"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the calls the second program's login and credentials
change answer within 100 ms each at a volume like production's - `POST /v1/device-requests` of a `program.login` with
its device check (`store._program_login_device`, `409 peer_outdated` and stored) and the device's read
`GET /v1/device/credentials/{owner}/{kind}` of the second program's record (with the switch `multi_agent` on, and off,
where it answers `404` and clears the notice) and the client's choice of a device for that login
(`GET /v1/me/devices?purpose=program_login`) - over many device requests, stored records and change notices of other
users. So do the routes that decide the access of the owner's live sessions again - the two that store the second
program's subscription, each ending a block of the family's key, and the owner's settings, a task's consent and model
and the further subscriptions (`PUT /v1/subscriptions/{id}` is an open call of ADR-1191 section 5) - with a live
session of the owner pinned to the second program's family and one of the first program, over the session volume of
the limit statements' timing test as well (`volume`). Each route is measured through the hub's application, from the
request to the last byte of its answer. The volume is an estimate of production's: no production row was read.

With `AGENT_HUB_E87_BEFORE=1` the routes that exist on the base branch are measured on its source the same way
(`tests/platform/hub/models/test_program_limits_timing.py`, `BEFORE`); the cases of this change's own calls are left
out there (`AFTER_ONLY`)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest

from agent_hub.agents import programs
from agent_hub.models import limits
from agent_hub.requests import store
from agent_hub.scheduler import settings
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
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.models.test_program_limits_timing import AFTER_ONLY, _own, clone, place, volume
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.subscriptions import test_records as further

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
KIND = f"{FAMILY}_subscription"
"""The second program's subscription."""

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
_BLOCK = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id,"
    " created_at) VALUES (gen_random_uuid(), %s, 'blocked', %s, NULL, NULL, %s, gen_random_uuid(), %s, %s)"
)
_OPEN = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL"


@pytest.fixture
def bound(desk: Desk) -> Iterator[None]:
    """The configuration the decisions of the placed sessions need, bound."""
    settings.bind(desk.hub.config)
    yield
    settings.unbind()


def _estate(desk: Desk, owner: psycopg.Connection[Any], template: str) -> None:
    """Other users' requests, records and notices at production's size; `template` names a stored request."""
    [(record,)] = desk.world.rows("SELECT id FROM hub.credential ORDER BY created_at LIMIT 1")
    with desk.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "device_request", template, REQUESTS, _REQUEST)
        clone(connection, "credential", record, RECORDS, _RECORD)
        connection.execute(_NOTICES, {"count": NOTICES})
    # what autovacuum does after a load (`ANALYZE` needs the owner of the tables)
    owner.execute("ANALYZE hub.device_request, hub.credential, hub.credential_notice, hub.device")


def _placed(desk: Desk, owner: psycopg.Connection[Any]) -> tuple[Json, str]:
    """The writer's own records of both programs, a live session pinned to the second program's subscription (the
    template of the session volume, `volume`) and a live session of the first program, both placed on orders the
    device carries out, over the volume of the sessions and of the other cases; the stored record of the second
    program and the pinned session."""
    writer, device = desk.scene.writer, desk.scene.device
    own = desk.record(writer, KIND, body=PROGRAM_LOGIN)
    _status(desk.put(writer, own, 0), 200)
    _status(desk.put(writer, desk.record(writer, further.KIND), 0), 200)
    pinned = place(desk.hub, desk.scene, "subscription")
    volume(desk.hub, owner, pinned, list(_own(writer.id)))
    place(desk.hub, desk.scene, None)  # after the volume, whose load pins every task without a combination
    _estate(desk, owner, _request(desk, writer, device))
    assert len(desk.world.rows(_LIVE_PLACED, writer.id)) == 2
    return own, pinned


_LIVE_PLACED = (
    "SELECT s.id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.owner_id = %s AND s.state NOT IN ('stopped', 'failed') AND a.applied AND a.kind IS NOT NULL"
)
"""The owner's live sessions on an order a runner carried out: the sessions every occasion decides again for."""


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


def _blocks(desk: Desk, key: str) -> int:
    [(count,)] = desk.world.rows(_OPEN, key)
    return int(count)


def _block(desk: Desk, key: str) -> None:
    """An open block of `key`, the one before it ended by the previous write."""
    assert _blocks(desk, key) == 0
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_BLOCK, (key, now, new_id(), desk.scene.device.id, now))


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_login_and_record_answer_within_100_ms_at_production_volume(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, KIND, body=PROGRAM_LOGIN), 0).status_code == 200
    _estate(desk, owner, _request(desk, writer, device))
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/{KIND}"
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


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_that_store_the_second_programs_subscription_answer_within_100_ms_at_production_volume(
    desk: Desk, owner: psycopg.Connection[Any], bound: None
) -> None:
    """The owner's `PUT /v1/me/credentials/openai_subscription` and the device's
    `PUT /v1/device/credentials/{owner}/openai_subscription` while it answers the owner's `program.login`, each through
    the hub's application from the request to the last byte: every call stores the next version of the record, and the
    decision after its commit (`occasions.credential_stored`) ends the open block of the family's own key that was made
    before the call, outside the measure, and decides again for the owner's two live sessions (`_placed`) - over the
    session volume and the requests, records and notices of the other cases."""
    writer, device = desk.scene.writer, desk.scene.device
    first, _pinned = _placed(desk, owner)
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


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_that_decide_again_for_a_pinned_session_answer_within_100_ms_at_production_volume(
    desk: Desk, owner: psycopg.Connection[Any], bound: None
) -> None:
    """The routes after whose write the hub decides the access of the owner's live sessions again - among them the
    session pinned to the second program's family (`_placed`) - each through the hub's application from the request to
    the last byte, each call an occasion: the owner's settings with the fallback changed (`PUT /v1/me/settings`), the
    task's consent given again after it was taken back outside the measure (`POST /v1/tasks/{task}/model-consent`),
    the task's model changed (`PUT /v1/tasks/{task}/model`), and a further subscription stored by the owner and by the
    device in a new version or removed (`PUT`/`DELETE /v1/subscriptions/{id}`, `PUT /v1/device/subscriptions/{id}`)."""
    writer, device = desk.scene.writer, desk.scene.device
    _first, pinned = _placed(desk, owner)
    [(task,)] = desk.world.rows("SELECT task_id::text FROM hub.session WHERE id = %s", pinned)
    client, model = desk.client(device), programs.FAMILY_DEFAULTS[FAMILY]
    fallback = [False]  # the owner's fallback the hub holds
    chosen: list[str | None] = [None]  # the task's model the hub holds

    def setting() -> Json:
        fallback[0] = not fallback[0]
        return {
            "model_access": "auto",
            "model_id": None,
            "locale": "en",
            "fallback": {"own_to_dfx": fallback[0], "operator_to_platform": False},
        }

    def taken_back() -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.task SET model_consent = false WHERE id = %s", (task,))

    def other_model() -> str | None:
        chosen[0] = model if chosen[0] is None else None
        return chosen[0]

    record = further._created(desk, writer)
    versions = [1]  # the version of the further subscription the hub holds

    def next_version(author: Actor) -> Json:
        return further._record(desk, writer, record_id=record["header"]["id"], version=versions[0] + 1, author=author)

    def stored(response: Any) -> None:
        _status(response, 200)
        versions[0] += 1

    request_id = further._request(desk, writer, device)
    figures = {
        "PUT /v1/me/settings (the fallback changed)": _slowest_sent(
            setting, lambda body: _status(writer.browser.put("/v1/me/settings", json=body), 200)
        ),
        "POST /v1/tasks/{task}/model-consent": _slowest_sent(
            taken_back, lambda _none: _status(writer.browser.post(f"/v1/tasks/{task}/model-consent", json={}), 200)
        ),
        "PUT /v1/tasks/{task}/model (the model changed)": _slowest_sent(
            other_model,
            lambda found: _status(writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": found}), 200),
        ),
        "PUT /v1/subscriptions/{id}": _slowest_sent(
            lambda: next_version(writer), lambda found: stored(further._put(writer, found, versions[0]))
        ),
        "PUT /v1/device/subscriptions/{id}": _slowest_sent(
            lambda: next_version(device),
            lambda found: stored(further._device_put(client, writer, found, versions[0], request_id)),
        ),
        "DELETE /v1/subscriptions/{id}": _slowest_sent(
            lambda: further._created(desk, writer)["header"]["id"],
            lambda found: _status(writer.browser.delete(f"/v1/subscriptions/{found}"), 200),
        ),
    }
    assert versions == [1 + 2 * TRIES]
    # the pinned session stayed live on its order through every occasion
    assert pinned in {str(row[0]) for row in desk.world.rows(_LIVE_PLACED, writer.id)}
    _report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


@AFTER_ONLY
@switched_off
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_with_multi_agent_off_the_read_of_a_second_program_kind_answers_within_100_ms(
    desk: Desk, owner: psycopg.Connection[Any]
) -> None:
    writer, device = desk.scene.writer, desk.scene.device
    assert desk.put(writer, desk.record(writer, further.KIND), 0).status_code == 200
    _estate(desk, owner, _request(desk, writer, device))
    client = desk.client(device)
    path = f"/v1/device/credentials/{writer.id}/{KIND}"
    slowest = _slowest(lambda: _status(client.get(path, extensions=NO_CONTRACT), 404))
    _report({"GET /v1/device/credentials/{owner}/openai_subscription (switch off, 404)": slowest})
    assert slowest < BOUND
