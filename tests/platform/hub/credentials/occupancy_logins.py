"""The two login scenes of the occupancy (rule E-87, ADR-1191 sections 1, 2 and 6, ML-05;
`tests/platform/hub/scheduler/occupancy_calls.py`): a stored login that starts the next attempt of a task that failed
for want of model access (`agent_hub.sessions.model_retry.after_credential`, which counts the occupancy in
`load.decide`), through `PUT /v1/me/credentials/{kind}` (V48) or `PUT /v1/device/credentials/{owner}/{kind}` (M54).

Each scene's estate is a fixture, set up before the test's call: the owner's scene that of V48's own measurement (its
fixture `volume` of `test_own_login_store_timing.py`: `login_timing.placed` and a naming of the account behind every
stored record), the device's that of M54's own measurement (its fixture `first` of
`test_program_login_store_timing.py`: `login_timing.placed`), each with the scheduler's candidate population and the
`TRIES` measured tasks (`occupancy_calls.candidates`). The owner's upload names an account (`account_ref`), a login of
another account each call, as V48's own test sends it, so the route reads and writes the account's naming
(`accounts.same`, `accounts.uploaded`). Every single call is held to the maximum. Each scene runs once with the switch
`central_images` off and once with it on, in a file of its own each (`test_occupancy_my_login_timing.py` and
`test_occupancy_my_login_on_timing.py`, `test_occupancy_device_login_timing.py` and
`test_occupancy_device_login_on_timing.py`): each run builds the whole estate, so one file per run keeps each well
within a run of its own. The fixtures are those of `tests/platform/hub/credentials/conftest.py`.

The decisions of the model access each write leaves for after its answer (`agent_hub.models.pending`: every live
session of the owner, 23 in these estates) run on the real notification worker, as in production (`real_decisions`),
not inline in the request as the test hub's default runs them: inline they were measured as part of each call (on
develop e125d7f about 535 of the 905 statements of an owner's upload, among them 44 task locks, and most of its 112 to
259 ms). Both workers are drained before each call, outside the measure (as
`tests/platform/hub/scheduler/test_after_answer_timing.py` does); every statement they run stays held to the maximum by
the statement guard (`tests/platform/hub/statement_budget.py`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.notifications import signals as notifications
from agent_hub.scheduler import signals as scheduler_signals
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.credentials.login_timing import PLACED_SEEDED, status
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import _device_put, _request
from tests.platform.hub.credentials.test_own_login_store_timing import SEEDED as OWN_SEEDED
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.occupancy_calls import Estate, attempts, candidates, failed, held, measured
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, TRIES
from tests.platform.hub.tasks.support import Desk as Tasks

KIND = "claude_subscription"
NAMED = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "subscription"}
"""The combination the measured tasks name: the request itself continues such a task, while one whose program the hub
chose is the worker's (`agent_hub.sessions.rechoice`) and would leave the measured call without its attempt."""
OFF = pytest.mark.parametrize("central_images", [False], ids=["central_images-off"], indirect=True)
"""The run with the switch off (the figure before)."""
ON = pytest.mark.parametrize("central_images", [True], ids=["central_images-on"], indirect=True)
"""The run with the switch on (the figure after)."""


@pytest.fixture
def owner_estate(volume: None, desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Estate:
    """V48's estate (its fixture `volume`) with the scheduler's candidate population and the measured tasks, quieted."""
    tasks = Tasks(desk.scene)
    started = candidates(tasks, owner, NAMED)
    quiet(migrated_db, *dict.fromkeys((*OWN_SEEDED, *SEEDED)))
    return Estate(tasks, started)


@pytest.fixture
def device_estate(first: Json, desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Estate:
    """M54's estate (its fixture `first`) with the scheduler's candidate population and the measured tasks, quieted."""
    tasks = Tasks(desk.scene)
    started = candidates(tasks, owner, NAMED)
    quiet(migrated_db, *dict.fromkeys((*PLACED_SEEDED, *SEEDED)))
    return Estate(tasks, started)


def _primary(desk: Desk) -> tuple[str, int]:
    """The owner's stored `claude_subscription` (`login_timing.placed` stores it): its record ID and version."""
    [(record_id, version)] = desk.world.rows(
        "SELECT id::text, version FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary",
        desk.scene.writer.id,
        KIND,
    )
    return str(record_id), int(version)


def _drained() -> None:
    """The work the call before left for the workers, done outside the measure (module docstring): the scheduler's
    placements, then the notification worker's decisions of the model access."""
    scheduler_signals.wait()
    notifications.wait()


def _measured(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, prepare: Callable[[int], object], call: Callable[[int], object]
) -> list[float]:
    """`occupancy_calls.measured` with the decisions on the real notification worker, both workers drained before
    each call and after the last (module docstring)."""

    def prepared(index: int) -> None:
        _drained()
        prepare(index)

    with real_decisions(desk.hub.app.state.hub):
        found = measured(desk.hub, monkeypatch, prepared, call)
        _drained()
    return found


def my_login(
    desk: Desk,
    *,
    estate: Estate,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    """`PUT /v1/me/credentials/claude_subscription` with an `account_ref`: the next version of the owner's login, a
    login of another account each call, each after its task failed for want of model access (outside the measure);
    each call starts that task's next attempt."""
    tasks, started = estate.desk, estate.started
    writer = desk.scene.writer
    record_id, version = _primary(desk)
    stored = [version]
    central_images.seed(migrated_db)

    def upload(index: int) -> None:
        record = desk.record(writer, KIND, version=stored[0] + 1, record_id=record_id)
        body = {"record": record, "expected_version": stored[0], "account_ref": f"{index + 1:064x}"}
        status(writer.browser.put(f"/v1/me/credentials/{KIND}", json=body), 200)
        stored[0] += 1

    found = _measured(desk, monkeypatch, lambda index: failed(tasks, started, index), upload)
    assert attempts(tasks, started) == TRIES
    named = desk.world.rows("SELECT account_ref FROM hub.subscription_account WHERE credential_id = %s", record_id)
    assert named == [(f"{TRIES:064x}",)], named  # the route wrote the naming of the last call's account
    central_images.check()
    held(
        "PUT /v1/me/credentials/claude_subscription (a login of another account, a failed task continued)",
        central_images,
        found,
    )


def device_login(
    desk: Desk,
    *,
    estate: Estate,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    """`PUT /v1/device/credentials/{owner}/claude_subscription`: the device's answer to the owner's `claude.login` (sent
    outside the measure, then the task failed for want of model access), the next version of the owner's login; each
    call starts that task's next attempt."""
    tasks, started = estate.desk, estate.started
    writer, device = desk.scene.writer, desk.scene.device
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

    found = _measured(desk, monkeypatch, asked, answered)
    assert attempts(tasks, started) == TRIES
    central_images.check()
    held("PUT /v1/device/credentials/{owner}/claude_subscription (a failed task continued)", central_images, found)
