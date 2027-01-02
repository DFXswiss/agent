"""U-HUB-subscriptions, ADR-1892: subscriptions owned by an organization. Every active admin reads the organization's
credential key and so has the owner's full access - the record, its own mailbox, a new login on a device, every
change and the removal -, the same for a second admin as for the first; a member that is no admin, a former admin
and strangers get nothing. A user's own subscriptions move to the organization as a transfer job without a new login
(the same record ID, its reading follows) and back; the organization's key rotates with every record. Switched off,
none of it exists."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.credentials import eligibility, records
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto import wrap as wrap_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.health import jobs as health_jobs
from agent_hub.health import signals as health_signals
from agent_hub.health import subscriptions as health_subscriptions
from agent_hub.models import candidate_rows
from agent_hub.ops import COLLECT_JOB
from agent_hub.orgs.logs import platform_state
from agent_hub.requests import purposes
from agent_hub.requests import store as requests_store
from agent_hub.subscriptions import orgowned, store
from agent_hub.usage import polling
from agent_hub.vnc import routes as vnc_routes
from agent_hub.wraps import catchup
from tests.platform.hub.central.test_central import root_public
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions.outcome_support import seen
from tests.platform.hub.walking import refused, walk

KIND = "claude_subscription"
MAILBOX = {
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_user": "seat",
    "imap_password": "own-mailbox-canary",
    "email": "seat@example.com",
}
Json = dict[str, Any]
NOT_CONTRACT = {"contract": False}
ROOT = Path(__file__).resolve().parents[4]


def _studio(desk: Any) -> Studio:
    return Studio(desk)


def _body(**extra: Any) -> Json:
    return {"email": "seat@example.com", "kind": "oauth_login", "name": "Seat", "mailbox": dict(MAILBOX), **extra}


def _key_epoch(
    studio: Studio, epoch: int, recipients: list[Actor], records: list[Json] | None = None
) -> httpx.Response:
    """`POST /v1/orgs/{org}/credentials/rotate` by the scene's admin."""
    admin = studio.scene.admin
    body = {
        "epoch": epoch,
        "wraps": [studio.wrap(admin, epoch, recipient) for recipient in recipients],
        "records": records or [],
    }
    return admin.browser.post(f"/v1/orgs/{studio.org}/credentials/rotate", json=body)


def _first_key(studio: Studio, *admins: Actor) -> None:
    scene = studio.scene
    response = _key_epoch(studio, 1, [scene.device, scene.other_device, scene.admin, *admins])
    assert response.status_code == 200, response.text
    assert response.json() == {"epoch": 1, "records": 0}


def _org_record(studio: Studio, record_id: str, version: int, author: Actor, body: Json | None = None) -> Json:
    epoch = studio.org_epoch()
    return studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=record_id,
        version=version,
        epoch=epoch,
        author=author,
        key=studio.org_key(epoch),
        body=body or _body(),
    )


def _put(caller: Actor, record: Json, expected: int, *, org: str | None = None) -> httpx.Response:
    body: Json = {"record": record, "expected_version": expected}
    if org is not None:
        body["org_id"] = org
    return caller.browser.put(f"/v1/subscriptions/{record['header']['id']}", json=body)


def _created(studio: Studio) -> str:
    record_id = uuid7()
    response = _put(studio.scene.admin, _org_record(studio, record_id, 1, studio.scene.admin), 0, org=studio.org)
    assert (response.status_code, response.json()) == (200, {"version": 1})
    return record_id


def _opened(studio: Studio, reader: Actor, answer: Json, author: Actor) -> Json:
    """The body of an organization's record as `reader` opens it: with the organization's key from its own wrap."""
    wraps = reader.browser.get("/v1/wraps", params={"scope": "cred", "scope_id": studio.org}).json()["wraps"]
    epoch = answer["record"]["header"]["epoch"]
    [wrap] = [item for item in wraps if item["epoch"] == epoch]
    key = wrap_format.unwrap_key(
        reader.identity.kem, scope="cred", scope_id=studio.org, epoch=epoch, recipient=reader.id, wrap=wrap["wrap"]
    )
    plain = credential_format.open_credential(key, answer["record"], author.identity.sig_public())
    return dict(json.loads(plain))


def test_a_second_admin_reads_the_mailbox_and_logs_the_subscription_in_again(desk: Any) -> None:
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    _first_key(studio)
    second = studio.promote(studio.scene.writer)  # an admin added later: the key reaches it by catch-up
    record_id = _created(studio)
    assert studio.rows(
        "SELECT owner_id::text, owner_kind, is_primary FROM hub.credential WHERE id = %s", record_id
    ) == [(studio.org, "org", False)]
    # the admin hands the organization's key to the second admin (catch-up): stored while the switch is on
    response = admin.browser.post("/v1/wraps", json={"wraps": [studio.wrap(admin, 1, second)]})
    assert response.status_code == 200, response.text
    # the second admin reads the record and opens its own mailbox exactly as the first one does
    for reader in (admin, second):
        answer = reader.browser.get(f"/v1/subscriptions/{record_id}").json()
        assert (answer["owner_id"], answer["primary"]) == (studio.org, False)
        assert _opened(studio, reader, answer, admin)["mailbox"] == MAILBOX
        seen(studio.hub)
        listed = reader.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
        assert [row["id"] for row in listed["subscriptions"]] == [record_id]
        assert listed["rotation_due"] is False
    # the second admin changes it (a logout) like the owner
    response = _put(second, _org_record(studio, record_id, 2, second, _body(note="logged out")), 1)
    assert (response.status_code, response.json()) == (200, {"version": 2})
    assert studio.audit("credential.put")[-1][:2] == ("user", desk.uuid(second))
    # the second admin logs it in again on a device that holds the organization's key
    envelope = desk.request(second, device, "claude.login", body={"mode": "automatic", "subscription_id": record_id})
    sent = second.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    client = desk.client(device)
    renewed = _org_record(studio, record_id, 3, device, _body(token="renewed-token"))
    body = {"owner_id": studio.org, "record": renewed, "expected_version": 2, "request_id": envelope["header"]["id"]}
    response = client.put(f"/v1/device/subscriptions/{record_id}", json=body)
    assert (response.status_code, response.json()) == (200, {"version": 3})
    assert (
        _opened(studio, second, second.browser.get(f"/v1/subscriptions/{record_id}").json(), device)["token"]
        == "renewed-token"
    )
    # and removes it like the owner
    assert second.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE id = %s", record_id) == [(0,)]


def test_the_catch_up_offers_a_new_admin_every_epoch_of_the_organizations_key(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = _studio(desk)
    scene = studio.scene
    admin = scene.admin

    def offered(caller: Actor) -> list[tuple[int, str]]:
        answer = caller.browser.get(f"/v1/orgs/{studio.org}/catch-up")
        assert answer.status_code == 200, answer.text
        missing = answer.json()["missing"]
        return [(s["epoch"], s["recipient_id"]) for s in missing if (s["scope"], s["scope_id"]) == ("cred", studio.org)]

    assert offered(admin) == []  # no key yet
    _first_key(studio)
    assert _key_epoch(studio, 2, [scene.device, scene.other_device, admin]).status_code == 200
    assert offered(admin) == []  # every reader has both epochs
    second = studio.promote(scene.writer)
    # the new admin holds nothing it could pass on, and a member that is no admin is never asked
    assert offered(second) == []
    assert offered(scene.reader) == []
    # an assigned device without the key is never offered and takes no place of the bound (KM-35)
    without = "DELETE FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s"
    studio.execute(without, studio.org, scene.device.id)
    assert offered(admin) == [(1, second.id), (2, second.id)]
    # the bound of one answer keeps the newest epoch, the one new records are sealed under
    monkeypatch.setattr(catchup, "ORG_CRED_MAX", 1)
    assert offered(admin) == [(2, second.id)]
    monkeypatch.undo()
    # an epoch whose wrap for the caller comes from somebody who reads the key no more opens in no client: not offered
    made_by = "UPDATE hub.key_wrap SET wrapped_by = %s WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s"
    studio.execute(f"{made_by} AND epoch = 1", scene.reader.id, studio.org, admin.id)
    assert offered(admin) == [(2, second.id)]
    studio.execute(made_by, admin.id, studio.org, admin.id)
    # what is offered is stored, and then nothing is missing for anybody
    wraps = [studio.wrap(admin, epoch, second) for epoch in (1, 2)]
    assert admin.browser.post("/v1/wraps", json={"wraps": wraps}).json() == {"stored": 2, "ignored": 0}
    assert offered(admin) == []
    assert offered(second) == []


def test_a_member_that_is_no_admin_gets_nothing(desk: Any) -> None:
    studio = _studio(desk)
    admin, reader, stranger, device = (
        studio.scene.admin,
        studio.scene.reader,
        studio.scene.stranger,
        studio.scene.device,
    )
    _first_key(studio)
    record_id = _created(studio)
    for person in (reader, stranger):
        assert person.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404
        assert person.browser.get(f"/v1/subscriptions/{record_id}/limits").status_code == 404
        assert person.browser.get(f"/v1/orgs/{studio.org}/subscriptions").status_code == 404
        assert person.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers").status_code == 404
        assert _put(person, _org_record(studio, record_id, 2, person), 1).status_code == 400
        assert person.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 404
    # a member cannot create one for the organization, and nobody wraps the organization's key for it
    assert _put(reader, _org_record(studio, uuid7(), 1, reader), 0, org=studio.org).status_code == 403
    refused = admin.browser.post("/v1/wraps", json={"wraps": [studio.wrap(admin, 1, reader)]})
    assert (refused.status_code, refused.json()) == (400, {"error": "wrap_unauthorized"})
    # its login request for the organization is refused
    envelope = desk.request(reader, device, "claude.login", body={"mode": "automatic", "subscription_id": record_id})
    sent = reader.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 403
    assert studio.rows("SELECT version FROM hub.credential WHERE id = %s", record_id) == [(1,)]


def test_an_admin_who_is_no_admin_any_more_loses_the_access(desk: Any) -> None:
    studio = _studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    record_id = _created(studio)
    assert second.browser.get(f"/v1/subscriptions/{record_id}").status_code == 200
    # the hub's projection of the membership log after a demotion
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, second.id
    )
    assert second.browser.get(f"/v1/subscriptions/{record_id}").status_code == 404
    assert _put(second, _org_record(studio, record_id, 2, second), 1).status_code == 400
    assert second.browser.get(f"/v1/orgs/{studio.org}/subscriptions").status_code == 404


def test_the_owner_moves_a_subscription_to_the_organization_and_back(desk: Any) -> None:
    studio = _studio(desk)
    admin = studio.scene.admin
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    record_id = uuid7()
    own = desk.record(admin, KIND, record_id=record_id, body=_body())
    assert _put(admin, own, 0).json() == {"version": 1}
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, '[]'::jsonb, false, %s, %s)",
        record_id,
        admin.id,
        now,
        studio.scene.device.id,
    )
    job = uuid7()
    start = {"id": job, "direction": "to_org", "filter": "domain=example.com", "subscriptions": [record_id]}
    started = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=start)
    assert started.status_code == 200, started.text
    assert [(item["state"], item["provider"]) for item in started.json()["items"]] == [("pending", "claude")]
    assert admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=start).status_code == 200
    moved = _org_record(studio, record_id, 2, admin)
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record_id}"
    response = admin.browser.put(url, json={"record": moved, "expected_version": 1})
    assert (response.status_code, response.json()) == (200, {"state": "done", "version": 2})
    assert admin.browser.put(url, json={"record": moved, "expected_version": 1}).json() == {
        "state": "done",
        "version": 2,
    }
    assert studio.rows("SELECT owner_id::text, owner_kind, version FROM hub.credential WHERE id = %s", record_id) == [
        (studio.org, "org", 2)
    ]
    assert studio.rows("SELECT owner_id::text FROM hub.subscription_quota WHERE credential_id = %s", record_id) == [
        (studio.org,)
    ]
    # every admin sees the job; the mailbox came along without a new login
    view = second.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{job}").json()
    assert (view["transfer"]["state"], view["transfer"]["done"]) == ("finished", 1)
    assert [item["provider"] for item in view["items"]] == ["claude"]
    assert [job] == [
        item["id"] for item in second.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers").json()["transfers"]
    ]
    assert (
        _opened(studio, admin, admin.browser.get(f"/v1/subscriptions/{record_id}").json(), admin)["mailbox"] == MAILBOX
    )
    assert studio.audit("subscription.transfer_item")[-1][5]["to_owner"] == studio.org
    # the rollback: the former owner moves it back under its own key
    back = uuid7()
    body = {"id": back, "direction": "to_user", "filter": f"back={job}", "subscriptions": [record_id]}
    assert admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body).status_code == 200
    returned = desk.record(admin, KIND, record_id=record_id, version=3, body=_body())
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{back}/items/{record_id}"
    assert admin.browser.put(url, json={"record": returned, "expected_version": 2}).json() == {
        "state": "done",
        "version": 3,
        "own_sessions": False,  # the item names no use, so the record is a further one
    }
    assert studio.rows("SELECT owner_id::text, owner_kind FROM hub.credential WHERE id = %s", record_id) == [
        (admin.id, "user")
    ]
    # nobody moves a subscription that is not the caller's
    other = uuid7()
    refused = {"id": uuid7(), "direction": "to_org", "filter": "", "subscriptions": [other]}
    assert second.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=refused).status_code == 400


def test_the_organizations_sessions_keep_using_its_subscription(desk: Any) -> None:
    """A subscription released for the organization's sessions stays released once the organization owns it: its
    devices that hold the organization's key are told about it (`shared_for`), a device that does not is not."""
    studio = _studio(desk)
    _first_key(studio)
    record_id = _created(studio)
    studio.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " VALUES (%s, %s, false, %s::jsonb, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs",
        record_id,
        studio.org,
        json.dumps([studio.org]),
        studio.hub.clock(),
    )
    with studio.hub.pool.connection() as connection:
        told = store.shared_for(connection, UUID(studio.scene.device.id), [studio.org], None)
        stranger = store.shared_for(connection, UUID(desk.stranger_device().id), [studio.org], None)
    assert told == [{"subscription_id": record_id, "owner_id": studio.org, "orgs": [studio.org]}]
    assert stranger == []


def _online(studio: Studio, device: Actor) -> None:
    """The device's live channel with a fresh heartbeat (the hub's own fact of its presence)."""
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " VALUES (%s, 'test', %s, %s) ON CONFLICT (device_id)"
        " DO UPDATE SET last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL",
        device.id,
        now,
        now,
    )


def test_the_organizations_device_measures_and_renews_its_subscription(desk: Any) -> None:
    """The election of the measuring device takes an organization as an owner (`polling.poll_owners`): its online
    device that holds the organization's key measures its subscriptions, and renews one without a request
    (`renewal.may_renew`); a device that is not elected and did not write the stored version does not."""
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _created(studio)
    _online(studio, scene.device)
    now = studio.hub.clock()
    with studio.hub.pool.connection() as connection:
        assert UUID(studio.org) in polling.poll_owners(connection, scene.device.id, now, 30)
        assert UUID(studio.org) not in polling.poll_owners(connection, scene.other_device.id, now, 30)
        assert polling.poll_owners(connection, desk.stranger_device().id, now, 30) == []
    refused = _org_record(studio, record_id, 2, scene.other_device, _body(token="other"))
    body = {"owner_id": studio.org, "record": refused, "expected_version": 1}
    other = desk.client(scene.other_device).put(f"/v1/device/subscriptions/{record_id}", json=body)
    assert other.status_code == 403
    renewed = _org_record(studio, record_id, 2, scene.device, _body(token="renewed"))
    body = {"owner_id": studio.org, "record": renewed, "expected_version": 1}
    response = desk.client(scene.device).put(f"/v1/device/subscriptions/{record_id}", json=body)
    assert (response.status_code, response.json()) == (200, {"version": 2})


FORMER = polling._POLL.format(eligible=polling._ELIGIBLE_OWNERS.format(owner="%(owner)s::uuid IS NULL"))
"""The election over every owner of every device (`test_poll_candidates`), against which the candidates are checked."""


def _eligible(studio: Studio, central: list[str] | None = None) -> set[str]:
    """The devices the election takes for the organization (online or not)."""
    params = {**polling._params(studio.hub.clock(), 30, studio.org, central or []), "device": None}
    query = polling._ELIGIBLE_OWNERS.format(owner=polling.ONE_OWNER)
    with studio.hub.pool.connection() as connection:
        return {str(row[1]) for row in connection.execute(query, params).fetchall()}


def test_the_election_of_an_organization_takes_the_devices_that_hold_its_key(desk: Any) -> None:
    """The measuring election of an organization owner takes exactly the devices that hold its key now
    (`eligibility.ORG_KEY_HOLDER`): its assigned devices with a wrap of the current epoch - the devices `holds` answers
    for, never a platform device outside its workgroups - and its candidates equal the former election over every
    owner; after a rotation without a wrap for a device, that device is no candidate any more."""
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _created(studio)
    stranger = desk.stranger_device()
    platform, _ = desk.fleet.platform_device()
    studio.execute(  # a member platform device of the organization outside its workgroups
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 0)",
        studio.org,
        platform.id,
    )
    for device in (scene.device, scene.other_device, stranger, platform):
        _online(studio, device)
    with studio.hub.pool.connection() as connection:
        holders = {
            device.id
            for device in (scene.device, scene.other_device, stranger, platform)
            if eligibility.holds(connection, device.id, studio.org, root_public())
        }
    assert _eligible(studio) == holders == {scene.device.id, scene.other_device.id}
    now = studio.hub.clock()
    with studio.hub.pool.connection() as connection:
        for device in (scene.device, scene.other_device, stranger, platform):
            params = {**polling._params(now, 30, None, []), "device": device.id}
            former = [UUID(str(row[0])) for row in connection.execute(FORMER, params).fetchall()]
            assert polling.poll_owners(connection, device.id, now, 30) == former, device
        # a central executor outside the organization's workgroups measures nothing of it, and does not take the duty
        # from the organization's own devices
        central = [platform.id]
        assert polling.poll_owners(connection, platform.id, now, 30, central=central) == []
        lowest = min(scene.device.id, scene.other_device.id)
        assert UUID(studio.org) in polling.poll_owners(connection, lowest, now, 30, central=central)
    # a device without a wrap of the current epoch (one the hub never stored for it) is no candidate after a rotation
    records = [_org_record_at(studio, record_id, 2, 2)]
    response = _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin], records)
    assert response.status_code == 200, response.text
    studio.execute(
        "DELETE FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND epoch = 2 AND recipient_id = %s",
        studio.org,
        scene.other_device.id,
    )
    assert _eligible(studio) == {scene.device.id}


def _org_record_at(studio: Studio, record_id: str, version: int, epoch: int) -> Json:
    admin = studio.scene.admin
    return studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=record_id,
        version=version,
        epoch=epoch,
        author=admin,
        key=studio.org_key(epoch),
        body=_body(),
    )


@switched_off
def test_switched_off_the_elected_device_still_writes_its_renewal(desk: Any) -> None:
    """With the switch off after an organization's subscription exists, its elected device still renews it at the
    provider (the election takes the stored record), so the hub writes the renewal of the stored record whatever the
    switch - a refused write would leave a dead login -, while a new record of the organization stays refused."""
    studio = _studio(desk)
    device = studio.scene.device
    studio.created_company()  # the organization's key of epoch 1 with its device wraps
    record_id = uuid7()
    record = _org_record_at(studio, record_id, 1, 1)
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, %s, %s, %s, now(), 'org', now(), false)",
        record_id,
        studio.org,
        KIND,
        canonical(record["header"]).decode("ascii"),
        b64u_decode(record["ct"]),
        b64u_decode(record["sig"]),
    )
    seen(studio.hub)
    _online(studio, device)
    key = studio.org_key(1)
    renewed = studio.desk.record(
        studio.org_actor, KIND, record_id=record_id, version=2, epoch=1, author=device, key=key, body=_body()
    )
    body = {"owner_id": studio.org, "record": renewed, "expected_version": 1}
    response = desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=body)
    assert (response.status_code, response.json()) == (200, {"version": 2})
    # an admin's login request the hub took while the switch was on: answering it with a new record of the
    # organization is what only the switch refuses (the device and the request would admit it)
    fresh_id = uuid7()
    envelope = desk.request(
        studio.scene.admin, device, "claude.login", body={"mode": "automatic", "subscription_id": fresh_id}
    )
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at,"
        " org_id) VALUES (%s, %s, %s, 'claude.login', 'pending', %s, %s, %s, %s)",
        envelope["header"]["id"],
        studio.scene.admin.id,
        device.id,
        canonical(envelope).decode("ascii"),
        now,
        now + timedelta(minutes=10),
        studio.org,
    )
    answer = _new_login(studio, fresh_id, envelope)
    refused = desk.client(device).put(f"/v1/device/subscriptions/{fresh_id}", json=answer)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})


def _new_login(studio: Studio, record_id: str, envelope: Json) -> Json:
    """The device's answer to an admin's login request: a new record of the organization (version 1)."""
    device = studio.scene.device
    record = studio.desk.record(
        studio.org_actor, KIND, record_id=record_id, epoch=1, author=device, key=studio.org_key(1), body=_body()
    )
    return {"owner_id": studio.org, "record": record, "expected_version": 0, "request_id": envelope["header"]["id"]}


def test_a_device_answers_an_admins_login_with_a_new_record_of_the_organization(desk: Any) -> None:
    """Switched on, the answer the switch refuses (`test_switched_off_the_elected_device_still_writes_its_renewal`)
    is written: a new record of the organization for an admin's login request."""
    studio = _studio(desk)
    device = studio.scene.device
    _first_key(studio)
    fresh_id = uuid7()
    envelope = desk.request(
        studio.scene.admin, device, "claude.login", body={"mode": "automatic", "subscription_id": fresh_id}
    )
    sent = studio.scene.admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    answer = _new_login(studio, fresh_id, envelope)
    written = desk.client(device).put(f"/v1/device/subscriptions/{fresh_id}", json=answer)
    assert (written.status_code, written.json()) == (200, {"version": 1})
    assert studio.rows("SELECT owner_kind FROM hub.credential WHERE id = %s", fresh_id) == [("org",)]


def test_a_follow_up_keeps_the_organization_of_its_root(desk: Any) -> None:
    """A follow-up of an admin's login request for an organization's subscription names the root's organization:
    without one it is `params_invalid` at `/envelope/header/follows`, with the root's organization it is admitted."""
    studio = _studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    _first_key(studio)
    record_id = _created(studio)
    body = {"mode": "automatic", "subscription_id": record_id}
    root = desk.request(admin, device, "claude.login", body=body)
    sent = admin.browser.post("/v1/device-requests", json={"envelope": root, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    follows = root["header"]["id"]
    alone = desk.request(admin, device, "claude.login", follows=follows, body=body)
    refused = admin.browser.post("/v1/device-requests", json={"envelope": alone})
    pointers = {"pointers": ["/envelope/header/follows"]}
    assert (refused.json()["error"], refused.json()["detail"]) == ("params_invalid", pointers)
    named = desk.request(admin, device, "claude.login", follows=follows, body=body)
    admitted = admin.browser.post("/v1/device-requests", json={"envelope": named, "org_id": studio.org})
    assert admitted.status_code == 200, admitted.text


def test_a_device_the_log_excludes_but_that_holds_a_wrap_is_still_a_candidate(desk: Any) -> None:
    """The declared deviation of ADR-1892 section 6: the election reads `eligibility.ORG_KEY_HOLDER` from the hub's
    tables, `holds` the verified log. A device the log does not name a reader (here one the tables alone assign,
    standing for a re-certified device or one of an organization that lost platform access) that still holds a wrap of
    the current epoch stays a candidate of the election while `holds` refuses it, until the organization's key
    rotates (`rotation_due`)."""
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    _created(studio)
    outsider, _ = desk.fleet.platform_device()
    studio.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 0)",
        studio.org,
        outsider.id,
    )
    studio.execute(
        "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", scene.wg, outsider.id
    )
    studio.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, %s, %s, %s, now())",
        studio.org,
        outsider.id,
        b"\x00" * 80,
        scene.admin.id,
        b"\x00" * 64,
    )
    assert outsider.id in _eligible(studio)
    with studio.hub.pool.connection() as connection:
        assert not eligibility.holds(connection, outsider.id, studio.org, root_public())


def test_an_admins_request_stays_with_a_device_of_the_organizations_key(desk: Any) -> None:
    """A login request of an admin for an organization's subscription is admitted, listed, delivered and kept by one
    rule - the device holds the organization's key while the sender is an active admin -, not by the admin's own
    `CK`: an admin without own access to the device's workgroup is served like any other admin."""
    studio = _studio(desk)
    scene, device = studio.scene, studio.scene.device
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    record_id = _created(studio)
    envelope = desk.request(second, device, "claude.login", body={"mode": "automatic", "subscription_id": record_id})
    sent = second.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    request_id = envelope["header"]["id"]
    # the admin's own access to the workgroups ends: the device is no longer eligible for the admin's `CK`
    studio.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s AND revoked_seq IS NULL", second.id)
    with studio.hub.pool.connection() as connection, connection.transaction():
        root = root_public()
        listed = requests_store.active_for_device(connection, UUID(device.id), studio.hub.clock(), root)
        assert {"request_id": request_id} in listed
        assert requests_store.fail_ineligible(connection, studio.hub.clock(), root) == 0
    assert desk.client(device).get(f"/v1/device/requests/{request_id}").status_code == 200
    # a demoted sender's request is no longer served
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, second.id
    )
    with studio.hub.pool.connection() as connection, connection.transaction():
        root = root_public()
        assert requests_store.active_for_device(connection, UUID(device.id), studio.hub.clock(), root) == []


LOGIN_FEATURES = ["github.ways", "subscriptions", "subscriptions.addresses", "subscriptions.parallel"]


def _login_devices(caller: Actor, org: str, purpose: str = "subscription_login") -> Json:
    answer = caller.browser.get("/v1/me/devices", params={"purpose": purpose, "org": org})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _without_own_access(studio: Studio, user: Actor) -> None:
    """The user's own access to the organization's workgroups ends (it reads them by inheritance only, ADR-058)."""
    studio.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s AND revoked_seq IS NULL", user.id)
    with studio.hub.pool.connection() as connection:
        own = {item.org_id for item in eligibility.eligible_devices(connection, user.id)}
    assert UUID(studio.org) not in own


def test_an_admitted_admin_and_an_admin_without_own_access_get_the_devices_of_the_key(desk: Any) -> None:
    """ADR-1892: for a login of the organization's subscription (`GET /v1/me/devices?purpose=subscription_login&org=`)
    every active admin gets the devices that hold the organization's key - an admin the organization admitted without
    its consent (no own `CK` in it, ADR-060) and the scene's admin without own access to the workgroups -, and
    the login request to the preferred device is admitted. Their own `CK` eligibility stays as it was (the plain list
    names no device of the organization for the admitted admin), a former admin and another purpose get nothing, and a
    device that holds no wrap of the current epoch is no row."""
    studio = _studio(desk)
    scene, device = studio.scene, studio.scene.device
    admitted = studio.promote(scene.writer)
    _first_key(studio, admitted)
    record_id = _created(studio)
    studio.execute(  # admitted, never accepted (ADR-060): the projection of an `admit` entry
        "UPDATE hub.org_member SET consented = false WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    studio.execute("UPDATE hub.device SET features = %s WHERE id = %s", LOGIN_FEATURES, device.id)
    _online(studio, device)
    _without_own_access(studio, scene.admin)
    with studio.hub.pool.connection() as connection:
        assert UUID(studio.org) not in {item.org_id for item in eligibility.eligible_devices(connection, admitted.id)}
    for admin in (admitted, scene.admin):
        found = _login_devices(admin, studio.org)
        assert found["preferred"] == device.id
        assert {row["device_id"] for row in found["devices"]} == {device.id, scene.other_device.id}
        assert {row["org_id"] for row in found["devices"]} == {studio.org}
        [row] = [row for row in found["devices"] if row["device_id"] == device.id]
        assert (row["online"], row["can"], row["wg_ids"]) == (True, purposes.can(LOGIN_FEATURES), [scene.wg])
        envelope = desk.request(admin, device, "claude.login", body={"mode": "automatic", "subscription_id": record_id})
        sent = admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
        assert sent.status_code == 200, sent.text
    # no widening of the admitted admin's own `CK`, and the company account's purposes keep it
    plain = admitted.browser.get("/v1/me/devices").json()["devices"]
    assert [row for row in plain if row["org_id"] == studio.org] == []
    assert _login_devices(admitted, studio.org, "request") == {"devices": [], "preferred": None}
    # a device without a wrap of the current epoch is no row (`ORG_KEY_HOLDER`)
    studio.execute(
        "DELETE FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s",
        studio.org,
        scene.other_device.id,
    )
    assert [row["device_id"] for row in _login_devices(admitted, studio.org)["devices"]] == [device.id]
    # a former admin gets nothing for the organization
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    assert _login_devices(admitted, studio.org) == {"devices": [], "preferred": None}


def _quota(studio: Studio, device: Actor, record_id: str, need: Json | None, seq: int) -> None:
    """The measuring device's reading of the organization's subscription (`quota` with `subscription_id`), with the
    subscription's `need` (None: it can be measured)."""
    studio.hub.clock.advance(1)
    body: Json = {
        "owner_id": studio.org,
        "subscription_id": record_id,
        "windows": [{"window": "seven_day", "used_percent": 10.0, "resets_at": None, "severity": None}],
        "fetched_at": format_time(studio.hub.clock()),
    }
    if need is not None:
        body["need"] = need
    pushed = studio.desk.client(device).post(
        "/v1/device/outbox", json={"items": [{"origin_seq": seq, "item_kind": "quota", "body": body}]}
    )
    assert pushed.status_code == 200, pushed.text
    assert pushed.json()["results"][0]["status"] == "ok", pushed.text


def _waiting(studio: Studio, admin: Actor) -> tuple[list[str], int, int]:
    """What waits for an admin: the organization's list (`owner_requests`), the tile's count of the admin and the
    count of the subscription health check of the organization (`scope_waiting`)."""
    seen(studio.hub)
    listed = admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    counted = admin.browser.get("/v1/me/attention/summary").json()
    tile = counted["subscription_requests"]
    # the part of the organizations by itself: this admin has no subscription of their own that waits
    assert counted["org_subscription_requests"] == tile
    with studio.hub.pool.connection() as connection:
        platform = platform_state(connection, root_public())
        health = len(health_subscriptions.scope_waiting(connection, UUID(studio.org), studio.hub.clock(), platform))
    assert listed["owner_requests"]["count"] == len(listed["owner_requests"]["subscriptions"])
    return listed["owner_requests"]["subscriptions"], tile, health


def test_the_health_check_counts_the_organizations_own_waiting_subscription(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The health check of the organization's subscriptions (`agent_hub.health.subscriptions`, owner decision of
    2026-12-23) counts the organization's own record that waits for a check for humans - the case its admins see in
    `owner_requests` - also when no use releases it to the organization's sessions. Of the organization's own records
    one that does not verify (its stored signature forged) and one whose need names no blocker do not count; the answer
    names no record, organization or device; and the job's next run after the need is cleared is `ok` again."""
    studio = _studio(desk)
    _first_key(studio)
    record_id, forged, handled = _created(studio), _created(studio), _created(studio)
    studio.execute("UPDATE hub.credential SET sig = %s WHERE id = %s", bytes(64), forged)
    since = studio.hub.clock()
    for record, cause, blocker in (
        (record_id, "token_expired", "human_check"),
        (forged, "token_expired", "human_check"),
        (handled, "token_expiring", None),
    ):
        studio.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            record,
            studio.org,
            cause,
            blocker,
            since,
            since,
            studio.scene.device.id,
        )
    seen(studio.hub)
    listed = studio.scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert listed["owner_requests"]["subscriptions"] == [record_id]
    with studio.hub.pool.connection() as connection:
        platform = platform_state(connection, root_public())
        found = health_subscriptions.scope_waiting(connection, UUID(studio.org), studio.hub.clock(), platform)
    assert [(item.cause, item.blocker) for item in found] == [("token_expired", "human_check")]
    assert found[0].since is not None
    assert format_time(found[0].since) == format_time(since)

    states = health_subscriptions.StateStore()
    monkeypatch.setattr(health_subscriptions, "STATES", states)
    config = SimpleNamespace(
        health_subscription_org=studio.org, platform_root_key=root_public(), features=studio.hub.config.features
    )
    context = SimpleNamespace(config=config, pool=studio.hub.pool, clock=studio.hub.clock)
    assert health_jobs.refresh_subscription_state(context) is True
    body = states.served(studio.org, studio.hub.clock()).state.body()
    assert (body["status"], body["waiting"], body["oldest_since"]) == ("waiting", 1, format_time(since))
    text = json.dumps(body)
    for leak in (record_id, forged, handled, studio.org, studio.scene.device.id, studio.scene.admin.id):
        assert leak not in text
    studio.execute("DELETE FROM hub.subscription_need WHERE credential_id = %s", record_id)
    assert health_jobs.refresh_subscription_state(context) is True
    assert states.served(studio.org, studio.hub.clock()).state.body()["status"] == "ok"


def _admitted_scene(studio: Studio) -> tuple[Actor, str, str]:
    """An admin the organization admitted without its consent and without own access to its workgroups, the
    organization's subscription with its own mailbox and one without, both released to its sessions, its online login
    device, and a key whose rotation is due (a former holder still holds the current epoch)."""
    scene, device = studio.scene, studio.scene.device
    admitted = studio.promote(scene.writer)
    _first_key(studio, admitted)
    record_id = _created(studio)
    without = uuid7()  # a second subscription, without its own mailbox (blocker `mailbox_missing`)
    bare = {key: value for key, value in _body().items() if key != "mailbox"}
    response = _put(scene.admin, _org_record(studio, without, 1, scene.admin, bare), 0, org=studio.org)
    assert response.status_code == 200, response.text
    studio.execute(  # released to the organization's sessions (the health check counts the organization's own anyway)
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " SELECT id, owner_id, false, %s::jsonb, now() FROM hub.credential WHERE id = ANY(%s::uuid[])"
        " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs",
        json.dumps([studio.org]),
        [record_id, without],
    )
    studio.execute(
        "UPDATE hub.org_member SET consented = false WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    _without_own_access(studio, admitted)
    studio.execute(
        "UPDATE hub.device SET features = %s, owner_org = %s WHERE id = %s", LOGIN_FEATURES, studio.org, device.id
    )
    _online(studio, device)
    # a former holder of the current epoch makes the rotation due: it blocks nothing below
    studio.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " SELECT scope, scope_id, epoch, %s, wrap, wrapped_by, sig, created_at FROM hub.key_wrap"
        " WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s",
        scene.reader.id,
        studio.org,
        scene.admin.id,
    )
    assert admitted.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["rotation_due"] is True
    return admitted, record_id, without


def test_a_reported_need_is_counted_at_once(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored need of the organization's subscription and its end each wake the job that counts them right after the
    commit of the report, and the new number wakes the collection of the operations page (ADR-4753, KONZEPT E-105)."""
    studio = _studio(desk)
    _admitted, record_id, _without = _admitted_scene(studio)
    states = health_subscriptions.StateStore()
    monkeypatch.setattr(health_subscriptions, "STATES", states)
    woken: list[str] = []
    monkeypatch.setattr(health_signals, "wake", woken.append)
    monkeypatch.setattr(health_jobs, "wake", woken.append)
    config = SimpleNamespace(
        health_subscription_org=studio.org, platform_root_key=root_public(), features=studio.hub.config.features
    )
    context = SimpleNamespace(config=config, pool=studio.hub.pool, clock=studio.hub.clock)
    assert health_jobs.refresh_subscription_state(context) is True
    assert states.served(studio.org, studio.hub.clock()).state.status == "ok"
    waits = {"cause": "token_expired", "blocker": "human_check"}
    for seq, need, waiting in ((1, waits, 1), (2, None, 0)):
        woken.clear()
        _quota(studio, studio.scene.device, record_id, need, seq)
        assert health_subscriptions.JOB in woken
        assert COLLECT_JOB not in woken
        assert health_jobs.refresh_subscription_state(context) is True
        assert len(states.served(studio.org, studio.hub.clock()).state.waiting) == waiting
        assert woken[-1] == COLLECT_JOB


def test_a_login_that_ends_soon_is_shown_to_the_admins_and_never_counted_by_the_health_check(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`login_ending` (ADR-092 section 2): the organization's list and the tile name it, the login still works, so the
    health check of the subscriptions stays `ok`."""
    studio = _studio(desk)
    admitted, record_id, _without = _admitted_scene(studio)
    states = health_subscriptions.StateStore()
    monkeypatch.setattr(health_subscriptions, "STATES", states)
    config = SimpleNamespace(
        health_subscription_org=studio.org, platform_root_key=root_public(), features=studio.hub.config.features
    )
    context = SimpleNamespace(config=config, pool=studio.hub.pool, clock=studio.hub.clock)
    _quota(studio, studio.scene.device, record_id, {"cause": "login_ending", "blocker": "manual"}, 1)
    assert _waiting(studio, admitted) == ([record_id], 1, 0)
    assert health_jobs.refresh_subscription_state(context) is True
    body = states.served(studio.org, studio.hub.clock()).state.body()
    assert (body["status"], body["waiting"], body["causes"]) == ("ok", 0, [])


def test_an_admitted_admin_takes_an_organizations_subscription_from_waiting_to_measured(desk: Any) -> None:
    """ADR-1892 end to end, for an admin the organization admitted without its consent and without own access to its
    workgroups: the subscription that waits for a check for humans is listed to the admin (`owner_requests`, the
    tile, the health check), the admin finds the device of the organization's key, sends the login, its click into
    the check and its screen take-over to that device (each naming the organization), the device writes the new login
    back under the organization's key while answering it, the measuring device's next reading clears the need, and
    every count goes down; the admin sets the own mailbox of another subscription like the owner. A key that waits
    for its rotation blocks none of it."""
    studio = _studio(desk)
    scene, device = studio.scene, studio.scene.device
    admitted, record_id, without = _admitted_scene(studio)

    # 1. the measuring device reports a check for humans: it waits for the admin (the list, the tile, the health check)
    _quota(studio, device, record_id, {"cause": "token_expired", "blocker": "human_check"}, 1)
    _quota(studio, device, without, {"cause": "token_expired", "blocker": "mailbox_missing"}, 2)
    asking, tile, health = _waiting(studio, admitted)
    assert sorted(asking) == sorted([record_id, without])
    assert (tile, health) == (2, 2)
    seen(studio.hub)
    rows = {
        row["id"]: row for row in admitted.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["subscriptions"]
    }
    assert rows[record_id]["need"]["blocker"] == "human_check"

    # 2. the device of the organization's key for the login with the own mailbox, and the login naming the organization
    found = _login_devices(admitted, studio.org, "subscription_parallel")
    assert found["preferred"] == device.id
    body = {"mode": "automatic", "subscription_id": record_id, "extended": True, "owner": studio.org}
    root = desk.request(admitted, device, "claude.login", body=body)
    sent = admitted.browser.post(
        "/v1/device-requests", json={"envelope": root, "org_id": studio.org, "slot": record_id}
    )
    assert sent.status_code == 200, sent.text
    request_id = root["header"]["id"]
    view = admitted.browser.get(f"/v1/device-requests/{request_id}").json()
    assert (view["org_id"], view["device_id"]) == (studio.org, device.id)

    # 3. the device takes it; the admin's click into the check and the screen take-over reach the same device
    assert desk.client(device).get(f"/v1/device/requests/{request_id}").status_code == 200
    click = desk.request(
        admitted, device, "claude.login", follows=request_id, body={"click": {"x": 0.5, "y": 0.5}, "owner": studio.org}
    )
    clicked = admitted.browser.post("/v1/device-requests", json={"envelope": click, "org_id": studio.org})
    assert clicked.status_code == 200, clicked.text
    screen = desk.request(admitted, device, "vnc.open", body={"kind": "login", "id": request_id, "owner": studio.org})
    opened = admitted.browser.post(
        "/v1/device-requests", json={"envelope": screen, "org_id": studio.org, "slot": request_id}
    )
    assert opened.status_code == 200, opened.text
    with studio.hub.pool.connection() as connection, connection.transaction():
        row = vnc_routes.device_row(
            connection, UUID(device.id), UUID(screen["header"]["id"]), studio.hub.clock(), root_public()
        )
        assert row.user_id == UUID(admitted.id)
    # 4. the relay instead: the admin's code goes to the same device
    code = desk.request(admitted, device, "claude.login", follows=request_id, body={"code": "abc", "owner": studio.org})
    assert (
        admitted.browser.post("/v1/device-requests", json={"envelope": code, "org_id": studio.org}).status_code == 200
    )

    def named() -> list[Any]:
        # the record the login wrote, as the view of the request and of its follow-up with the code name it
        views = [
            admitted.browser.get(f"/v1/device-requests/{found}").json() for found in (request_id, code["header"]["id"])
        ]
        return [view["subscription_id"] for view in views]

    assert named() == [None, None]

    # 5. the device writes the new login back under the organization's key while answering the admin's request
    logged = _org_record(studio, record_id, 2, device, _body(token="fresh-token"))
    answer = {"owner_id": studio.org, "record": logged, "expected_version": 1, "request_id": request_id}
    written = desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=answer)
    assert (written.status_code, written.json()) == (200, {"version": 2})
    assert named() == [record_id, record_id]
    assert _opened(studio, admitted, admitted.browser.get(f"/v1/subscriptions/{record_id}").json(), device)[
        "token"
    ] == ("fresh-token")
    # the measuring device reads it again: the need clears and every count goes down by one
    _quota(studio, device, record_id, None, 3)
    asking, tile, health = _waiting(studio, admitted)
    assert (asking, tile, health) == ([without], 1, 1)

    # 6. the admin sets the own mailbox of the other subscription like the owner
    boxed = _org_record(studio, without, 2, admitted, _body())
    assert _put(admitted, boxed, 1).json() == {"version": 2}
    assert (
        _opened(studio, scene.admin, scene.admin.browser.get(f"/v1/subscriptions/{without}").json(), admitted)[
            "mailbox"
        ]
        == MAILBOX
    )


@switched_off
def test_switched_off_an_admin_keeps_the_devices_of_its_own_ck(desk: Any) -> None:
    """With the switch `org_subscriptions` off no request names an organization's subscription: the scene's admin
    (no own access to the workgroup) gets no device of the organization for a login."""
    studio = _studio(desk)
    studio.created_company()  # the organization's key of epoch 1 with its device wraps
    studio.execute("UPDATE hub.device SET features = %s WHERE id = %s", LOGIN_FEATURES, studio.scene.device.id)
    _online(studio, studio.scene.device)
    _without_own_access(studio, studio.scene.admin)
    assert _login_devices(studio.scene.admin, studio.org) == {"devices": [], "preferred": None}


def test_a_transfer_item_the_client_cannot_move_ends_failed(desk: Any) -> None:
    studio = _studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = uuid7()
    assert _put(admin, desk.record(admin, KIND, record_id=record_id, body=_body()), 0).status_code == 200
    job = uuid7()
    start = {"id": job, "direction": "to_org", "filter": "domain=example.com", "subscriptions": [record_id]}
    assert admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=start).status_code == 200
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record_id}"
    assert admin.browser.put(url, json={"failed": "decrypt_failed"}).json() == {"state": "failed"}
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{job}").json()
    assert (view["transfer"]["failed"], view["items"][0]["reason"]) == (1, "decrypt_failed")
    assert studio.rows("SELECT owner_kind FROM hub.credential WHERE id = %s", record_id) == [("user",)]


def test_the_rotation_takes_every_reader_and_every_record(desk: Any) -> None:
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _created(studio)
    missing = _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin])
    assert missing.status_code == 409
    sealed = _org_record(studio, record_id, 2, scene.admin)  # epoch 1 still: refused as stale
    no_admin = _key_epoch(studio, 2, [scene.device, scene.other_device], [sealed])
    assert (no_admin.status_code, no_admin.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/wraps"]}},
    )
    record = studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=record_id,
        version=2,
        epoch=2,
        author=scene.admin,
        key=studio.org_key(2),
        body=_body(),
    )
    done = _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin], [record])
    assert (done.status_code, done.json()) == (200, {"epoch": 2, "records": 1})
    assert studio.rows("SELECT version, epoch FROM hub.credential WHERE id = %s", record_id) == [(2, 2)]
    (_, actor, _device, _kind, _target, detail) = studio.audit("credential.rotate")[-1]
    assert (str(actor), detail) == (scene.admin.id, {"epoch": 2, "records": 1, "owner_kind": "org"})


def _rotation_state(studio: Studio) -> tuple[Any, ...]:
    """The organization's epochs, wraps and records and its rotation audit rows: a refused rotation changes none."""
    return (
        studio.rows("SELECT epoch FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s ORDER BY 1", studio.org),
        studio.rows(
            "SELECT recipient_id::text, epoch FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s ORDER BY 1, 2",
            studio.org,
        ),
        studio.rows(
            "SELECT id::text, kind, version, epoch, header_text FROM hub.credential WHERE owner_id = %s ORDER BY 1",
            studio.org,
        ),
        studio.audit("credential.rotate"),
    )


def _resealed(studio: Studio, record_id: str, *, kind: str = KIND, version: int = 2) -> Json:
    """The organization's record `record_id` sealed under epoch 2 by the scene's admin."""
    return studio.desk.record(
        studio.org_actor,
        kind,
        record_id=record_id,
        version=version,
        epoch=2,
        author=studio.scene.admin,
        key=studio.org_key(2),
        body=_body(),
    )


@pytest.mark.parametrize(
    ("case", "status", "body"),
    [
        ("epoch_skip", 409, {"error": "version_conflict", "detail": {"expected": 2}}),
        ("wrap_of_another_scope", 400, {"error": "request_invalid", "detail": {"pointers": ["/wraps/1"]}}),
        ("wrap_of_another_scope_id", 400, {"error": "request_invalid", "detail": {"pointers": ["/wraps/1"]}}),
        ("wrap_of_another_epoch", 400, {"error": "request_invalid", "detail": {"pointers": ["/wraps/1"]}}),
        ("unknown_kind", 400, {"error": "header_invalid"}),
        ("no_header", 400, {"error": "header_invalid"}),
        ("unknown_id", 409, {"error": "version_conflict"}),
        ("other_kind", 409, {"error": "version_conflict"}),
        ("stale_version", 409, {"error": "version_conflict"}),
        ("skipped_version", 409, {"error": "version_conflict"}),
    ],
)
def test_a_refused_part_of_the_organizations_rotation_changes_nothing(
    desk: Any, case: str, status: int, body: Json
) -> None:
    """`rotate_org` refuses every malformed part before it writes: an epoch that is not the current one + 1, a wrap of
    another scope, scope ID or epoch (its pointer), a record whose header names no credential kind, and a record of an
    unknown ID, of another kind than the stored one or with a version other than the stored one + 1."""
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _created(studio)
    before = _rotation_state(studio)
    epoch = 2
    wraps = [studio.wrap(scene.admin, 2, recipient) for recipient in (scene.device, scene.other_device, scene.admin)]
    sealed = [_resealed(studio, record_id)]
    if case == "epoch_skip":
        epoch = 3
    elif case == "wrap_of_another_scope":
        wraps[1] = {**wraps[1], "scope": "wg"}
    elif case == "wrap_of_another_scope_id":
        wraps[1] = studio.wrap(scene.admin, 2, scene.other_device, scope_id=scene.admin.id)
    elif case == "wrap_of_another_epoch":
        wraps[1] = studio.wrap(scene.admin, 3, scene.other_device)
    elif case == "unknown_kind":
        sealed[0] = {**sealed[0], "header": {**sealed[0]["header"], "kind": "ssh"}}
    elif case == "no_header":
        sealed[0] = {"ct": sealed[0]["ct"], "sig": sealed[0]["sig"]}
    elif case == "unknown_id":
        sealed[0] = _resealed(studio, uuid7())
    elif case == "other_kind":
        sealed[0] = _resealed(studio, record_id, kind="mailbox")
    elif case == "stale_version":
        sealed[0] = _resealed(studio, record_id, version=1)
    else:
        sealed[0] = _resealed(studio, record_id, version=3)
    answer = scene.admin.browser.post(
        f"/v1/orgs/{studio.org}/credentials/rotate",
        json={"epoch": epoch, "wraps": wraps, "records": sealed},
        extensions=NOT_CONTRACT,
    )
    assert (answer.status_code, answer.json()) == (status, body)
    assert _rotation_state(studio) == before


def test_the_organizations_rotation_in_one_request_takes_as_many_records_as_its_contract(desk: Any) -> None:
    """`rotate_org` judges `MAX_ROTATED` records (the repeated one is a `version_conflict`); one more is `size_exceeded`
    with the reason `rotation_in_parts` (`test_org_rotation_parts.py`), and nothing changes."""
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _created(studio)
    before = _rotation_state(studio)
    wraps = [studio.wrap(scene.admin, 2, recipient) for recipient in (scene.device, scene.other_device, scene.admin)]
    sealed = _resealed(studio, record_id)
    url = f"/v1/orgs/{studio.org}/credentials/rotate"
    body = {"epoch": 2, "wraps": wraps, "records": [sealed] * orgowned.MAX_ROTATED}
    at_bound = scene.admin.browser.post(url, json=body)
    assert (at_bound.status_code, at_bound.json()) == (409, {"error": "version_conflict"})
    body["records"] = [sealed] * (orgowned.MAX_ROTATED + 1)
    beyond = scene.admin.browser.post(url, json=body, extensions=NOT_CONTRACT)
    assert (beyond.status_code, beyond.json()) == (
        400,
        {"error": "size_exceeded", "detail": {"reason": "rotation_in_parts"}},
    )
    assert _rotation_state(studio) == before


@pytest.mark.parametrize(
    ("request_of", "bound"),
    [("org-credentials-rotate", orgowned.MAX_ROTATED), ("org-credentials-rotation-records", orgowned.MAX_PART)],
)
def test_the_contract_bounds_the_organizations_rotation_like_the_hub(request_of: str, bound: int) -> None:
    contract = json.loads((ROOT / "contracts" / "api" / f"{request_of}.request.json").read_text("utf-8"))
    assert contract["properties"]["records"]["maxItems"] == bound


@switched_off
def test_switched_off_nothing_of_it_exists(desk: Any) -> None:
    """Switched off, no route of an organization's subscriptions exists; the key rule itself holds already: a catch-up
    wrap of the organization's key for an admin is stored (never counted as one that exists while dropped, so a runner
    that takes `ignored` for done misses none when the switch comes on)."""
    studio = _studio(desk)
    admin = studio.scene.admin
    studio.created_company()  # the organization's key exists (a company record)
    stored = admin.browser.post("/v1/wraps", json={"wraps": [studio.wrap(admin, 1, admin)]})
    assert (stored.status_code, stored.json()) == (200, {"stored": 1, "ignored": 0})
    assert studio.rows(
        "SELECT count(*) FROM hub.key_wrap WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s",
        studio.org,
        admin.id,
    ) == [(1,)]
    assert admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").status_code == 404
    rotate = {"epoch": 2, "wraps": [studio.wrap(admin, 2, studio.scene.device)], "records": []}
    assert admin.browser.post(f"/v1/orgs/{studio.org}/credentials/rotate", json=rotate).status_code == 404
    refused = _put(admin, _org_record(studio, uuid7(), 1, admin), 0, org=studio.org)
    assert (refused.status_code, refused.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/org_id"]}},
    )


def test_a_holder_that_reads_no_more_makes_the_rotation_due(desk: Any) -> None:
    """A wrap of the current epoch for a principal that is no reader any more (a former admin: here a member that
    holds one) makes `rotation_due` true until an admin rotates the key."""
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _created(studio)
    studio.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " SELECT scope, scope_id, epoch, %s, wrap, wrapped_by, sig, created_at FROM hub.key_wrap"
        " WHERE scope = 'cred' AND scope_id = %s AND recipient_id = %s",
        scene.reader.id,
        studio.org,
        scene.admin.id,
    )
    seen(studio.hub)
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert listed["rotation_due"] is True
    record = studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=record_id,
        version=2,
        epoch=2,
        author=scene.admin,
        key=studio.org_key(2),
        body=_body(),
    )
    assert _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin], [record]).status_code == 200
    assert scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["rotation_due"] is False


def test_a_transfer_never_takes_the_new_owner_beyond_its_bound(desk: Any) -> None:
    """ADR-1892: the organization (and, on the way back, the user) holds at most `MAX_SUBSCRIPTIONS` records, counting
    the pending items of its jobs; a job beyond it and an item that would cross it are `size_exceeded`."""
    studio = _studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id, other_id = uuid7(), uuid7()
    assert _put(admin, desk.record(admin, KIND, record_id=record_id, body=_body()), 0).status_code == 200
    assert _put(admin, desk.record(admin, KIND, record_id=other_id, body=_body()), 0).status_code == 200
    job = uuid7()
    start = {"id": job, "direction": "to_org", "filter": "", "subscriptions": [record_id]}
    assert admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=start).status_code == 200
    now = studio.hub.clock()
    with storing(studio.hub.pool) as connection:
        for _ in range(records.MAX_SUBSCRIPTIONS):  # the organization is full meanwhile (placeholder rows)
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, 'org', %s, false)",
                (uuid7(), studio.org, KIND, b"x" * 28, b"s" * 64, now, now),
            )
    seen(studio.hub)
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record_id}"
    refused = admin.browser.put(url, json={"record": _org_record(studio, record_id, 2, admin), "expected_version": 1})
    assert refused.json() == {"error": "size_exceeded", "detail": {"reason": "first_program_full"}}
    # a job of another record beyond the bound (the pending record itself is reserved by its job: `duplicate`)
    second = {"id": uuid7(), "direction": "to_org", "filter": "", "subscriptions": [other_id]}
    over = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=second)
    assert over.json() == {"error": "size_exceeded", "detail": {"reason": "first_program_full"}}
    assert studio.rows("SELECT owner_kind FROM hub.credential WHERE id = %s", record_id) == [("user",)]


def test_a_committed_rotation_or_record_write_announces_its_moved_candidate_lists(desk: Any, monkeypatch: Any) -> None:
    """ADR-1963 section 2 (the coordinator's decision (b) of 2026-12-22): a committed rotation of the organization's key
    and a committed write of its record announce the prepared lists they moved (`candidate_rows.moved`, owner the
    organization) after their commit; a refused rotation announces nothing."""
    moved: list[dict[str, Any]] = []
    monkeypatch.setattr(candidate_rows, "moved", lambda **ids: moved.append(ids))
    studio = _studio(desk)
    scene = studio.scene
    _first_key(studio)
    assert moved == [{"owner": UUID(studio.org)}]
    record_id = UUID(_created(studio))
    # the record's own lists, and those of the organization's other records (a new epoch of its key may come with it)
    after_write = [{"owner": UUID(studio.org)}, {"record": record_id}, {"owner": UUID(studio.org)}]
    assert moved == after_write
    # the stored record is missing from the rotation: refused, rolled back, nothing announced
    refused = _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin])
    assert refused.status_code == 409
    assert moved == after_write


def _hidden(studio: Studio) -> None:
    """Two records no list shows, beside the ones stored so far: one whose login never completed and one without an
    outcome of its first measurement; the ones from before get an outcome (`seen`)."""
    broken, now = _created(studio), studio.hub.clock()
    seen(studio.hub)
    studio.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, record_version, since, fetched_at,"
        " device_id) VALUES (%s, %s, 'login_incomplete', 1, %s, %s, %s)",
        broken,
        studio.org,
        now,
        now,
        studio.scene.device.id,
    )
    _created(studio)


def test_the_subscriptions_of_an_organization_are_read_by_pages(desk: Any) -> None:
    """No page holds or counts a record no list shows (`_hidden`)."""
    studio = _studio(desk)
    reader, path = studio.scene.admin.browser, f"/v1/orgs/{studio.org}/subscriptions"
    _first_key(studio)
    for _ in range(3):
        _created(studio)
    _hidden(studio)
    whole = reader.get(path).json()
    listed = whole["subscriptions"]
    assert (len(listed), "subscriptions_total" in whole) == (3, False)
    cut = reader.get(path, params={"limit": "2"}).json()
    assert (cut["subscriptions"], cut["subscriptions_total"]) == (listed[:2], 3)
    assert (cut["program_records"], cut["program_records_total"]) == ([], 0)
    for limit in (1, 2, 3):
        assert walk(reader, path, "subscriptions", limit=limit, part="subscriptions") == (listed, {3})
    assert walk(reader, path, "program_records", limit=1, part="program_records") == ([], {0})
    assert refused(reader, path, part="members") == ["/part"]
    assert refused(reader, path, before="x") == ["/before"]
    assert studio.scene.writer.browser.get(path, params={"limit": "2"}).status_code == 404


def test_the_subscriptions_of_an_organization_are_chosen_and_ordered(desk: Any) -> None:
    """`need`, `state` and `sort` choose and order the rows, the requests beside them stay whole; a page with
    `records=sealed` holds the records and the addresses of its rows alone, and no page a record no list shows
    (`_hidden`)."""
    studio = _studio(desk)
    admin, path = studio.scene.admin, f"/v1/orgs/{studio.org}/subscriptions"
    reader = admin.browser
    _first_key(studio)
    for _ in range(4):
        _created(studio)
    _hidden(studio)
    made = [str(row["id"]) for row in reader.get(path).json()["subscriptions"]]  # newest change first
    newest, late, idle, early = made
    now = studio.hub.clock()
    for record, blocker, minutes in ((late, "manual", 1), (early, None, 5)):
        studio.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " VALUES (%s, %s, 'token_refused', %s, %s, %s, %s)",
            record,
            studio.org,
            blocker,
            now - timedelta(minutes=minutes),
            now,
            studio.scene.device.id,
        )
    part = {"part": "subscriptions"}

    def listed(limit: int, **asked: str) -> list[str]:
        rows, totals = walk(reader, path, "subscriptions", limit=limit, **part, **asked)
        assert totals == {len(rows)}
        return [str(row["id"]) for row in rows]

    for limit in (1, 3, 4):
        assert listed(limit, sort="attention") == [late, early, newest, idle]
        assert listed(limit, sort="waiting") == [early, late, newest, idle]
        assert listed(limit, sort="waiting", need="1") == [early, late]
        assert listed(limit, need="1") == [late, early]
        assert (listed(limit, state="unknown"), listed(limit, state="exhausted")) == (made, [])
    page = reader.get(path, params={**part, "limit": "2", "sort": "waiting", "records": "sealed"}).json()
    assert [row["id"] for row in page["subscriptions"]] == [early, late]
    for name in ("records", "addresses"):
        assert [item["id"] for item in page[name]] == sorted((early, late)), name
    whole, cut = reader.get(path).json(), reader.get(path, params={"limit": "1", "need": "1"}).json()
    assert ([row["id"] for row in cut["subscriptions"]], cut["subscriptions_total"]) == ([late], 2)
    assert (cut["rotation_due"], cut["owner_requests"]) == (whole["rotation_due"], whole["owner_requests"])
    assert refused(reader, path, need="1") == ["/need"]
    assert refused(reader, path, limit="1", sort="created") == ["/sort"]
    assert refused(reader, path, limit="1", state="blocked") == ["/state"]
    for stranger in (studio.scene.writer, studio.scene.stranger):
        assert stranger.browser.get(path, params={**part, "need": "1", "records": "sealed"}).status_code == 404
