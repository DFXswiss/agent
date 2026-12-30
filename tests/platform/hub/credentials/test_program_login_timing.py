"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the calls the second program's login and credentials
change answer within the maximum each at a volume like production's - `POST /v1/device-requests` of a `program.login`
with its device check (`store._program_login_device`, `409 peer_outdated` and stored) and the device's read
`GET /v1/device/credentials/{owner}/{kind}` of the second program's record (with the switch `multi_agent` on, and off,
where it answers `404` and clears the notice) and the client's choice of a device for that login
(`GET /v1/me/devices?purpose=program_login`) - over many device requests, stored records and change notices of other
users (`login_timing.estate`). The routes that decide the access of the owner's live sessions again are measured in
`test_program_login_store_timing.py` and `test_program_login_decide_timing.py`, each in a file of its own
(`login_timing.py`). Each route is measured through the hub's application, from the request to the last byte of its
answer. The volume is an estimate of production's: no production row was read.

With `AGENT_HUB_E87_BEFORE=1` the routes that exist on the base branch are measured on its source the same way
(`tests/platform/hub/models/test_program_limits_timing.py`, `BEFORE`); the cases of this change's own calls are left
out there (`AFTER_ONLY`)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.requests import store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.credentials.login_timing import (
    BOUND,
    DEVICES,
    KIND,
    SEEDED,
    estate,
    report,
    slowest,
    slowest_sent,
    status,
)
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.credentials.test_device import (
    LOGIN_BODY,
    NO_CONTRACT,
    PROGRAM_LOGIN,
    _request,
    program_device,
)
from tests.platform.hub.models.test_program_limits_timing import AFTER_ONLY
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions import test_records as further


def _loaded(desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, record: Any) -> None:
    """The writer's `record` stored, then `estate` before the test's call; the load runs as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): its bulk inserts are the test's own SQL, reported with the test, not
    hub work."""
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, record, 0).status_code == 200
    template = _request(desk, writer, device)
    with statement_budget.fixture_setup("estate"):
        estate(desk, owner, template)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call


@pytest.fixture
def own_estate(desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """`_loaded` with the writer's own record of the second program."""
    _loaded(desk, owner, migrated_db, desk.record(desk.scene.writer, KIND, body=PROGRAM_LOGIN))


@pytest.fixture
def further_estate(desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """`_loaded` with a further subscription of the writer."""
    _loaded(desk, owner, migrated_db, desk.record(desk.scene.writer, further.KIND))


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("own_estate")
def test_the_second_programs_login_and_record_answer_within_the_maximum_at_production_volume(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/{KIND}"
    figures: dict[str, float] = {}

    def envelope() -> Any:
        return desk.request(writer, device, "program.login", body=LOGIN_BODY)

    # the device has not announced `login.program`: refused with `409 peer_outdated`, nothing stored
    figures["POST /v1/device-requests (409 peer_outdated)"] = slowest_sent(
        envelope, lambda found: status(desk.send(writer, found), 409)
    )
    program_device(desk, device)
    with desk.hub.pool.connection() as connection:
        figures["_program_login_device"] = slowest(lambda: store._program_login_device(connection, desk.uuid(device)))
    figures["POST /v1/device-requests (program.login stored)"] = slowest_sent(
        envelope, lambda found: status(desk.send(writer, found), 200)
    )
    figures["GET /v1/device/credentials/{owner}/openai_subscription"] = slowest(lambda: status(client.get(path), 200))
    # the client's choice of a device for the login: the device that announced `login.program` serves the purpose
    chosen = writer.browser.get(DEVICES, params={"purpose": "program_login"})
    status(chosen, 200)
    assert "program_login" in {item["device_id"]: item["can"] for item in chosen.json()["devices"]}[device.id]
    figures["GET /v1/me/devices?purpose=program_login"] = slowest(
        lambda: status(writer.browser.get(DEVICES, params={"purpose": "program_login"}), 200)
    )
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


@AFTER_ONLY
@switched_off
@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("further_estate")
def test_with_multi_agent_off_the_read_of_a_second_program_kind_answers_within_the_maximum(desk: Desk) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/{KIND}"
    found = slowest(lambda: status(client.get(path, extensions=NO_CONTRACT), 404))
    report({"GET /v1/device/credentials/{owner}/openai_subscription (switch off, 404)": found})
    assert found < BOUND
