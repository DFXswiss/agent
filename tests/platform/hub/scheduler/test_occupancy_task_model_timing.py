"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05): `PUT /v1/tasks/{task}/model` of a task
whose start waits on a device without `task.model`, at a volume like production's with the switch `central_images` off
and on, every single call within 100 ms (`tests/platform/hub/scheduler/occupancy_calls.py`; the estate is the fixture
`scheduler_estate`). The request leaves the end of that start and its successor for right after its answer
(`agent_hub.models.choice.after_choice` on the real notification worker, `real_decisions`), and the scheduler's worker
places the successor, where the occupancy is counted (ADR-2431 decision 9). The scene drains both workers before each
call and before it counts, so none of their work runs during the next measured call, and checks that every start was
ended and every successor placed. The route's inventory entry V25 is no exemption: a call over the bound fails with the
switch off as well, a finding about the existing call."""

from __future__ import annotations

import pytest

from agent_hub.notifications import signals as notification_signals
from agent_hub.scheduler import signals as scheduler_signals
from tests.platform.hub.conftest import HubDatabase, real_decisions, switched_off
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.scheduler.occupancy_calls import Estate, held, measured, sessions
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok

MODEL = "claude-opus-4-8"
_PLACED = (
    "SELECT count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND failover_of = ANY(%s::uuid[])"
    " AND device_id IS NOT NULL AND device_id <> %s"
)


def _drained(_index: int = 0) -> None:
    """Both workers did what the calls so far left for them: first the end of the starts, then the placements."""
    notification_signals.wait()
    scheduler_signals.wait()


@pytest.mark.timing
@pytest.mark.timeout(900)
@switched_off  # the choice of a model as `tests/platform/hub/tasks/test_model.py` makes it
def test_a_model_choice_that_places_a_successor_answers_within_100_ms(
    scheduler_estate: Estate,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk, started = scheduler_estate.desk, scheduler_estate.started
    # every device runs a chosen model but the scene's device, where each measured task's start waits unseen
    desk.execute("UPDATE hub.device SET features = array_append(array_remove(features, 'task.model'), 'task.model')")
    desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'task.model') WHERE id = %s", desk.scene.device.id
    )
    desk.execute(
        "UPDATE hub.session SET device_id = %s WHERE id = ANY(%s::uuid[])", desk.scene.device.id, sessions(started)
    )
    central_images.seed(migrated_db)

    def chosen(index: int) -> None:
        _ok(desk.scene.writer.browser.put(f"/v1/tasks/{started[index][0]}/model", json={"model_id": MODEL}))

    with real_decisions(desk.hub.app.state.hub):
        found = measured(desk.hub, monkeypatch, _drained, chosen)
        _drained()
    taken = desk.rows(
        "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND state = 'failed'", sessions(started)
    )
    assert taken == [(TRIES,)], taken
    placed = desk.rows(_PLACED, [task for task, _session in started], sessions(started), desk.scene.device.id)
    assert placed == [(TRIES,)], placed
    central_images.check()
    held("PUT /v1/tasks/{task}/model (a start taken back after the answer)", central_images, found)
