"""The two login scenes of the occupancy (rule E-87, ADR-1191 sections 1, 2 and 6, ML-05;
`tests/platform/hub/scheduler/occupancy_calls.py`): a stored login that starts the next attempt of a task that failed
for want of model access (`agent_hub.sessions.model_retry.after_credential`, which counts the occupancy in
`load.decide`), through `PUT /v1/me/credentials/{kind}` (V48) or `PUT /v1/device/credentials/{owner}/{kind}` (M54),
over the estate of those entries' own measurements (`login_timing.placed`) and the scheduler's candidate population.
Every single call is held to 100 ms. Each scene runs once with the switch `central_images` off and once with it on, in
a file of its own each (`test_occupancy_my_login_timing.py` and `test_occupancy_my_login_on_timing.py`,
`test_occupancy_device_login_timing.py` and `test_occupancy_device_login_on_timing.py`): each run builds the whole
estate, so one file per run keeps each well within a part of the job `timing`."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import status
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_device import _device_put, _request
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.scheduler.occupancy_calls import attempts, failed, held, login_estate, measured
from tests.platform.hub.scheduler.test_runner_version_timing import TRIES

KIND = "claude_subscription"
OFF = pytest.mark.parametrize("central_images", [False], ids=["central_images-off"], indirect=True)
"""The run with the switch off (the figure before)."""
ON = pytest.mark.parametrize("central_images", [True], ids=["central_images-on"], indirect=True)
"""The run with the switch on (the figure after)."""


def _primary(desk: Desk) -> tuple[str, int]:
    """The owner's stored `claude_subscription` (`login_timing.placed` stores it): its record ID and version."""
    [(record_id, version)] = desk.world.rows(
        "SELECT id::text, version FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary",
        desk.scene.writer.id,
        KIND,
    )
    return str(record_id), int(version)


def my_login(
    desk: Desk,
    *,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    """`PUT /v1/me/credentials/claude_subscription`: the next version of the owner's login, each after its task failed
    for want of model access (outside the measure); each call starts that task's next attempt."""
    tasks = login_estate(desk, owner, migrated_db)
    writer = desk.scene.writer
    started = [tasks.started() for _ in range(TRIES)]
    record_id, version = _primary(desk)
    stored = [version]
    central_images.seed(migrated_db)

    def upload(_index: int) -> None:
        record = desk.record(writer, KIND, version=stored[0] + 1, record_id=record_id)
        status(desk.put(writer, record, stored[0]), 200)
        stored[0] += 1

    found = measured(desk.hub, monkeypatch, lambda index: failed(tasks, started, index), upload)
    assert attempts(tasks, started) == TRIES
    central_images.check()
    held("PUT /v1/me/credentials/claude_subscription (a failed task continued)", central_images, found)


def device_login(
    desk: Desk,
    *,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    """`PUT /v1/device/credentials/{owner}/claude_subscription`: the device's answer to the owner's `claude.login` (sent
    outside the measure, then the task failed for want of model access), the next version of the owner's login; each
    call starts that task's next attempt."""
    tasks = login_estate(desk, owner, migrated_db)
    writer, device = desk.scene.writer, desk.scene.device
    started = [tasks.started() for _ in range(TRIES)]
    record_id, version = _primary(desk)
    stored = [version]
    requests: list[str] = []
    central_images.seed(migrated_db)

    def asked(index: int) -> None:
        requests.append(_request(desk, writer, device, "claude.login"))
        failed(tasks, started, index)

    def answered(index: int) -> None:
        record = desk.record(writer, KIND, author=device, version=stored[0] + 1, record_id=record_id)
        status(_device_put(desk.client(device), writer, record, stored[0], requests[index]), 200)
        stored[0] += 1

    found = measured(desk.hub, monkeypatch, asked, answered)
    assert attempts(tasks, started) == TRIES
    central_images.check()
    held("PUT /v1/device/credentials/{owner}/claude_subscription (a failed task continued)", central_images, found)
