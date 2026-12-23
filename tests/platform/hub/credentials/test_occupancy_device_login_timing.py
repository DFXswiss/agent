"""U-HUB-credentials (timing, rule E-87, ADR-1191 sections 1, 2 and 6, ML-05):
`PUT /v1/device/credentials/{owner}/{kind}` that stores the owner's `claude_subscription` while answering the owner's
`claude.login` and so starts the next attempt of a task that failed for want of model access
(`agent_hub.sessions.model_retry.after_credential`, which counts the occupancy in `load.decide`), over the estate of
the route's own measurement (M54, `login_timing.placed`) and the scheduler's candidate population, with the switch
`central_images` off and on, every single call within 100 ms (`tests/platform/hub/scheduler/occupancy_calls.py`). A
file of its own: the volume fills one part of the job `timing`."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import status
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_device import _device_put, _request
from tests.platform.hub.images.occupancy_switch import Switched, central_images  # noqa: F401 - its fixture
from tests.platform.hub.scheduler.occupancy_calls import attempts, failed, held, login_estate, measured
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES

KIND = "claude_subscription"


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("bound")
def test_a_device_login_that_continues_a_failed_task_answers_within_100_ms(
    desk: Desk,
    *,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,  # noqa: F811 - the fixture of `occupancy_switch`
) -> None:
    tasks = login_estate(desk, owner, migrated_db)
    writer, device = desk.scene.writer, desk.scene.device
    started = [tasks.started() for _ in range(TRIES)]
    [(record_id, version)] = desk.world.rows(
        "SELECT id::text, version FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary", writer.id, KIND
    )
    stored = [int(version)]
    requests: list[str] = []
    central_images.seed(migrated_db)

    def asked(index: int) -> None:  # the owner's login request to the device, then the failed task
        requests.append(_request(desk, writer, device, "claude.login"))
        failed(tasks, started, index)

    def answered(index: int) -> None:  # the device's answer: the next version of the owner's login
        record = desk.record(writer, KIND, author=device, version=stored[0] + 1, record_id=str(record_id))
        status(_device_put(desk.client(device), writer, record, stored[0], requests[index]), 200)
        stored[0] += 1

    found = measured(desk.hub, monkeypatch, asked, answered)
    assert attempts(tasks, started) == TRIES
    central_images.check()
    held("PUT /v1/device/credentials/{owner}/claude_subscription (a failed task continued)", central_images, found)
