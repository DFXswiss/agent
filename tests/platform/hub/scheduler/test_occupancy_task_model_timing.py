"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05): `PUT /v1/tasks/{task}/model` that takes a
start back from a device without `task.model` and places its successor (`agent_hub.models.choice.replace_outdated`,
which counts the occupancy in `load.decide`), at a volume like production's with the switch `central_images` off and
on, every single call within 100 ms (`tests/platform/hub/scheduler/occupancy_calls.py`). The route's inventory entry
V25 is no exemption: a call over the bound fails with the switch off as well, a finding about the existing call."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.occupancy_calls import held, measured, scene, sessions
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok

MODEL = "claude-opus-4-8"


@pytest.mark.timing
@pytest.mark.timeout(900)
@switched_off  # the choice of a model as `tests/platform/hub/tasks/test_model.py` makes it
def test_a_model_choice_that_places_a_successor_answers_within_100_ms(
    world: World,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    desk = scene(world, owner, migrated_db)
    started = [desk.started() for _ in range(TRIES)]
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

    found = measured(desk.hub, monkeypatch, lambda _index: None, chosen)
    taken = desk.rows(
        "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND state = 'failed'", sessions(started)
    )
    assert taken == [(TRIES,)], taken
    central_images.check()
    held("PUT /v1/tasks/{task}/model (a start taken back, its successor placed)", central_images, found)
