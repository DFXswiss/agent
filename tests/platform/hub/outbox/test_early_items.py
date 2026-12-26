"""U-HUB-outbox-early (rule E-87, ADR-1191 sections 3 and 6): the items of a push that need none of the event phase's
locks and share no row with another push run before it (`agent_hub.outbox.process.early_items`, rule 2), so a push
holds the scope head of its workgroup, the org rows and the audit lock for less.

Held: a `metrics` item before which the push holds only events, `runtime` and `metrics` items runs before the scope
heads are locked (`agent_hub.events.store._lock_heads`); every other item, every `runtime` item too, runs after them, in
request order, as before. The `runtime` items of one session from two devices write the same `cost_hour` row: both run
under the scope head, so neither push holds that row while it waits for the head, and they never deadlock. A reseal
stops the push at its event: an early item after it is not applied (the attempt is rolled back and the push runs as
without early items), an early item before it is kept.

The measurement (`timing`): two devices push the same mix into one workgroup at once - session events, `runtime`, a
`metrics` and a `usage` item, as a runner sends them - with and without a busy Python thread in the hub's process (a
thread that holds the interpreter about 85 % of the time). Each push's wait for the scope head (the call that locks it)
and its hold (from the end of that call to the end of its commit) are measured on the push's thread, once with the
early items and once with none (`early_items` answering nothing: the order of before, events first). The figures are
printed (`pytest -s`).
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
from agent_hub.outbox.bodies import RawItem, RuntimeBody
from agent_hub.outbox.process import Planned, early_items, parse_all
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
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
    """For every item the push ran (`process.run_item`): its kind, `origin_seq` and whether the push held its scope
    heads by then (`store._lock_heads` was called)."""

    def __init__(self) -> None:
        self.heads = False
        self.ran: list[tuple[str, int, bool]] = []


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> Order:
    found = Order()
    lock_heads, run_item = store._lock_heads, process.run_item

    def locked(*args: Any, **kwargs: Any) -> Any:
        found.heads = True
        return lock_heads(*args, **kwargs)

    def ran(context: Any, raw: Any, parsed: Any = None) -> Any:
        found.ran.append((raw.item_kind, raw.origin_seq, found.heads))
        return run_item(context, raw, parsed)

    monkeypatch.setattr(store, "_lock_heads", locked)
    monkeypatch.setattr(process, "run_item", ran)
    return found


def test_leading_metrics_items_run_before_the_scope_heads_are_taken(outbox: Outbox, order: Order) -> None:
    """The scope head is not taken yet while a leading `metrics` item runs; the events, the `runtime` and `usage`
    items and a `metrics` item after another kind run under it. Develop ran every item after the event phase."""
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
    assert order.ran == [
        ("metrics", 4, False),
        ("runtime", 1, True),
        ("event", 2, True),
        ("runtime", 3, True),
        ("usage", 5, True),
        ("event", 6, True),
        ("runtime", 7, True),
        ("metrics", 8, True),  # after the `usage` item: it keeps its place
    ]
    assert held(outbox, session) == 3 * RUNTIME_MS
    assert [row[0] for row in outbox.receipts()] == list(range(1, 9))
    rows = outbox.desk.rows(
        "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq", outbox.desk.wg
    )
    assert rows == [(event["header"]["id"], seq) for seq, event in enumerate(events, start=1)]


def test_the_runtime_items_of_one_session_from_two_devices_never_deadlock(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One session's `runtime` items from two devices write the same `cost_hour` row (its key names no device). Device
    B holds the workgroup's scope head and writes the row with a Mac item after its event phase; device A pushes a
    `runtime` item of the same session and an event. When A's item ran before the event phase (6fadbabd), A held the
    row while it waited for B's head, and B waited for A's row: a deadlock that PostgreSQL broke by aborting one push.
    Now A's item runs under the head as well, so A waits for B's commit before it writes anything and nothing
    deadlocks."""
    _task, session = outbox.session()
    other = outbox.scene.other_device
    runtime = Runtime(outbox)
    deadlocks: list[str] = []
    phased: set[str] = set()
    ran: list[tuple[str, str, bool]] = []
    written = _written_behind_the_heads(monkeypatch, phased, outbox.device.id)
    holding, release = threading.Event(), threading.Event()
    original, store_events, run_item = process.process, process.store_events, process.run_item

    def counted(connection: Any, device: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return original(connection, device, *args, **kwargs)
        except psycopg.errors.DeadlockDetected:
            deadlocks.append(str(device))
            raise

    def in_order(context: Any, raw: Any, parsed: Any = None) -> Any:
        # each device pushes once: whether its push's event phase (and with it the scope head) came before the item
        ran.append((str(context.device), raw.item_kind, str(context.device) in phased))
        return run_item(context, raw, parsed)

    def heads_held(push: Any, new: Any, parsed: Any) -> Any:
        phase = store_events(push, new, parsed)
        phased.add(str(push.device))
        if str(push.device) == other.id and not holding.is_set():
            holding.set()  # B holds the scope head until its commit
            assert release.wait(30)
        return phase

    monkeypatch.setattr(routes, "process", counted)
    monkeypatch.setattr(process, "store_events", heads_held)
    monkeypatch.setattr(process, "run_item", in_order)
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
    assert holding.wait(30)
    pushes["a"].start()
    _until_a_lock_wait(outbox)
    release.set()
    for thread in pushes.values():
        thread.join(60)
    assert deadlocks == []
    # B's Mac item, whose chain writes, ran after its push's event phase; A's item writes nothing itself, and the
    # rows of both were written under the scope head: neither push holds a `cost_hour` row of the session while it
    # waits for the scope head, so no cycle can form
    runtime_items = [(device, after) for device, kind, after in ran if kind == "runtime"]
    assert sorted(runtime_items) == sorted([(outbox.device.id, False), (other.id, True)])
    assert sorted(written) == sorted([(outbox.device.id, True), (other.id, True)])
    for name in ("a", "b"):
        assert answers[name].status_code == 200, answers[name].text
        assert {result["status"] for result in answers[name].json()["results"]} == {"ok"}
    assert held(outbox, session) == 2 * RUNTIME_MS


def _written_behind_the_heads(monkeypatch: pytest.MonkeyPatch, phased: set[str], last: str) -> list[tuple[str, bool]]:
    """The devices whose pushes wrote their common rows, each with whether its scope head was taken before; the device
    `last` takes its heads with the first statement of its last pipeline and is added to `phased` there."""
    found: list[tuple[str, bool]] = []
    send_events, write_together = store.send_events, process._write_together

    def heads_sent(connection: Any, ready: Any, *, now: Any) -> Any:
        phased.add(last)
        return send_events(connection, ready, now=now)

    def rows_written(push: Any) -> None:
        found.append((str(push.device), str(push.device) in phased))
        write_together(push)

    monkeypatch.setattr(process, "send_events", heads_sent)
    monkeypatch.setattr(process, "_write_together", rows_written)
    return found


def _until_a_lock_wait(outbox: Outbox) -> None:
    """Until a backend of the hub waits for a lock (device A behind device B), at most 5 s."""
    until = time.perf_counter() + 5
    query = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
    while time.perf_counter() < until and int(outbox.desk.rows(query)[0][0]) == 0:
        time.sleep(0.02)


def _planned(*items: Json) -> list[Planned]:
    return [Planned(RawItem.model_validate(raw), b"", resend=False) for raw in items]


def test_the_early_items_of_a_push() -> None:
    session, end = new_id(), "2026-12-24T12:00:00.000Z"
    body = {"samples": [sample("session", session, end)]}
    new = _planned(
        item(1, "metrics", body),
        item(2, "event", {"event": {}}),
        item(3, "runtime", runtime_body(session, 10, end=end)),
        item(4, "runtime", runtime_body(session, 10, end=end, vm_id="mac-0000e002", vm_kind="mac", size="mac")),
        item(5, "metrics", body),
        item(6, "metrics", {"samples": "none"}),  # its body does not parse: refused in its place
        item(7, "metrics", body),
        item(8, "usage", usage_body(session)),
        item(9, "runtime", runtime_body(session, 10, end=end)),
        item(10, "metrics", body),
    )
    parsed = parse_all([entry.item for entry in new])
    assert isinstance(parsed[3], RuntimeBody)
    assert isinstance(parsed[4], RuntimeBody)
    # no `runtime` item, of any device or VM: its rows are shared with the late `runtime` items of other devices
    assert [entry.origin_seq for entry in early_items(new, parsed)] == [1, 5, 7]


def test_a_reseal_before_an_early_item_applies_nothing_after_it(outbox: Outbox) -> None:
    """The `metrics` item after the resealed event ran before the event phase: the attempt is rolled back, and the
    push stores what comes before the reseal, as without early items."""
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


def test_a_reseal_after_the_early_items_keeps_them(outbox: Outbox, order: Order) -> None:
    _task, session = outbox.session()
    stale = outbox.output(3, session, epoch=3)
    body = outbox.ok(metrics(1, outbox, session), outbox.output(2, session), stale, outbox.usage(4, session))
    assert body["acked_through"] == 2
    assert [result["status"] for result in body["results"]] == ["ok", "ok", "reseal"]
    assert latest(outbox, session) == 1
    assert order.ran[0] == ("metrics", 1, False)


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
    lock_heads, done = store._lock_heads, timing.statement_done

    def measured_lock(*args: Any, **kwargs: Any) -> Any:
        return found.lock(lambda: lock_heads(*args, **kwargs))

    def measured_done(query: Any, seconds: float, **kwargs: Any) -> None:
        done(query, seconds, **kwargs)
        if kwargs.get("command") and timing.command_shape(query).text == "COMMIT":
            found.committed()

    monkeypatch.setattr(store, "_lock_heads", measured_lock)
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
        for mode in ("events_first", "early"):
            with monkeypatch.context() as patch:
                patch.setattr(process, "takes_heads_last", lambda *_args: False)  # rule 2, not 2a
                if mode == "events_first":
                    patch.setattr(process, "early_items", lambda *_args: [])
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
                f"early-items gil_busy={loaded} mode={mode} pushes={len(holds.holds)}"
                f" hold_ms {_figures(holds.holds)} take_heads_ms {_figures(holds.waits)}"
                f" take_heads_to_commit_ms {_figures(holds.spans)}"
            )
    print("\n" + "\n".join(lines))
    assert all(device.statuses == {"ok"} for device in devices), [device.statuses for device in devices]
    # every push of every cell was measured; the figures are the report (the order is proven by the tests above)
    assert set(measured.values()) == {ROUNDS * len(devices)}, measured
