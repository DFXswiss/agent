"""U-HUB-outbox-early (rule E-87, ADR-1191 sections 3 and 6): no item of a push runs while the push holds the scope head
of its workgroup (`agent_hub.outbox.process`, rules 2 and 2a).

Held: a push with an item that may wait for a lock stores its events in a transaction of their own, which commits
before the first item runs; the items then run in request order. The `runtime` items of one session from two devices
write the same `cost_hour` row: the push that writes it in its items holds no scope head, so a push that holds the head
and waits for the row never deadlocks with it. A reseal stops the push at its event: an item after it is not applied,
an item before it is kept.

The measurement (`timing`): two devices push the same mix into one workgroup at once - session events, `runtime`, a
`metrics` and a `usage` item, as a runner sends them - with and without a busy Python thread in the hub's process (a
thread that holds the interpreter about 85 % of the time). Each push's wait for the scope head (the call that takes it)
and its hold (from the end of that call to the end of its commit) are measured on the push's thread, once with the
events in a transaction of their own (rule 2) and once with the heads in the last pipeline (rule 2a, how the hub runs
this mix; that call only sends its statement, so its wait counts as hold there). The figures are printed
(`pytest -s`).
"""

from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.events import store
from agent_hub.http import timing
from agent_hub.outbox import process, routes
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox, item, sample, usage_body

RUNTIME_MS = 5_000
ROUNDS = 10
"""Pushes per device and cell of the measurement, after one warm push each."""
BUSY_SHARE = 0.85
"""The share of the time the busy thread holds the interpreter."""


def runtime_body(session: str, ms: int, *, end: str, vm_id: str = "vm-0000e001", **fields: Any) -> Json:
    """A `runtime` item body of a session VM of `session` for the `ms` before `end`."""
    body: Json = {
        "session_id": session,
        "vm_id": vm_id,
        "vm_kind": "session",
        "size": "session",
        "from": end,
        "to": end,
        "runtime_ms": ms,
    }
    body.update(fields)
    return body


class Runtime:
    """`runtime` items of the outbox's hub clock."""

    def __init__(self, outbox: Outbox) -> None:
        self.outbox = outbox

    def __call__(self, seq: int, session: str, ms: int = RUNTIME_MS, **fields: Any) -> Json:
        end = self.outbox.hub.clock()
        body = runtime_body(session, ms, end=format_time(end), **fields)
        body["from"] = format_time(end - timedelta(milliseconds=ms))
        return item(seq, "runtime", body)


def held(outbox: Outbox, session: str) -> int:
    """The milliseconds of the session's `held` reservation (`hub.reservation_counter`, the share of its items)."""
    rows = outbox.desk.rows(
        "SELECT COALESCE(sum(quantity), 0) FROM hub.reservation_counter WHERE session_id = %s AND resource = 'held'",
        session,
    )
    return int(rows[0][0])


def latest(outbox: Outbox, session: str) -> int:
    """The newest metrics rows of the session (`hub.metric_latest`)."""
    rows = outbox.desk.rows(
        "SELECT count(*) FROM hub.metric_latest WHERE entity_kind = 'session' AND entity_id::text = %s", session
    )
    return int(rows[0][0])


def metrics(seq: int, outbox: Outbox, session: str, seconds: float = 0) -> Json:
    return item(seq, "metrics", {"samples": [sample("session", session, outbox.now(seconds))]})


class Order:
    """For every item the push ran (`process.run_item`): its kind, `origin_seq` and whether its transaction held a scope
    head by then (`store._lock_heads` or `process.send_events` was called since the last commit)."""

    def __init__(self) -> None:
        self.heads = False
        self.ran: list[tuple[str, int, bool]] = []


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> Order:
    found = Order()
    lock_heads, send_events, run_item = store._lock_heads, store.send_events, process.run_item
    done = timing.statement_done

    def locked(*args: Any, **kwargs: Any) -> Any:
        found.heads = True
        return lock_heads(*args, **kwargs)

    def sent(*args: Any, **kwargs: Any) -> Any:
        found.heads = True
        return send_events(*args, **kwargs)

    def ran(context: Any, raw: Any, parsed: Any = None) -> Any:
        found.ran.append((raw.item_kind, raw.origin_seq, found.heads))
        return run_item(context, raw, parsed)

    def ended(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        if options.get("command") and timing.command_shape(query).text in {"COMMIT", "ROLLBACK"}:
            found.heads = False

    monkeypatch.setattr(store, "_lock_heads", locked)
    monkeypatch.setattr(process, "send_events", sent)
    monkeypatch.setattr(process, "run_item", ran)
    monkeypatch.setattr(timing, "statement_done", ended)
    return found


def test_no_item_runs_while_its_push_holds_a_scope_head(outbox: Outbox, order: Order) -> None:
    """The events are stored and committed before the first item runs, and the items keep their order. Before, every
    item but a leading `metrics` item ran under the scope head, also while it waited for a lock of another scope."""
    _task, session = outbox.session()
    runtime = Runtime(outbox)
    mac = runtime(7, session, vm_id="mac-0000e001", vm_kind="mac", size="mac")
    events = [outbox.scene.session_event(outbox.device, session) for _ in range(2)]
    items = [
        runtime(1, session),
        outbox.event(2, events[0]),
        runtime(3, session),
        metrics(4, outbox, session),
        outbox.usage(5, session),
        outbox.event(6, events[1]),
        mac,
        metrics(8, outbox, session, 1),
    ]
    assert {status for _seq, status, _error in outbox.statuses(*items)} == {"ok"}
    kinds = ("runtime", "event", "runtime", "metrics", "usage", "event", "runtime", "metrics")
    assert order.ran == [(kind, seq, False) for seq, kind in enumerate(kinds, start=1)]
    assert held(outbox, session) == 3 * RUNTIME_MS
    assert [row[0] for row in outbox.receipts()] == list(range(1, 9))
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert rows == [(event["header"]["id"], seq) for seq, event in enumerate(events, start=1)]


def test_the_runtime_items_of_one_session_from_two_devices_never_deadlock(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session's `runtime` items from two devices write the same `cost_hour` row (its key names no device). Device B
    wrote the row with a Mac item, in the transaction of its items, and has not committed; device A takes the
    workgroup's scope head with its event and waits for B's row behind it (rule 2a). B needs no scope head any more -
    its event is stored and committed - so A goes on with B's commit. When a push wrote such a row before it waited for
    the head (6fadbabd), the two waited for each other."""
    _task, session = outbox.session()
    other = outbox.scene.other_device
    runtime = Runtime(outbox)
    deadlocks: list[str] = []
    holding, release = threading.Event(), threading.Event()
    original, write_together = process.process, process._write_together

    def counted(connection: Any, device: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return original(connection, device, *args, **kwargs)
        except psycopg.errors.DeadlockDetected:
            deadlocks.append(str(device))
            raise

    def written(push: Any) -> None:
        write_together(push)
        if str(push.device) == other.id and not holding.is_set():
            with push.connection.pipeline():
                pass  # the end of the block waits for the rows sent so far: B holds them now
            holding.set()
            assert release.wait(30)

    monkeypatch.setattr(routes, "process", counted)
    monkeypatch.setattr(process, "_write_together", written)
    outbox.hub.clock.advance(0.3)  # the pacer's refill for one push of each device
    mac = runtime(2, session, vm_id="mac-0000e201", vm_kind="mac", size="mac")
    items = {
        "b": (other, [outbox.output(1, outbox.session(other)[1], device=other), mac]),
        "a": (outbox.device, [runtime(1, session), outbox.output(2, session)]),
    }
    answers: dict[str, Any] = {}

    def push(name: str) -> None:
        device, pushed = items[name]
        answers[name] = outbox.push(*pushed, device=device, pace=False)

    pushes = {name: threading.Thread(target=push, args=(name,)) for name in items}
    pushes["b"].start()
    try:
        assert holding.wait(30)
        pushes["a"].start()
        until_waiting(outbox.hub.pool, what="device A (for the row of device B)")
    finally:
        release.set()
    for thread in pushes.values():
        thread.join(60)
    assert deadlocks == []
    for name in ("a", "b"):
        assert answers[name].status_code == 200, answers[name].text
        assert {result["status"] for result in answers[name].json()["results"]} == {"ok"}
    assert held(outbox, session) == 2 * RUNTIME_MS


def test_a_reseal_before_an_item_applies_nothing_after_it(outbox: Outbox) -> None:
    """The push stores what comes before the reseal, and nothing of the items behind the resealed event."""
    _task, session = outbox.session()
    runtime = Runtime(outbox)
    stale = outbox.output(2, session, epoch=3)
    body = outbox.ok(runtime(1, session), stale, metrics(3, outbox, session), outbox.usage(4, session))
    assert body == {
        "acked_through": 1,
        "results": [{"origin_seq": 1, "status": "ok"}, {"origin_seq": 2, "status": "reseal"}],
    }
    assert outbox.position() == 1
    assert outbox.receipts() == [(1, "runtime", "ok", None)]
    assert held(outbox, session) == RUNTIME_MS
    assert latest(outbox, session) == 0
    assert outbox.desk.rows("SELECT count(*) FROM hub.event WHERE origin_seq IS NOT NULL") == [(0,)]
    assert outbox.desk.rows("SELECT count(*) FROM hub.usage_counter WHERE session_id = %s", session) == [(0,)]
    # the runner re-seals origin_seq 2 and pushes the rest again: each item counts once
    resealed = outbox.output(2, session)
    pushed = [resealed, metrics(3, outbox, session), outbox.usage(4, session)]
    assert outbox.statuses(*pushed) == [(2, "ok", None), (3, "ok", None), (4, "ok", None)]
    assert latest(outbox, session) == 1
    scope_seqs = outbox.desk.rows("SELECT scope_seq FROM hub.event WHERE scope_id = %s", outbox.desk.wg)
    assert scope_seqs == [(1,)]


def test_a_reseal_keeps_the_items_before_it(outbox: Outbox, order: Order) -> None:
    _task, session = outbox.session()
    stale = outbox.output(3, session, epoch=3)
    body = outbox.ok(metrics(1, outbox, session), outbox.output(2, session), stale, outbox.usage(4, session))
    assert body["acked_through"] == 2
    assert [result["status"] for result in body["results"]] == ["ok", "ok", "reseal"]
    assert latest(outbox, session) == 1
    assert order.ran[-2:] == [("metrics", 1, False), ("event", 2, False)]


# --- measurement ---


class Holds:
    """Per push, on its thread: the wait for the scope head (the call that locks it), its hold (from the end of that
    call to the end of the commit) and both together (from the call to the end of the commit)."""

    def __init__(self) -> None:
        self.spans: list[float] = []
        self.holds: list[float] = []
        self.waits: list[float] = []
        self._begun: dict[int, tuple[float, float]] = {}
        self._mutex = threading.Lock()

    def lock(self, call: Callable[[], Any]) -> Any:
        begun = time.perf_counter()
        try:
            return call()
        finally:
            ended = time.perf_counter()
            with self._mutex:
                self._begun[threading.get_ident()] = (begun, ended)
                self.waits.append(ended - begun)

    def committed(self) -> None:
        ended = time.perf_counter()
        with self._mutex:
            begun = self._begun.pop(threading.get_ident(), None)
            if begun is not None:
                self.spans.append(ended - begun[0])
                self.holds.append(ended - begun[1])

    def clear(self) -> None:
        with self._mutex:
            self.spans.clear()
            self.holds.clear()
            self.waits.clear()


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch) -> Holds:
    found = Holds()
    lock_heads, send_events, done = store._lock_heads, store.send_events, timing.statement_done

    def measured_lock(*args: Any, **kwargs: Any) -> Any:
        return found.lock(lambda: lock_heads(*args, **kwargs))

    def measured_send(*args: Any, **kwargs: Any) -> Any:
        return found.lock(lambda: send_events(*args, **kwargs))

    def measured_done(query: Any, seconds: float, **kwargs: Any) -> None:
        done(query, seconds, **kwargs)
        if kwargs.get("command") and timing.command_shape(query).text == "COMMIT":
            found.committed()

    monkeypatch.setattr(store, "_lock_heads", measured_lock)
    monkeypatch.setattr(process, "send_events", measured_send)
    monkeypatch.setattr(timing, "statement_done", measured_done)
    return found


@pytest.fixture
def busy() -> Iterator[Callable[[bool], None]]:
    """A thread that holds the interpreter `BUSY_SHARE` of the time while on (pure Python work, short sleeps)."""
    on, stop = threading.Event(), threading.Event()

    def run() -> None:
        while not stop.is_set():
            if not on.wait(0.05):
                continue
            until = time.perf_counter() + 0.010 * BUSY_SHARE
            while time.perf_counter() < until:
                pass
            time.sleep(0.010 * (1 - BUSY_SHARE))

    thread = threading.Thread(target=run, name="outbox-busy-interpreter", daemon=True)
    thread.start()

    def switch(value: bool) -> None:
        if value:
            on.set()
        else:
            on.clear()

    yield switch
    stop.set()
    on.set()
    thread.join(5)


class Device:
    """One pushing device of the measurement: its session, its next `origin_seq` and the answers of its pushes."""

    def __init__(self, outbox: Outbox, actor: Actor, vm: str) -> None:
        self.outbox, self.actor, self.vm = outbox, actor, vm
        self.session = outbox.session(actor)[1]
        self.seq = 0
        self.statuses: set[str] = set()

    def mix(self) -> list[Json]:
        """A push as a runner sends it: two session events, four `runtime` items, one `metrics` and one `usage`."""
        outbox, session, base = self.outbox, self.session, self.seq
        self.seq += 8
        runtime = Runtime(outbox)

        def event(seq: int) -> Json:
            return outbox.event(seq, outbox.scene.session_event(self.actor, session))

        return [
            runtime(base + 1, session, vm_id=self.vm),
            event(base + 2),
            runtime(base + 3, session, vm_id=self.vm),
            item(base + 4, "metrics", {"samples": [sample("session", session, outbox.now())]}),
            runtime(base + 5, session, vm_id=self.vm),
            event(base + 6),
            runtime(base + 7, session, vm_id=self.vm),
            item(base + 8, "usage", usage_body(session)),
        ]


def _push(device: Device, items: list[Json], barrier: threading.Barrier, errors: list[BaseException]) -> None:
    """One push of `device` once every device of the round is ready; a failure goes to `errors`."""
    try:
        barrier.wait()
        answer = device.outbox.fleet.client(device.actor).post("/v1/device/outbox", json={"items": items})
        assert answer.status_code == 200, answer.text
        device.statuses |= {result["status"] for result in answer.json()["results"]}
    except BaseException as error:  # reported by the round
        errors.append(error)


def _rounds(outbox: Outbox, devices: list[Device], rounds: int) -> None:
    """`rounds` rounds in which every device pushes its mix at once (one thread per device)."""
    for _ in range(rounds):
        outbox.hub.clock.advance(0.3)  # the pacer's refill for one push of each device
        barrier = threading.Barrier(len(devices), timeout=30)
        errors: list[BaseException] = []
        threads = [threading.Thread(target=_push, args=(device, device.mix(), barrier, errors)) for device in devices]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert errors == []


def _figures(values: list[float]) -> str:
    ordered = sorted(values)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)]
    return f"p50={statistics.median(ordered) * 1000:.1f} p99={p99 * 1000:.1f} max={ordered[-1] * 1000:.1f}"


@pytest.mark.timing
def test_the_hold_of_the_scope_head_by_concurrent_pushes_of_a_runner_mix(
    outbox: Outbox, holds: Holds, busy: Callable[[bool], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = [Device(outbox, outbox.device, "vm-0000e101"), Device(outbox, outbox.scene.other_device, "vm-0000e102")]
    _rounds(outbox, devices, 1)  # warm: the devices' stream rows, the hub's caches
    measured: dict[tuple[bool, str], int] = {}
    lines: list[str] = []
    for loaded in (False, True):
        for mode in ("apart", "last"):
            with monkeypatch.context() as patch:
                if mode == "apart":
                    patch.setattr(process, "takes_heads_last", lambda *_args: False)  # rule 2, not 2a
                busy(loaded)
                holds.clear()
                try:
                    # the frames of the `usage` items on the notification worker, as production sends them
                    with real_decisions(outbox.hub.app.state.hub):
                        _rounds(outbox, devices, ROUNDS)
                finally:
                    busy(False)
            measured[(loaded, mode)] = len(holds.holds)
            lines.append(
                f"scope-head gil_busy={loaded} mode={mode} pushes={len(holds.holds)}"
                f" hold_ms {_figures(holds.holds)} take_heads_ms {_figures(holds.waits)}"
                f" take_heads_to_commit_ms {_figures(holds.spans)}"
            )
    print("\n" + "\n".join(lines))
    assert all(device.statuses == {"ok"} for device in devices), [device.statuses for device in devices]
    # every push of every cell was measured; the figures are the report (the order is proven by the tests above)
    assert set(measured.values()) == {ROUNDS * len(devices)}, measured
