"""U-HUB-images (timing, ADR-1191 sections 2 and 3, ADR-2020 D-2020-8, ML-05): a call that appends an audit row while a
placement pass of the job `images.loop` holds the global audit lock answers within 100 ms, each single call, at the
production volume of `tests/platform/hub/images/test_images_timing.py` (`_seed`).

The holder is the real `store.place_pass`, in a thread of its own, placing `store.PLACE_LIMIT` waiting builds of the
estate's workgroup, older than every other waiting build, on the estate's 300 devices. The order is fixed for every
call: right after the pass took the placement's lock (`store._try_lock` with `occupancy.LOCK`, the audit lock) it
stops; the call is sent only then, and the pass goes on only once the call's backend waits behind the pass's backend
(`pg_blocking_pids`, as `tests/platform/hub/merging/test_merge_requests.py` and `tests/platform/hub/loki/test_claims.py`
wait for it). So each call waits for the whole rest of the pass under the lock: its ranking of the plans, its claims,
its writes and its commit.

The call is `PUT /v1/platform/devices/{device}/pause` of a platform operator on the bench's build device (no device of
the estate's workgroup, so the pass never ranks it), closing and opening the device by turns: each appends its audit
row (`device.pause`, `device.resume`) in the request's transaction under the audit lock (`append_audit`). It is timed
at the hub (`Timer`, around the app's whole ASGI stack, ADR-1191 section 2), `CALLS` times, after `WARM` calls without
a pass. Asserted: every call below `BOUND`, every pass placed `store.PLACE_LIMIT` builds, and every statement below 100
ms (the statement budget, `tests/platform/hub/statement_budget.py`, which fails the test on any slower one, also the
call's wait for the lock). Printed: every call's time and, per pass, its span under the lock from the moment the call
waits to its commit and the statements it ran in that span (its owner's count, `agent_hub.http.timing.attributed`).

`AGENT_HUB_E87_BEFORE=1` only labels the output as the figure before the change: this file run on the merge base's
source, whose pass took the lock before its reads of the live builds and of the candidates. CI never sets it. Marked
`timing`, the file runs only in the job `timing` of the heavy suite platform-runner, on a manual start or in the release
suites; its figures of a test VM with 1 core are no measurement at the hub.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.images import store
from agent_hub.scheduler import occupancy
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.images.support import Bench, verify
from tests.platform.hub.images.test_images_timing import END_PLACED, SEEDED, Scene, _seed
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk as TaskDesk

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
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
    """The hook of the pass's lock (`store._try_lock`): once the pass took the placement's lock, it notes the backend
    and the pass's statements so far, signals the scene and waits until the scene saw the call wait behind it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.current: Held | None = None
        self.real = store._try_lock
        monkeypatch.setattr(store, "_try_lock", self.hooked)

    def hooked(self, connection: Any, key: int) -> bool:
        taken = self.real(connection, key)
        held = self.current
        if key != occupancy.LOCK or not taken or held is None:
            return taken
        owner = timing.CURRENT.get()
        assert owner is not None
        held.pid = int(connection.info.backend_pid)
        held.statements_at, held.seconds_at = owner.statements, owner.statement_seconds
        held.locked.set()
        assert held.go.wait(WAIT_S), "the scene never saw the call wait"
        held.resumed = time.perf_counter()
        return taken


def _pass(bench: Bench, held: Held) -> None:
    """The real placement pass in a transaction of its own, as the job runs it, with its own owner of statements."""
    hub = bench.hub
    try:
        with timing.attributed("images.loop place_pass", "job") as owner:
            with hub.pool.connection() as connection, connection.transaction():
                held.placed = store.place_pass(
                    connection, now=hub.clock(), online_seconds=hub.config.device_online_seconds
                )
            held.committed = time.perf_counter()
            held.statements = owner.statements - held.statements_at
            held.seconds = owner.statement_seconds - held.seconds_at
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
        holding.current = None
    passing.join(WAIT_S)
    calling.join(WAIT_S)
    assert not passing.is_alive()
    assert not calling.is_alive()
    assert held.failure is None, held.failure
    assert held.placed == store.PLACE_LIMIT, (index, held.placed)
    [answer] = answers
    assert answer.status_code == 200, answer.text
    assert answer.json()["changed"] is True
    assert len(scene.timer.seen) == before + 1
    return scene.timer.seen[-1], held


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_call_that_appends_an_audit_row_while_a_pass_holds_the_lock_answers_within_100_ms(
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
    label = "before" if BEFORE else "after"
    print(
        f"\nE-87 {label}: PUT /v1/platform/devices/{{device}}/pause beside a place_pass under the audit lock,"
        f" slowest {max(calls) * 1000:.1f} ms at the hub; every call ms {[round(value * 1000, 1) for value in calls]}"
        f"\nE-87 {label}: place_pass under the lock from the call's wait to its commit, ms"
        f" {[round((held.committed - held.resumed) * 1000, 1) for held in passes]}"
        f"\nE-87 {label}: place_pass statements under the lock {[held.statements for held in passes]},"
        f" their ms {[round(held.seconds * 1000, 1) for held in passes]}"
    )
    assert max(calls) < BOUND, calls
