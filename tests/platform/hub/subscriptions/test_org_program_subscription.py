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

from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials import eligibility, notices
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.credentials.test_device import LOGIN_BODY, PROGRAM_LOGIN, _renew, program_device
from tests.platform.hub.github.support import Studio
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
    listed = scene.admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert listed["program_records"] == [{"kind": KIND, "record": renewed}]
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
    `eligibility.org_key_holders`), as for the login of its first-program subscriptions, with the device that runs the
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
    """The one renewing party of the organization's first-program subscriptions (`renewal.measures_owner`): the online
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
    return str(record["header"]["id"])


def _job(studio: Studio, person: Any, direction: str, record_id: str, filter_text: str = "program") -> str:
    job = uuid7()
    body = {"id": job, "direction": direction, "filter": filter_text, "subscriptions": [record_id]}
    started = person.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert started.status_code == 200, started.text
    assert [item["state"] for item in started.json()["items"]] == ["pending"]
    return job


def _item(studio: Studio, person: Any, job: str, record: Json, expected: int) -> Any:
    url = f"/v1/orgs/{studio.org}/subscription-transfers/{job}/items/{record['header']['id']}"
    return person.browser.put(url, json={"record": record, "expected_version": expected})


def _owner(studio: Studio, record_id: str) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT owner_id::text, owner_kind, is_primary, version FROM hub.credential WHERE id = %s", record_id
    )


def test_the_person_moves_the_own_login_to_the_organization_without_a_new_login_and_back(desk: Any) -> None:
    """`agent-platform subscriptions transfer --program`: the person's one primary record of the kind becomes the
    organization's one primary record of it - the same ID, the next version sealed under the organization's key, its
    reading along -, so there is one record and never two live copies of the login; afterwards the person holds none,
    the organization's list carries it, and the way back makes it the person's own record again."""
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
    listed = admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()
    assert listed["program_records"] == [{"kind": KIND, "record": moved}]
    # every holder of the organization's key reads it now
    read = desk.client(studio.scene.other_device).get(f"/v1/device/credentials/{studio.org}/{KIND}")
    assert (read.status_code, read.json()) == (200, {"record": moved})
    # the way back: the same record under the person's own key again
    back = _job(studio, admin, "to_user", record_id, f"back={job}")
    returned = studio.desk.record(admin, KIND, record_id=record_id, version=3, body=PROGRAM_LOGIN)
    assert _item(studio, admin, back, returned, 2).json() == {"state": "done", "version": 3}
    assert _owner(studio, record_id) == [(admin.id, "user", True, 3)]
    assert admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["program_records"] == []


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
        listed = person.browser.get("/v1/me/subscriptions").json()["shared"]
        [entry] = [item for item in listed if item["id"] == record_id]
        assert (entry["via"], entry["owner_id"]) == ({"pool": False, "orgs": [studio.org]}, studio.org)


def test_a_person_of_no_organization_is_offered_no_subscription_of_one(desk: Any) -> None:
    """`shared.usable_by` of a person who is an active member of no organization reads no record of one (`ORG_PROGRAM`
    is not asked) and answers nothing; a member gets the organization's record of the second program."""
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
    assert [(str(item.id), item.family) for item in found if item.family is not None] == [(record_id, "openai")]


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


def test_no_move_takes_an_organization_beyond_its_one_login(desk: Any) -> None:
    """An organization holds at most one record of the kind (`credential_owner_primary`): a job towards an
    organization that holds one already is `409 conflict` (`exists`), and so is its item when the organization
    logged one in after the job started; nothing moves."""
    studio = Studio(desk)
    scene = studio.scene
    _first_key(studio)
    record_id = _own(studio, scene.admin)
    job = _job(studio, scene.admin, "to_org", record_id)
    program_device(desk, scene.device)
    held = _record(studio, scene.device)
    assert _store(studio, held, 0, request_id=_login(studio, scene.admin)).status_code == 200
    item = _item(studio, scene.admin, job, _record(studio, scene.admin, version=2, record_id=record_id), 1)
    assert (item.status_code, item.json()) == (409, {"error": "conflict", "detail": {"reason": "exists"}})
    body = {"id": uuid7(), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
    refused = scene.admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
    assert (refused.status_code, refused.json()) == (409, {"error": "conflict", "detail": {"reason": "exists"}})
    assert _owner(studio, record_id) == [(scene.admin.id, "user", True, 1)]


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
    with studio.hub.pool.connection() as connection, connection.transaction():
        for _ in range(records.MAX_SUBSCRIPTIONS - 1):
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, 'org', %s, false)",
                (uuid7(), studio.org, "claude_subscription", b"x" * 28, b"s" * 64, now, now),
            )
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
    (the first job is resumed with `--job`), also for a repeat with a new job ID; once the item is done, the way back is
    a job of its own."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _own(studio, admin)
    job = _job(studio, admin, "to_org", record_id)
    for _ in range(2):
        body = {"id": uuid7(), "direction": "to_org", "filter": "program", "subscriptions": [record_id]}
        again = admin.browser.post(f"/v1/orgs/{studio.org}/subscription-transfers", json=body)
        assert (again.status_code, again.json()) == (409, {"error": "conflict", "detail": {"reason": "duplicate"}})
    assert studio.rows("SELECT count(*) FROM hub.subscription_transfer_item WHERE credential_id = %s", record_id) == [
        (1,)
    ]
    assert _item(studio, admin, job, _record(studio, admin, version=2, record_id=record_id), 1).status_code == 200
    assert _job(studio, admin, "to_user", record_id, f"back={job}")


def test_two_concurrent_starts_of_the_same_login_reserve_it_once(desk: Any) -> None:
    """The records of a start are locked before their owners are read (`orgowned._LOCK_RECORDS`): a second start of the
    same login waits for the first one's transaction and then finds its pending item (`duplicate`)."""
    import threading  # noqa: PLC0415

    from agent_hub.errors import HubError  # noqa: PLC0415
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = UUID(_own(studio, admin))
    pool, now = studio.hub.pool, studio.hub.clock()
    found: list[Any] = []

    def start(connection: Any) -> Any:
        return orgowned.start_transfer(
            connection,
            org=UUID(studio.org),
            user=UUID(admin.id),
            transfer_id=UUID(uuid7()),
            direction="to_org",
            filter_text="program",
            subscriptions=[record_id],
            now=now,
        )

    def second() -> None:
        with pool.connection() as connection, connection.transaction():
            try:
                found.append(start(connection))
            except HubError as error:
                found.append(error)

    with pool.connection() as connection, connection.transaction():
        start(connection)
        waiting = threading.Thread(target=second)
        waiting.start()
        # it waits on the locked record; the first transaction ends well within the statement budget of the wait
        waiting.join(timeout=0.05)
        assert waiting.is_alive()
        assert found == []
    waiting.join(timeout=10.0)
    [result] = found
    assert isinstance(result, HubError)
    assert (result.code, result.detail) == ("conflict", {"reason": "duplicate"})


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
