"""The locks of concurrent pushes that carry a meter pass's `runtime` items (rule E-87, ADR-1191 section 3).

The runner's meter enqueues one `runtime` item per holder of every running VM in one transaction every 5 s
(`agent_runner.billing.meter`), so one push carries as many as the device runs VMs. Two devices push into one workgroup
at once: an `audit` item, two session events, the `runtime` items of `VMS` VMs, a `metrics` and a `usage` item.

Not driven here: the copy of a late push the runner sends (ADR-050), which waits for the device's stream row as long as
the push it copies runs. That is a cause of its own, still open, with its figures in
`docs/platform/hub-call-inventory/V2.md` (#2706).

Read on each push's own thread, for every single push: whether it takes the workgroup's scope head and the audit lock,
and how many statements run under the scope head up to the commit. The time of a statement only orders it before or
after the lock; no test here judges a duration (ADR-3753). A push runs in one part here (`agent_hub.outbox.process`,
rule 2a): for its `audit` item it takes the audit lock before its items and the scope head last, so it never waits for
the audit lock while it holds the head, and what runs behind either lock does not grow with the running VMs.
"""

from __future__ import annotations

import threading
import time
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
from tests.platform.hub.outbox.test_early_items import Runtime

ROUTE = "/v1/device/outbox"
VMS = (4, 16)
"""The running VMs of a device, one `runtime` item each: two sizes, so a count that grows with them shows."""
ROUNDS = 2
AUDIT = "pg_advisory_xact_lock"
HEAD = "INSERT INTO hub.scope_head"


@dataclass
class Push:
    """One transaction of a push on its thread: every statement as `(begun, text)` and when the call that locks its
    heads ended."""

    statements: list[tuple[float, str]] = field(default_factory=list)
    head: float | None = None

    def places(self, text: str) -> list[int]:
        """The places of the statements with `text`, in the order they ran."""
        return [at for at, (_begun, shape) in enumerate(self.statements) if text in shape]

    def under_head(self) -> int | None:
        """The statements run under the scope head, up to the commit; None for a push that locks no head."""
        if self.head is None:
            return None
        return sum(begun >= self.head for begun, _text in self.statements)


class Watch:
    """The pushes and the requests of the route while the test runs."""

    def __init__(self) -> None:
        self.pushes: list[Push] = []
        self.requests: list[str] = []
        self._local = local()

    def begun(self, push: Push) -> None:
        self._local.push = push

    def statement(self, begun: float, text: str) -> None:
        push: Push | None = getattr(self._local, "push", None)
        if push is None:
            return
        push.statements.append((begun, text))
        if text in {"COMMIT", "ROLLBACK"}:
            self.pushes.append(push)
            self._local.push = None

    def head(self, ended: float) -> None:
        push: Push | None = getattr(self._local, "push", None)
        if push is not None and push.head is None:
            push.head = ended

    def clear(self) -> None:
        self.pushes, self.requests = [], []


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> Watch:
    found = Watch()
    lock_heads, send_events, done = store._lock_heads, store.send_events, timing.statement_done
    record = timing.TIMINGS.request

    def measured_transaction(original: Any) -> Any:
        def measured(*args: Any, **kwargs: Any) -> Any:
            found.begun(Push())
            return original(*args, **kwargs)

        return measured

    def measured_heads(original: Any) -> Any:
        def measured(*args: Any, **kwargs: Any) -> Any:
            try:
                return original(*args, **kwargs)
            finally:
                found.head(time.perf_counter())

        return measured

    def measured_done(query: Any, seconds: float, **options: Any) -> None:
        ended = time.perf_counter()
        done(query, seconds, **options)
        if options.get("fixed") is not None:
            text = options["fixed"].text
        else:
            text = timing.command_shape(query).text if options.get("command") else timing.query_text(query)
        found.statement(ended - seconds, text)

    def measured_request(method: str, route: str, kind: str, seconds: float) -> None:
        record(method, route, kind, seconds)
        if route == ROUTE:
            found.requests.append(kind)

    monkeypatch.setattr(routes, "process", measured_transaction(process.process))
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


def test_the_locks_of_concurrent_pushes_with_the_runtime_items_of_a_meter_pass(outbox: Outbox, watch: Watch) -> None:
    """Every push runs in one transaction that waits for the audit lock before it takes the scope head, never behind it;
    as many statements run behind the audit lock and under the scope head for sixteen VMs as for four."""
    runners = [Runner(outbox, outbox.device, "a0"), Runner(outbox, outbox.scene.other_device, "b0")]
    _round(outbox, runners, 1)  # first: the devices' stream rows, the hub's caches
    under: set[int] = set()
    behind: set[int] = set()
    for vms in VMS:
        watch.clear()
        for _ in range(ROUNDS):
            _round(outbox, runners, vms)
        assert len(watch.requests) == ROUNDS * len(runners)
        assert len(watch.pushes) == len(watch.requests)
        for push in watch.pushes:
            audits, [head] = push.places(AUDIT), push.places(HEAD)
            assert audits, "a push with an audit item took no audit lock"
            assert max(audits) < head, "a push asked for the audit lock while it held its scope head"
            behind.add(len(push.statements) - audits[0])
        under.update(count for push in watch.pushes if (count := push.under_head()) is not None)
    assert len(under) == 1, "the statements under the scope head grow with the runtime items of a push"
    assert len(behind) == 1, "the statements behind the audit lock grow with the runtime items of a push"
