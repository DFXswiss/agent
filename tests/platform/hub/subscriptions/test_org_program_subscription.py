"""The organization's subscription of the second agent program (ADR-1882 as amended on 2026-12-21 and 2026-12-23,
ADR-1892).

The owner's decision of 2026-12-23 ("das von mir hinterlegte gpt abo muss gleich hinterlegt sein wie die 77 claude
abos"): the record is held, logged in, read, renewed, noticed and moved exactly like the organization's first-program
subscriptions. An admin logs it in on a device that holds the organization's credential key (`program.login` naming the
organization, as `claude.login`); the device stores it as the organization's primary `openai_subscription` record under
that key (`PUT /v1/device/credentials/{org}/openai_subscription` answering the request), every device that holds the key
reads it back, and the elected device renews it without a request. Every admin's list carries it, and the rotation of
the organization's key seals it again with the organization's other records. A person's own login of it moves to the
organization without a new login (`subscription-transfers`, the same record updated in place) and back, and a renewal
stored meanwhile refuses the item's write until it is sealed again. A member that is no admin, a device without the key
and a request without an admin get nothing. No central executor and no relay exists here: production as it is now.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, TRY_AUDIT_LOCK
from agent_hub.credentials import claims, eligibility, notices, records
from agent_hub.credentials import routes as credential_routes
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import OWN_WORDS
from agent_hub.models import occasions
from agent_hub.orgs import logs
from agent_hub.requests import store as request_store
from agent_hub.requests.store import expire_due
from agent_hub.subscriptions import orgowned as transfers
from agent_hub.subscriptions import verdict
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.credentials.test_device import (
    LOGIN_BODY,
    PROGRAM_LOGIN,
    _device_put,
    _renew,
    _request,
    program_device,
)
from tests.platform.hub.github.support import Studio
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscription_addresses import SEALED, org_address, own_address
from tests.platform.hub.subscriptions.outcome_support import all_measured, seen
from tests.platform.hub.subscriptions.test_org_owned import (
    _first_key,
    _key_epoch,
    _login_devices,
    _online,
    _without_own_access,
)

KIND = "openai_subscription"
Json = dict[str, Any]


def _record(studio: Studio, author: Any, *, version: int = 1, record_id: str | None = None, epoch: int = 1) -> Json:
    return studio.desk.record(
        studio.org_actor,
        KIND,
        version=version,
        epoch=epoch,
        author=author,
        key=studio.org_key(epoch),
        body=PROGRAM_LOGIN,
        record_id=record_id,
    )


def _login(studio: Studio, sender: Any, device: Any = None) -> str:
    """An admin's `program.login` of the organization's subscription to `device` (the scene's device by default)."""
    device = device or studio.scene.device
    envelope = studio.desk.request(sender, device, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    sent = sender.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    return str(envelope["header"]["id"])


def _store(studio: Studio, record: Json, expected: int, device: Any = None, **extra: Any) -> Any:
    client = studio.desk.client(device or studio.scene.device)
    body = {"record": record, "expected_version": expected, **extra}
    return client.put(f"/v1/device/credentials/{studio.org}/{KIND}", json=body)


def test_an_admin_logs_the_organizations_subscription_in_on_any_device_of_its_key(desk: Any) -> None:
    """The rule of the organization's first-program subscriptions: every device that holds the organization's key -
    no central executor needed - takes the admin's login, stores the record and reads it; a device without the key gets
    nothing."""
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    program_device(desk, scene.other_device)
    request_id = _login(studio, scene.admin)
    record = _record(studio, scene.device)
    written = _store(studio, record, 0, request_id=request_id)
    assert (written.status_code, written.json()) == (200, {"version": 1})
    assert studio.rows(
        "SELECT owner_kind, is_primary FROM hub.credential WHERE owner_id = %s AND kind = %s", studio.org, KIND
    ) == [("org", True)]
    # every device that holds the organization's key reads it, a central executor or not; one without it gets `404`
    for holder in (scene.device, scene.other_device):
        read = desk.client(holder).get(f"/v1/device/credentials/{studio.org}/{KIND}")
        assert (read.status_code, read.json()) == (200, {"record": record})
    stranger = desk.client(desk.stranger_device()).get(f"/v1/device/credentials/{studio.org}/{KIND}")
    assert stranger.status_code == 404
    # the other key holder takes a new login of it as well, and stores its result
    again = _login(studio, scene.admin, scene.other_device)
    renewed = _record(studio, scene.other_device, version=2, record_id=record["header"]["id"])
    stored = _store(studio, renewed, 1, scene.other_device, request_id=again)
    assert (stored.status_code, stored.json()) == (200, {"version": 2})
    # a device without the organization's key gets no login
    outsider = desk.stranger_device()
    envelope = desk.request(scene.admin, outsider, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    refused = scene.admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert (refused.status_code, refused.json()["error"]) == (403, "device_not_assigned")
    # every admin's list carries it, the sealed record itself
    seen(studio.hub)
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert [(row["kind"], row["record"]) for row in listed["program_records"]] == [(KIND, renewed)]
    # the same request never writes another kind of the organization
    key = studio.desk.record(
        studio.org_actor, "openai_api_key", epoch=1, author=scene.device, key=studio.org_key(1), body={"key": "k"}
    )
    other = desk.client(scene.device).put(
        f"/v1/device/credentials/{studio.org}/openai_api_key",
        json={"record": key, "expected_version": 0, "request_id": request_id},
    )
    assert other.status_code == 403


def test_the_login_of_the_organizations_subscription_gets_the_devices_of_its_key(desk: Any) -> None:
    """`agent-platform program login --org` asks `GET /v1/me/devices?purpose=program_login&org=` (`devicereq.
    org_serving_device`): an active admin - one admitted without consent and one without own access to the
    organization's workgroups - gets every device that holds the organization's key (`purposes.ORG_KEY_PURPOSES`,
    `eligibility.HOLDERS`), as for the login of its first-program subscriptions, with the device that runs the
    program's login preferred, and its `program.login` to that device is admitted; the admitted admin's own `CK` names
    no device of the organization."""
    studio = Studio(desk)
    scene, device = studio.scene, studio.scene.device
    admitted = studio.promote(scene.writer)
    _first_key(studio, admitted)
    studio.execute(  # admitted, never accepted (ADR-060): the projection of an `admit` entry
        "UPDATE hub.org_member SET consented = false WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    program_device(desk, device)
    _online(studio, device)
    _without_own_access(studio, scene.admin)
    with studio.hub.pool.connection() as connection:
        assert UUID(studio.org) not in {item.org_id for item in eligibility.eligible_devices(connection, admitted.id)}
    for admin in (admitted, scene.admin):
        found = _login_devices(admin, studio.org, "program_login")
        assert found["preferred"] == device.id
        assert {row["device_id"] for row in found["devices"]} == {device.id, scene.other_device.id}
        assert {row["org_id"] for row in found["devices"]} == {studio.org}
        [row] = [row for row in found["devices"] if row["device_id"] == device.id]
        assert "program_login" in row["can"]
        assert _login(studio, admin)
    plain = admitted.browser.get("/v1/me/devices").json()["devices"]
    assert [row for row in plain if row["org_id"] == studio.org] == []
    # a former admin gets nothing for the organization
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    assert _login_devices(admitted, studio.org, "program_login") == {"devices": [], "preferred": None}


def test_a_member_that_is_no_admin_cannot_log_the_organizations_subscription_in(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    envelope = desk.request(scene.writer, scene.device, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    refused = scene.writer.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert refused.status_code in (403, 404), refused.text
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", studio.org) == [(0,)]


def test_the_elected_device_renews_the_organizations_subscription_without_a_request(desk: Any) -> None:
    """The one renewing party of the organization's first-program subscriptions (`renewal.may_renew`): the online
    device of its key the hub elects renews it; the other holder, offline, does not."""
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    first = _record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    record_id = first["header"]["id"]
    _online(studio, scene.device)
    other = _record(studio, scene.other_device, version=2, record_id=record_id)
    assert _store(studio, other, 1, scene.other_device, renewal=True).status_code == 403
    renewed = _record(studio, scene.device, version=2, record_id=record_id)
    answer = _store(studio, renewed, 1, renewal=True)
    assert (answer.status_code, answer.json()) == (200, {"version": 2})


def test_the_rotation_of_the_organizations_key_takes_its_subscription_of_the_second_program(desk: Any) -> None:
    """`rotate_org` is all or nothing over every record of the organization: the record must come with the next
    version under the new epoch, and a rotation without it is `409 version_conflict`."""
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    first = _record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    readers = [scene.device, scene.other_device, scene.admin]
    without = _key_epoch(studio, 2, readers)
    assert (without.status_code, without.json()["error"]) == (409, "version_conflict")
    resealed = studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=first["header"]["id"],
        version=2,
        epoch=2,
        author=scene.admin,
        key=studio.org_key(2),
        body=PROGRAM_LOGIN,
    )
    rotated = _key_epoch(studio, 2, readers, [resealed])
    assert rotated.status_code == 200, rotated.text
    assert studio.rows("SELECT version, epoch FROM hub.credential WHERE owner_id = %s", studio.org) == [(2, 2)]


def _hints(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The `credentials` hints the hub sends, as (device, owner)."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        notices, "hint", lambda device, _kind, payload: sent.append((str(device), str(payload["owner_id"])))
    )
    return sent


def _noticed(studio: Studio, device: Any) -> list[tuple[str]]:
    return studio.rows(
        "SELECT kind FROM hub.credential_notice WHERE device_id = %s AND owner_id = %s ORDER BY kind",
        device.id,
        studio.org,
    )


def _changed(studio: Studio, device: Any) -> list[str]:
    return list(studio.desk.client(device).get("/v1/device/state").json()["credentials_changed"])


def test_every_holder_of_the_organizations_key_gets_the_notice_of_its_subscription(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As for the organization's first-program subscriptions: every device that holds its key reads the record, so
    every one but the writing device gets its change notice and hint - at the login, the renewal and the rotation of
    the organization's key - and clears it by reading the record."""
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    program_device(desk, scene.device)
    sent = _hints(monkeypatch)
    first = _record(studio, scene.device)
    assert _store(studio, first, 0, request_id=_login(studio, scene.admin)).status_code == 200
    assert (_noticed(studio, scene.other_device), _noticed(studio, scene.device)) == ([(KIND,)], [])
    assert sent == [(scene.other_device.id, studio.org)]
    assert studio.org in _changed(studio, scene.other_device)
    # the read of the record clears the notice
    assert desk.client(scene.other_device).get(f"/v1/device/credentials/{studio.org}/{KIND}").status_code == 200
    assert _noticed(studio, scene.other_device) == []
    _online(studio, scene.device)
    renewed = _record(studio, scene.device, version=2, record_id=first["header"]["id"])
    assert _store(studio, renewed, 1, renewal=True).status_code == 200
    assert _noticed(studio, scene.other_device) == [(KIND,)]
    resealed = studio.desk.record(
        studio.org_actor,
        KIND,
        record_id=first["header"]["id"],
        version=3,
        epoch=2,
        author=scene.admin,
        key=studio.org_key(2),
        body=PROGRAM_LOGIN,
    )
    sent.clear()
    rotated = _key_epoch(studio, 2, [scene.device, scene.other_device, scene.admin], [resealed])
    assert rotated.status_code == 200, rotated.text
    assert sorted(sent) == sorted([(scene.device.id, studio.org), (scene.other_device.id, studio.org)])
    assert _noticed(studio, scene.device) == [(KIND,)]


# --- the move of a person's own login to the organization (ADR-1882 amendment of 2026-12-23) -----------------------


def _own(studio: Studio, person: Any, body: Json | None = None) -> str:
    """The person's own primary record of the second program's login, under the person's `CK`."""
    record = studio.desk.record(person, KIND, body=body or PROGRAM_LOGIN)
    stored = person.browser.put(f"/v1/me/credentials/{KIND}", json={"record": record, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    seen(studio.hub)
    return str(record["header"]["id"])


def _job(studio: Studio, person: Any, direction: str, record_id: str, filter_text: str = "program") -> str:
    job = uuid7()
    body = {"id": job, "direction": direction, "filter": filter_text, "subscriptions": [record_id]}
    started = person.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert started.status_code == 200, started.text
    assert [item["state"] for item in started.json()["items"]] == ["pending"]
    return job


NOBODY: Json = {"pool": False, "orgs": []}
"""The use a client names for a record without one that comes back to a person."""


def _item(
    studio: Studio, person: Any, job: str, record: Json, expected: int, *, use: Json | None = None, **said: Any
) -> Any:
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record['header']['id']}"
    body: Json = {"record": record, "expected_version": expected, **said}
    return person.browser.put(url, json=body if use is None else {**body, "use": use})


def _unassign(studio: Studio) -> None:
    """The admin takes the scene's device out of its workgroup: an entry of the signed log, from which the hub reads
    who holds an organization's key, and new keys for those who stay."""
    scene = studio.scene
    draft, admin = scene.draft, scene.admin
    draft.add("device_unassign", admin, device=scene.device.id, wg=scene.wg)
    wraps: list[Json] = []
    for scope, scope_id in (("wg", scene.wg), ("org", scene.org)):
        draft.add("rotate", admin, scope=scope, scope_id=scope_id, epoch=2)
        wraps += draft.wraps(admin, scope, scope_id, 2, [admin, scene.writer, scene.reader, scene.other_device])
    response = draft.post(admin, wraps)
    assert response.status_code == 200, response.text


NO_LOGIN = {"own_sessions": False}
"""What the answer of a way back adds when it left the person's own sessions without a login of the kind."""


def _own_words(studio: Studio) -> None:
    """Every device announced `subscriptions.own_words`: a login that comes back may be the one of the own sessions."""
    studio.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE NOT %s = ANY(features)", OWN_WORDS, OWN_WORDS
    )


def _owner(studio: Studio, record_id: str) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT owner_id::text, owner_kind, is_primary, version FROM hub.credential WHERE id = %s", record_id
    )


def test_the_person_moves_the_own_login_to_the_organization_without_a_new_login_and_back(desk: Any) -> None:
    """`agent-platform subscriptions transfer --program`: the person's primary record of the kind becomes the
    primary record of an organization that holds none - the same ID, the next version sealed under the organization's
    key, its reading along -, so there is one record and never two live copies of the login; afterwards the person holds
    none, the organization's list carries it, and the way back makes it the person's own record again."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
        " VALUES (%s, %s, '[]'::jsonb, false, %s, %s)",
        record_id,
        admin.id,
        now,
        studio.scene.device.id,
    )
    job = _job(studio, admin, "to_org", record_id)
    moved = _record(studio, admin, version=2, record_id=record_id)
    done = _item(studio, admin, job, moved, 1)
    assert (done.status_code, done.json()) == (200, {"state": "done", "version": 2})
    assert _item(studio, admin, job, moved, 1).json() == {"state": "done", "version": 2}  # an idempotent retry
    assert _owner(studio, record_id) == [(studio.org, "org", True, 2)]
    assert studio.rows("SELECT owner_id::text FROM hub.subscription_quota WHERE credential_id = %s", record_id) == [
        (studio.org,)
    ]
    assert admin.browser.get(f"/v1/me/credentials/{KIND}").status_code == 404
    seen(studio.hub)
    listed = admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert [(row["kind"], row["record"]) for row in listed["program_records"]] == [(KIND, moved)]
    # every holder of the organization's key reads it now
    read = desk.client(studio.scene.other_device).get(f"/v1/device/credentials/{studio.org}/{KIND}")
    assert (read.status_code, read.json()) == (200, {"record": moved})
    # the way back: the same record under the person's own key again
    _own_words(studio)
    back = _job(studio, admin, "to_user", record_id, f"back={job}")
    returned = studio.desk.record(admin, KIND, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    assert _item(studio, admin, back, returned, 2, use=NOBODY).json() == {"state": "done", "version": 3}
    assert _owner(studio, record_id) == [(admin.id, "user", True, 3)]
    assert admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["program_records"] == []


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_every_way_to_write_an_organizations_subscription_leaves_a_record_that_verifies(desk: Any, kind: str) -> None:
    """Each path that stores an organization's record of either program stores the signature it checked with the whole
    header and ciphertext: the move from a person, the renewal of the elected device, the rotation of the
    organization's key and a new login on a device. So the access decision never finds a stored record it cannot verify
    while its writer is one of the organization - also after a restart of the hub, which keeps no check and no log."""
    studio = Studio(desk)
    admin, device = studio.scene.admin, studio.scene.device
    program = kind == KIND
    _first_key(studio)
    program_device(desk, device)
    _online(studio, device)
    record_id = uuid7()

    def sealed(version: int, author: Any, epoch: int = 1) -> Json:
        return studio.desk.record(
            studio.org_actor,
            kind,
            record_id=record_id,
            version=version,
            epoch=epoch,
            author=author,
            key=studio.org_key(epoch),
            body=PROGRAM_LOGIN,
        )

    def device_write(record: Json, expected: int, request_id: str | None = None) -> Any:
        if program:
            extra: Json = {"renewal": True} if request_id is None else {"request_id": request_id}
            return _store(studio, record, expected, **extra)
        body = {"owner_id": studio.org, "record": record, "expected_version": expected}
        if request_id is not None:
            body["request_id"] = request_id
        return desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=body)

    def verifies(version: int) -> None:
        verdict._SIGNED.clear()
        verdict._NAMED.clear()
        logs.ORG_LOGS.clear()
        assert _owner(studio, record_id) == [(studio.org, "org", program, version)]
        with studio.hub.pool.connection() as connection:
            platform = logs.platform_state(connection, studio.hub.config.platform_root_key)
            found = verdict.of_records(connection, [(UUID(record_id), UUID(studio.org))], platform, kinds=(kind,))
        assert found == {UUID(record_id): verdict.VERIFIED}

    own = studio.desk.record(admin, kind, record_id=record_id, body=PROGRAM_LOGIN)
    url = f"/v1/me/credentials/{KIND}" if program else f"/v1/subscriptions/{record_id}"
    assert admin.browser.put(url, json={"record": own, "expected_version": 0}).status_code == 200
    moved = _item(studio, admin, _job(studio, admin, "to_org", record_id), sealed(2, admin), 1)
    assert moved.status_code == 200, moved.text
    verifies(2)
    renewed = device_write(sealed(3, device), 2)
    assert renewed.status_code == 200, renewed.text
    verifies(3)
    rotated = _key_epoch(studio, 2, [device, studio.scene.other_device, admin], [sealed(4, admin, 2)])
    assert rotated.status_code == 200, rotated.text
    verifies(4)
    if program:
        request_id = _login(studio, admin)
    else:
        envelope = desk.request(admin, device, "claude.login", body={"mode": "automatic", "subscription_id": record_id})
        sent = admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
        assert sent.status_code == 200, sent.text
        request_id = str(envelope["header"]["id"])
    logged_in = device_write(sealed(5, device, 2), 4, request_id)
    assert logged_in.status_code == 200, logged_in.text
    verifies(5)


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_a_login_of_the_organization_a_device_stored_is_an_occasion_at_once(
    desk: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The hub decides the access again right after a device stored a login of the organization, for the sessions on the
    record and those that wait where it is released, of either program; a refused write is no occasion."""
    seen: list[tuple[str, str, str]] = []

    def asked(_connection: Any, owner: Any, of_kind: str, _now: Any, **options: Any) -> list[UUID]:
        seen.append((str(owner), of_kind, str(options["record"])))
        return []

    monkeypatch.setattr(occasions, "credential_sessions", asked)
    studio = Studio(desk)
    admin, device, record_id = studio.scene.admin, studio.scene.device, uuid7()
    _first_key(studio)
    program_device(desk, device)

    def sealed(version: int, author: Any) -> Json:
        key, body = studio.org_key(1), PROGRAM_LOGIN
        return studio.desk.record(
            studio.org_actor, kind, record_id=record_id, version=version, epoch=1, author=author, key=key, body=body
        )

    def stored(version: int) -> int:
        """The device's write of `version` after an admin's login request; its status."""
        if kind == KIND:
            written = _store(studio, sealed(version, device), version - 1, request_id=_login(studio, admin))
            return int(written.status_code)
        login = {"mode": "automatic", "subscription_id": record_id}
        envelope = desk.request(admin, device, "claude.login", body=login)
        sent = admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
        assert sent.status_code == 200, sent.text
        body = {"owner_id": studio.org, "record": sealed(version, device), "expected_version": version - 1}
        body["request_id"] = str(envelope["header"]["id"])
        return int(desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=body).status_code)

    if kind == KIND:
        assert stored(1) == 200
    else:
        first = {"record": sealed(1, admin), "expected_version": 0, "org_id": studio.org}
        assert admin.browser.put(f"/v1/subscriptions/{record_id}", json=first).status_code == 200
    occasion = (studio.org, kind, record_id)
    assert seen == [occasion]
    assert stored(2) == 200
    assert seen == [occasion] * 2
    assert stored(2) == 409  # the version is stored already
    assert seen == [occasion] * 2
    with studio.hub.pool.connection() as connection:
        assert connection.execute("SELECT count(*) FROM hub.access_pending WHERE decided_at IS NULL").fetchone() == (0,)


def _summary(person: Any) -> dict[str, dict[str, Any]]:
    response = person.browser.get("/v1/me/subscriptions/summary")
    assert response.status_code == 200, response.text
    return {item["key"]: item for item in response.json()["general"]["subscriptions"]}


def test_the_moved_login_is_shown_as_a_subscription_of_the_organization(desk: Any) -> None:
    """ "My subscriptions" (`GET /v1/me/subscriptions/summary`, the page and `agent-platform subscriptions summary`):
    before the move the person sees the login as the own subscription of the second program (source `program`, "Your
    ChatGPT subscription" on the page); after it, the person and every other member see it as a subscription of the
    organization - source `shared`, provider `openai`, verified -, as the organization's first-program subscriptions,
    and nobody as an own one."""
    studio = Studio(desk)
    scene = studio.scene
    admin = scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    before = _summary(admin)
    assert (before[record_id]["source"], before[record_id]["provider"]) == ("program", "openai")
    assert record_id not in _summary(scene.writer)
    job = _job(studio, admin, "to_org", record_id)
    assert _item(studio, admin, job, _record(studio, admin, version=2, record_id=record_id), 1).status_code == 200
    for person in (admin, scene.writer):
        shown = _summary(person)[record_id]
        assert (shown["source"], shown["provider"], shown["category"], shown["verdict"]) == (
            "shared",
            "openai",
            "workspace",
            "verified",
        )
        assert "program" not in shown
        assert not [item for item in _summary(person).values() if item["source"] == "program"]
        # the list of the page (`GET /v1/me/subscriptions`, `shared`) names it like the organization's other ones
        seen(studio.hub)
        listed = person.browser.get("/v1/me/subscriptions").json()["shared"]
        [entry] = [item for item in listed if item["id"] == record_id]
        assert (entry["via"], entry["owner_id"]) == ({"pool": False, "orgs": [studio.org]}, studio.org)
        assert entry["provider"] == "openai"
    # who used how much of it (`GET /v1/me/subscriptions/usage`) names the provider in the same field;
    # the row is written here as a device's report would write it (`outbox._UPSERT`)
    studio.execute(
        "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
        " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, 7, 0, 0, 0)",
        record_id,
        studio.org,
        scene.writer.id,
        studio.org,
        str(uuid7()),
        slot_of(studio.hub.clock() - timedelta(minutes=10)),
    )
    for person in (admin, scene.writer):
        [used] = person.browser.get("/v1/me/subscriptions/usage?period=week").json()["subscriptions"]
        assert (used["subscription_id"], used["workspace"], used["provider"]) == (record_id, True, "openai")


def test_a_person_of_no_organization_is_offered_no_subscription_of_one(desk: Any) -> None:
    """`shared.usable_by` of a person who is an active member of no organization reads no record of one and
    answers nothing; a member gets the organization's record of the second program."""
    from agent_hub.subscriptions import shared  # noqa: PLC0415

    studio = Studio(desk)
    _first_key(studio)
    record_id = _own(studio, studio.scene.admin)
    job = _job(studio, studio.scene.admin, "to_org", record_id)
    moved = _record(studio, studio.scene.admin, version=2, record_id=record_id)
    assert _item(studio, studio.scene.admin, job, moved, 1).status_code == 200
    with studio.hub.pool.connection() as connection:
        assert shared.usable_by(connection, UUID(uuid7()), None) == []
        found = shared.usable_by(connection, UUID(studio.scene.writer.id), None)
    assert [(str(item.id), item.kind) for item in found] == [(record_id, "openai_subscription")]


def test_the_families_of_the_shared_list_are_those_of_the_store() -> None:
    """`shared.ORG_PROGRAM_FAMILIES` (the module imports nothing of the subscriptions area) is the inverse of
    `store.FAMILY_KINDS`, and its kinds are the organization's primary kinds (`records.ORG_PRIMARY_KINDS`)."""
    from agent_hub.credentials import records  # noqa: PLC0415
    from agent_hub.subscriptions import shared, store  # noqa: PLC0415

    inverse = {kind: family for family, kind in store.FAMILY_KINDS.items()}
    assert inverse == shared.ORG_PROGRAM_FAMILIES
    assert set(shared.ORG_PROGRAM_FAMILIES) == set(records.ORG_PRIMARY_KINDS)


def test_a_renewal_during_the_move_refuses_the_item_until_it_is_sealed_again(desk: Any) -> None:
    """The elected device renews the person's login while it moves (the provider rotated the refresh token): the
    item's write of the version before is `409 version_conflict` naming the renewed version, and only the renewed
    version sealed for the organization moves - one record, holding the new refresh token. Once moved, a renewal the
    device still writes for the person finds nothing to renew (`404`): the tool moves no login whose renewal is due
    (`agent_platform.orgsubs.MOVE_MARGIN_S`)."""
    studio = Studio(desk)
    scene = studio.scene
    admin = scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    _online(studio, scene.device)
    renewed_body = {**PROGRAM_LOGIN, "token": "t2", "refresh_token": "r2"}
    renewed = studio.desk.record(admin, KIND, author=scene.device, version=2, record_id=record_id, body=renewed_body)
    answer = _renew(desk.client(scene.device), admin, renewed, 1)
    assert (answer.status_code, answer.json()) == (200, {"version": 2})
    stale = _item(studio, admin, job, _record(studio, admin, version=2, record_id=record_id), 1)
    assert (stale.status_code, stale.json()) == (409, {"error": "version_conflict", "detail": {"expected": 2}})
    assert _owner(studio, record_id) == [(admin.id, "user", True, 2)]
    sealed = studio.desk.record(
        studio.org_actor,
        KIND,
        version=3,
        epoch=1,
        author=admin,
        key=studio.org_key(1),
        body=renewed_body,
        record_id=record_id,
    )
    assert _item(studio, admin, job, sealed, 2).json() == {"state": "done", "version": 3}
    assert _owner(studio, record_id) == [(studio.org, "org", True, 3)]
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(1,)]
    late = studio.desk.record(admin, KIND, author=scene.device, version=3, record_id=record_id, body=PROGRAM_LOGIN)
    assert _renew(desk.client(scene.device), admin, late, 2).status_code in (403, 404)


def test_a_pending_move_of_the_login_takes_no_place_of_the_further_subscriptions(desk: Any) -> None:
    """Review 2 of #2227: the bound of `MAX_SUBSCRIPTIONS` counts further subscriptions only - the organization holds
    199 of them and a pending item of the person's program login, and a job of its 200th further subscription is still
    admitted; one more is `size_exceeded`."""
    from agent_hub.credentials import records  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    _job(studio, admin, "to_org", _own(studio, admin))
    now = studio.hub.clock()
    with storing(studio.hub.pool) as connection:
        for _ in range(records.MAX_SUBSCRIPTIONS - 1):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, 'org', %s, false)",
                (uuid7(), studio.org, "claude_subscription", b"x" * 28, b"s" * 64, now, now),
            )
    seen(studio.hub)
    further = []
    for _ in range(2):
        record_id = uuid7()
        made = studio.desk.record(admin, "claude_subscription", record_id=record_id, body={"kind": "oauth_login"})
        stored = admin.browser.put(f"/v1/subscriptions/{record_id}", json={"record": made, "expected_version": 0})
        assert stored.status_code == 200, stored.text
        further.append(record_id)
    assert _job(studio, admin, "to_org", further[0], "domain=example.com")
    body = {"id": uuid7(), "direction": "to_org", "filter": "", "subscriptions": [further[1]]}
    over = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (over.status_code, over.json()["error"]) == (400, "size_exceeded")


def test_a_login_has_at_most_one_outstanding_move(desk: Any) -> None:
    """A second job of the same program login while the first one's item is pending is `409 conflict` `duplicate`
    naming the first job (`transfer_id`, which the person resumes with `--job`), also for a repeat with a new job ID;
    once the item is done, the way back is a job of its own."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    for _ in range(2):
        body = {"id": uuid7(), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
        again = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
        assert (again.status_code, again.json()) == (
            409,
            {"error": "conflict", "detail": {"reason": "duplicate", "transfer_id": job}},
        )
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer_item WHERE credential_id = %s", record_id) == [
        (1,)
    ]
    assert _item(studio, admin, job, _record(studio, admin, version=2, record_id=record_id), 1).status_code == 200
    assert _job(studio, admin, "to_user", record_id, f"back={job}")


def _start(studio: Studio, person: Any, transfer_id: UUID, record_id: str, filter_text: str = "program") -> Any:
    """`orgowned.start_transfer` of one record towards the organization, as the route calls it."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    def start(connection: Any) -> Any:
        return orgowned.start_transfer(
            connection,
            org=UUID(studio.org),
            user=UUID(person.id),
            transfer_id=transfer_id,
            direction="to_org",
            filter_text=filter_text,
            subscriptions=[UUID(record_id)],
            now=studio.hub.clock(),
        )

    return start


OWNER_RELATIONS = frozenset({"hub.principal", "hub.org"})
"""The relations of the owners' locks (`records.lock_owner`, `orgowned._lock_owners`)."""


def _lock_wait(studio: Studio, backend: list[int], timeout: float = 10.0) -> set[str]:
    """Wait until the backend in `backend` (filled by the second transaction) waits on a lock
    (`pg_stat_activity.wait_event_type` `Lock`), and the relations of the row locks it holds while it waits
    (`pg_locks` of the kind `tuple`: the row it waits for). Fails when it never waits within `timeout`."""
    import time  # noqa: PLC0415

    deadline = time.monotonic() + timeout
    while True:
        if backend:
            with studio.hub.pool.connection() as watch:
                row = watch.execute(
                    "SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", (backend[0],)
                ).fetchone()
                if row is not None and row[0] == "Lock":
                    rows = watch.execute(
                        "SELECT n.nspname || '.' || c.relname FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE l.pid = %s AND l.locktype = 'tuple'",
                        (backend[0],),
                    ).fetchall()
                    return {str(found[0]) for found in rows}
        assert time.monotonic() < deadline, "the second transaction never waited on a lock"
        time.sleep(0.005)


def _concurrent(
    studio: Studio,
    first: Any,
    second: Any,
    *,
    waits_on: frozenset[str] | None = None,
    measured: list[float] | None = None,
) -> Any:
    """`second` runs in a transaction of its own while `first`'s transaction is open: it is shown waiting on a lock
    (`_lock_wait`, with `waits_on`: on a row of one of those relations) before `first` commits, and its answer (or
    `HubError`) is returned once it ended. `measured` (a test marked `timing` only) gets the seconds from the first
    one's commit to the second one's end."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    from agent_hub.errors import HubError  # noqa: PLC0415

    pool, found, backend = studio.hub.pool, [], []

    def other() -> None:
        with storing(pool) as connection:
            backend.append(connection.info.backend_pid)
            try:
                found.append(second(connection))
            except HubError as error:
                found.append(error)

    with storing(pool) as connection:
        first(connection)
        waiting = threading.Thread(target=other)
        waiting.start()
        held = _lock_wait(studio, backend)
        assert found == []
        if waits_on is not None:
            assert held & waits_on, held
    released = time.perf_counter()
    waiting.join(timeout=10.0)
    if measured is not None:
        measured.append(time.perf_counter() - released)
    [result] = found
    return result


def test_two_concurrent_starts_of_the_same_login_reserve_it_once(desk: Any) -> None:
    """Both owners of a start are locked before its records' owners are read (`orgowned._lock_owners`): a second start
    of the same login waits for the first one's transaction and then finds its pending item (`duplicate`, naming the
    job)."""
    from agent_hub.errors import HubError  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    first = UUID(uuid7())
    again = _start(studio, admin, UUID(uuid7()), record_id)
    result = _concurrent(studio, _start(studio, admin, first, record_id), again, waits_on=OWNER_RELATIONS)
    assert isinstance(result, HubError)
    assert (result.code, result.detail) == ("conflict", {"reason": "duplicate", "transfer_id": str(first)})


def _further(studio: Studio, person: Any) -> str:
    record_id = uuid7()
    made = studio.desk.record(person, "claude_subscription", record_id=record_id, body={"kind": "oauth_login"})
    stored = person.browser.put(f"/v1/subscriptions/{record_id}", json={"record": made, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    return record_id


def test_a_concurrent_identical_start_is_answered_with_the_stored_job(desk: Any) -> None:
    """Review 2 of #2266: two identical starts under the same job ID at the same time (a client's retry): the second
    one waits on the record's lock, finds the job the first one committed (`orgowned._repeat` after the lock) and is
    answered with it - never `duplicate`, and the login is reserved once."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = UUID(uuid7())
    result = _concurrent(studio, _start(studio, admin, job, record_id), _start(studio, admin, job, record_id))
    assert isinstance(result, dict)
    assert (result["transfer"]["id"], [item["state"] for item in result["items"]]) == (str(job), ["pending"])
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer_item WHERE credential_id = %s", record_id) == [
        (1,)
    ]
    # and the same repeat afterwards, through the route: the stored job again
    body = {"id": str(job), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
    again = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (again.status_code, again.json()["transfer"]["id"]) == (200, str(job))


@pytest.mark.parametrize("other", ["filter", "records"])
def test_a_concurrent_other_start_under_the_same_id_is_an_id_conflict(desk: Any, other: str) -> None:
    """Another body under the ID of a job that commits at the same time is `409 id_conflict`
    (`03-api.md`): another filter of the same record waits on its lock and then compares the stored job; another record
    takes no common lock, and the job's insert waits on the first one's ID (`ON CONFLICT`). The same refusal
    afterwards: the comparison names the records too."""
    from agent_hub.errors import HubError  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = UUID(uuid7())
    if other == "filter":
        second = _start(studio, admin, job, record_id, "program=again")
    else:
        second = _start(studio, admin, job, _further(studio, admin), "domain=example.com")
    result = _concurrent(studio, _start(studio, admin, job, record_id), second)
    assert isinstance(result, HubError)
    assert result.code == "id_conflict"
    later = {"id": str(job), "direction": "to_org", "filter": "program", "subscriptions": [_further(studio, admin)]}
    refused = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=later)
    assert (refused.status_code, refused.json()["error"]) == (409, "id_conflict")
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer WHERE id = %s", str(job)) == [(1,)]


def test_a_job_of_the_same_id_committed_while_the_start_waited_is_an_id_conflict(desk: Any) -> None:
    """A job of the same ID that another writer inserts without the owners' locks (a start of another organization
    with a colliding ID) and commits while this start inserts its own: the insert waits for it, finds the ID taken
    (`ON CONFLICT (id) DO NOTHING`) and answers `409 id_conflict` - never a unique violation."""
    from agent_hub.errors import HubError  # noqa: PLC0415

    studio = Studio(desk)
    scene = studio.scene
    admin = scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job, other = UUID(uuid7()), str(uuid7())
    # another organization (its job takes its own owners' rows, never this start's, so nothing but the ID collides)
    studio.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, now(), 0, 'h')",
        other,
        scene.wg,
        scene.writer.id,
    )

    def other_writer(connection: Any) -> None:
        connection.execute(
            "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, created_at,"
            " updated_at) VALUES (%s, %s, %s, 'to_org', 'other', 1, now(), now())",
            (job, other, scene.writer.id),
        )

    result = _concurrent(studio, other_writer, _start(studio, admin, job, record_id))
    assert isinstance(result, HubError)
    assert result.code == "id_conflict"
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer_item WHERE credential_id = %s", record_id) == [
        (0,)
    ]


def test_a_start_names_each_record_once(desk: Any) -> None:
    """A record named twice in `subscriptions` is `request_invalid` at `/subscriptions` before anything is read (the
    request contract's `uniqueItems` refuses it at the route already; `start_transfer` itself refuses it too)."""
    from agent_hub.errors import HubError  # noqa: PLC0415
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = UUID(_own(studio, admin))
    with studio.hub.pool.connection() as connection, connection.transaction(), pytest.raises(HubError) as refused:
        orgowned.start_transfer(
            connection,
            org=UUID(studio.org),
            user=UUID(admin.id),
            transfer_id=UUID(uuid7()),
            direction="to_org",
            filter_text="program",
            subscriptions=[record_id, record_id],
            now=studio.hub.clock(),
        )
    assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/subscriptions"]})
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer") == [(0,)]


def _demote(studio: Studio, person: Any, role: str = "member") -> None:
    draft = studio.scene.draft
    draft.add("role", studio.scene.admin, subject=person.id, role=role)
    response = draft.post(studio.scene.admin)
    assert response.status_code == 200, response.text


def test_a_reservation_older_than_its_time_is_released_by_a_new_start(desk: Any) -> None:
    """Review 2 of #2266: a pending item whose job was left (the tool stopped after the start and never printed the
    job) reserves the login for `orgowned.RESERVATION_S` only: a new start afterwards ends it `failed` (`released`,
    audited) and moves the login by its own job; the old job's write is refused (`transfer_item_moved`) - one record,
    never two live copies."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    left = _job(studio, admin, "to_org", record_id)
    studio.hub.clock.advance(orgowned.RESERVATION_S - 1)
    body = {"id": uuid7(), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
    early = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (early.status_code, early.json()["detail"]) == (409, {"reason": "duplicate", "transfer_id": left})
    studio.hub.clock.advance(1)
    fresh = _job(studio, admin, "to_org", record_id)
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{left}").json()
    assert ([item["state"] for item in view["items"]], view["items"][0]["reason"]) == (["failed"], "released")
    assert (view["transfer"]["failed"], view["transfer"]["state"]) == (1, "finished")
    moved = _record(studio, admin, version=2, record_id=record_id)
    stale = _item(studio, admin, left, moved, 1)
    assert (stale.status_code, stale.json()["detail"]) == (409, {"reason": "transfer_item_moved"})
    assert _item(studio, admin, fresh, moved, 1).json() == {"state": "done", "version": 2}
    assert _owner(studio, record_id) == [(studio.org, "org", True, 2)]
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(1,)]
    released = [row for row in studio.audit("subscription.transfer_item") if "released" in str(row)]
    assert len(released) == 1


def test_a_starter_who_lost_the_admin_right_resumes_after_regaining_it(desk: Any) -> None:
    """Review 2 of #2266: the person started the move as an admin and lost the right before the item's write. Nothing
    of the job can be written then (`403`), and no new start either; the login stays the person's own. Once the
    person is an admin again the pending job resumes - a new start names it (`duplicate` with its `transfer_id`) - and
    moves the one record."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    record_id = _own(studio, second)
    job = _job(studio, second, "to_org", record_id)
    _demote(studio, second)
    moved = _record(studio, second, version=2, record_id=record_id)
    assert _item(studio, second, job, moved, 1).status_code in (403, 404)
    body = {"id": uuid7(), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
    assert second.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body).status_code in (403, 404)
    assert _owner(studio, record_id) == [(second.id, "user", True, 1)]
    _demote(studio, second, "admin")
    again = second.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (again.status_code, again.json()["detail"]) == (409, {"reason": "duplicate", "transfer_id": job})
    assert _item(studio, second, job, moved, 1).json() == {"state": "done", "version": 2}
    assert _owner(studio, record_id) == [(studio.org, "org", True, 2)]


def test_a_reservation_nobody_can_finish_is_released_by_a_new_start(desk: Any) -> None:
    """A pending item whose job's starter is no admin of its organization any more (`rights.ORG_ADMIN`) can never be
    written: the next start of the login releases it at once (`released`) and reserves the login for its own job. Here
    the job's starter is a member that is no admin (the state after a demotion of the job's starter)."""
    studio = Studio(desk)
    scene = studio.scene
    admin = scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    left = _job(studio, admin, "to_org", record_id)
    studio.execute("UPDATE hub.subscription_transfer SET started_by = %s WHERE id = %s", scene.writer.id, left)
    fresh = _job(studio, admin, "to_org", record_id)
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{left}").json()
    assert [(item["state"], item["reason"]) for item in view["items"]] == [("failed", "released")]
    # the release is audited as the act of the caller whose start released it, not of the old job's starter
    assert studio.rows(
        "SELECT actor_id::text FROM hub.audit WHERE action = 'subscription.transfer_item' AND detail->>'failed' = %s",
        "released",
    ) == [(admin.id,)]
    assert _item(studio, admin, fresh, _record(studio, admin, version=2, record_id=record_id), 1).status_code == 200
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(1,)]


def test_a_reservation_towards_another_organization_is_released_by_a_start_in_this_one(desk: Any) -> None:
    """A person who administers two organizations starts the move of the own login to the second one and then to
    this one: the second job's pending item can never finish once the person moves the login here, so the start here
    releases it (`released`) and reserves the login for its own job; the login is still the person's one record. The
    second organization is the projection of its log (its row and the person's active admin membership)."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    scene = studio.scene
    admin = scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    other = str(uuid7())
    studio.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, now(), 0, 'h')",
        other,
        scene.wg,
        admin.id,
    )
    studio.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, consented)"
        " VALUES (%s, %s, 'user', 'admin', 0, true)",
        other,
        admin.id,
    )
    elsewhere = UUID(uuid7())
    with storing(studio.hub.pool) as connection:
        orgowned.start_transfer(
            connection,
            org=UUID(other),
            user=UUID(admin.id),
            transfer_id=elsewhere,
            direction="to_org",
            filter_text="program",
            subscriptions=[UUID(record_id)],
            now=studio.hub.clock(),
        )
    here = _job(studio, admin, "to_org", record_id)
    rows = studio.rows(
        "SELECT transfer_id::text, state, reason FROM hub.subscription_transfer_item WHERE credential_id = %s"
        " ORDER BY transfer_id",
        record_id,
    )
    assert sorted(rows) == sorted([(str(elsewhere), "failed", "released"), (here, "pending", None)])
    assert _owner(studio, record_id) == [(admin.id, "user", True, 1)]


def test_an_item_of_a_record_that_is_gone_is_refused_as_moved(desk: Any) -> None:
    """The record of a pending item was deleted (`DELETE /v1/subscriptions/{id}`): `orgowned._kind_of` reads it as a
    further subscription, and its write is `409 conflict` `transfer_item_moved`; nothing is stored."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _further(studio, admin)
    job = _job(studio, admin, "to_org", record_id, "domain=example.com")
    assert admin.browser.delete(f"/v1/subscriptions/{record_id}").status_code == 200
    made = studio.desk.record(
        studio.org_actor,
        "claude_subscription",
        version=2,
        epoch=1,
        author=admin,
        key=studio.org_key(1),
        body={"kind": "oauth_login"},
        record_id=record_id,
    )
    gone = _item(studio, admin, job, made, 1)
    assert (gone.status_code, gone.json()) == (409, {"error": "conflict", "detail": {"reason": "transfer_item_moved"}})
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE id = %s", record_id) == [(0,)]


def test_nobody_moves_another_persons_login(desk: Any) -> None:
    """Only the person's own record of the kind moves, and only by the person as an admin: another admin's job naming
    it is `request_invalid`, and a member that is no admin starts no job."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    record_id = _own(studio, scene.admin)
    body = {"id": uuid7(), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
    refused = second.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert _owner(studio, record_id) == [(scene.admin.id, "user", True, 1)]


def test_only_the_jobs_starter_writes_or_fails_its_items_and_each_once(desk: Any) -> None:
    """The item's write and its failure take both owners' locks first, then the job's and the item's
    (`orgowned._lock_owners`): another admin writes and fails nothing of the job (`403 forbidden`); an item the job
    does not have is `404`; a record whose header names another ID or version is `400 request_invalid`
    (`/record/header`); and a failure of an item that is no longer pending changes nothing and answers the item's
    state (Review 2 of #2266: it answered `failed` for a moved item before, with no audit row)."""
    studio = Studio(desk)
    scene = studio.scene
    admin = scene.admin
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    moved = _record(studio, admin, version=2, record_id=record_id)
    base = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items"
    assert _item(studio, second, job, moved, 1).json()["error"] == "forbidden"
    failed = second.browser.put(f"{base}/{record_id}", json={"failed": "other"})
    assert (failed.status_code, failed.json()["error"]) == (403, "forbidden")
    stranger = admin.browser.put(f"{base}/{uuid7()}", json={"record": moved, "expected_version": 1})
    assert (stranger.status_code, stranger.json()["error"]) == (404, "not_found")
    skipped = _item(studio, admin, job, _record(studio, admin, version=3, record_id=record_id), 1)
    assert (skipped.status_code, skipped.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/record/header"]}},
    )
    assert _item(studio, admin, job, moved, 1).json() == {"state": "done", "version": 2}
    late = admin.browser.put(f"{base}/{record_id}", json={"failed": "late"})
    assert (late.status_code, late.json()) == (200, {"state": "done"})  # it moved: the failure changes nothing
    unknown = admin.browser.put(f"{base}/{uuid7()}", json={"failed": "late"})
    assert (unknown.status_code, unknown.json()["error"]) == (404, "not_found")
    for body in ({"record": moved}, {"failed": "x", "record": moved, "expected_version": 1}):
        both = admin.browser.put(f"{base}/{record_id}", json=body)
        assert (both.status_code, both.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/record"]}},
        )
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{job}").json()
    assert ([item["state"] for item in view["items"]], view["transfer"]["failed"]) == (["done"], 0)
    assert _owner(studio, record_id) == [(studio.org, "org", True, 2)]


def test_a_release_ends_only_an_item_that_is_still_pending(desk: Any) -> None:
    """`orgowned._fail_pending` counts an item in its job only while it is pending: a second end of the same item
    changes neither the item nor the job's count."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    with storing(studio.hub.pool) as connection:
        now = studio.hub.clock()
        assert orgowned._fail_pending(connection, UUID(job), UUID(record_id), orgowned.RELEASED, now) is True
        assert orgowned._fail_pending(connection, UUID(job), UUID(record_id), "again", now) is False
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{job}").json()
    assert ([(item["state"], item["reason"]) for item in view["items"]], view["transfer"]["failed"]) == (
        [("failed", "released")],
        1,
    )
    # the item names the provider of its record (SUB-PROVIDER), and none once the record is gone
    assert [item["provider"] for item in view["items"]] == ["openai"]
    studio.execute("DELETE FROM hub.credential WHERE id = %s", record_id)
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{job}").json()
    assert [(item["subscription_id"], item["provider"]) for item in view["items"]] == [(record_id, None)]
    # also while a record of another kind has its ID
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, 'github', 1, 1, 'h', %s, %s, now(), now(), false)",
        record_id,
        admin.id,
        bytes(40),
        bytes(64),
    )
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{job}").json()
    assert [(item["subscription_id"], item["provider"]) for item in view["items"]] == [(record_id, None)]


# --- one lock order for every write of a record (Review 2 of #2266 at 9974eb5) ----------------------------------------


def _author(connection: Any, person: Any) -> Any:
    from agent_hub.credentials import records  # noqa: PLC0415

    key = records.identity_key(connection, UUID(person.id))
    assert key is not None
    return records.Author(id=UUID(person.id), kind="user", sig_public=key)


def _put_item(studio: Studio, person: Any, job: str, record: Json, expected: int) -> Any:
    """`orgowned.put_item` of one record, as the route calls it."""
    from agent_hub.credentials.given import Given  # noqa: PLC0415
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    epoch = record["header"]["epoch"]
    given = Given((epoch, SEALED), ((studio.org, 1, SEALED),), needed=True)

    def put(connection: Any) -> Any:
        return orgowned.put_item(
            connection,
            org=UUID(studio.org),
            user=UUID(person.id),
            transfer_id=UUID(job),
            record_id=UUID(record["header"]["id"]),
            record=record,
            expected_version=expected,
            author=_author(connection, person),
            now=studio.hub.clock(),
            root_key=studio.hub.config.platform_root_key,
            given=given,
        )

    return put


def _renewal(studio: Studio, record: Json, expected: int) -> Any:
    """`records.put_record` of the person's own login by the elected device (the renewal of `PUT /v1/device/...`)."""
    from agent_hub.credentials import records  # noqa: PLC0415

    device = studio.scene.device

    def renew(connection: Any) -> Any:
        key = records.device_key(connection, UUID(device.id))
        author = records.Author(id=UUID(device.id), kind="device", sig_public=key)
        return records.put_record(
            connection,
            owner=UUID(studio.scene.admin.id),
            kind=KIND,
            record=record,
            expected_version=expected,
            author=author,
            now=studio.hub.clock(),
            root_key=studio.hub.config.platform_root_key,
        )

    return renew


def _rotation(studio: Studio, epoch: int, record_list: list[Json]) -> Any:
    """`orgowned.rotate_org` of the organization's key to `epoch` by the scene's admin."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    scene = studio.scene
    wraps = [studio.wrap(scene.admin, epoch, reader) for reader in (scene.device, scene.other_device, scene.admin)]

    def rotate(connection: Any) -> Any:
        return orgowned.rotate_org(
            connection,
            org=UUID(studio.org),
            user=UUID(scene.admin.id),
            author=_author(connection, scene.admin),
            epoch=epoch,
            wraps=wraps,
            record_list=record_list,
            now=studio.hub.clock(),
            root_key=studio.hub.config.platform_root_key,
        )

    return rotate


def _demotion(studio: Studio, person: Any) -> Any:
    """The demotion of `person` as the organization's log writes it: the org row locked (`orgs.append.append_batch`)
    and the member's role changed by the projection (`orgs.projection`), in one transaction."""

    def demote(connection: Any) -> None:
        connection.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (studio.org,))
        connection.execute(
            "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", (studio.org, person.id)
        )

    return demote


def _fail_item(studio: Studio, person: Any, job: str, record_id: str) -> Any:
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    def fail(connection: Any) -> Any:
        return orgowned.fail_item(
            connection,
            org=UUID(studio.org),
            user=UUID(person.id),
            transfer_id=UUID(job),
            record_id=UUID(record_id),
            reason="stopped",
            now=studio.hub.clock(),
        )

    return fail


@pytest.mark.parametrize("write", ["start", "item", "failure"])
def test_a_demotion_committed_while_a_transfer_write_waited_refuses_it(desk: Any, write: str) -> None:
    """Review 2 of #2266 at 64ec091: the admin right is checked again under the owners' locks
    (`orgowned._lock_owners`). A demotion of the job's starter holds the organization's row and commits while the
    start, the item's write or its failure waits on it (shown in `pg_locks`): the write is refused, and the record's
    owner and the item's state are as before."""
    from agent_hub.errors import HubError  # noqa: PLC0415

    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    record_id = _own(studio, second)
    job = None if write == "start" else _job(studio, second, "to_org", record_id)
    if job is None:
        waiting = _start(studio, second, UUID(uuid7()), record_id)
    elif write == "item":
        waiting = _put_item(studio, second, job, _record(studio, second, version=2, record_id=record_id), 1)
    else:
        waiting = _fail_item(studio, second, job, record_id)
    result = _concurrent(studio, _demotion(studio, second), waiting, waits_on=OWNER_RELATIONS)
    assert isinstance(result, HubError)
    assert result.code in ("forbidden", "not_found")
    assert _owner(studio, record_id) == [(second.id, "user", True, 1)]
    items = studio.rows("SELECT state FROM hub.subscription_transfer_item WHERE credential_id = %s", record_id)
    assert items == ([] if job is None else [("pending",)])


def test_a_rotation_that_waited_for_a_demotion_of_its_admin_is_refused(desk: Any) -> None:
    """`orgowned.rotate_org` checks the admin right again under the organization's lock: a demotion of the rotating
    admin holds the organization's row and commits while the rotation waits behind it, and the rotation is refused -
    the epoch stays."""
    from agent_hub.errors import HubError  # noqa: PLC0415
    from agent_hub.wraps.rules import cred_epoch  # noqa: PLC0415

    studio = Studio(desk)
    _first_key(studio)
    result = _concurrent(
        studio, _demotion(studio, studio.scene.admin), _rotation(studio, 2, []), waits_on=OWNER_RELATIONS
    )
    assert isinstance(result, HubError)
    assert result.code in ("forbidden", "not_found")
    with studio.hub.pool.connection() as connection:
        assert cred_epoch(connection, studio.org) == 1


def test_a_device_that_may_not_write_for_the_organization_takes_no_lock_of_it(desk: Any) -> None:
    """`PUT /v1/device/credentials/{org}/...` checks the writer before it takes the owner's lock: a device that does
    not hold the organization's key is refused `403` at once while another transaction holds the organization's row -
    it never waits on that row (nothing waits behind it in `pg_locks`), so no device stalls the writes of an owner it
    may not write for."""
    import threading  # noqa: PLC0415

    studio = Studio(desk)
    _first_key(studio)
    stranger = desk.stranger_device()
    record = _record(studio, stranger)
    answers: list[Any] = []

    def write() -> None:
        body = {"record": record, "expected_version": 0, "request_id": str(uuid7())}
        answers.append(desk.client(stranger).put(f"/v1/device/credentials/{studio.org}/{KIND}", json=body))

    with storing(studio.hub.pool) as connection:
        connection.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (studio.org,))
        mine = connection.info.backend_pid
        writer = threading.Thread(target=write)
        writer.start()
        writer.join(timeout=10)
        assert not writer.is_alive(), "the refused device waited on the organization's row"
        waiting = connection.execute(
            "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation WHERE l.locktype = 'tuple'"
            " AND c.relname = 'org' AND l.pid <> %s",
            (mine,),
        ).fetchone()
        assert waiting == (0,)
    [answer] = answers
    assert answer.status_code == 403


def test_a_device_write_that_waited_for_a_demotion_of_the_requesting_admin_is_refused(desk: Any) -> None:
    """The device's write of the organization's record answering an admin's `program.login`
    (`PUT /v1/device/credentials/{org}/openai_subscription`) is authorized under the owner's lock
    (`writer` first, then `records.lock_owner`, then the writer, the request and its admin again): a demotion of the
    requesting admin holds the organization's row and commits while the write waits behind it (shown in `pg_locks`),
    and the write is refused - no record of the organization is stored."""
    import threading  # noqa: PLC0415
    import time  # noqa: PLC0415

    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    request_id = _login(studio, second)
    record = _record(studio, scene.device)
    answers: list[Any] = []
    writer = threading.Thread(target=lambda: answers.append(_store(studio, record, 0, request_id=request_id)))
    with storing(studio.hub.pool) as connection:
        _demotion(studio, second)(connection)
        mine = connection.info.backend_pid
        writer.start()
        deadline = time.monotonic() + 10
        while True:
            with studio.hub.pool.connection() as watch:
                waiting = watch.execute(
                    "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                    " JOIN pg_stat_activity a ON a.pid = l.pid WHERE l.locktype = 'tuple' AND c.relname = 'org'"
                    " AND l.pid <> %s AND a.wait_event_type = 'Lock'",
                    (mine,),
                ).fetchone()
            if waiting is not None and int(waiting[0]) > 0:
                break
            assert time.monotonic() < deadline, "the device's write never waited on the organization's row"
            time.sleep(0.005)
        assert answers == []
    writer.join(10)
    [answer] = answers
    assert answer.status_code == 403
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s AND kind = %s", studio.org, KIND) == [
        (0,)
    ]


def test_a_deletion_that_waited_for_a_transfer_of_its_record_is_refused(desk: Any) -> None:
    """Review 2 of #2266 at 64ec091 (a risk before this pull request): `DELETE /v1/subscriptions/{id}` authorizes the
    deletion for the owner it read (`orgowned.manageable`) before the owner's lock. A transfer that moves the record to
    the organization commits while the deletion waits on that lock (shown in `pg_locks`): the deletion finds the record
    under another owner and is `404 not_found` (`records.delete_identity` deletes only for the authorized owner) - the
    moved record stays."""
    from agent_hub.credentials import records  # noqa: PLC0415
    from agent_hub.errors import HubError  # noqa: PLC0415
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _further(studio, admin)
    job = _job(studio, admin, "to_org", record_id, "domain=example.com")
    moved = studio.desk.record(
        studio.org_actor,
        "claude_subscription",
        version=2,
        epoch=1,
        author=admin,
        key=studio.org_key(1),
        body={"kind": "oauth_login"},
        record_id=record_id,
    )

    def delete(connection: Any) -> Any:
        identity = orgowned.manageable(connection, UUID(record_id), UUID(admin.id), enabled=True, programs=True)
        actor = records.Author(id=UUID(admin.id), kind="user", sig_public=b"")
        return records.delete_identity(
            connection, identity, actor=actor, now=studio.hub.clock(), root_key=studio.hub.config.platform_root_key
        )

    result = _concurrent(studio, _put_item(studio, admin, job, moved, 1), delete, waits_on=OWNER_RELATIONS)
    assert isinstance(result, HubError)
    assert result.code == "not_found"
    assert studio.rows("SELECT owner_kind, version FROM hub.credential WHERE id = %s", record_id) == [("org", 2)]


@pytest.mark.parametrize("first", ["renewal", "item"])
def test_an_item_and_a_renewal_of_its_login_wait_for_each_other_and_check_again(desk: Any, first: str) -> None:
    """The item's write and the renewal of the login (`records.put_record`) both take the person's lock before the
    record's: whichever runs second waits and then reads the record again - an item after a renewal is
    `version_conflict` (the client seals the renewed version), a renewal after the move finds no own record to renew.
    Never a deadlock, never two copies."""
    from agent_hub.errors import HubError  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    _online(studio, studio.scene.device)
    renewed = studio.desk.record(admin, KIND, author=studio.scene.device, version=2, record_id=record_id)
    item = _put_item(studio, admin, job, _record(studio, admin, version=2, record_id=record_id), 1)
    if first == "renewal":
        result = _concurrent(studio, _renewal(studio, renewed, 1), item, waits_on=OWNER_RELATIONS)
        assert isinstance(result, HubError)
        assert (result.code, result.detail) == ("version_conflict", {"expected": 2})
        assert _owner(studio, record_id) == [(admin.id, "user", True, 2)]
        sealed = _record(studio, admin, version=3, record_id=record_id)
        assert _item(studio, admin, job, sealed, 2).json() == {"state": "done", "version": 3}
    else:
        result = _concurrent(studio, item, _renewal(studio, renewed, 1), waits_on=OWNER_RELATIONS)
        assert isinstance(result, HubError)
        assert result.code == "version_conflict"
        assert _owner(studio, record_id) == [(studio.org, "org", True, 2)]
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(1,)]


@pytest.mark.parametrize("first", ["rotation", "item"])
def test_an_item_and_a_rotation_of_the_organizations_key_wait_for_each_other_and_check_again(
    desk: Any, first: str
) -> None:
    """The rotation of the organization's key (`orgowned.rotate_org`) takes the organization's lock before its records,
    the item both owners' locks first: the second one waits and checks again - an item sealed under the epoch the
    rotation replaced is refused and moves nothing (sealed under the new epoch it moves), and a rotation that lists
    the organization's records without the login the item just moved is `version_conflict`."""
    from agent_hub.errors import HubError  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    item = _put_item(studio, admin, job, _record(studio, admin, version=2, record_id=record_id), 1)
    if first == "rotation":
        result = _concurrent(studio, _rotation(studio, 2, []), item, waits_on=OWNER_RELATIONS)
        assert isinstance(result, HubError)
        assert _owner(studio, record_id) == [(admin.id, "user", True, 1)]
        sealed = _record(studio, admin, version=2, record_id=record_id, epoch=2)
        assert _item(studio, admin, job, sealed, 1).json() == {"state": "done", "version": 2}
    else:
        result = _concurrent(studio, item, _rotation(studio, 2, []), waits_on=OWNER_RELATIONS)
        assert isinstance(result, HubError)
        assert result.code == "version_conflict"
        from agent_hub.wraps.rules import cred_epoch  # noqa: PLC0415

        with studio.hub.pool.connection() as connection:
            assert cred_epoch(connection, studio.org) == 1  # the rotation wrote nothing
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(1,)]


def test_items_of_both_directions_take_the_owners_in_one_order(desk: Any) -> None:
    """A move to the organization and a move back of another record of the same person at the same time: both items
    lock the person and the organization in the order of their IDs, whatever their direction, so the second waits for
    the first and both end done - never a deadlock."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    forth, back = _further(studio, admin), _further(studio, admin)
    first = _job(studio, admin, "to_org", back, "domain=example.com")

    def org_sealed(record_id: str, version: int) -> Json:
        return studio.desk.record(
            studio.org_actor,
            "claude_subscription",
            version=version,
            epoch=1,
            author=admin,
            key=studio.org_key(1),
            body={"kind": "oauth_login"},
            record_id=record_id,
        )

    assert _item(studio, admin, first, org_sealed(back, 2), 1).json() == {"state": "done", "version": 2}
    to_org = _job(studio, admin, "to_org", forth, "domain=example.com")
    to_user = _job(studio, admin, "to_user", back, f"back={first}")
    returned = studio.desk.record(admin, "claude_subscription", record_id=back, version=3, body={"kind": "oauth_login"})
    towards = _put_item(studio, admin, to_org, org_sealed(forth, 2), 1)
    # the second item waits on an owner's row (`hub.principal` or `hub.org`), never on the other item's record
    result = _concurrent(studio, towards, _put_item(studio, admin, to_user, returned, 2), waits_on=OWNER_RELATIONS)
    assert result.version == 3
    owners = studio.rows("SELECT id::text, owner_kind FROM hub.credential WHERE id = ANY(%s::uuid[])", [forth, back])
    assert sorted(owners) == sorted([(forth, "org"), (back, "user")])


# --- findings 5 and 6 of the second review of #2302: one record per login request, the order of done moves ---------


IN_USE = (409, {"error": "conflict", "detail": {"reason": "in_use"}})
"""The answer to an item of a login whose former owner has an open login request (`orgowned.LOGIN_OPEN`) or a device a
renewal it may still write (`claims.outstanding`)."""
ITEM_DONE = "UPDATE hub.subscription_transfer_item SET state = 'done' WHERE transfer_id = %s AND credential_id = %s"
"""The item's update to done as the previous hub code writes it, past `orgowned._mark_done`."""


def _previous_hub_item(studio: Studio, job: str, record_id: str) -> str | None:
    """The previous hub code's update of the item to done in its own transaction: the constraint name of the trigger's
    refusal, None when it was written."""
    try:
        with storing(studio.hub.pool) as connection:
            connection.execute(ITEM_DONE, (UUID(job), UUID(record_id)))
    except psycopg.errors.CheckViolation as error:
        return error.diag.constraint_name
    return None


def _expire(studio: Studio, person: Any) -> int:
    """The expiry job's pass for `person`'s requests, an hour after their expiry (`requests.store.expire_due`)."""
    with storing(studio.hub.pool) as connection:
        return expire_due(connection, studio.hub.clock() + timedelta(hours=1), user_id=UUID(person.id))


def test_a_bound_login_never_moves_while_its_request_is_open(desk: Any) -> None:
    """Review 2 of #2325 at edf46f23, finding 2: the device's write of version 2 answering the person's
    `program.login` commits through this hub, which binds the request to the record (`requests.store.bind_record`), and
    its answer is lost. The previous hub code never checks a binding, so a repeat it serves after a move could store a
    fresh record for the former owner's empty slot. While the request is open, every move of the login is refused - the
    item through the endpoint with `409 conflict` (`in_use`), the previous hub code's item write by the trigger
    `subscription_transfer_item_login_open` - and the record stays the person's. Once the request has expired, the move
    goes through, and no write of the request lands any more - the repeat of the same bytes and the write for the empty
    slot alike are `403`, the check every hub version makes (`authorizes_write`): one record, the organization's."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    record_id = _own(studio, second)
    request_id = _request(desk, second, scene.device, "program.login", body=LOGIN_BODY)
    client = desk.client(scene.device)
    written = desk.record(second, KIND, author=scene.device, version=2, record_id=record_id, body=PROGRAM_LOGIN)
    assert _device_put(client, second, written, 1, request_id).json() == {"version": 2}
    assert _binding(studio, request_id) == [(record_id,)]
    job = _job(studio, second, "to_org", record_id)
    moved = _record(studio, second, version=3, record_id=record_id)
    refused = _item(studio, second, job, moved, 2)
    assert (refused.status_code, refused.json()) == IN_USE
    assert _previous_hub_item(studio, job, record_id) == "subscription_transfer_item_login_open"
    assert _owner(studio, record_id) == [(second.id, "user", True, 2)]
    assert _expire(studio, second) == 1
    assert _item(studio, second, job, moved, 2).json() == {"state": "done", "version": 3}
    assert _device_put(client, second, written, 1, request_id).status_code == 403
    fresh = desk.record(second, KIND, author=scene.device, version=1, body=PROGRAM_LOGIN)
    assert _device_put(client, second, fresh, 0, request_id).status_code == 403
    assert studio.rows("SELECT id::text, owner_kind FROM hub.credential WHERE kind = %s", KIND) == [(record_id, "org")]


def test_an_open_login_request_of_the_organization_holds_the_way_back(desk: Any) -> None:
    """The same in the other direction: an admin's `program.login` of the organization writes the organization's
    record (moved there from the admin) and stays open; the way back of the record to the admin is refused while it is
    open (`in_use`) and goes through once it expired, and the request's write for the organization's empty slot is
    refused (`403`) - nothing is created under the organization."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    record_id = _own(studio, second)
    job = _job(studio, second, "to_org", record_id)
    assert _item(studio, second, job, _record(studio, second, version=2, record_id=record_id), 1).status_code == 200
    request_id = _login(studio, second)
    written = _record(studio, scene.device, version=3, record_id=record_id)
    assert _store(studio, written, 2, request_id=request_id).json() == {"version": 3}
    back = _job(studio, second, "to_user", record_id, f"back={job}")
    returned = studio.desk.record(second, KIND, record_id=record_id, version=4, body=PROGRAM_LOGIN)
    held = _item(studio, second, back, returned, 3)
    assert (held.status_code, held.json()) == IN_USE
    assert _expire(studio, second) == 1
    assert _item(studio, second, back, returned, 3).json() == {"state": "done", "version": 4, **NO_LOGIN}
    assert _store(studio, _record(studio, scene.device), 0, request_id=request_id).status_code == 403
    assert studio.rows("SELECT id::text, owner_kind FROM hub.credential WHERE kind = %s", KIND) == [(record_id, "user")]


def _asked(studio: Studio, person: Any, kind: str, record_id: str | None = None) -> str:
    """A login request of either program: the organization's, naming its record `record_id`, or without one the
    person's own; the request's ID."""
    desk, device = studio.desk, studio.scene.device
    if record_id is None:
        if kind == KIND:
            return _request(desk, person, device, "program.login", body=LOGIN_BODY)
        return _request(desk, person, device, "claude.login")
    if kind == KIND:
        return _login(studio, person)
    body = {"mode": "automatic", "subscription_id": record_id}
    envelope = desk.request(person, device, "claude.login", body=body)
    sent = person.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    return str(envelope["header"]["id"])


def _sealed(studio: Studio, author: Any, kind: str, record_id: str, version: int) -> Json:
    """A version of the organization's record of `kind`."""
    return studio.desk.record(
        studio.org_actor,
        kind,
        version=version,
        epoch=1,
        author=author,
        key=studio.org_key(1),
        body=PROGRAM_LOGIN,
        record_id=record_id,
    )


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_the_login_of_the_own_sessions_moves_and_comes_back_for_either_program(desk: Any, kind: str) -> None:
    """ADR-1882 as amended on 2026-12-29: the person's primary record of either program moves to the organization by the
    same steps. An open login request of the former owner holds it up (`in_use`) in both directions, for the first
    program by the hub (`orgowned._login_open`), for the second by the trigger `LOGIN_OPEN`; once it expired, the move
    goes through. At the organization it is a primary record of the second program alone (`ORG_PRIMARY_KINDS`); back at
    the person it is the login of the own sessions again."""
    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    program_device(desk, studio.scene.device)
    own = desk.record(second, kind, body=PROGRAM_LOGIN)
    record_id, mine = str(own["header"]["id"]), f"/v1/me/credentials/{kind}"
    assert second.browser.put(mine, json={"record": own, "expected_version": 0}).status_code == 200
    assert _owner(studio, record_id) == [(second.id, "user", True, 1)]
    _asked(studio, second, kind)
    job, moved = _job(studio, second, "to_org", record_id), _sealed(studio, second, kind, record_id, 2)
    held = _item(studio, second, job, moved, 1)
    assert (held.status_code, held.json()) == IN_USE
    assert _owner(studio, record_id) == [(second.id, "user", True, 1)]
    assert _expire(studio, second) == 1
    assert _item(studio, second, job, moved, 1).json() == {"state": "done", "version": 2}
    assert _owner(studio, record_id) == [(studio.org, "org", kind == KIND, 2)]
    assert second.browser.get(mine).status_code == 404
    _asked(studio, second, kind, record_id)
    back = _job(studio, second, "to_user", record_id, f"back={job}")
    returned = desk.record(second, kind, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    _own_words(studio)
    held = _item(studio, second, back, returned, 2, use=NOBODY)
    assert (held.status_code, held.json()) == IN_USE
    assert _expire(studio, second) == 1
    assert _item(studio, second, back, returned, 2, use=NOBODY).json() == {"state": "done", "version": 3}
    assert _owner(studio, record_id) == [(second.id, "user", True, 3)]
    assert second.browser.get(mine).json() == {"record": returned}


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_a_claimed_renewal_holds_the_move_up_in_both_directions(desk: Any, kind: str) -> None:
    """A device that claimed a renewal may hold the only new refresh token, also hours before the expiry (a renewal
    after a `401`), and could store it nowhere after the move: the item waits (`in_use`) while that claim allows a write
    (`claims.outstanding`), for either program, to the organization and back. It moves once the device gave the claim
    back, or once the claim is too old for a write; the claim of an earlier login holds nothing up."""
    studio = Studio(desk)
    # the devices of the workgroup write for its writer, never for the scene's admin, who only inherits it
    admin, device = studio.promote(studio.scene.writer), studio.scene.device
    _first_key(studio, admin)
    own = desk.record(admin, kind, body=PROGRAM_LOGIN)
    record_id = str(own["header"]["id"])
    stored = admin.browser.put(f"/v1/me/credentials/{kind}", json={"record": own, "expected_version": 0})
    assert stored.status_code == 200, stored.text

    def claimed(by: Any, version: int) -> UUID:
        with storing(studio.hub.pool) as connection:
            now = studio.hub.clock()
            claim = claims.take(connection, record=UUID(record_id), device=UUID(by.id), version=version, now=now)
        assert claim is not None
        return claim

    claim = claimed(device, 1)
    job, moved = _job(studio, admin, "to_org", record_id), _sealed(studio, admin, kind, record_id, 2)
    held = _item(studio, admin, job, moved, 1)
    assert (held.status_code, held.json()) == IN_USE
    assert _owner(studio, record_id) == [(admin.id, "user", True, 1)]
    with storing(studio.hub.pool) as connection:
        claims.give_back(connection, owner=UUID(admin.id), record=UUID(record_id), device=UUID(device.id), claim=claim)
    assert _item(studio, admin, job, moved, 1).json() == {"state": "done", "version": 2}
    # the way back: the claim of the login before it does not count, the one of the stored login does
    studio.execute("UPDATE hub.renewal_claim SET claimed_at = %s", studio.hub.clock())
    claims_of = "SELECT version FROM hub.renewal_claim WHERE credential_id = %s"
    assert studio.rows(claims_of, record_id) == [(1,)]
    back = _job(studio, admin, "to_user", record_id, f"back={job}")
    returned = desk.record(admin, kind, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    claimed(device, 2)
    held = _item(studio, admin, back, returned, 2, use=NOBODY)
    assert (held.status_code, held.json()) == IN_USE
    assert _owner(studio, record_id) == [(studio.org, "org", kind == KIND, 2)]
    studio.execute("UPDATE hub.renewal_claim SET claimed_at = %s", studio.hub.clock() - claims.FINISH)
    # no device here announced `subscriptions.own_words`, and the item does not say it: it stays a further one
    assert _item(studio, admin, back, returned, 2, use=NOBODY).json() == {"state": "done", "version": 3, **NO_LOGIN}
    assert _owner(studio, record_id)[0][:2] == (admin.id, "user")


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
@pytest.mark.parametrize("opens", [True, False], ids=["valid-certification", "older-certification"])
def test_a_renewal_opened_again_holds_the_move_up_for_a_limited_time(desk: Any, kind: str, *, opens: bool) -> None:
    """A renewal the hub opened again (`hub.renewal_handover.reopened`) may be the only copy of the new refresh token,
    and its executor drops it once the record is another owner's: the item waits as for a claim, at most as long
    (`claims.reopened_waits`). A copy its executor cannot open any more, of a sender that may hand no renewal over
    (here a device of the organization), holds nothing up."""
    studio = Studio(desk)
    admin, device = studio.promote(studio.scene.writer), studio.scene.device
    executor, seq = desk.fleet.platform_device()
    _first_key(studio, admin)
    own = desk.record(admin, kind, body=PROGRAM_LOGIN)
    record_id, now = str(own["header"]["id"]), studio.hub.clock()
    stored = admin.browser.put(f"/v1/me/credentials/{kind}", json={"record": own, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    studio.execute(
        "INSERT INTO hub.renewal_handover (id, device_id, executor_id, executor_seq, subscription_id, owner_id,"
        " base_version, sealed, sig, created_at, kind, generation, generation_sig, confirmed_at, confirmed_by, outcome,"
        " confirmed_generation, reopened, reopened_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, 'gone', %s, true, %s)",
        *(uuid7(), device.id, executor.id, seq if opens else seq - 1, record_id, admin.id),
        *(b"\x00" * 64, b"\x00" * 64, now, kind, "0" * 64, b"\x00" * 64, now, executor.id, "0" * 64, now),
    )
    job, moved = _job(studio, admin, "to_org", record_id), _sealed(studio, admin, kind, record_id, 2)
    if opens:
        held = _item(studio, admin, job, moved, 1)
        assert (held.status_code, held.json()) == IN_USE
        studio.execute("UPDATE hub.renewal_handover SET reopened_at = %s", now - claims.FINISH)
    assert _item(studio, admin, job, moved, 1).json() == {"state": "done", "version": 2}


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
@pytest.mark.parametrize("direction", ["to_org", "to_user"])
def test_a_claim_of_a_device_that_may_not_write_any_more_holds_no_move_up(desk: Any, direction: str, kind: str) -> None:
    """Follow-up to #4174: a lost device never gives its claim back. Once it left the workgroup it may write nothing for
    the owner, so no renewal of it can still arrive (`claims.outstanding`, `may_write`), in both directions."""
    studio = Studio(desk)
    person, device = studio.promote(studio.scene.writer), studio.scene.device
    _first_key(studio, person)
    own = desk.record(person, kind, body=PROGRAM_LOGIN)
    record_id, version = str(own["header"]["id"]), 1
    stored = person.browser.put(f"/v1/me/credentials/{kind}", json={"record": own, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    job, moved = _job(studio, person, "to_org", record_id), _sealed(studio, person, kind, record_id, 2)
    use: Json = {"pool": False, "orgs": [studio.org]}
    if direction == "to_user":
        assert _item(studio, person, job, moved, 1, use=use).json() == {"state": "done", "version": 2}
        job, version, use = _job(studio, person, "to_user", record_id, f"back={job}"), 2, NOBODY
        moved = desk.record(person, kind, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    with storing(studio.hub.pool) as connection:
        now = studio.hub.clock()
        assert claims.take(connection, record=UUID(record_id), device=UUID(device.id), version=version, now=now)
    held = _item(studio, person, job, moved, version, use=use)
    assert (held.status_code, held.json()) == IN_USE
    _unassign(studio)
    # its members read the account's address under the new epoch of the organization's key
    named: Json = {"address": own_address(), "addresses": [org_address(studio.org, 2)]}
    done = _item(studio, person, job, moved, version, use=use, **named)
    assert (done.status_code, done.json()["state"]) == (200, "done"), done.text


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
@pytest.mark.parametrize("primary", [True, False])
@pytest.mark.parametrize(
    ("renewed", "other_first", "held"),
    [(True, True, False), (False, True, True), (True, False, True)],
    ids=["a renewal ends the older claim", "a mark ends none", "a newer claim stays"],
)
def test_a_stored_renewal_ends_the_older_claims_of_other_devices(
    desk: Any, *, renewed: bool, other_first: bool, held: bool, primary: bool, kind: str
) -> None:
    """Follow-up to #4174: a device that is gone claimed a renewal and never gave it back; after `claims.UNANSWERED`
    another one renewed the login. The provider took the refresh token from that one, so the first got no login and
    holds no move up. Only the device can say so (`renewed`): the mark of a refused renewal is the same write, and a
    claim made after the writer's own may still bring a login."""
    studio = Studio(desk)
    person, device, other = studio.promote(studio.scene.writer), studio.scene.device, studio.scene.other_device
    _first_key(studio, person)
    own = desk.record(person, kind, body=PROGRAM_LOGIN)
    record_id = str(own["header"]["id"])
    path = f"/v1/me/credentials/{kind}" if primary else f"/v1/subscriptions/{record_id}"
    stored = person.browser.put(path, json={"record": own, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    now = studio.hub.clock()
    with storing(studio.hub.pool) as connection:
        for by, at in ((other if other_first else device, now - 2 * claims.UNANSWERED), (None, now)):
            claimant = by or (device if other_first else other)
            assert claims.take(connection, record=UUID(record_id), device=UUID(claimant.id), version=1, now=at)
    written = desk.record(person, kind, record_id=record_id, version=2, author=device, body=PROGRAM_LOGIN)
    said = {"renewed": True} if renewed else {}
    if primary:
        answer = _renew(desk.client(device), person, written, 1, **said)
    else:
        body = {"owner_id": person.id, "record": written, "expected_version": 1, **said}
        answer = desk.client(device).put(f"/v1/device/subscriptions/{record_id}", json=body)
    assert (answer.status_code, answer.json()) == (200, {"version": 2}), answer.text
    kept = studio.rows("SELECT device_id::text, version FROM hub.renewal_claim WHERE credential_id = %s", record_id)
    assert dict(kept) == {device.id: 1, other.id: 2 if held else 1}
    job = _job(studio, person, "to_org", record_id)
    moved = _item(studio, person, job, _sealed(studio, person, kind, record_id, 3), 2)
    assert (moved.status_code, moved.json()) == (IN_USE if held else (200, {"state": "done", "version": 3}))


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_only_a_renewal_says_that_the_provider_renewed_the_login(desk: Any, kind: str) -> None:
    """`renewed` beside a request, or beside the address of a login the platform made itself, is refused with its
    pointer, at both writes of a device and before anything is stored."""
    scene, unchecked = desk.scene, {"contract": False}
    record = desk.record(scene.writer, kind, author=scene.device, body=PROGRAM_LOGIN)
    record_id, client = record["header"]["id"], desk.client(scene.device)
    body = {"record": record, "expected_version": 0, "renewed": True, "request_id": uuid7()}
    for path, extra in (
        (f"/v1/device/credentials/{scene.writer.id}/{kind}", {}),
        (f"/v1/device/subscriptions/{record_id}", {"owner_id": scene.writer.id}),
    ):
        refused = client.put(path, json={**body, **extra}, extensions=unchecked)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
        assert refused.json()["detail"] == {"pointers": ["/renewed"]}
    assert desk.world.rows("SELECT id FROM hub.credential WHERE id = %s", record_id) == []


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_a_claim_of_an_earlier_login_holds_no_move_up(desk: Any, kind: str) -> None:
    """A login of the person ends every claim of the login before it: the record moves at once."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    mine, first = f"/v1/me/credentials/{kind}", desk.record(admin, kind, body=PROGRAM_LOGIN)
    record_id = str(first["header"]["id"])
    assert admin.browser.put(mine, json={"record": first, "expected_version": 0}).status_code == 200
    with storing(studio.hub.pool) as connection:
        record, device, now = UUID(record_id), UUID(studio.scene.device.id), studio.hub.clock()
        assert claims.take(connection, record=record, device=device, version=1, now=now) is not None
    login = desk.record(admin, kind, record_id=record_id, version=2, body=PROGRAM_LOGIN)
    assert admin.browser.put(mine, json={"record": login, "expected_version": 1}).status_code == 200
    job = _job(studio, admin, "to_org", record_id)
    done = _item(studio, admin, job, _sealed(studio, admin, kind, record_id, 3), 2)
    assert done.json() == {"state": "done", "version": 3}, done.text


@pytest.mark.parametrize(
    ("kind", "words", "kept"),
    [
        ("claude_subscription", False, True),
        ("claude_subscription", True, False),
        ("claude_subscription", None, False),
        (KIND, False, True),
        (KIND, True, True),
        (KIND, None, False),
    ],
)
def test_the_way_back_while_a_device_of_the_person_is_older(
    desk: Any, kind: str, words: bool | None, kept: bool
) -> None:
    """A runner without `subscriptions.own_words` takes a primary record of the first program with a name, a note or a
    use for a further one, and none of the second program. So the device counts only there, and not when the client says
    that the body holds none of them (`own_words`): the login is the one of the own sessions again, for either program.
    An older client does not say it and names the empty use of a record that is only measured as well, so the device
    counts for both programs then.
    Where it stays a further one the answer says that the own sessions have no login, a repeat as well.
    Red before: either program lost the login while one device was older, and nothing said so."""
    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    own = desk.record(second, kind, body=PROGRAM_LOGIN)
    record_id, mine = str(own["header"]["id"]), f"/v1/me/credentials/{kind}"
    assert second.browser.put(mine, json={"record": own, "expected_version": 0}).status_code == 200
    job = _job(studio, second, "to_org", record_id)
    assert _item(studio, second, job, _sealed(studio, second, kind, record_id, 2), 1).status_code == 200
    _own_words(studio)
    studio.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", OWN_WORDS, studio.scene.device.id
    )
    back = _job(studio, second, "to_user", record_id, f"back={job}")
    body = {**PROGRAM_LOGIN, "name": "Mine"} if words else PROGRAM_LOGIN
    returned = desk.record(second, kind, record_id=record_id, version=3, body=body)
    said = {} if words is None else {"own_words": words}
    done = {"state": "done", "version": 3, **({} if kept else NO_LOGIN)}
    for _repeat in range(2):
        answer = _item(studio, second, back, returned, 2, use=NOBODY, **said)
        assert answer.json() == done, answer.text
    assert _owner(studio, record_id) == [(second.id, "user", kept, 3)]
    assert second.browser.get(mine).status_code == (200 if kept else 404)


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_a_login_that_comes_back_for_others_says_that_the_own_sessions_have_none(desk: Any, kind: str) -> None:
    """A use that names somebody keeps the record a further one for either program, and the answer says that the
    person's own sessions have no login of the kind. `own_words` goes only with a record."""
    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    own = desk.record(second, kind, body=PROGRAM_LOGIN)
    record_id, mine = str(own["header"]["id"]), f"/v1/me/credentials/{kind}"
    assert second.browser.put(mine, json={"record": own, "expected_version": 0}).status_code == 200
    job = _job(studio, second, "to_org", record_id)
    assert _item(studio, second, job, _sealed(studio, second, kind, record_id, 2), 1).status_code == 200
    _own_words(studio)
    back = _job(studio, second, "to_user", record_id, f"back={job}")
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{back}/items/{record_id}"
    refused = second.browser.put(url, json={"failed": "unreadable", "own_words": True})
    assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/own_words"]})
    use = {"pool": False, "orgs": [studio.org]}
    returned = desk.record(second, kind, record_id=record_id, version=3, body={**PROGRAM_LOGIN, "use": use})
    answer = _item(studio, second, back, returned, 2, use=use, own_words=True)
    assert answer.json() == {"state": "done", "version": 3, **NO_LOGIN}, answer.text
    assert _owner(studio, record_id) == [(second.id, "user", False, 3)]


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_a_login_request_of_someone_else_holds_no_move_up(desk: Any, kind: str) -> None:
    """The guard reads the requests of the former owner alone: an open login of another person, and one of the
    organization while a person's record moves there, leave the move as it is."""
    studio = Studio(desk)
    admin, second = studio.scene.admin, studio.promote(studio.scene.writer)
    _first_key(studio, second)
    program_device(desk, studio.scene.device)
    own = desk.record(admin, kind, body=PROGRAM_LOGIN)
    record_id = str(own["header"]["id"])
    stored = admin.browser.put(f"/v1/me/credentials/{kind}", json={"record": own, "expected_version": 0})
    assert stored.status_code == 200, stored.text
    _asked(studio, second, kind)
    _asked(studio, admin, kind, uuid7())
    job = _job(studio, admin, "to_org", record_id)
    moved = _item(studio, admin, job, _sealed(studio, admin, kind, record_id, 2), 1)
    assert moved.json() == {"state": "done", "version": 2}, moved.text


@pytest.mark.parametrize("kind", ["claude_subscription", KIND])
def test_a_login_that_comes_back_beside_a_newer_one_is_a_further_one(desk: Any, kind: str) -> None:
    """The person logged the own sessions in again while the former login served the organization: that newer record
    stays the one of the own sessions, and the one that comes back is a further record, for either program."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    mine = f"/v1/me/credentials/{kind}"
    first, newer = (desk.record(admin, kind, body=PROGRAM_LOGIN) for _ in range(2))
    record_id, newer_id = str(first["header"]["id"]), str(newer["header"]["id"])
    assert admin.browser.put(mine, json={"record": first, "expected_version": 0}).status_code == 200
    job = _job(studio, admin, "to_org", record_id)
    assert _item(studio, admin, job, _sealed(studio, admin, kind, record_id, 2), 1).status_code == 200
    assert admin.browser.put(mine, json={"record": newer, "expected_version": 0}).status_code == 200
    back = _job(studio, admin, "to_user", record_id, f"back={job}")
    returned = desk.record(admin, kind, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    assert _item(studio, admin, back, returned, 2, use=NOBODY).json() == {"state": "done", "version": 3}
    assert _owner(studio, record_id) == [(admin.id, "user", False, 3)]
    assert _owner(studio, newer_id) == [(admin.id, "user", True, 1)]
    assert admin.browser.get(mine).json() == {"record": newer}


OTHER_RECORD = (400, {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}})
"""The answer to a login's write that names another record than the one its request is bound to (`bind_record`)."""
BOUND_IN_ROW = "UPDATE hub.device_request SET credential_id = %s WHERE id = %s"
"""A binding in the request's own row, as the hub of #2325 and the previous hub code write it."""


def _binding(studio: Studio, request_id: str) -> list[tuple[Any, ...]]:
    """The binding of a login request in `hub.request_binding` (migration `20261224005232_request_binding`)."""
    return studio.rows("SELECT credential_id::text FROM hub.request_binding WHERE request_id = %s", request_id)


def test_a_login_write_binds_its_request_outside_the_request_row(desk: Any) -> None:
    """The write of the organization's record answering an admin's `program.login` binds the request in
    `hub.request_binding` and leaves the request's row as it was (`device_request.credential_id` stays NULL): the
    write takes no lock on it. A repeat of the same write is answered with the stored version and keeps the binding."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    request_id = _login(studio, second)
    record = _record(studio, scene.device)
    assert _store(studio, record, 0, request_id=request_id).json() == {"version": 1}
    assert _binding(studio, request_id) == [(record["header"]["id"],)]
    assert studio.rows("SELECT credential_id FROM hub.device_request WHERE id = %s", request_id) == [(None,)]
    assert _store(studio, record, 0, request_id=request_id).json() == {"version": 1}
    assert _binding(studio, request_id) == [(record["header"]["id"],)]


@pytest.mark.parametrize("where", ["table", "row"])
def test_a_login_request_bound_to_another_record_writes_nothing(desk: Any, where: str) -> None:
    """`requests.store.bind_record` stays the hub's second guard: a `program.login` bound to another record (seeded
    here, as no move can pass an open request any more) refuses a write that names a new record
    (`400 request_invalid`, pointer `/record/header/id`), and the write rolls back - no record is stored and the
    binding stays. The binding counts in `hub.request_binding` (`table`) and, written by the hub of #2325 or by the
    previous hub code during the roll-out or after a rollback, in the request's own row (`row`)."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    request_id = _login(studio, second)
    other = uuid7()
    if where == "table":
        studio.execute("INSERT INTO hub.request_binding (request_id, credential_id) VALUES (%s, %s)", request_id, other)
    else:
        studio.execute(BOUND_IN_ROW, other, request_id)
    refused = _store(studio, _record(studio, scene.device), 0, request_id=request_id)
    assert (refused.status_code, refused.json()) == OTHER_RECORD
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(0,)]
    assert _binding(studio, request_id) == ([(other,)] if where == "table" else [])


def _waiting_backend(studio: Studio, mine: int, timeout: float = 10.0) -> list[int]:
    """The backend other than `mine` that waits on a lock (`pg_stat_activity.wait_event_type` `Lock`), as the list
    `_lock_wait` reads; fails when none waits within `timeout`."""
    deadline = time.monotonic() + timeout
    while True:
        with studio.hub.pool.connection() as watch:
            found = watch.execute(
                "SELECT pid FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
                " AND pid <> %s",
                (mine,),
            ).fetchall()
        if found:
            return [int(found[0][0])]
        assert time.monotonic() < deadline, "no other transaction waited on a lock"
        time.sleep(0.005)


def test_two_writes_of_one_login_request_are_serialized_by_the_owners_lock(desk: Any) -> None:
    """Two writes of one `program.login` never bind at once: the first one's transaction holds the organization's
    row (`records.lock_owner`, the first lock of every write) and binds its record, uncommitted; the second write -
    another record for the slot the first one has not filled yet - waits on the organization's row, never on the
    binding's key or on the request's row, and once the first one commits it finds the request bound to the first
    record and is refused (`400`, `/record/header/id`). No deadlock: the second write held nothing while it waited."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    request_id = _login(studio, second)
    first, answers = uuid7(), []
    writer = threading.Thread(
        target=lambda: answers.append(_store(studio, _record(studio, scene.device), 0, request_id=request_id))
    )
    with storing(studio.hub.pool) as connection:
        connection.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (UUID(studio.org),))
        assert request_store.bind_record(connection, UUID(request_id), first)
        writer.start()
        held = _lock_wait(studio, _waiting_backend(studio, connection.info.backend_pid))
        assert "hub.org" in held, held
        assert not held & {"hub.request_binding", "hub.device_request"}, held
        assert answers == []
    writer.join(10)
    [answer] = answers
    assert (answer.status_code, answer.json()) == OTHER_RECORD
    assert _binding(studio, request_id) == [(first,)]
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(0,)]


def test_two_writers_of_the_organization_never_deadlock_on_its_row(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2401 at 4f20202b, finding 2: two writes of the organization's record both pass the preliminary
    writer check before either takes the organization's row `FOR NO KEY UPDATE` (`records.lock_owner`, held at a
    barrier until both arrived). The preliminary check reads the organization without a lock, so neither holds its
    row shared and no deadlock arises (a read `FOR SHARE` there would deadlock both upgrades): one write is stored,
    the other one waits for it on the organization's row (`_lock_wait`), checks the writer and the request again
    under the lock and is refused as a stale version."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    request_id = _login(studio, second)
    arrived, release = threading.Barrier(2, timeout=10), threading.Event()
    calls, deadlocks, answers = [0], [], []
    winner: list[int] = []
    # one record of the client, sealed anew by each write: another ID would be refused before the version is compared
    record_id = uuid7()
    guard, lock_owner = threading.Lock(), records.lock_owner

    def at_barrier(connection: Any, owner: UUID, owner_kind: str = records.USER) -> None:
        with guard:
            calls[0] += 1
            first = calls[0] <= 2
        if first:
            arrived.wait()  # both writes passed the preliminary check, holding what it took
        try:
            lock_owner(connection, owner, owner_kind)
        except psycopg.errors.DeadlockDetected:
            deadlocks.append(owner)
            raise
        with guard:
            wins = first and not winner
            if wins:
                winner.append(connection.info.backend_pid)
        if wins:
            release.wait(10)  # held until the other write is seen waiting

    def write() -> None:
        record = _record(studio, scene.device, record_id=record_id)
        answers.append(_store(studio, record, 0, request_id=request_id))

    monkeypatch.setattr(records, "lock_owner", at_barrier)
    writers = [threading.Thread(target=write) for _ in range(2)]
    for writer in writers:
        writer.start()
    deadline = time.monotonic() + 10
    while not winner:
        assert time.monotonic() < deadline, "no write took the organization's row"
        time.sleep(0.005)
    held = _lock_wait(studio, _waiting_backend(studio, winner[0]))
    release.set()
    for writer in writers:
        writer.join(20)
    assert "hub.org" in held, held
    assert deadlocks == []
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    [refused] = [answer.json() for answer in answers if answer.status_code == 409]
    assert refused["error"] == "version_conflict"
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(1,)]


def test_a_login_write_never_waits_for_a_transition_of_its_request(desk: Any) -> None:
    """Review 2 of #2325 at edf46f23, finding 1: a device's response, the expiry, a new request and the job
    `requests.expire` lock request rows and then take the audit lock, while the login's write takes the audit lock
    (`records.put_record`) before it binds. Another transaction holds the request's row as such a transition does,
    and the write is stored while it holds it - the write waits on nothing the transition holds, so the two never
    wait for each other - and the transition then takes the audit lock at once."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    request_id = _login(studio, second)
    record = _record(studio, scene.device)
    answers: list[Any] = []
    writer = threading.Thread(target=lambda: answers.append(_store(studio, record, 0, request_id=request_id)))
    with storing(studio.hub.pool) as connection:
        assert request_store.load(connection, UUID(request_id), lock=True) is not None  # as a transition holds it
        writer.start()
        writer.join(10)
        assert not writer.is_alive(), "the login's write waited for the request's row"
        [answer] = answers
        assert (answer.status_code, answer.json()) == (200, {"version": 1})
        assert connection.execute(TRY_AUDIT_LOCK, (AUDIT_LOCK,)).fetchone() == (True,)
    assert _binding(studio, request_id) == [(record["header"]["id"],)]


def test_another_violation_of_an_items_update_is_not_answered_in_use(desk: Any, owner: psycopg.Connection[Any]) -> None:
    """`orgowned._mark_done` answers only the trigger's refusal `orgowned.LOGIN_OPEN` with `in_use`: a violation of
    another check (a probe constraint the schema's owner adds in this transaction, which is rolled back - the hub's
    writer holds no DDL right) is raised as it is."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    probe = "ALTER TABLE hub.subscription_transfer_item ADD CONSTRAINT probe_not_done CHECK (state <> 'done') NOT VALID"
    with owner.transaction(force_rollback=True):
        owner.execute(probe)
        with pytest.raises(psycopg.errors.CheckViolation) as raised:
            transfers._mark_done(owner, UUID(job), UUID(record_id), studio.hub.clock())
    assert raised.value.diag.constraint_name == "probe_not_done"
    assert studio.rows("SELECT count(*) FROM pg_constraint WHERE conname = 'probe_not_done'") == [(0,)]


def test_a_login_written_through_the_previous_hub_code_never_moves_while_its_request_is_open(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2325 at 578ed9f5, the upgrade boundary of finding 5: the device's write of version 2 answering the
    person's `program.login` commits through the hub code before #2325, which binds nothing (`bind_record` is replaced
    here for that write by one that binds nothing), and its answer is lost. While that request is active, the move of
    the login is refused - the item through the endpoint with `409 conflict` (`in_use`), the previous hub code's item
    write by the trigger `subscription_transfer_item_login_open` - and the record stays the person's. Once the request
    has expired, the move goes through, and the runner's write for the former owner's empty slot is refused (the
    request no longer authorizes a write, `403`): one record of the login, the organization's."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    record_id = _own(studio, second)
    request_id = _request(desk, second, scene.device, "program.login", body=LOGIN_BODY)
    client = desk.client(scene.device)
    written = desk.record(second, KIND, author=scene.device, version=2, record_id=record_id, body=PROGRAM_LOGIN)
    with monkeypatch.context() as previous_code:
        previous_code.setattr(credential_routes, "bind_record", lambda *_: True)
        assert _device_put(client, second, written, 1, request_id).json() == {"version": 2}
    assert _binding(studio, request_id) == []
    job = _job(studio, second, "to_org", record_id)
    moved = _record(studio, second, version=3, record_id=record_id)
    refused = _item(studio, second, job, moved, 2)
    assert (refused.status_code, refused.json()) == (409, {"error": "conflict", "detail": {"reason": "in_use"}})
    assert _owner(studio, record_id) == [(second.id, "user", True, 2)]
    done = "UPDATE hub.subscription_transfer_item SET state = 'done' WHERE transfer_id = %s AND credential_id = %s"
    with (
        pytest.raises(psycopg.errors.CheckViolation) as previous,
        studio.hub.pool.connection() as connection,
        connection.transaction(),
    ):
        connection.execute(done, (UUID(job), UUID(record_id)))
    assert previous.value.diag.constraint_name == "subscription_transfer_item_login_open"
    with storing(studio.hub.pool) as connection:
        assert expire_due(connection, studio.hub.clock() + timedelta(hours=1), user_id=UUID(second.id)) == 1
    assert _item(studio, second, job, moved, 2).json() == {"state": "done", "version": 3}
    fresh = desk.record(second, KIND, author=scene.device, version=1, body=PROGRAM_LOGIN)
    assert _device_put(client, second, fresh, 0, request_id).status_code == 403
    assert studio.rows("SELECT id::text, owner_kind FROM hub.credential WHERE kind = %s", KIND) == [(record_id, "org")]


# --- Review 2 of #2401 at c628f05e: the binding across a rollback, the legacy column ---------------------------------


@pytest.mark.parametrize("direction", ["to_org", "to_user"])
def test_a_login_bound_in_its_requests_row_never_moves_while_the_request_is_open(
    desk: Any, monkeypatch: pytest.MonkeyPatch, direction: str
) -> None:
    """Review 2 of #2401 at c628f05e, finding 3: the login's write commits through the previous hub code, which binds
    the request in its own row (`device_request.credential_id`, the legacy column, set here as that code writes it)
    and not in `hub.request_binding`. While the request is active, the move of the record is refused - the item
    through the endpoint with `409 conflict` (`in_use`), the previous hub code's item write by the trigger
    `subscription_transfer_item_login_open` - and once it expired the move goes through: the person's request holds
    the move to the organization (`to_org`), an admin's request of the organization the way back (`to_user`)."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    record_id = _own(studio, second)
    with monkeypatch.context() as previous_code:
        previous_code.setattr(credential_routes, "bind_record", lambda *_: True)
        if direction == "to_org":
            request_id = _request(desk, second, scene.device, "program.login", body=LOGIN_BODY)
            written = desk.record(second, KIND, author=scene.device, version=2, record_id=record_id, body=PROGRAM_LOGIN)
            assert _device_put(desk.client(scene.device), second, written, 1, request_id).json() == {"version": 2}
            job, version = _job(studio, second, "to_org", record_id), 2
            moved = _record(studio, second, version=3, record_id=record_id)
        else:
            first = _job(studio, second, "to_org", record_id)
            there = _record(studio, second, version=2, record_id=record_id)
            assert _item(studio, second, first, there, 1).status_code == 200
            request_id = _login(studio, second)
            written = _record(studio, scene.device, version=3, record_id=record_id)
            assert _store(studio, written, 2, request_id=request_id).json() == {"version": 3}
            job, version = _job(studio, second, "to_user", record_id, f"back={first}"), 3
            moved = studio.desk.record(second, KIND, record_id=record_id, version=4, body=PROGRAM_LOGIN)
    studio.execute(BOUND_IN_ROW, record_id, request_id)
    assert _binding(studio, request_id) == []
    refused = _item(studio, second, job, moved, version)
    assert (refused.status_code, refused.json()) == IN_USE
    assert _previous_hub_item(studio, job, record_id) == "subscription_transfer_item_login_open"
    assert _expire(studio, second) == 1
    left = {} if direction == "to_org" else NO_LOGIN  # the item names no use
    assert _item(studio, second, job, moved, version).json() == {"state": "done", "version": version + 1, **left}
    expected = "org" if direction == "to_org" else "user"
    assert studio.rows("SELECT id::text, owner_kind FROM hub.credential WHERE kind = %s", KIND) == [
        (record_id, expected)
    ]


PREVIOUS_BIND = (
    "UPDATE hub.device_request SET credential_id = COALESCE(credential_id, %s::uuid) WHERE id = %s AND kind = %s"
    " RETURNING credential_id"
)
"""The statement of `requests.store.bind_record` of the hub code of #2325 (edf46f23), verbatim."""


def _previous_bind_record(connection: Any, request_id: UUID, record_id: str) -> bool:
    """`requests.store.bind_record` of the hub code of #2325 (edf46f23), verbatim: it binds in the request's own row
    and compares the record the statement returns."""
    row = connection.execute(PREVIOUS_BIND, (record_id, request_id, "program.login")).fetchone()
    return row is None or str(row[0]) == str(UUID(record_id))


BINDING_KEPT_NAME = "device_request_binding_kept"
"""The constraint name with which the trigger of that name refuses the previous hub code's binding of a request bound
in `hub.request_binding` to another record (migration `20261224012514_request_binding_kept`)."""
RECORD_COLUMNS = "owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind, created_at, is_primary"


def _previous_hub_write(connection: Any, request_id: UUID, stored: tuple[Any, ...]) -> None:
    """The previous hub code's write of a new record for the empty slot in the caller's transaction: the record's insert
    (`records.put_record`, here the columns of a stored record under a new ID), then its `bind_record`."""
    fresh = uuid7()
    marks = ", ".join(["%s"] * (len(stored) + 1))
    connection.execute(f"INSERT INTO hub.credential (id, {RECORD_COLUMNS}) VALUES ({marks})", (UUID(fresh), *stored))
    all_measured(connection.execute)
    _previous_bind_record(connection, request_id, fresh)


def _bound_in_row(connection: Any, request_id: str) -> Any:
    found = connection.execute("SELECT credential_id::text FROM hub.device_request WHERE id = %s", (UUID(request_id),))
    return found.fetchone()[0]


def test_the_previous_hub_codes_binding_of_a_request_bound_to_another_record_is_refused(desk: Any) -> None:
    """Review 2 of #2401 at c628f05e, finding 1: the trigger `device_request_binding_kept` refuses the previous hub
    code's statement when `hub.request_binding` binds the request to another record (`check_violation`); the same
    record, a request without a binding in the table and a backup restore (`agent_hub.restoring`) pass as before (each
    step in a transaction rolled back)."""
    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    program_device(desk, studio.scene.device)
    request_id = _login(studio, second)
    first, other = uuid7(), uuid7()
    with studio.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        assert _previous_bind_record(connection, UUID(request_id), other)
        assert _bound_in_row(connection, request_id) == other
    studio.execute("INSERT INTO hub.request_binding (request_id, credential_id) VALUES (%s, %s)", request_id, first)
    with (
        pytest.raises(psycopg.errors.CheckViolation) as refused,
        studio.hub.pool.connection() as connection,
        connection.transaction(),
    ):
        _previous_bind_record(connection, UUID(request_id), other)
    assert refused.value.diag.constraint_name == BINDING_KEPT_NAME
    with studio.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        assert _previous_bind_record(connection, UUID(request_id), first)
        assert _bound_in_row(connection, request_id) == first
    with studio.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute("SELECT set_config('agent_hub.restoring', 'on', true)")
        assert _previous_bind_record(connection, UUID(request_id), other)
    assert studio.rows("SELECT credential_id FROM hub.device_request WHERE id = %s", request_id) == [(None,)]


def test_a_rollback_to_the_previous_hub_code_never_recreates_a_deleted_login(desk: Any) -> None:
    """Review 2 of #2401 at c628f05e, finding 1, the rollback boundary, replayed in SQL: the device's write of version 2
    answering the person's `program.login` commits through this hub, which binds the request in `hub.request_binding`
    only (the request's row stays NULL), and its answer is lost. The person deletes the record while the request is
    active - the deletion is unchanged. After a rollback the code of #2325 serves the runner's repeat with a new record
    ID for the empty slot: in one transaction it inserts the record (`records.put_record`) and binds it in the request's
    row (`bind_record`, its statement verbatim). The trigger `device_request_binding_kept` refuses the binding, the
    transaction rolls back as a whole, and nothing new stays: the deleted login is not recreated."""
    studio = Studio(desk)
    scene = studio.scene
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    program_device(desk, scene.device)
    record_id = _own(studio, second)
    request_id = _request(desk, second, scene.device, "program.login", body=LOGIN_BODY)
    written = desk.record(second, KIND, author=scene.device, version=2, record_id=record_id, body=PROGRAM_LOGIN)
    assert _device_put(desk.client(scene.device), second, written, 1, request_id).json() == {"version": 2}
    assert _binding(studio, request_id) == [(record_id,)]
    [stored] = studio.rows(f"SELECT {RECORD_COLUMNS} FROM hub.credential WHERE id = %s", record_id)
    deleted = second.browser.delete(f"/v1/me/credentials/{KIND}")
    assert (deleted.status_code, deleted.json()) == (200, {})
    with (
        pytest.raises(psycopg.errors.CheckViolation) as refused,
        studio.hub.pool.connection() as connection,
        connection.transaction(),
    ):
        _previous_hub_write(connection, UUID(request_id), stored)
    assert refused.value.diag.constraint_name == BINDING_KEPT_NAME
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = %s", KIND) == [(0,)]
    assert studio.rows("SELECT credential_id FROM hub.device_request WHERE id = %s", request_id) == [(None,)]
    assert _binding(studio, request_id) == [(record_id,)]


def test_the_way_back_reads_the_last_done_move_by_its_completion_order(desk: Any) -> None:
    """Second review of #2302, finding 6: three moves of one login at one clock value (the hub's clock does not move
    here) - forth, back, forth - share their `updated_at`; their completion order is `done_seq` 1, 2, 3, numbered under
    both owners' locks. The way back after them reads the last one (forth, from the person) and is admitted and
    numbered 4; once it is done, a further way back is refused (`request_invalid`, `/subscriptions`) - the record is
    the person's again and its last move, number 4, is a move back."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    first = _job(studio, admin, "to_org", record_id)
    assert _item(studio, admin, first, _record(studio, admin, version=2, record_id=record_id), 1).status_code == 200
    back = _job(studio, admin, "to_user", record_id, f"back={first}")
    returned = studio.desk.record(admin, KIND, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    assert _item(studio, admin, back, returned, 2).status_code == 200
    again = _job(studio, admin, "to_org", record_id)
    assert _item(studio, admin, again, _record(studio, admin, version=4, record_id=record_id), 3).status_code == 200
    done = studio.rows(
        "SELECT transfer_id::text, done_seq, updated_at FROM hub.subscription_transfer_item"
        " WHERE credential_id = %s AND state = 'done' ORDER BY done_seq",
        record_id,
    )
    assert [(job, seq) for job, seq, _at in done] == [(first, 1), (back, 2), (again, 3)]
    assert len({at for _job, _seq, at in done}) == 1  # one clock value: `updated_at` orders nothing
    last = _job(studio, admin, "to_user", record_id, f"back={again}")
    home = studio.desk.record(admin, KIND, record_id=record_id, version=5, body=PROGRAM_LOGIN)
    assert _item(studio, admin, last, home, 4).json() == {"state": "done", "version": 5, **NO_LOGIN}
    assert studio.rows(
        "SELECT done_seq FROM hub.subscription_transfer_item WHERE transfer_id = %s AND credential_id = %s",
        last,
        record_id,
    ) == [(4,)]
    further = {"id": uuid7(), "direction": "to_user", "filter": f"back={last}", "subscriptions": [record_id]}
    refused = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=further)
    assert (refused.status_code, refused.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/subscriptions"]}},
    )


def test_a_later_move_to_another_organization_at_the_same_clock_value_refuses_the_way_back(desk: Any) -> None:
    """The same order with a move to another organization: after the login's move to this organization, a later done
    move of the record towards another organization (the hub's second organization, written as its item would be,
    at the same clock value) is the last one - numbered after it by the trigger -, so the way back to the person from
    this organization is refused (`request_invalid`); the wall clock could not tell the two apart."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    first = _job(studio, admin, "to_org", record_id)
    assert _item(studio, admin, first, _record(studio, admin, version=2, record_id=record_id), 1).status_code == 200
    [(other,)] = studio.rows("SELECT id::text FROM hub.org WHERE id <> %s LIMIT 1", studio.org)
    later, now = uuid7(), studio.hub.clock()
    with storing(studio.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
            " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'program', 1, 1, 0, %s, %s)",
            (later, other, admin.id, now, now),
        )
        connection.execute(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at) VALUES (%s, %s, %s, %s, 'done', %s)",
            (later, record_id, admin.id, other, now),
        )
    assert studio.rows(
        "SELECT transfer_id::text, done_seq FROM hub.subscription_transfer_item WHERE credential_id = %s"
        " AND state = 'done' ORDER BY done_seq",
        record_id,
    ) == [(first, 1), (later, 2)]
    body = {"id": uuid7(), "direction": "to_user", "filter": f"back={first}", "subscriptions": [record_id]}
    refused = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (refused.status_code, refused.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/subscriptions"]}},
    )


# --- the second review of #2302: one owner per request, the bound of further reservations ---------------------------


def _stored_request(studio: Studio, sender: Any, *, org: bool) -> UUID:
    """An active `program.login` of `sender` to the scene's device as the hub stores it, naming the organization or
    not (its admission at creation is tested above, `_login`)."""
    request_id, now = UUID(uuid7()), studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at, org_id)"
        " VALUES (%s, %s, %s, 'program.login', 'pending', %s, %s, %s + interval '15 minutes', %s)",
        request_id,
        sender.id,
        studio.scene.device.id,
        json.dumps({"header": {"user": str(sender.id), "follows": ""}}),
        now,
        now,
        studio.org if org else None,
    )
    return request_id


def test_a_login_request_authorizes_the_write_of_exactly_one_owner(desk: Any) -> None:
    """Second review of #2302, finding 4 (`requests.store.authorizes_write`): a `program.login` that names the
    organization authorizes the organization's record only, while its sender is an active admin - never the sender's
    own record, whatever keys the device holds (the writer's rule is checked apart, `writes_for`, `is_eligible`); one
    that names no organization authorizes the sender's own record only. A demotion of the sender after the request
    ends the organization's write, and the request never falls back to the sender's own."""
    from agent_hub.requests import store  # noqa: PLC0415

    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    named, own = _stored_request(studio, second, org=True), _stored_request(studio, second, org=False)
    device, now = UUID(studio.scene.device.id), studio.hub.clock()

    def authorizes(owner: str, request_id: UUID) -> bool:
        with studio.hub.pool.connection() as connection:
            return store.authorizes_write(connection, device, UUID(owner), request_id=request_id, kind=KIND, now=now)

    assert authorizes(studio.org, named)
    assert not authorizes(second.id, named)
    assert authorizes(second.id, own)
    assert not authorizes(studio.org, own)
    _demote(studio, second)
    assert not authorizes(studio.org, named)
    assert not authorizes(second.id, named)
    assert authorizes(second.id, own)


def test_a_deleted_record_ends_its_pending_item_and_the_bound_reads_only_outstanding_ones(desk: Any) -> None:
    """Second review of #2302, finding 7: a deleted record ends its pending item (`failed`, reason `deleted`, counted
    in its job - the trigger `credential_ends_transfer_items`), so a start and an abandoned job of a record deleted
    afterwards leave nothing pending. The bound of further subscriptions (`orgowned._PENDING_FURTHER`) counts the
    pending items of further subscriptions alone, by their own partial index: the pending items of program logins and
    of records that never were further subscriptions towards the same organization - however many - are not read."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    gone, kept = _further(studio, admin), _further(studio, admin)
    left = _job(studio, admin, "to_org", gone, "domain=example.com")
    outstanding = _job(studio, admin, "to_org", kept, "domain=example.com")
    _job(studio, admin, "to_org", _own(studio, admin))  # a program login's reservation towards the same organization
    deleted = admin.browser.delete(f"/v1/subscriptions/{gone}")
    assert deleted.status_code in (200, 204), deleted.text
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{left}").json()
    assert [(item["state"], item["reason"]) for item in view["items"]] == [("failed", "deleted")]
    assert (view["transfer"]["failed"], view["transfer"]["state"]) == (1, "finished")
    # a long history of pending items that count nothing: items of records that are no further subscriptions
    now = studio.hub.clock()
    with storing(studio.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at) SELECT %s, gen_random_uuid(), %s, %s, 'pending', %s FROM generate_series(1, 2000)",
            (UUID(outstanding), UUID(admin.id), UUID(studio.org), now),
        )
    with studio.hub.pool.connection() as connection, connection.transaction():
        bound = (UUID(studio.org), orgowned.KIND)
        [(pending,)] = connection.execute(orgowned._PENDING_FURTHER, bound).fetchall()
        assert pending == 1  # the outstanding further item alone
        connection.execute("SET LOCAL enable_seqscan = off")
        plan = " ".join(str(row[0]) for row in connection.execute("EXPLAIN " + orgowned._PENDING_FURTHER, bound))
    assert "subscription_transfer_item_further_kind_pending" in plan
    assert studio.rows(
        "SELECT state FROM hub.subscription_transfer_item WHERE transfer_id = %s AND credential_id = %s",
        outstanding,
        kept,
    ) == [("pending",)]


def test_a_further_subscription_is_reserved_once_and_its_deletion_ends_one_item(desk: Any) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 6: a further subscription has at most one outstanding item, like a
    program login (`orgowned._reserve_program` for every record of a start, and the unique index
    `subscription_transfer_item_one_pending` for every writer, whatever job or target): a second job of the record
    while the first one's item is pending is `409 conflict` `duplicate`, a second pending item written past the
    route is refused by the store, and the record's deletion ends exactly one item and counts it in one job (the
    trigger `credential_ends_transfer_items`)."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _further(studio, admin)
    first = _job(studio, admin, "to_org", record_id, "domain=example.com")
    again = {"id": uuid7(), "direction": "to_org", "filter": "domain=example.com", "subscriptions": [record_id]}
    refused = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=again)
    assert (refused.status_code, refused.json()["detail"]) == (409, {"reason": "duplicate", "transfer_id": first})
    other, now = UUID(uuid7()), studio.hub.clock()

    def reserve_past_the_hub() -> None:
        with storing(studio.hub.pool) as connection:
            connection.execute(
                "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
                " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'other', 1, 0, 0, %s, %s)",
                (other, UUID(studio.org), UUID(admin.id), now, now),
            )
            connection.execute(
                "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
                " updated_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
                (other, UUID(record_id), UUID(admin.id), UUID(studio.org), now),
            )

    with pytest.raises(psycopg.errors.UniqueViolation):
        reserve_past_the_hub()
    pending = "SELECT count(*) FROM hub.subscription_transfer_item WHERE credential_id = %s AND state = 'pending'"
    assert studio.rows(pending, record_id) == [(1,)]
    deleted = admin.browser.delete(f"/v1/subscriptions/{record_id}")
    assert deleted.status_code in (200, 204), deleted.text
    assert studio.rows(pending, record_id) == [(0,)]
    view = admin.browser.get(f"/v1/orgs/{studio.org}/subscription-transfers/{first}").json()
    assert [(item["state"], item["reason"]) for item in view["items"]] == [("failed", "deleted")]
    assert (view["transfer"]["failed"], view["transfer"]["state"]) == (1, "finished")


def _further_program(studio: Studio) -> str:
    """A further record of the second program's subscription the organization owns, written past the hub
    (the migration `20261224093007_org_program_subscriptions` admits it; the routes that make one are tested in
    `test_org_program_manage.py`)."""
    record = _record(studio, studio.scene.device)
    header = record["header"]
    with storing(studio.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            " updated_at, created_at, is_primary) VALUES (%s, %s, 'org', %s, 1, 1, 'h', %s, %s, now(), now(), false)",
            (UUID(header["id"]), UUID(studio.org), KIND, b"ct", bytes(64)),
        )
    seen(studio.hub)
    return str(header["id"])


def test_an_item_of_a_further_record_of_either_program_is_marked(desk: Any) -> None:
    """The trigger `subscription_transfer_item_further` since the migration `20261224093007_org_program_subscriptions`:
    an item of a further record is marked for either program, since `20261224204425_transfer_item_program` with that
    program, so the bound of a start counts it for its program alone (`orgowned._PENDING_FURTHER`); an item of a primary
    record of the second program and one of an unknown record are not. A mark the writer names (a backup restore) is
    kept, and one without its program (a backup from before) takes the program of its record, the first one's for a
    record that is gone."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    first, second = _further(studio, admin), _further_program(studio)
    primary, unknown, restored, old = _own(studio, admin), uuid7(), uuid7(), _further_program(studio)
    job = UUID(_job(studio, admin, "to_org", first, "domain=example.com"))
    now = studio.hub.clock()
    insert = (
        "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
        " updated_at, further) VALUES (%s, %s, %s, %s, 'pending', %s, %s)"
    )
    with storing(studio.hub.pool) as connection:
        rows = ((second, None), (primary, None), (unknown, None), (restored, True), (old, True))
        for record_id, further in rows:
            connection.execute(insert, (job, UUID(record_id), UUID(admin.id), UUID(studio.org), now, further))
        pending = [
            connection.execute(transfers._PENDING_FURTHER, (UUID(studio.org), kind)).fetchall()[0][0]
            for kind in (transfers.KIND, KIND)
        ]
    marks = {
        record_id: (further, kind)
        for record_id, further, kind in studio.rows(
            "SELECT credential_id::text, further, further_kind FROM hub.subscription_transfer_item"
        )
    }
    assert marks == {
        first: (True, transfers.KIND),
        second: (True, KIND),
        primary: (False, None),
        unknown: (False, None),
        restored: (True, transfers.KIND),
        old: (True, KIND),
    }
    assert pending == [2, 2]


def test_a_login_without_a_subscription_knows_the_primary_record_and_a_way_back_a_moved_one_alone(desk: Any) -> None:
    """A login that names no subscription writes the organization's primary record as before: a record of another ID is
    refused. A job back to a person that names a further record the person never moved there is refused as well (the
    moves of a further record are tested in `test_org_program_manage.py`)."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    program_device(desk, studio.scene.device)
    first = _record(studio, studio.scene.device)
    stored = _store(studio, first, 0, request_id=_login(studio, admin))
    assert stored.status_code == 200, stored.text
    other = _store(studio, _record(studio, studio.scene.device), 0, request_id=_login(studio, admin))
    assert (other.status_code, other.json()) == OTHER_RECORD
    held = "SELECT id::text, is_primary FROM hub.credential WHERE owner_id = %s AND kind = %s"
    assert studio.rows(held, studio.org, KIND) == [(first["header"]["id"], True)]
    further = _further_program(studio)
    body = {"id": uuid7(), "direction": "to_user", "filter": "program", "subscriptions": [further]}
    refused = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer") == [(0,)]


ONE_PENDING = (
    Path(__file__).resolve().parents[4]
    / "src/agent_hub/db/migrations/20261223194021_subscription_transfer_item_one_pending.sql"
).read_text(encoding="utf-8")


def test_the_reservation_migration_keeps_the_newest_pending_item_and_counts_the_ended_ones(
    desk: Any, owner: psycopg.Connection[Any]
) -> None:
    """Review 2 of #2334 at 0246740c, finding 5: the backfill of `20261223194021_subscription_transfer_item_one_pending`
    on the real store. Before its unique index, a further subscription could be reserved by several pending items of
    several jobs; the migration keeps the newest one (`updated_at`, then `transfer_id`), ends every older one as a start
    releases it (`failed`, `released`) and counts each in its own job (`failed`), so the index can be built. Run here on
    a store whose index is dropped first and whose record has three pending items in three jobs; the DDL and the
    migration run as the schema's owner, as `agent-hub migrate` runs them."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _further(studio, admin)
    newest = _job(studio, admin, "to_org", record_id, "domain=example.com")
    now = studio.hub.clock()
    older = [(UUID(uuid7()), now - timedelta(hours=1)), (UUID(uuid7()), now - timedelta(hours=2))]
    with owner.transaction():
        owner.execute("DROP INDEX hub.subscription_transfer_item_one_pending")
        for job, at in older:
            owner.execute(
                "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
                " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'older', 1, 0, 0, %s, %s)",
                (job, UUID(studio.org), UUID(admin.id), at, at),
            )
            owner.execute(
                "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
                " updated_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
                (job, UUID(record_id), UUID(admin.id), UUID(studio.org), at),
            )
        owner.execute(ONE_PENDING)
    items = "SELECT state, reason FROM hub.subscription_transfer_item WHERE transfer_id = %s AND credential_id = %s"
    jobs = "SELECT failed, done FROM hub.subscription_transfer WHERE id = %s"
    assert studio.rows(items, newest, record_id) == [("pending", None)]
    assert studio.rows(jobs, newest) == [(0, 0)]
    for job, _at in older:
        assert studio.rows(items, str(job), record_id) == [("failed", "released")]
        assert studio.rows(jobs, str(job)) == [(1, 0)]
    index = "SELECT count(*) FROM pg_indexes WHERE schemaname = 'hub' AND indexname = %s"
    assert studio.rows(index, "subscription_transfer_item_one_pending") == [(1,)]


REPLAY_ORDER = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261223200001_transfer_login_replay_order.sql"
).read_text(encoding="utf-8")

LOGIN_OPEN_ANY = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261223233051_transfer_login_open_any.sql"
).read_text(encoding="utf-8")

BINDING_KEPT = (
    Path(__file__).resolve().parents[4] / "src/agent_hub/db/migrations/20261224012514_request_binding_kept.sql"
).read_text(encoding="utf-8")

UNDO_REPLAY_ORDER = (
    "DROP TRIGGER device_request_binding_kept ON hub.device_request",
    "DROP FUNCTION hub.device_request_binding_kept()",
    "DROP INDEX hub.device_request_program_login_open",
    "DROP INDEX hub.subscription_transfer_item_credential_last",
    "ALTER TABLE hub.subscription_transfer_item DROP CONSTRAINT subscription_transfer_item_done_numbered",
    "DROP TRIGGER subscription_transfer_item_login_open ON hub.subscription_transfer_item",
    "DROP FUNCTION hub.subscription_transfer_item_login_open()",
    "DROP TRIGGER subscription_transfer_item_done_seq ON hub.subscription_transfer_item",
    "DROP FUNCTION hub.subscription_transfer_item_done_seq()",
    "ALTER TABLE hub.subscription_transfer_item DROP COLUMN done_seq",
    "ALTER TABLE hub.device_request DROP COLUMN credential_id",
)
"""The objects `20261223200001_transfer_login_replay_order` and `20261223233051_transfer_login_open_any` add, dropped
in the order that frees each (first the trigger of `20261224012514_request_binding_kept` on the column, then the later
migration's index; the earlier one's index of unbound requests went with the later migration); the test runs the
three migrations again, so the store ends as every other test finds it."""

DONE_ITEM = (
    "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state, updated_at"
)


def _done_move(
    connection: Any, studio: Studio, person: Any, job: UUID, record: UUID, *, at: Any, seq: int | None = None
) -> None:
    """A done move of `record` from `person` to the scene's organization in its own job `job` at `at`; `seq` names its
    `done_seq` as a restored row holds it, None leaves the number to the trigger (or to a store without the column)."""
    connection.execute(
        "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
        " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'program', 1, 1, 0, %s, %s)",
        (job, UUID(studio.org), UUID(person.id), at, at),
    )
    item = (job, record, UUID(person.id), UUID(studio.org), at)
    if seq is None:
        connection.execute(DONE_ITEM + ") VALUES (%s, %s, %s, %s, 'done', %s)", item)
    else:
        connection.execute(DONE_ITEM + ", done_seq) VALUES (%s, %s, %s, %s, 'done', %s, %s)", (*item, seq))


def test_the_replay_order_migration_numbers_the_done_moves_of_each_record_by_time_and_job(
    desk: Any, owner: psycopg.Connection[Any]
) -> None:
    """Review 1 of #2325 at f4a86c48: the backfill of `20261223200001_transfer_login_replay_order` on the real store.
    The store is taken back to the schema before it (its index, CHECK, trigger, function and both columns dropped in
    one transaction) and holds the done moves of two records - the first with one older move and two at one clock
    value, written in the reverse order of their job IDs, the second with one. The migration numbers each record's
    done moves 1, 2, ... by `updated_at`, then job ID, adds the CHECK `subscription_transfer_item_done_numbered` and
    the unique index `subscription_transfer_item_credential_last`; the next done move of a record takes the number
    after its highest, and a done row written with a number (a backup restore) keeps it. The DDL and the migrations
    run as the schema's owner, as `agent-hub migrate` runs them; the later moves are the hub writer's."""
    studio = Studio(desk)
    admin = studio.scene.admin
    now = studio.hub.clock()
    first, second = UUID(uuid7()), UUID(uuid7())
    old, tied_low, tied_high, other = sorted(UUID(uuid7()) for _ in range(4))
    with owner.transaction():
        for statement in UNDO_REPLAY_ORDER:
            owner.execute(statement)
        _done_move(owner, studio, admin, tied_high, first, at=now - timedelta(hours=1))
        _done_move(owner, studio, admin, tied_low, first, at=now - timedelta(hours=1))
        _done_move(owner, studio, admin, old, first, at=now - timedelta(hours=2))
        _done_move(owner, studio, admin, other, second, at=now)
        owner.execute(REPLAY_ORDER)
        owner.execute(LOGIN_OPEN_ANY)
        owner.execute(BINDING_KEPT)
    numbers = (
        "SELECT transfer_id::text, done_seq FROM hub.subscription_transfer_item WHERE credential_id = %s"
        " AND state = 'done' ORDER BY done_seq"
    )
    assert studio.rows(numbers, str(first)) == [(str(old), 1), (str(tied_low), 2), (str(tied_high), 3)]
    assert studio.rows(numbers, str(second)) == [(str(other), 1)]
    check = "SELECT count(*) FROM pg_constraint WHERE conname = %s"
    assert studio.rows(check, "subscription_transfer_item_done_numbered") == [(1,)]
    index = "SELECT count(*) FROM pg_indexes WHERE schemaname = 'hub' AND indexname = %s"
    assert studio.rows(index, "subscription_transfer_item_credential_last") == [(1,)]
    later, restored = UUID(uuid7()), UUID(uuid7())
    with storing(studio.hub.pool) as connection:
        _done_move(connection, studio, admin, later, first, at=now)
        _done_move(connection, studio, admin, restored, second, at=now, seq=9)
    assert studio.rows(numbers, str(first))[-1] == (str(later), 4)
    assert studio.rows(numbers, str(second)) == [(str(other), 1), (str(restored), 9)]
