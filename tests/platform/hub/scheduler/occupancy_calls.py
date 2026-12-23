"""The shared parts of the timing scenes (rule E-87, ADR-1191 sections 2 and 6, ML-05) of the request paths that count
the occupancy (`occupancy.counts`, ADR-1452) and had no timing scene of their own for that path, each measured at a
volume like production's with the switch `central_images` off and on (`tests/platform/hub/images/occupancy_switch.py`:
on, one live image build per device and 200,000 ended ones, and one `occupancy.IMAGE_BUILDS` per occupancy count). One
file per call, so each stays within a part of the job `timing`:

- `test_occupancy_task_placement_timing.py`: `PUT /v1/tasks/{task}/placement`, the task's main session waits for a
  device, so the call's rescheduling places it (`agent_hub.scheduler.reschedule`, `load.refreshed`); held to the bound.
- `test_occupancy_task_model_timing.py`: `PUT /v1/tasks/{task}/model` (the open violation V25), the task's main session
  waits to start on a device that runs no chosen model, so the choice takes it back and places its successor
  (`agent_hub.models.choice.replace_outdated`, `load.decide`); recorded.
- `test_occupancy_my_login_timing.py` and `test_occupancy_device_login_timing.py`: `PUT /v1/me/credentials/{kind}`
  (the open violation V48, recorded) and `PUT /v1/device/credentials/{owner}/{kind}` (M54, held to the bound), the
  owner's task failed for want of model access, so the stored login starts its next attempt
  (`agent_hub.sessions.model_retry.after_credential`, `load.decide`).
- `test_occupancy_pr_watch_timing.py`: `POST /v1/device/pr-watch` (the open violation V17), a conflict of a pull request
  whose task's main session failed, so the watch starts a new main session (`agent_hub.contexts.watch`, `load.decide`);
  recorded.

The estate is the one of `tests/platform/hub/scheduler/test_runner_version_timing.py` (`_estate`: 300 online devices of
the scene's workgroup, 100,000 tasks, 500,000 ended and 20,000 resting main sessions). Each call is measured at the hub
(`HubTime`, ADR-1191 section 2), `TRIES` calls each, every one after an unmeasured preparation that puts it on the path
that counts the occupancy. A recorded call (an open violation) keeps the form of its entry: the figures of both runs
are printed, before and after, and the bound decides nothing; every run asserts its path and the count of
`occupancy.IMAGE_BUILDS`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES, HubTime, _estate
from tests.platform.hub.tasks.support import Desk

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
REASON = "model_access_unavailable"
"""The failure the stored login continues (`agent_hub.sessions.model_retry`)."""
_FAILED_SESSION = "UPDATE hub.session SET state = 'failed', state_reason = %s WHERE id = %s"
_FAILED_TASK = "UPDATE hub.task SET state = 'failed', state_reason = %s WHERE id = %s"


def scene(world: World, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Desk:
    """The estate of the module docstring, quieted."""
    desk = Desk(org_device_scene(world))
    _estate(desk, owner)
    quiet(migrated_db, *SEEDED)
    return desk


def measured(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, prepare: Callable[[int], object], call: Callable[[int], object]
) -> list[float]:
    """`TRIES` calls, each one request at the hub after its unmeasured `prepare`; their durations at the hub."""
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    found = []
    for index in range(TRIES):
        prepare(index)
        before = len(hub_time.seconds)
        call(index)
        assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        found.append(hub_time.seconds[-1])
    return found


def report(name: str, central: Switched, found: list[float]) -> None:
    """The slowest call (the figure of the entry), then every call in milliseconds."""
    print(
        f"E-87 {name} (central_images {'on' if central.on else 'off'}): {max(found) * 1000:.1f} ms; every call ms"
        f" {[round(value * 1000, 1) for value in found]}"
    )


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
