"""U-HUB-scheduler (timing, rule E-87, ADR-1191 sections 2 and 6, ML-05): `PUT /v1/device/credentials/{owner}/{kind}`
that stores the owner's model login while answering the owner's `claude.login` request and so starts the next attempt
of a task that failed for want of model access (`agent_hub.sessions.model_retry.after_credential`, which counts the
occupancy in `load.decide`), at a volume like production's with the switch `central_images` off and on
(`tests/platform/hub/scheduler/occupancy_calls.py`); held to the bound (M54)."""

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
from tests.platform.hub.scheduler.occupancy_calls import BOUND, attempts, failed, measured, report, scene
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES, _ok

KIND = "claude_subscription"


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_device_login_that_continues_a_failed_task_answers_within_100_ms(
    world: World,
    *,
    fleet: Fleet,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    desk = scene(world, owner, migrated_db)
    writer, device = desk.scene.writer, desk.scene.device
    credentials = Credentials(world, fleet, desk.scene)
    credentials.ck(writer, 1)
    started = [desk.started() for _ in range(TRIES)]
    record_id = uuid7()
    requests: list[str] = []
    central_images.seed(migrated_db)

    def asked(index: int) -> None:  # the owner's login request to the device, then the failed task
        envelope = credentials.request(writer, device, "claude.login")
        _ok(credentials.send(writer, envelope))
        requests.append(str(envelope["header"]["id"]))
        failed(desk, started, index)

    def stored(index: int) -> None:  # the device's answer: the next version of the owner's login
        record = credentials.record(writer, KIND, version=index + 1, record_id=record_id, author=device)
        body = {"record": record, "expected_version": index, "request_id": requests[index]}
        _ok(credentials.client(device).put(f"/v1/device/credentials/{writer.id}/{KIND}", json=body))

    found = measured(desk, monkeypatch, asked, stored)
    report("PUT /v1/device/credentials/{owner}/claude_subscription (a failed task continued)", central_images, found)
    assert attempts(desk, started) == TRIES
    assert max(found) < BOUND, found
    central_images.check()
