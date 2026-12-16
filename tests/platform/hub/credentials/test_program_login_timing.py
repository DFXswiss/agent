"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the calls the second program's login and credentials
change answer within 100 ms each at a volume like production's - `POST /v1/device-requests` of a `program.login` with
its device check (`store._program_login_device`, `409 peer_outdated` and stored) and the device's read
`GET /v1/device/credentials/{owner}/{kind}` of the second program's record (with the switch `multi_agent` on, and off,
where it answers `404` and clears the notice) and the client's choice of a device for that login
(`GET /v1/me/devices?purpose=program_login`) - over many device requests, stored records and change notices of other
users - and so do the two routes that store the second program's subscription, each ending a block of the family's
key, over the limits as well. Each route is measured through the hub's application, from the request to the last byte
of its answer."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.models import limits, occasions
from agent_hub.requests import store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import (
    LOGIN_BODY,
    NO_CONTRACT,
    PROGRAM_LOGIN,
    _device_put,
    _request,
    program_device,
)
from tests.platform.hub.models.test_program_limits_timing import _HISTORY, _LIMITS, LIMITS, OWNERS, clone
from tests.platform.hub.orgs.support import Actor, new_id

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
REQUESTS = 500_000
"""Device requests of other users (`hub.device_request`), ended, never deleted (E-66)."""
RECORDS = 100_000
"""Stored records of other owners (`hub.credential`)."""
NOTICES = 500_000
"""Change notices of other devices and owners (`hub.credential_notice`)."""
DEVICES = "/v1/me/devices"

_REQUEST = {
    "id": "gen_random_uuid()",
    "user_id": "gen_random_uuid()",
    "device_id": "gen_random_uuid()",
    "slot": "NULL",
    "state": "(ARRAY['answered', 'expired', 'failed'])[1 + i %% 3]",
    "created_at": "t.created_at - i * interval '1 minute'",
    "expires_at": "t.created_at - i * interval '1 minute' + interval '10 minutes'",
}
"""Ended requests of other users on other devices."""
_RECORD = {"id": "gen_random_uuid()", "owner_id": "gen_random_uuid()"}
"""The record of another owner."""
_NOTICES = """
INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at)
SELECT gen_random_uuid(), gen_random_uuid(), 'claude_subscription', now() - i * interval '1 second'
FROM generate_series(1, %(count)s) i
"""


def _estate(desk: Desk, owner: psycopg.Connection[Any], template: str) -> None:
    """Other users' requests, records and notices at production's size; `template` names a stored request."""
    [(record,)] = desk.world.rows("SELECT id FROM hub.credential ORDER BY created_at LIMIT 1")
    with desk.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "device_request", template, REQUESTS, _REQUEST)
        clone(connection, "credential", record, RECORDS, _RECORD)
        connection.execute(_NOTICES, {"count": NOTICES})
    # what autovacuum does after a load (`ANALYZE` needs the owner of the tables)
    owner.execute("ANALYZE hub.device_request, hub.credential, hub.credential_notice, hub.device")


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    return _slowest_sent(lambda: None, lambda _prepared: call())


def _slowest_sent(prepare: Callable[[], Any], call: Callable[[Any], object]) -> float:
    """`_slowest` of calls that each get what `prepare` made for them outside the measure (a sealed envelope)."""
    slowest = 0.0
    for _ in range(TRIES):
        prepared = prepare()
        started = time.perf_counter()
        call(prepared)
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _status(response: Any, status: int) -> None:
    assert response.status_code == status, response.text


def _report(figures: dict[str, float]) -> None:
    """One `E-87` line per timed call, each at the start of a line (pytest's progress may stand before the first)."""
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))


KIND = "openai_subscription"
FAMILY = occasions.PROGRAM_SUBSCRIPTIONS[KIND]
_BLOCK = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id,"
    " created_at) VALUES (gen_random_uuid(), %s, 'blocked', %s, NULL, NULL, %s, gen_random_uuid(), %s, %s)"
)
_OPEN = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL"


def _limits(desk: Desk, owner: psycopg.Connection[Any], writer: Actor) -> None:
    """The limits ever kept (`LIMITS` of other owners, as the timing test of the limit statements loads them) and the
    writer's own history under the family's key."""
    values = {"now": desk.hub.clock(), "org": new_id(), "device": desk.scene.device.id, "owners": OWNERS}
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_LIMITS, {**values, "count": LIMITS})
        connection.execute(_HISTORY, {**values, "keys": [limits.own_key(writer.id, FAMILY)]})
    owner.execute("ANALYZE hub.access_limit")


def _blocks(desk: Desk, key: str) -> int:
    [(count,)] = desk.world.rows(_OPEN, key)
    return int(count)


def _block(desk: Desk, key: str) -> None:
    """An open block of `key`, the one before it ended by the previous write."""
    assert _blocks(desk, key) == 0
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_BLOCK, (key, now, new_id(), desk.scene.device.id, now))


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_login_and_record_answer_within_100_ms_at_production_volume(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, "openai_subscription", body=PROGRAM_LOGIN), 0).status_code == 200
    _estate(desk, owner, _request(desk, writer, device))
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/openai_subscription"
    figures: dict[str, float] = {}

    def envelope() -> Any:
        return desk.request(writer, device, "program.login", body=LOGIN_BODY)

    # the device has not announced `login.program`: refused with `409 peer_outdated`, nothing stored
    figures["POST /v1/device-requests (409 peer_outdated)"] = _slowest_sent(
        envelope, lambda found: _status(desk.send(writer, found), 409)
    )
    program_device(desk, device)
    with desk.hub.pool.connection() as connection:
        figures["_program_login_device"] = _slowest(lambda: store._program_login_device(connection, desk.uuid(device)))
    figures["POST /v1/device-requests (program.login stored)"] = _slowest_sent(
        envelope, lambda found: _status(desk.send(writer, found), 200)
    )
    figures["GET /v1/device/credentials/{owner}/openai_subscription"] = _slowest(lambda: _status(client.get(path), 200))
    # the client's choice of a device for the login: the device that announced `login.program` serves the purpose
    chosen = writer.browser.get(DEVICES, params={"purpose": "program_login"})
    _status(chosen, 200)
    assert "program_login" in {item["device_id"]: item["can"] for item in chosen.json()["devices"]}[device.id]
    figures["GET /v1/me/devices?purpose=program_login"] = _slowest(
        lambda: _status(writer.browser.get(DEVICES, params={"purpose": "program_login"}), 200)
    )
    _report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_that_store_the_second_programs_subscription_answer_within_100_ms_at_production_volume(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    """The owner's `PUT /v1/me/credentials/openai_subscription` and the device's
    `PUT /v1/device/credentials/{owner}/openai_subscription` while it answers the owner's `program.login`, each through
    the hub's application from the request to the last byte: every call stores the next version of the record, and the
    decision after its commit (`occasions.credential_stored`) ends the open block of the family's own key that was made
    before the call, outside the measure - over the requests, records and notices of the other cases and the limits
    the timing test of the limit statements loads."""
    writer, device = desk.scene.writer, desk.scene.device
    first = desk.record(writer, KIND, body=PROGRAM_LOGIN)
    assert desk.put(writer, first, 0).status_code == 200
    _estate(desk, owner, _request(desk, writer, device))
    _limits(desk, owner, writer)
    program_device(desk, device)
    request_id = _request(desk, writer, device, "program.login", body=LOGIN_BODY)
    key, client = limits.own_key(writer.id, FAMILY), desk.client(device)
    stored = [1]  # the version of the record the hub holds

    def next_version(author: Actor) -> Json:
        _block(desk, key)
        return desk.record(
            writer, KIND, author=author, version=stored[0] + 1, record_id=first["header"]["id"], body=PROGRAM_LOGIN
        )

    def by_owner(record: Json) -> None:
        _status(desk.put(writer, record, stored[0]), 200)
        stored[0] += 1

    def by_device(record: Json) -> None:
        _status(_device_put(client, writer, record, stored[0], request_id), 200)
        stored[0] += 1

    figures = {
        "PUT /v1/me/credentials/openai_subscription (a block ended)": _slowest_sent(
            lambda: next_version(writer), by_owner
        ),
        "PUT /v1/device/credentials/{owner}/openai_subscription (a block ended)": _slowest_sent(
            lambda: next_version(device), by_device
        ),
    }
    assert _blocks(desk, key) == 0
    assert stored == [1 + 2 * TRIES]
    _report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


@switched_off
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_with_multi_agent_off_the_read_of_a_second_program_kind_answers_within_100_ms(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, "claude_subscription"), 0).status_code == 200
    _estate(desk, owner, _request(desk, writer, device))
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/openai_subscription"
    slowest = _slowest(lambda: _status(client.get(path, extensions=NO_CONTRACT), 404))
    _report({"GET /v1/device/credentials/{owner}/openai_subscription (switch off, 404)": slowest})
    assert slowest < BOUND
