"""The locks of concurrent pushes that carry a meter pass's `runtime` items (rule E-87, ADR-1191 sections 2, 3 and 6).

The runner's meter enqueues one `runtime` item per holder of every running VM in one transaction every 5 s
(`agent_runner.billing.meter`), so one push carries as many as the device runs VMs. Two devices push into one workgroup
at once: an `audit` item, two session events, the `runtime` items of `VMS` VMs, a `metrics` and a `usage` item, on an
idle hub and beside a thread that keeps the interpreter busy.

Not driven here: the copy of a late push the runner sends (ADR-050), which waits for the device's stream row as long as
the push it copies runs. That is a cause of its own, still open, with its figures in
`docs/platform/hub-call-inventory/V2.md` (#2706).

Measured on each push's own thread, for every single push: the wait for and the hold of the device's stream row, of the
workgroup's scope head and of the audit lock, in milliseconds and in statements up to the commit, and the hub's own
time of every request (the figures are printed, `pytest -s`). A push runs in two transactions here (its `audit` item,
`agent_hub.outbox.process`, rule 2), each measured on its own: the one of its events takes the scope head, the one of
its items the audit lock.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from threading import local
from typing import Any

import pytest

from agent_hub.events import store
from agent_hub.http import timing
from agent_hub.outbox import process, routes
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox, item, sample, usage_body
from tests.platform.hub.outbox.test_early_items import Runtime, busy

__all__ = ["busy"]
ROUTE = "/v1/device/outbox"
VMS = (4, 16)
"""The running VMs of a device, one `runtime` item each: an assumption of the measurement, not a production count."""
ROUNDS = 8
STREAM = "SELECT last_origin_seq FROM hub.device_stream"
AUDIT = "pg_advisory_xact_lock"
WRITES = ("hub.reservation_counter", "hub.cost_hour", "hub.unheld_cost_hour")


@dataclass
class Push:
    """One transaction of a push on its thread: every statement as `(begun, ended, text)` and the call that locks its
    heads."""

    device: str
    pid: int
    statements: list[tuple[float, float, str]] = field(default_factory=list)
    head: tuple[float, float] | None = None
    ended: float = 0.0

    def locked(self, text: str) -> tuple[float, float] | None:
        """When the first statement with `text` began and ended; the stream row's goes out in a pipeline, so it is held
        at the latest when the wait of that pipeline ends."""
        for at, (begun, ended, shape) in enumerate(self.statements):
            if text in shape:
                later = self.statements[at + 1 :] if text == STREAM else []
                return begun, next((until for _b, until, sent in later if sent == timing.PIPELINE_WAIT), ended)
        return None

    def held(self, lock: tuple[float, float] | None) -> tuple[float, float, int] | None:
        """The wait for the lock, its hold up to the commit (both ms) and the statements run under it."""
        if lock is None:
            return None
        under = sum(begun >= lock[1] for begun, _ended, _text in self.statements)
        return (lock[1] - lock[0]) * 1000, (self.ended - lock[1]) * 1000, under


class Watch:
    """The pushes and the hub's time of every request of the route while the test runs."""

    def __init__(self) -> None:
        self.pushes: list[Push] = []
        self.requests: list[float] = []
        self._local = local()

    def begun(self, push: Push) -> None:
        self._local.push = push

    def statement(self, begun: float, ended: float, text: str) -> None:
        push: Push | None = getattr(self._local, "push", None)
        if push is None:
            return
        push.statements.append((begun, ended, text))
        if text in {"COMMIT", "ROLLBACK"}:
            push.ended = ended
            self.pushes.append(push)
            self._local.push = None

    def head(self, begun: float, ended: float) -> None:
        push: Push | None = getattr(self._local, "push", None)
        if push is not None and push.head is None:
            push.head = (begun, ended)

    def clear(self) -> None:
        self.pushes, self.requests = [], []


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> Watch:
    found = Watch()
    lock_heads, send_events, done = store._lock_heads, store.send_events, timing.statement_done
    record = timing.TIMINGS.request

    def measured_transaction(original: Any) -> Any:
        def measured(connection: Any, device: Any, *args: Any, **kwargs: Any) -> Any:
            found.begun(Push(str(device), connection.info.backend_pid))
            return original(connection, device, *args, **kwargs)

        return measured

    def measured_heads(original: Any) -> Any:
        def measured(*args: Any, **kwargs: Any) -> Any:
            begun = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                found.head(begun, time.perf_counter())

        return measured

    def measured_done(query: Any, seconds: float, **options: Any) -> None:
        ended = time.perf_counter()
        done(query, seconds, **options)
        if options.get("fixed") is not None:
            text = options["fixed"].text
        else:
            text = timing.command_shape(query).text if options.get("command") else timing.query_text(query)
        found.statement(ended - seconds, ended, text)

    def measured_request(method: str, route: str, kind: str, seconds: float) -> None:
        record(method, route, kind, seconds)
        if route == ROUTE:
            found.requests.append(seconds * 1000)

    monkeypatch.setattr(routes, "process", measured_transaction(process.process))
    monkeypatch.setattr(routes, "store_first", measured_transaction(process.store_first))
    monkeypatch.setattr(store, "_lock_heads", measured_heads(lock_heads))
    monkeypatch.setattr(process, "send_events", measured_heads(send_events))
    monkeypatch.setattr(timing, "statement_done", measured_done)
    monkeypatch.setattr(timing.TIMINGS, "request", measured_request)
    return found


class Runner:
    """One pushing device with three sessions: its next `origin_seq` and the body of its next push."""

    def __init__(self, outbox: Outbox, actor: Actor, name: str) -> None:
        self.outbox, self.actor, self.name = outbox, actor, name
        self.sessions = [outbox.session(actor)[1] for _ in range(3)]
        self.seq = 0

    def mix(self, vms: int) -> list[Json]:
        outbox, runtime, first = self.outbox, Runtime(self.outbox), self.sessions[0]

        def event() -> Json:
            return {"event": outbox.scene.session_event(self.actor, first)}

        alert = {"action": "runner.alert", "result": "ok", "target_kind": "device", "target_id": "x"}
        bodies: list[tuple[str, Json]] = [
            ("audit", {**alert, "detail": {"alert": "vm_budget_exceeded", "value": 2}}),
            ("event", event()),
            *(
                ("runtime", runtime(0, self.sessions[vm % 3], vm_id=f"vm-0000{self.name}{vm:02x}", cpus=2)["body"])
                for vm in range(vms)
            ),
            ("event", event()),
            ("metrics", {"samples": [sample("session", first, outbox.now())]}),
            ("usage", usage_body(first)),
        ]
        begun, self.seq = self.seq, self.seq + len(bodies)
        return [item(begun + at, kind, body) for at, (kind, body) in enumerate(bodies, start=1)]


def _round(outbox: Outbox, runners: list[Runner], vms: int) -> None:
    """Every device pushes at once."""
    outbox.hub.clock.advance(0.3)
    bodies = [(runner, runner.mix(vms)) for runner in runners]
    barrier = threading.Barrier(len(bodies), timeout=30)
    errors: list[BaseException] = []

    def push(runner: Runner, items: list[Json]) -> None:
        try:
            barrier.wait()
            answer = outbox.fleet.client(runner.actor).post(ROUTE, json={"items": items})
            assert answer.status_code == 200, answer.text
            assert {result["status"] for result in answer.json()["results"]} == {"ok"}
        except BaseException as error:  # reported by the round
            errors.append(error)

    threads = [threading.Thread(target=push, args=body) for body in bodies]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []


def _figure(values: list[float]) -> str:
    return "-" if not values else f"{min(values):.1f}..{max(values):.1f}"


def _lines(cell: str, watch: Watch) -> Iterator[str]:
    """The figures of a cell: the smallest and the largest of each, never an average."""
    yield f"{cell} request_ms {_figure(watch.requests)} over_100={sum(ms > 100 for ms in watch.requests)}"
    for name, locks in (
        ("stream", [push.held(push.locked(STREAM)) for push in watch.pushes]),
        ("head", [push.held(push.head) for push in watch.pushes]),
        ("audit", [push.held(push.locked(AUDIT)) for push in watch.pushes]),
    ):
        found = [lock for lock in locks if lock is not None]
        yield (
            f"{cell} {name} n={len(found)} wait_ms {_figure([lock[0] for lock in found])}"
            f" hold_ms {_figure([lock[1] for lock in found])} statements {_figure([lock[2] for lock in found])}"
        )


@pytest.mark.timing
def test_the_locks_of_concurrent_pushes_with_the_runtime_items_of_a_meter_pass(
    outbox: Outbox, watch: Watch, busy: Any
) -> None:
    runners = [Runner(outbox, outbox.device, "a0"), Runner(outbox, outbox.scene.other_device, "b0")]
    _round(outbox, runners, 1)  # warm: the devices' stream rows, the hub's caches
    lines: list[str] = []
    under: set[int] = set()
    for vms in VMS:
        for loaded in (False, True):
            watch.clear()
            busy(loaded)
            try:
                for _ in range(ROUNDS):
                    _round(outbox, runners, vms)
            finally:
                busy(False)
            cell = f"runtime-hold vms={vms} busy={loaded}"
            lines.extend(_lines(cell, watch))
            lines.extend("push " + json.dumps(_single(push, cell)) for push in watch.pushes)
            assert len(watch.requests) == ROUNDS * len(runners)
            assert len(watch.pushes) == 2 * len(watch.requests)
            heads = [push for push in watch.pushes if push.head is not None]
            assert len(heads) == len(watch.requests)
            assert not any(push.locked(AUDIT) for push in heads), "a push held its scope head and the audit lock"
            under.update(held[2] for push in watch.pushes if (held := push.held(push.head)) is not None)
    print("\n" + "\n".join(lines))
    assert len(under) == 1, "the statements under the scope head grow with the runtime items of a push"


def _single(push: Push, cell: str) -> Json:
    """One push for the report: who it was and its three locks (wait ms, hold ms, statements)."""
    locks = {"stream": push.locked(STREAM), "head": push.head, "audit": push.locked(AUDIT)}
    found: Json = {"cell": cell, "device": push.device[-4:], "pid": push.pid, "all": len(push.statements)}
    found["ended"] = round(push.ended, 4)
    found["writes"] = sum(any(table in text for table in WRITES) for _b, _e, text in push.statements)
    for name, lock in locks.items():
        held = push.held(lock)
        found[name] = None if held is None or lock is None else [round(lock[1], 4), *(round(part, 1) for part in held)]
    return found
