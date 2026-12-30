"""U-HUB-images (timing, ADR-1191 sections 2 and 3, ADR-2020 D-2020-8, ML-05): a call that appends an audit row while a
placement pass of the job `images.loop` holds the global audit lock answers within the maximum, each single call, at the
production volume of `tests/platform/hub/images/test_images_timing.py` (`_seed`).

The holder is the job's real placement (`jobs.place`), in a thread of its own, with `store.PLACE_LIMIT` waiting builds
of the estate's workgroup, older than every other waiting build, on the estate's 300 devices, each placed in a
transaction of its own. The order is fixed for every call: right after the pass took the placement's lock for its first
build (`occupancy.try_lock`, after the audit lock) it stops; the call is sent only then, and the pass goes
on only once the call's backend waits behind the pass's backend (`pg_blocking_pids`, as
`tests/platform/hub/merging/test_merge_requests.py` and `tests/platform/hub/loki/test_claims.py` wait for it). So each
call waits for the whole rest of that build under the lock - the ranking of its plan, its claim, its write and its
commit - and for no further build.

The call is `PUT /v1/platform/devices/{device}/pause` of a platform operator on the bench's build device (no device of
the estate's workgroup, so the pass never ranks it), closing and opening the device by turns: each appends its audit
row (`device.pause`, `device.resume`) in the request's transaction under the audit lock (`append_audit`). It is timed
at the hub (`Timer`, around the app's whole ASGI stack, ADR-1191 section 2), `CALLS` times, after `WARM` calls without
a pass. Asserted: every call below `BOUND`, every pass placed its first build (the second waits for a later pass when
the call holds the lock just then), and every statement below the maximum (the statement budget,
`tests/platform/hub/statement_budget.py`, which fails the test on any slower one, also the call's wait for the lock).
Printed: every call's time and, per pass, its span under the lock from the moment the call waits to the commit of the
first build and the statements it ran in that span (its owner's count, `agent_hub.http.timing.attributed`).

Marked `timing`, the file runs only in the heavy test run `hub/deploy and release`; its figures of a test VM with few
cores are no measurement at the hub.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import limits, maximum, timing
from agent_hub.images import jobs, store
from agent_hub.scheduler import occupancy
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.images.support import Bench, verify
from tests.platform.hub.images.test_images_timing import END_PLACED, SEEDED, Scene, _seed
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk as TaskDesk

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
CALLS, WARM = 20, 4
"""Calls measured beside a pass, and calls without one before them (an even number: the device is open again)."""
WAIT_S = 20.0
"""How long the scene waits for a step of the other thread before it fails."""
BLOCKED = "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE %s = ANY(pg_catalog.pg_blocking_pids(pid))"
"""The backends that wait for a lock the given backend (the pass's) holds: only the call can."""
REASON = "Image placement lock scene"


@dataclass
class Held:
    """One pass in its thread: the events of the fixed order and what it measured."""

    locked: threading.Event = field(default_factory=threading.Event)
    go: threading.Event = field(default_factory=threading.Event)
    pid: int = 0
    resumed: float = 0.0
    committed: float = 0.0
    statements_at: int = 0
    seconds_at: float = 0.0
    statements: int = 0
    seconds: float = 0.0
    placed: int | None = None
    failure: BaseException | None = None


class Holding:
    """The hooks of the pass: once it took the placement's lock for its first build (`occupancy.try_lock`), the first
    notes the backend and the pass's statements so far, signals the scene and waits until the scene saw the call wait
    behind it; the second notes the end of that build's transaction right after its commit, before the pass borrows a
    connection for the next build (`jobs.transaction`)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.current: Held | None = None
        self.real = occupancy.try_lock
        monkeypatch.setattr(occupancy, "try_lock", self.hooked)
        monkeypatch.setattr(jobs, "transaction", self.transaction)

    def hooked(self, connection: Any) -> bool:
        taken = self.real(connection)
        held = self.current
        if not taken or held is None or held.pid:
            return taken
        owner = timing.CURRENT.get()
        assert owner is not None
        held.pid = int(connection.info.backend_pid)
        held.statements_at, held.seconds_at = owner.statements, owner.statement_seconds
        held.locked.set()
        assert held.go.wait(WAIT_S), "the scene never saw the call wait"
        held.resumed = time.perf_counter()
        return taken

    @contextmanager
    def transaction(self, pool: Any) -> Iterator[Any]:
        with transaction(pool) as connection:
            yield connection
        held = self.current
        if held is not None and held.pid and not held.committed:
            owner = timing.CURRENT.get()
            assert owner is not None
            held.committed = time.perf_counter()
            held.statements = owner.statements - held.statements_at
            held.seconds = owner.statement_seconds - held.seconds_at


def _pass(bench: Bench, held: Held) -> None:
    """The real placement of a pass, as the job runs it, with its own owner of statements."""
    hub = bench.hub
    try:
        with timing.attributed("images.loop place", "job"):
            held.placed = jobs.place(hub.pool, hub.clock, hub.config.device_online_seconds)
    except BaseException as error:
        held.failure = error
        raise
    finally:
        held.locked.set()


def _pause(operator: Actor, device: str, index: int) -> Any:
    """Close the device on an even `index`, open it on an odd one: each changes it and appends its audit row."""
    body: dict[str, Any] = {"paused": True, "reason": REASON} if index % 2 == 0 else {"paused": False}
    return operator.browser.put(f"/v1/platform/devices/{device}/pause", json=body)


def _waiting(scene: Scene, estate: str, index: int) -> None:
    """Outside the clock: fresh heartbeats and `PLACE_LIMIT` waiting builds of the estate's workgroup, older than every
    other waiting build, for the pass to place (as `Scene.passes` prepares them)."""
    hub = scene.bench.hub
    hub.clock.advance(1)
    scene.renew()
    oldest = hub.clock() - timedelta(days=3) + timedelta(seconds=index)
    for _ in range(store.PLACE_LIMIT):
        scene.build(store.WAITING, task=estate, device=None, executor=None, sha256=None, created=oldest)


def _beside_a_pass(scene: Scene, holding: Holding, operator: Actor, index: int) -> tuple[float, Held]:
    """One call beside one pass in the fixed order of the module docstring: its time at the hub and the pass."""
    bench, held = scene.bench, Held()
    answers: list[Any] = []
    holding.current = held
    passing = threading.Thread(target=_pass, args=(bench, held), daemon=True)
    calling = threading.Thread(target=lambda: answers.append(_pause(operator, bench.device.id, index)), daemon=True)
    before = len(scene.timer.seen)
    passing.start()
    try:
        assert held.locked.wait(WAIT_S), "the pass never took the placement's lock"
        assert held.failure is None, held.failure
        calling.start()
        deadline = time.monotonic() + WAIT_S
        with bench.hub.pool.connection() as probe:
            probe.autocommit = True
            while probe.execute(BLOCKED, (held.pid,)).fetchone() == (0,):
                assert calling.is_alive(), "the call ended without waiting for the pass"
                assert time.monotonic() < deadline, "the call never waited for the pass"
                time.sleep(0.001)
    finally:
        held.go.set()
    passing.join(WAIT_S)
    calling.join(WAIT_S)
    holding.current = None
    assert not passing.is_alive()
    assert not calling.is_alive()
    assert held.failure is None, held.failure
    assert held.placed, (index, held.placed)
    assert held.committed > held.resumed > 0, index
    [answer] = answers
    assert answer.status_code == 200, answer.text
    assert answer.json()["changed"] is True
    assert len(scene.timer.seen) == before + 1
    return scene.timer.seen[-1], held


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_call_that_appends_an_audit_row_while_a_pass_holds_the_lock_answers_within_the_maximum(
    bench: Bench,
    world: World,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # the call is measured, not the rate limit of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    desk = TaskDesk.build(world)
    estate, seconds = _seed(owner, bench, desk)
    print(f"seeded in {seconds:.1f} s")
    quiet(migrated_db, *SEEDED)
    operator = world.user()
    grant_operator(desk, bench.central.fleet, operator)
    scene = Scene(bench, estate, migrated_db.writer_url)
    scene.renew()
    verify(bench.hub)
    holding = Holding(monkeypatch)
    for index in range(WARM):  # warm, without a pass
        assert _pause(operator, bench.device.id, index).status_code == 200
    calls: list[float] = []
    passes: list[Held] = []
    for index in range(CALLS):
        _waiting(scene, estate, index)
        seconds_at_hub, held = _beside_a_pass(scene, holding, operator, index)
        calls.append(seconds_at_hub)
        passes.append(held)
        scene.insert(END_PLACED, now=bench.hub.clock(), kept=scene.seeded)
    print(
        f"\nE-87: PUT /v1/platform/devices/{{device}}/pause beside a placement under the audit lock,"
        f" slowest {max(calls) * 1000:.1f} ms at the hub; every call ms {[round(value * 1000, 1) for value in calls]}"
        f"\nE-87: the first build under the lock from the call's wait to its commit, ms"
        f" {[round((held.committed - held.resumed) * 1000, 1) for held in passes]}"
        f"\nE-87: its statements there {[held.statements for held in passes]},"
        f" their ms {[round(held.seconds * 1000, 1) for held in passes]};"
        f" builds placed {[held.placed for held in passes]}"
    )
    assert max(calls) < BOUND, calls
