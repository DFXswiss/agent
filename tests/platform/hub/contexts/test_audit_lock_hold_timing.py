"""U-HUB-contexts (timing, ADR-1191; Review 2 of #2562, findings 4 and 7): how long the requests on the paths of the
global audit lock wait for it and hold it, each route in threads of its own at the same time.

The order of `agent_hub.sessions.taskstate` (the audit lock before the task rows) makes a writer hold the audit lock
from its task lock on, so a request that ends without a change, or a job that only reads before it decides, held the
one lock every writer of the hub queues for. The routes measured: a repeated `PUT /v1/tasks/{task}/watch`, a
`DELETE /v1/tasks/{task}/modes/{mode}` of a mode that is off, `supervision.step` of a task with nothing to decide, a
pr-watch report with a conflict, a registration, an unchanged `POST /v1/device/pr-outcomes`, a session's transition
and an operation's result - and every job of the hub that takes the lock meanwhile.

The measure is taken with the hub's own code, on every connection: a statement that takes the audit lock
(`WAIT_AUDIT_LOCK`, `append_audit`'s own, or a try that got it) starts a hold and its time is the wait; the end of the
outermost transaction (commit or rollback) ends it. Each grant is named by the outermost frame of the hub's code that
asked for it (the route's module and function). In a pipeline the wait is not seen and the hold counts from the
statement's send (a bound from above). The figures are printed (`audit-lock`, `flow`); every hold and every wait must
stay below `BOUND_MS` - no average or percentile excuses one."""

from __future__ import annotations

import threading
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import partial
from itertools import cycle
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.sessions.effects import Effects
from agent_hub.supervision import store as supervision
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops

pytestmark = [pytest.mark.timing]
ROUNDS = 4
"""Requests per thread."""
BOUND_MS = maximum.DEFAULT_MS


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@dataclass
class Holds:
    """The grants of the audit lock by the name of their asker: waits and holds in ms (module docstring)."""

    guard: threading.Lock = field(default_factory=threading.Lock)
    open: dict[int, tuple[str, float]] = field(default_factory=dict)
    waits: dict[str, list[float]] = field(default_factory=dict)
    holds: dict[str, list[float]] = field(default_factory=dict)
    pipelined: dict[str, int] = field(default_factory=dict)

    def granted(self, connection: Any, name: str, at: float, wait: float | None) -> None:
        with self.guard:
            self.open[id(connection)] = (name, at)
            if wait is None:
                self.pipelined[name] = self.pipelined.get(name, 0) + 1
            else:
                self.waits.setdefault(name, []).append(wait * 1000)

    def ended(self, connection: Any) -> None:
        if connection.info.transaction_status != TransactionStatus.IDLE:
            return  # a savepoint ended, not the transaction
        with self.guard:
            found = self.open.pop(id(connection), None)
            if found is not None:
                self.holds.setdefault(found[0], []).append((time.perf_counter() - found[1]) * 1000)


def _asker() -> str:
    """The outermost frame of the hub's code on the stack: the route or job that asked for the audit lock."""
    for frame in traceback.extract_stack():
        if "/agent_hub/" in frame.filename:
            return f"{frame.filename.split('/agent_hub/', 1)[1]}:{frame.name}"
    return "test"


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch) -> Holds:
    """Every grant of the audit lock and every end of a transaction of the process, measured (module docstring)."""
    found = Holds()
    execute, exit_, commit, rollback = (
        psycopg.Connection.execute,
        psycopg.Transaction.__exit__,
        psycopg.Connection.commit,
        psycopg.Connection.rollback,
    )

    def timed_execute(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        params = tuple(args[0] or ()) if args else ()
        audit = isinstance(query, str) and "advisory_xact_lock(" in query and AUDIT_LOCK in params
        if not audit or id(self) in found.open:
            return execute(self, query, *args, **kwargs)
        name = _asker()
        started = time.perf_counter()
        cursor = execute(self, query, *args, **kwargs)
        ended = time.perf_counter()
        pipelined = getattr(self, "_pipeline", None) is not None
        taken = True
        if "try_advisory" in query and not pipelined:
            row = cursor.fetchone()
            cursor.scroll(-1)  # the caller reads the answer as if nothing had read it
            taken = bool(row and row[-1])  # the try's answer is the last column (`audit.chain._LOCK_TRYING`)
        if taken:
            found.granted(self, name, ended, None if pipelined else ended - started)
        return cursor

    def timed_exit(self: Any, *args: Any) -> Any:
        result = exit_(self, *args)
        found.ended(self.connection)
        return result

    def timed_commit(self: Any) -> None:
        commit(self)
        found.ended(self)

    def timed_rollback(self: Any) -> None:
        rollback(self)
        found.ended(self)

    monkeypatch.setattr(psycopg.Connection, "execute", timed_execute)
    monkeypatch.setattr(psycopg.Transaction, "__exit__", timed_exit)
    monkeypatch.setattr(psycopg.Connection, "commit", timed_commit)
    monkeypatch.setattr(psycopg.Connection, "rollback", timed_rollback)
    return found


def _ok(response: Any) -> None:
    assert response.status_code == 200, response.text


Flow = tuple[str, Callable[[], object], bool]
"""A flow's name, one request of it, and whether it pushes the device's outbox: such flows push one after the other, as
a runner does (`origin_seq` counts on), and the time a request waits for its turn there is no time of the hub's."""


def _flows(checkpoints: Checkpoints, ops: Ops) -> list[Flow]:
    """One flow per thread: the routes of the module docstring, each on rows of its own."""
    from tests.platform.hub.contexts import test_pr_outcomes as outcomes  # noqa: PLC0415
    from tests.platform.hub.contexts import test_pr_watch as watch  # noqa: PLC0415
    from tests.platform.hub.contexts.test_pr_links import OTHER  # noqa: PLC0415
    from tests.platform.hub.contexts.test_pr_links import post as link  # noqa: PLC0415

    writer = ops.scene.writer
    watch.scene(checkpoints)  # the link of the pr-watch report, of a task of its own
    task, _session = ops.session()
    _ok(writer.browser.put(f"/v1/tasks/{task}/watch", json={}))  # watched from now on: each repeat changes nothing
    _task, linked = ops.session()
    assert link(checkpoints, linked, tag=OTHER)[0] == 200  # another pull request than the one of the pr-watch scene
    _task, moving = ops.session()
    _task, finishing = ops.session()
    results = iter([ops.decide(finishing)[0] for _ in range(ROUNDS)])
    states = cycle(["idle", "working"])

    def step() -> None:
        with transaction(ops.hub.pool) as connection:
            assert supervision.step(connection, UUID(task), ops.hub.clock(), Effects()) is None

    def transition() -> None:
        _ok(ops.outbox.push(ops.outbox.transition(ops.outbox.position() + 1, moving, next(states))))

    def watched() -> None:
        _ok(writer.browser.put(f"/v1/tasks/{task}/watch", json={}))

    def mode_off() -> None:
        _ok(writer.browser.delete(f"/v1/tasks/{task}/modes/test"))

    def unchanged() -> None:
        assert outcomes.report(checkpoints, outcomes.item(linked, "open", tag=OTHER))[0] == 200

    flows: list[Flow] = [
        ("PUT /v1/tasks/{task}/watch, repeated", watched, False),
        ("DELETE /v1/tasks/{task}/modes/{mode}, off", mode_off, False),
        ("supervision.step, nothing to decide", step, False),
        ("POST /v1/device/pr-watch, conflict", lambda: watch.report(checkpoints, watch.item()), False),
        ("POST /v1/device/pr-outcomes, unchanged", unchanged, False),
        ("session transition (push)", transition, True),
        ("operation result", lambda: ops.finish(next(results)), True),
    ]
    for _ in range(2):
        _task, session = ops.session()
        flows.append(("registration", partial(ops.decide, session), False))
    return flows


def test_every_request_waits_for_the_audit_lock_and_holds_it_within_the_bound(
    checkpoints: Checkpoints, ops: Ops, holds: Holds, capsys: pytest.CaptureFixture[str]
) -> None:
    flows = _flows(checkpoints, ops)
    took: dict[str, list[float]] = {}
    with holds.guard:
        holds.open.clear()
        holds.waits.clear()
        holds.holds.clear()
        holds.pipelined.clear()

    pushing = threading.Lock()

    def run(name: str, flow: Callable[[], object], pushes: bool) -> None:
        for _ in range(ROUNDS):
            with pushing if pushes else nullcontext():
                started = time.perf_counter()
                flow()
                took.setdefault(name, []).append((time.perf_counter() - started) * 1000)

    with ThreadPoolExecutor(max_workers=len(flows)) as pool:
        for done in [pool.submit(run, *flow) for flow in flows]:
            done.result(timeout=120)
    lines = [f"flow {name}: requests={len(times)} max_ms={max(times):.1f}" for name, times in sorted(took.items())]
    over: list[tuple[str, str, float]] = []
    for name in sorted(set(holds.holds) | set(holds.waits)):
        waits, kept = holds.waits.get(name, []), holds.holds.get(name, [])
        lines.append(
            f"audit-lock {name}: grants={len(kept)} wait_max_ms={max(waits, default=0):.1f}"
            f" hold_max_ms={max(kept, default=0):.1f} pipelined={holds.pipelined.get(name, 0)}"
        )
        over += [("wait", name, round(value, 1)) for value in waits if value >= BOUND_MS]
        over += [("hold", name, round(value, 1)) for value in kept if value >= BOUND_MS]
    with capsys.disabled():
        print("\n" + "\n".join(lines))
    assert over == [], f"waits or holds of the audit lock at or over {BOUND_MS} ms: {over}"
