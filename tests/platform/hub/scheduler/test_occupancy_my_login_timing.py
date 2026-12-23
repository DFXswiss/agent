"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6, ML-05): `PUT /v1/me/credentials/{kind}` that stores
a model login and so starts the next attempt of a task that failed for want of model access
(`agent_hub.sessions.model_retry.after_credential`, which counts the occupancy in `load.decide`), at a volume like
production's with the switch `central_images` off and on (`tests/platform/hub/scheduler/occupancy_calls.py`). The call
is the open violation V48: recorded, before and after, the bound decides nothing."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk as Credentials
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.occupancy_calls import attempts, failed, measured, report, scene
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok

KIND = "claude_subscription"


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_stored_login_that_continues_a_failed_task_is_recorded(
    world: World,
    *,
    fleet: Fleet,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    desk = scene(world, owner, migrated_db)
    writer = desk.scene.writer
    credentials = Credentials(world, fleet, desk.scene)
    credentials.ck(writer, 1)
    started = [desk.started() for _ in range(TRIES)]
    record_id = uuid7()
    central_images.seed(migrated_db)

    def stored(index: int) -> None:  # the next version of the owner's login
        record = credentials.record(writer, KIND, version=index + 1, record_id=record_id)
        _ok(credentials.put(writer, record, index))

    found = measured(desk, monkeypatch, lambda index: failed(desk, started, index), stored)
    report("PUT /v1/me/credentials/claude_subscription (a failed task continued)", central_images, found)
    assert attempts(desk, started) == TRIES
    central_images.check()
