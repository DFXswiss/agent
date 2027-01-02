"""U-HUB-capacity (timing, rule E-87, ADR-1191): the stop and the resume of a placed work VM (ML-18, ADR-5898 step 3,
`agent_hub.workplace.store.stop` and `resume`, the body `{placement_id, action}` of
`POST /v1/device/work-placements/cancel`), the target's reports `stopped` and `ending`, what a hub before that change
left `stopped` or was resuming, also while the target's runner is below `KEPT_DISK_VERSION`, and the job
`workplace.kept` at a volume like production's.

The estate is the one of `test_placements_held_timing.py` (`_volume`): 200,000 ended and 600 running placements, of
which `OWN` belong to the caller; those get a live session and one target that is online and announces
`work.placed`.

Every call of `PATHS` is measured at the hub around the whole request (`HubTime`), `TRIES` times without a held lock and
`TRIES` times while another connection holds the audit lock and the placement lock, there each as the write log's first
row of its key; each single one is asserted below `BOUND`. Then every live placement is one a former hub left stopped:
each step of the job with its `COMMIT` stays below `BOUND`, and the plan of `KEPT` scans neither table sequentially. A
second pass over as many resumes whose time is over ends them within the same bound.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.features import WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.scheduler import occupancy
from agent_hub.workplace import jobs, store
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_placements_held_timing import OWN, _volume
from tests.platform.hub.capacity.test_work_start_placed_switched_off_timing import RUNNING
from tests.platform.hub.capacity.test_work_start_placed_timing import HELD, _first_rows
from tests.platform.hub.capacity.test_work_start_timing import BOUND, TRIES, _report
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

CANCEL = "/v1/device/work-placements/cancel"
REPORT = "/v1/device/work-placements/report"
_LIVE_SESSION = (
    "SELECT s.id::text FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id = %s"
    " AND s.state NOT IN ('stopping', 'stopped', 'failed') AND t.state <> 'closed' ORDER BY s.created_at LIMIT 1"
)
_LIVE_TICKETS = (
    "UPDATE hub.work_start SET session_id = %(session)s, ticket = lpad(to_hex(seq), 16, 'e')"
    " WHERE seq IN (SELECT work_start FROM hub.work_placement WHERE id = ANY(%(own)s::uuid[]))"
)
_LIVE_PLACEMENTS = (
    "UPDATE hub.work_placement SET session_id = %(session)s, target = %(target)s,"
    " task_id = (SELECT task_id FROM hub.session WHERE id = %(session)s) WHERE id = ANY(%(own)s::uuid[])"
)
"""The caller's running placements belong to a session that lives, on a target that is online."""
_ANNOUNCED = (
    "UPDATE hub.device SET features = array_append(array_remove(features, 'work.placed'), 'work.placed'),"
    f" runner_version = {KEPT_DISK_VERSION} WHERE id = %(target)s"
)
_RUNNER = "UPDATE hub.device SET runner_version = %(version)s WHERE id = %(target)s"
_STANDS = (
    "UPDATE hub.work_placement SET state = %(state)s, kept_until = %(kept)s, resumed_at = %(resumed)s, ended_at = NULL,"
    " reason = NULL, expires_at = %(lease)s WHERE id = %(id)s"
)
"""The placement is in the state a path begins with (`STATES`)."""
_ALL_STOPPED = (
    "UPDATE hub.work_placement SET state = 'stopped', kept_until = %(kept)s WHERE state IN ('placed', 'running')"
)
_ALL_RESUMED = (
    "UPDATE hub.work_placement SET state = 'placed', kept_until = %(kept)s, resumed_at = %(began)s,"
    " expires_at = %(kept)s, ended_at = NULL, reason = NULL, session_id = %(session)s,"
    " task_id = (SELECT task_id FROM hub.session WHERE id = %(session)s)"
    " WHERE state = 'cancelled' AND kept_until IS NOT NULL"
)
"""Every placement the first pass ended is a resume of a session that lives; its time is over, its lease is not."""
PATHS: dict[str, tuple[str | None, str, str, bool, str]] = {
    "stop": ("running", "source", "stop", False, "cancelled"),
    "stop again": (None, "source", "stop", False, "cancelled"),
    "resume of a stopped one": ("stopped", "source", "resume", False, "cancelled"),
    "stop of a resume": ("placed", "source", "stop", False, "cancelled"),
    "stop of a resume, target outdated": ("placed", "source", "stop", True, "cancelled"),
    "report of a stopped one": ("stopped", "target", "alive", False, "cancelled"),
    "report of a resume, target outdated": ("placed", "target", "accepted", True, "cancelled"),
    "stopped by the target": ("running", "target", "stopped", False, "ended"),
    "ended for the target": ("running", "target", "ending", False, "ended"),
}
"""Per path: the state its placement begins in (None: as the path before left it), who speaks, the action or event,
whether the target's runner is below `KEPT_DISK_VERSION`, and the state of the answer."""


@pytest.fixture
def switches() -> Switches | None:
    """Every feature on but the one-core rule of every work VM: `work_vm_anywhere` on."""
    return feature_switches.without(WORK_VM_ONE_CORE_ALL)


def _estate(desk: Desk, migrated_db: HubDatabase) -> tuple[list[str], str]:
    """The caller's running placements at the volume, on a target that is online, and their live session."""
    scene = desk.scene
    own = _volume(desk, migrated_db)
    desk.online(scene.device)
    desk.online(scene.other_device)
    [(session,)] = desk.rows(_LIVE_SESSION, scene.device.id)
    with seeding(desk.hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        values = {"own": own, "session": session, "target": scene.other_device.id}
        connection.execute(_LIVE_TICKETS, values)
        connection.execute(_LIVE_PLACEMENTS, values)
        connection.execute(_ANNOUNCED, values)
        connection.execute("ANALYZE hub.work_placement, hub.work_start")
    quiet(migrated_db, "hub.work_placement", "hub.work_start")
    return own, str(session)


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_a_stop_and_a_resume_answer_within_the_maximum_at_production_volume(  # noqa: PLR0915 - one measurement
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    own, session = _estate(desk, migrated_db)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    clients = {"source": fleet.client(desk.scene.device), "target": fleet.client(desk.scene.other_device)}
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}
    attempts: dict[str, str | None] = {}

    def begins(placement: str, state: str, *, outdated: bool) -> None:
        """The test's own unmeasured step, off the hub's timed pool."""
        now = hub.clock()
        resumed = now if state == "placed" else None
        attempts[placement] = None if resumed is None else format_time(resumed)
        kept = None if state == "running" else now + timedelta(hours=1)
        version = KEPT_DISK_VERSION - outdated
        times = {"kept": kept, "resumed": resumed, "lease": now + store.ATTEMPT_LEASE}
        with seeding(hub.pool) as connection:
            connection.execute(_RUNNER, {"version": version, "target": desk.scene.other_device.id})
            connection.execute(_STANDS, {"id": placement, "state": state, **times})

    def measured(name: str, placement: str, *, locked: bool) -> None:
        state, who, word, outdated, expected = PATHS[name]
        if state is not None:
            begins(placement, state, outdated=outdated)
        requests = len(hub_time.seconds)
        with contextlib.ExitStack() as holding:
            if locked:
                holder: Any = holding.enter_context(hub.pool.connection())
                holding.enter_context(holder.transaction())
                occupancy.lock(holder)
                _first_rows(hub.app.state.hub.read_log)
            started = time.perf_counter()
            body = {"placement_id": placement, "resumed_at": attempts[placement]}
            said = {"action": word} if who == "source" else {"event": word, "reason": "restart"}
            response = clients[who].post(CANCEL if who == "source" else REPORT, json={**body, **said})
            seconds = time.perf_counter() - started
        assert response.status_code == 200, (name, response.text)
        assert response.json()["state"] == expected, (name, response.text)
        assert len(hub_time.seconds) == requests + 1, name
        path = name + (HELD if locked else "")
        figures.setdefault(path, []).append(hub_time.seconds[-1])
        client.setdefault(path, []).append(seconds)
        answers.setdefault(path, []).append(expected)

    for index in range(2 * TRIES):
        for name in PATHS:
            measured(name, own[index % OWN], locked=bool(index % 2))
    for placement in own:  # the job finds every one of them live
        begins(placement, "running", outdated=False)
    _report(figures, client, answers)
    assert set(figures) == {name + suffix for name in PATHS for suffix in ("", HELD)}
    assert {len(found) for found in figures.values()} == {TRIES}
    assert all(max(found) < BOUND for found in figures.values()), figures
    _job(hub, migrated_db, monkeypatch, session)


def _job(hub: Any, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, session: str) -> None:
    """One pass of `workplace.kept` ends every stopped placement in short steps, another every resume that is over."""
    with seeding(hub.pool) as connection:
        connection.execute(_ALL_STOPPED, {"kept": hub.clock() + timedelta(hours=1)})
        connection.execute("ANALYZE hub.work_placement")
    quiet(migrated_db, "hub.work_placement")
    with hub.pool.connection() as connection:
        rows = connection.execute("EXPLAIN " + jobs.KEPT, jobs.kept_values(hub.clock()))
        plan = "\n".join(str(found[0]) for found in rows)
    print(f"ML-18 kept: plan\n{plan}")
    assert "Seq Scan on work_placement" not in plan, plan
    assert "Seq Scan on work_start" not in plan, plan
    steps: list[float] = []

    @contextlib.contextmanager
    def timed(pool: Any) -> Iterator[Any]:
        started = time.perf_counter()
        with transaction(pool) as opened:
            yield opened
        steps.append(time.perf_counter() - started)

    monkeypatch.setattr(jobs, "transaction", timed)
    features = feature_switches.without(WORK_VM_ONE_CORE_ALL)
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=features))
    for what in ("stopped", "resumed"):
        steps.clear()
        changed = jobs.kept(context)
        print(f"ML-18 kept job: {changed} {what}; every step ms {[round(value * 1000, 1) for value in steps]}")
        assert changed == RUNNING, what
        assert len(steps) == RUNNING // jobs.STEP + 1  # the last one finds nothing left
        assert max(steps) < BOUND, (what, steps)
        if what == "stopped":
            times = {"kept": hub.clock() + timedelta(hours=1), "began": hub.clock() - store.RESUME_WITHIN}
            with seeding(hub.pool) as connection:
                connection.execute(_ALL_RESUMED, {**times, "session": session})
                connection.execute("ANALYZE hub.work_placement")
            quiet(migrated_db, "hub.work_placement")
