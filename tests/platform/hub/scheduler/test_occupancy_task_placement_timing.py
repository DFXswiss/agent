"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05): `PUT /v1/tasks/{task}/placement` that
places a waiting main session (`agent_hub.scheduler.reschedule`, which counts the occupancy in `load.refreshed`), at a
volume like production's with the switch `central_images` off and on, every single call within the maximum
(`tests/platform/hub/scheduler/occupancy_calls.py`; the estate is the fixture `scheduler_estate`). With the switch
`child_anywhere` on, the request queues that pass on the scheduler's signal thread and does not wait for it
(`agent_hub.placement.routes._put_task`): the scene drains the thread before each step and before it counts the placed
sessions, so each call's pass places the session its step made wait and none runs during the next measured call."""

from __future__ import annotations

import pytest

from agent_hub.scheduler import signals as scheduler_signals
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.scheduler.occupancy_calls import Estate, held, measured, sessions
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok

_PLACED = "UPDATE hub.session SET device_id = %s WHERE id = ANY(%s::uuid[]) AND device_id IS NULL"


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_task_placement_that_places_a_waiting_session_answers_within_the_maximum(
    scheduler_estate: Estate,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk, started = scheduler_estate.desk, scheduler_estate.started
    # every measured session on a device first, so each call places exactly the one session its step made wait
    desk.execute(_PLACED, desk.scene.device.id, sessions(started))
    central_images.seed(migrated_db)

    def waiting(index: int) -> None:  # the pass of the call before has ended; its main session waits for a device again
        scheduler_signals.wait()
        desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", started[index][1])

    def placement(index: int) -> None:
        body = {"device_id": None, "vm_id": None}
        _ok(desk.scene.writer.browser.put(f"/v1/tasks/{started[index][0]}/placement", json=body))

    found = measured(desk.hub, monkeypatch, waiting, placement)
    scheduler_signals.wait()
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NOT NULL", sessions(started)
    )
    assert placed == [(TRIES,)], placed
    central_images.check()
    held("PUT /v1/tasks/{task}/placement (a waiting session placed)", central_images, found)
