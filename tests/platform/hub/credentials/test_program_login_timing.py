"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the calls the second program's login and credentials
change answer within 100 ms each at a volume like production's - `POST /v1/device-requests` of a `program.login` with
its device check (`store._program_login_device`, `409 peer_outdated` and stored) and the device's read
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


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_login_and_record_answer_within_100_ms_at_production_volume(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, KIND, body=PROGRAM_LOGIN), 0).status_code == 200
    estate(desk, owner, _request(desk, writer, device))
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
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
def test_with_multi_agent_off_the_read_of_a_second_program_kind_answers_within_100_ms(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, further.KIND), 0).status_code == 200
    estate(desk, owner, _request(desk, writer, device))
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/{KIND}"
    found = slowest(lambda: status(client.get(path, extensions=NO_CONTRACT), 404))
    report({"GET /v1/device/credentials/{owner}/openai_subscription (switch off, 404)": found})
    assert found < BOUND
