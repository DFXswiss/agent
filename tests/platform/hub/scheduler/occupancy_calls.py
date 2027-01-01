"""The shared parts of the timing scenes (rule E-87, ADR-1191 sections 1, 2 and 6, ML-05) of the request paths that
count the occupancy (`occupancy.counts`, ADR-1452) and had no timing scene of their own for that path, each measured at
a volume like production's with the switch `central_images` off and on (`tests/platform/hub/images/occupancy_switch.py`:
on, one live image build per device and 200,000 ended ones, and one `occupancy.IMAGE_BUILDS` per call of
`occupancy.counts`). One file per call, so each fits a run of its own:

- `tests/platform/hub/scheduler/test_occupancy_task_placement_timing.py`: `PUT /v1/tasks/{task}/placement`, the task's
  main session waits for a device, so the rescheduling the call starts places it (`agent_hub.scheduler.reschedule`,
  `load.refreshed`): inside the request with the switch `child_anywhere` off, on the scheduler's signal thread with it
  on (`agent_hub.placement.routes._put_task`), which the scene drains before each step and before its count.
- `tests/platform/hub/scheduler/test_occupancy_task_model_timing.py`: `PUT /v1/tasks/{task}/model` (the inventory
  entry V25), the task's main session waits to start on a device that runs no chosen model, so the choice takes it back
  and places its successor (`agent_hub.models.choice.replace_outdated`, `load.decide`).
- `tests/platform/hub/credentials/occupancy_logins.py`, run by `test_occupancy_my_login_timing.py`,
  `test_occupancy_my_login_on_timing.py`, `test_occupancy_device_login_timing.py` and
  `test_occupancy_device_login_on_timing.py` there (the switch off and on in files of their own, since each run builds
  the whole estate): `PUT /v1/me/credentials/{kind}` (V48) and `PUT /v1/device/credentials/{owner}/{kind}` (M54), the
  owner's task failed for want of model access, so the stored login starts its next attempt
  (`agent_hub.sessions.model_retry`, `load.decide`), over the estate of those entries' own measurements (their
  fixtures `volume` and `first`; the owner's upload names an account, as V48's own test sends it).
- `tests/platform/hub/contexts/occupancy_pr_watch.py`, run by `test_occupancy_pr_watch_timing.py` and
  `test_occupancy_pr_watch_on_timing.py` there (the switch off and on in files of their own, since each run builds the
  whole estate): `POST /v1/device/pr-watch` (V17), a conflict of a pull request whose task's main session failed, so
  the watch starts a new main session (`agent_hub.contexts.watch`, `load.decide`), over the volume of V17's own
  measurements (`tests/platform/hub/automerge/reasons_timing.py`).

Every scene has the scheduler's candidate population of `tests/platform/hub/scheduler/test_runner_version_timing.py`
(`candidates`, the population of its `_estate`: 300 online devices of the scene's workgroup, 100,000 tasks, 500,000
ended and 20,000 resting main sessions), laid over whatever the scene's domain estate holds: its template session is
reported by the device the scheduler really gave it. Every estate is a fixture (`scheduler_estate` here, `owner_estate`
and `device_estate` of the credentials suite, `watch_estate` of the pr-watch scene), set up before the test's call, so
no load of it runs while the statement guard counts the call; inside the call run only the measured requests, their
small unmeasured steps and the image builds of `occupancy_switch.Switched.seed` (on a connection outside the hub's pool,
`tests/platform/hub/seeding.py`). Each call is measured at the hub (`HubTime`, ADR-1191 section 2), `TRIES` calls
each, every one after an unmeasured preparation that puts it on the path that counts the occupancy, and every single
call is held to the maximum with the switch off and on (ADR-1191 section 1); the figures of both runs are printed, the
run with the switch off the figure before, the run with it on the figure after. V25, V48 and V17 are inventory entries
of these routes, no exemption: a call over the bound fails the scene with the switch off as well, a finding about the
existing call that the scene shows. The scenes are marked `timing` and run in the heavy test runs of their
directories (`tests/platform/heavy-suites.json`); V48 and M54 hold figures of the login scenes with the switch off."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    _DEVICES,
    _PRESENCE,
    _SESSION_VALUES,
    _TASK_VALUES,
    BOUND,
    DEVICES,
    RESTING,
    SEEDED,
    SESSIONS,
    TASKS,
    TRIES,
    HubTime,
    _copied,
)
from tests.platform.hub.tasks.support import Desk

_COPIED_TASKS = """
INSERT INTO hub.task (<columns>)
SELECT <values>
FROM hub.task x,
  (SELECT max(t.number) AS top FROM hub.task t WHERE t.org_id = (SELECT org_id FROM hub.task WHERE id = %(task)s)) n,
  generate_series(1, %(count)s) i
WHERE x.id = %(task)s
"""
"""`_TASKS` of `test_runner_version_timing` (the copies of the template task), numbered above every task of the
template's organization (`n.top`): the scene started its measured tasks after the template, so `x.number + i` would
repeat their numbers (`task_org_number`, unique per organization)."""
_COPIED_TASK_VALUES = {**_TASK_VALUES, "number": "n.top + i"}
REASON = "model_access_unavailable"
"""The failure the stored login continues (`agent_hub.sessions.model_retry`)."""
_FAILED_SESSION = "UPDATE hub.session SET state = 'failed', state_reason = %s WHERE id = %s"
_FAILED_TASK = "UPDATE hub.task SET state = 'failed', state_reason = %s WHERE id = %s"
_COPIED_SESSIONS = """
WITH t AS (SELECT array_agg(id) AS a FROM hub.task WHERE id <> %(task)s AND id <> ALL(%(measured)s::uuid[])),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.session (<columns>)
SELECT <values>
FROM hub.session x, t, d, generate_series(1, %(count)s) i
WHERE x.id = %(session)s
"""
"""`_SESSIONS` of `test_runner_version_timing` (the copies of the template session, `_SESSION_VALUES`), but never on a
task the scene measures (`measured`): those keep exactly the main session their start made, so each scene's counts of
their sessions (the next attempts, the taken-back starts, the placed sessions) count what the measured calls did."""


def candidates(
    desk: Desk, owner: psycopg.Connection[Any], program: dict[str, Any] | None = None
) -> list[tuple[str, str]]:
    """The scheduler's candidate population of `test_runner_version_timing._estate` (module docstring) over whatever the
    scene already holds: both devices of the scene online, a template task whose main session the scheduler placed and
    whose transitions the device it was really given reports (a scene whose first device already runs sessions gets it
    placed on the other one), the `TRIES` tasks the scene measures (started while only the scene's two devices are
    there, so their creation is no call of the volume), then the bulk copies of `_estate` through the test's own
    connection `owner`, never the hub's timed pool, whose copied sessions never land on a measured task
    (`_COPIED_SESSIONS`); the measured tasks and their main sessions. `program`: the combination the measured tasks
    name, None: the hub chooses it."""
    scene = desk.scene
    desk.online(scene.device)
    desk.online(scene.other_device)
    task, session = desk.started()
    [(given,)] = desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
    assert given in (scene.device.id, scene.other_device.id), f"the template session was placed on {given}"
    device = next(actor for actor in (scene.device, scene.other_device) if actor.id == given)
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    measured_tasks = [desk.started(program=program) for _ in range(TRIES)]
    values: dict[str, Any] = {
        "device": scene.device.id,
        "task": task,
        "session": session,
        "now": desk.hub.clock(),
        "measured": [measured_task for measured_task, _session in measured_tasks],
    }
    with owner.transaction():
        owner.execute(_DEVICES, {**values, "count": DEVICES})
        owner.execute(_PRESENCE, values)
        tasks = _copied(owner, _COPIED_TASKS, "task", _COPIED_TASK_VALUES)
        sessions = _copied(owner, _COPIED_SESSIONS, "session", _SESSION_VALUES)
        owner.execute(tasks, {**values, "count": TASKS})
        owner.execute(sessions, {**values, "count": SESSIONS, "state": "stopped"})
        owner.execute(sessions, {**values, "count": RESTING, "state": "idle"})
        owner.execute("ANALYZE hub.device, hub.session, hub.task, hub.wg_device, hub.org_member")
    online = desk.rows("SELECT count(*) FROM hub.wg_device WHERE wg_id = %s AND unassigned_seq IS NULL", desk.wg)
    assert int(online[0][0]) >= DEVICES, online
    return measured_tasks


@dataclass(frozen=True)
class Estate:
    """A scene's estate, set up by its fixture before the test's call: the tasks desk and the measured tasks with their
    main sessions."""

    desk: Desk
    started: list[tuple[str, str]]


@pytest.fixture
def scheduler_estate(world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Estate:
    """The scheduler's candidate population alone (`candidates` on a new scene), quieted, set up before the test's
    call: the scenes of the task routes."""
    desk = Desk(org_device_scene(world))
    started = candidates(desk, owner)
    quiet(migrated_db, *SEEDED)
    return Estate(desk, started)


def measured(
    hub: Any, monkeypatch: pytest.MonkeyPatch, prepare: Callable[[int], object], call: Callable[[int], object]
) -> list[float]:
    """`TRIES` calls, each one request at the hub after its unmeasured `prepare`; their durations at the hub."""
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    found = []
    for index in range(TRIES):
        prepare(index)
        before = len(hub_time.seconds)
        call(index)
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        found.append(hub_time.seconds[-1])
    return found


def held(name: str, central: Switched, found: list[float]) -> None:
    """Print the slowest call and every call in milliseconds (the run with the switch off the figure before, on the
    figure after), then hold every single call to the bound."""
    print(
        f"E-87 {name} ({'after: central_images on' if central.on else 'before: central_images off'}):"
        f" {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
    )
    assert max(found) < BOUND, found


def sessions(started: list[tuple[str, str]]) -> list[str]:
    """The main sessions of the started tasks."""
    return [session for _task, session in started]


def failed(desk: Desk, started: list[tuple[str, str]], index: int) -> None:
    """The task's main session failed for want of model access (its task with it), as the hub stores it."""
    task, session = started[index]
    desk.execute(_FAILED_SESSION, REASON, session)
    desk.execute(_FAILED_TASK, REASON, task)


def failed_session(desk: Desk, session: str, reason: str) -> None:
    """The main session failed for `reason`, as the hub stores it."""
    desk.execute(_FAILED_SESSION, reason, session)


def attempts(desk: Desk, started: list[tuple[str, str]]) -> int:
    """The main sessions created after the failed ones (each failed task's next attempt)."""
    found = desk.rows(
        "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0 AND NOT id = ANY(%s::uuid[])",
        [task for task, _session in started],
        sessions(started),
    )
    return int(found[0][0])
