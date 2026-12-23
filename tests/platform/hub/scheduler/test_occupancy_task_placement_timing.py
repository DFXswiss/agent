"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6, ML-05): `PUT /v1/tasks/{task}/placement` that places
a waiting main session (`agent_hub.scheduler.reschedule`, which counts the occupancy in `load.refreshed`), at a volume
like production's with the switch `central_images` off and on (`tests/platform/hub/scheduler/occupancy_calls.py`)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.occupancy_calls import BOUND, measured, report, scene, sessions
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_task_placement_that_places_a_waiting_session_answers_within_100_ms(
    world: World,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    desk = scene(world, owner, migrated_db)
    started = [desk.started() for _ in range(TRIES)]
    central_images.seed(migrated_db)

    def waiting(index: int) -> None:  # its main session waits for a device again
        desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", started[index][1])

    def placement(index: int) -> None:
        body = {"device_id": None, "vm_id": None}
        _ok(desk.scene.writer.browser.put(f"/v1/tasks/{started[index][0]}/placement", json=body))

    found = measured(desk, monkeypatch, waiting, placement)
    report("PUT /v1/tasks/{task}/placement (a waiting session placed)", central_images, found)
    placed = desk.rows(
        "SELECT count(*) FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NOT NULL", sessions(started)
    )
    assert placed == [(TRIES,)], placed
    assert max(found) < BOUND, found
    central_images.check()
