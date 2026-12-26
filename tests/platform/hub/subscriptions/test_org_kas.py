"""U-HUB-credentials, ADR-418 and ADR-1892 as amended on 2026-12-23: the organization's KAS login
(`agent_hub.credentials.orgkas`, switches `org_kas` and `org_subscriptions`). Every active admin reads, stores,
replaces, reveals and removes the organization's one `kas` record - a second admin who did not store it as well as the
first -, a member that is no admin, a former admin and an admin of another organization get `404 not_found`; a user's
own record from before moves to the organization in one statement and is never lost; the organization's key rotation
seals it again; the password reaches no table, audit row or log of the hub in clear. Switched off, none of it exists
and a user stores a `kas` record as before."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import jsonschema
import pytest

from agent_hub.credentials import orgkas as orgkas_hub
from agent_hub.crypto.encoding import b64u_decode, canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.subscriptions import store as subscriptions_store
from tests.platform.feature_switches import without
from tests.platform.hub.agents.own import add_batch, paired, submitted, user_uuid
from tests.platform.hub.agents.support import gesture_client, handover
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.support import database_dump
from tests.platform.hub.credentials.test_device import program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.invites.support import accept, create_invitation
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.orgs.test_admit import Anchors, _admit
from tests.platform.hub.orgs.test_admit import _wraps as _admit_wraps
from tests.platform.hub.subscriptions.test_org_owned import _first_key, _key_epoch, _opened
from tests.platform.hub.subscriptions.test_org_program_subscription import _demotion
from tests.platform.hub.subscriptions.test_org_program_subscription import _login as _program_login
from tests.platform.hub.subscriptions.test_org_program_subscription import _record as _program_record
from tests.platform.hub.subscriptions.test_org_program_subscription import _store as _program_store

KAS = "kas"
PASSWORD = "CANARY-kas-password-5d1e"
"""The password of the made-up KAS login: it must never reach the hub in clear."""
LOGIN = "w0000000"
Json = dict[str, Any]


def _body(note: str = "") -> Json:
    return {"login": LOGIN, "password": f"{PASSWORD}{note}"}


def _org_record(
    studio: Studio, record_id: str, version: int, author: Actor, *, epoch: int | None = None, body: Json | None = None
) -> Json:
    """A `kas` record of the organization sealed under its key of `epoch` (default: the current one). Its body is
    `body`, else a new login of that version (`-v<version>`): a replacement, where the test means one; a move and a
    rotation carry the body they found (`body`), which the tests then find unchanged."""
    found = studio.org_epoch() if epoch is None else epoch
    return studio.desk.record(
        studio.org_actor,
        KAS,
        record_id=record_id,
        version=version,
        epoch=found,
        author=author,
        key=studio.org_key(found),
        body=_body(f"-v{version}") if body is None else body,
    )


def _url(studio: Studio, part: str = "") -> str:
    return f"/v1/orgs/{studio.org}/kas{part}"


def _reveal(caller: Actor, studio: Studio, version: int, record_id: str | None = None) -> httpx.Response:
    """`POST /v1/orgs/{org}/kas/reveal` of the record `record_id` (default: one no record has) of `version`."""
    return caller.browser.post(_url(studio, "/reveal"), json={"record_id": record_id or uuid7(), "version": version})


def _put(caller: Actor, studio: Studio, record: Json, expected: int) -> httpx.Response:
    return caller.browser.put(_url(studio), json={"record": record, "expected_version": expected})


def _named(studio: Studio) -> tuple[str, int]:
    """The ID and version of the organization's stored `kas` record, as a client that shows it names them (an ID no
    record has and version 1 without one)."""
    rows = studio.rows(
        "SELECT id, version FROM hub.credential WHERE owner_id = %s AND kind = 'kas' AND owner_kind = 'org'", studio.org
    )
    return (str(rows[0][0]), int(rows[0][1])) if rows else (uuid7(), 1)


def _delete(caller: Actor, studio: Studio, named: tuple[str, int] | None = None) -> httpx.Response:
    """`DELETE /v1/orgs/{org}/kas` of the record `named` (default: the stored one, `_named`)."""
    record_id, version = _named(studio) if named is None else named
    return caller.browser.delete(_url(studio, f"?record_id={record_id}&version={version}"))


STORED_BODY = _body("-v1")
"""The body of the organization's `kas` record of `_stored` (version 1): a rotation carries it unchanged."""


def _stored(studio: Studio) -> str:
    """The organization's `kas` record of version 1 with `STORED_BODY`, stored by the scene's admin."""
    record_id = uuid7()
    record = _org_record(studio, record_id, 1, studio.scene.admin, body=STORED_BODY)
    response = _put(studio.scene.admin, studio, record, 0)
    assert (response.status_code, response.json()) == (200, {"version": 1})
    return record_id


OWN_BODY = _body("-own")
"""The body of a user's `kas` record from before (`_own`): a move carries it unchanged."""


def _own(studio: Studio, owner: Actor) -> Json:
    """A user's `kas` record from before (version 1, sealed under the user's `CK` of epoch 1), written as a hub from
    before the switch stored it: while the switch is on, no user stores one any more."""
    record = studio.desk.record(owner, KAS, body=OWN_BODY)
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, 'kas', 1, 1, %s, %s, %s, %s, 'user', %s, true)",
        record["header"]["id"],
        owner.id,
        canonical(record["header"]).decode("ascii"),
        b64u_decode(record["ct"]),
        b64u_decode(record["sig"]),
        now,
        now,
    )
    return record


def _owners(studio: Studio) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT id::text, owner_id::text, owner_kind, version, epoch FROM hub.credential WHERE kind = 'kas' ORDER BY id"
    )


def test_every_admin_reads_and_changes_the_organizations_kas_login(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    second = studio.promote(studio.scene.writer)  # an admin who never stored the record
    _first_key(studio, second)
    record_id = _stored(studio)
    assert studio.rows(
        "SELECT owner_id::text, owner_kind, is_primary FROM hub.credential WHERE id = %s", record_id
    ) == [(studio.org, "org", True)]
    # both admins read it and open it with the organization's key from their own wrap
    for reader in (admin, second):
        answer = reader.browser.get(_url(studio)).json()
        assert answer["record"]["header"]["owner"] == studio.org
        assert _opened(studio, reader, answer, admin) == _body("-v1")
    # the second admin replaces it like the first; a stale version is refused with the stored one
    response = _put(second, studio, _org_record(studio, record_id, 2, second), 1)
    assert (response.status_code, response.json()) == (200, {"version": 2})
    stale = _put(admin, studio, _org_record(studio, record_id, 2, admin), 1)
    assert (stale.status_code, stale.json()) == (409, {"error": "version_conflict", "detail": {"expected": 2}})
    # a repeat of the stored bytes is answered with the stored version
    again = admin.browser.get(_url(studio)).json()["record"]
    assert _put(second, studio, again, 1).json() == {"version": 2}
    assert _opened(studio, admin, admin.browser.get(_url(studio)).json(), second) == _body("-v2")
    # a second record of the organization does not exist: another ID is refused
    other = _put(admin, studio, _org_record(studio, uuid7(), 3, admin), 2)
    assert other.json() == {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}}
    # the rotation of the organization's key finds it among the organization's primary records
    listed = admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["program_records"]
    assert [(item["kind"], item["record"]["header"]["id"]) for item in listed] == [(KAS, record_id)]
    puts = studio.audit("credential.put")
    assert [(row[0], str(row[1]), row[4], row[5]) for row in puts[-2:]] == [
        ("user", admin.id, record_id, {"kind": KAS, "version": 1, "owner_kind": "org"}),
        ("user", second.id, record_id, {"kind": KAS, "version": 2, "owner_kind": "org"}),
    ]
    assert studio.rows(
        "SELECT org_id::text FROM hub.audit WHERE action = 'credential.put' AND target_id = %s", record_id
    ) == [(studio.org,), (studio.org,)]
    # no device holds a notice of it, and no device reads it - not even a device that holds the organization's key and
    # is served the organization's primary record of the second program (ADR-1882 as amended on 2026-12-23)
    assert studio.rows("SELECT count(*) FROM hub.credential_notice WHERE kind = 'kas'") == [(0,)]
    program_device(desk, studio.scene.device)
    program = _program_record(studio, studio.scene.device)
    stored = _program_store(studio, program, 0, request_id=_program_login(studio, admin))
    assert (stored.status_code, stored.json()) == (200, {"version": 1})
    device = desk.client(studio.scene.device)
    served = device.get(f"/v1/device/credentials/{studio.org}/openai_subscription")
    assert (served.status_code, served.json()) == (200, {"record": program})
    assert device.get(f"/v1/device/credentials/{studio.org}/kas").status_code == 404
    # the second admin removes it
    assert _delete(second, studio).status_code == 200
    assert admin.browser.get(_url(studio)).status_code == 404
    assert _delete(second, studio).status_code == 404
    [deleted] = studio.audit("credential.delete")
    assert (str(deleted[1]), deleted[5]) == (second.id, {"kind": KAS, "version": 2, "owner_kind": "org"})


def test_an_organization_without_a_key_takes_no_record_before_an_admin_creates_one(desk: Any) -> None:
    """The record is sealed under the organization's current epoch: without one the write is `epoch_stale`; an admin's
    rotation with no record creates the first epoch, as for the organization's subscriptions."""
    studio = Studio(desk)
    admin = studio.scene.admin
    refused = _put(admin, studio, _org_record(studio, uuid7(), 1, admin, epoch=1), 0)
    assert refused.json() == {"error": "epoch_stale"}
    _first_key(studio)
    assert _put(admin, studio, _org_record(studio, uuid7(), 1, admin), 0).status_code == 200


def _member_agent(desk: Any, member: Actor) -> Actor:
    """An own-identity agent of `member` (no admin), with the member's `CK` of epoch 1 wrapped to it, as
    `test_own_identity_areas.admin_agent` makes one for the admin."""
    hub, draft = desk.hub, desk.scene.draft
    agent = paired(hub)
    recipient = Actor(str(agent.agent_id), "agent", agent.identity)
    batch = add_batch(draft, member, agent)
    confirm = handover(
        agent, member.id, member.identity, batches=[batch], cred_wraps=[desk.wrap(member, member, 1, recipient)]
    )
    response = gesture_client(hub, user_uuid(member), agent.agent_id).post("/v1/me/agents", json=confirm.body)
    assert response.status_code == 200, response.text
    submitted(draft)
    agent.user_id = user_uuid(member)
    assert agent.client(hub).post("/v1/agent/claim", json=confirm.claim_body).status_code == 200
    return Actor(recipient.id, "agent", agent.identity, agent.client(hub))


def test_nobody_but_an_active_admin_gets_anything(desk: Any) -> None:
    """A member that is no admin, a former admin and the admin of another organization get `404 not_found` on every
    route, as for an unknown or malformed organization; nothing changes."""
    studio = Studio(desk)
    scene = studio.scene
    former = studio.promote(scene.writer)
    _first_key(studio, former)
    record_id = _stored(studio)
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, former.id
    )
    _own(studio, scene.reader)
    before = _owners(studio)
    for person in (scene.reader, former, scene.stranger):
        assert person.browser.get(_url(studio)).status_code == 404
        assert _put(person, studio, _org_record(studio, record_id, 2, person), 1).status_code == 404
        assert _delete(person, studio).status_code == 404
        assert _reveal(person, studio, 1, record_id).status_code == 404
        moved = _org_record(studio, uuid7(), 2, person)
        assert person.browser.post(
            _url(studio, "/move"), json={"record": moved, "expected_version": 1}
        ).status_code == (404)
    admin = scene.admin
    for path in ("/v1/orgs/not-an-org/kas", f"/v1/orgs/{uuid7()}/kas"):
        assert admin.browser.get(path).status_code == 404
    # an agent is refused the reveal as `human_only` only by an active admin's organization: the agent of a member
    # that is no admin, and any agent on an unknown or malformed organization, get the 404 of the rule
    member_agent = _member_agent(desk, scene.reader)
    refused = _reveal(member_agent, studio, 1, record_id)
    assert (refused.status_code, refused.json()) == (404, {"error": "not_found"})
    agent = admin_agent(desk).actor
    for org in ("not-an-org", uuid7()):
        unknown = agent.browser.post(f"/v1/orgs/{org}/kas/reveal", json={"record_id": record_id, "version": 1})
        assert (unknown.status_code, unknown.json()) == (404, {"error": "not_found"}), org
    assert _owners(studio) == before
    assert studio.audit("credential.reveal") == []


def test_a_reveal_is_audited_without_the_value_and_only_for_the_person(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    response = _reveal(admin, studio, 1, record_id)
    assert (response.status_code, response.json()) == (200, {})
    [(actor_kind, actor_id, _device, target_kind, target_id, detail)] = studio.audit("credential.reveal")
    assert (actor_kind, str(actor_id), target_kind, target_id) == ("user", admin.id, "credential", record_id)
    assert detail == {"kind": KAS, "version": 1, "owner_kind": "org"}
    stale = _reveal(admin, studio, 2, record_id)
    assert (stale.status_code, stale.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    # an agent with its own identity is never shown a password, even of its own admin
    agent = admin_agent(desk).actor
    refused = _reveal(agent, studio, 1, record_id)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden", "detail": {"reason": "human_only"}})
    assert len(studio.audit("credential.reveal")) == 1


def test_a_reveal_names_the_record_the_client_opened(desk: Any) -> None:
    """The login is deleted and stored anew between the client's opening and its report: the new record has version 1
    as well, so the report names the record it opened by ID; the hub refuses the old one (`409 version_conflict`, no
    audit row), audits the new one by its own ID, and answers `404` once no record is stored."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    opened = _stored(studio)
    assert _delete(admin, studio).status_code == 200
    again = _stored(studio)
    refused = _reveal(admin, studio, 1, opened)
    assert (refused.status_code, refused.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert studio.audit("credential.reveal") == []
    assert _reveal(admin, studio, 1, again).status_code == 200
    assert [row[4] for row in studio.audit("credential.reveal")] == [again]
    # an active admin's report of a login that is gone: the missing record, not the 404 rule
    assert _delete(admin, studio).status_code == 200
    gone = _reveal(admin, studio, 1, again)
    assert (gone.status_code, gone.json()) == (404, {"error": "not_found"})
    assert len(studio.audit("credential.reveal")) == 1


def test_a_delete_removes_only_the_record_the_client_showed(desk: Any) -> None:
    """An admin confirmed deleting the login it was shown (version 1): another admin stored version 2 meanwhile, or
    deleted it and stored a new record of version 1; both are `409 version_conflict` with the stored version, and
    nothing is deleted or audited. A delete that names neither the record nor its version (a client from before) is
    `400 request_invalid`; the record shown is deleted."""
    studio = Studio(desk)
    admin, second = studio.scene.admin, studio.promote(studio.scene.writer)
    _first_key(studio, second)
    shown = (_stored(studio), 1)
    assert _put(second, studio, _org_record(studio, shown[0], 2, second), 1).status_code == 200
    stale = _delete(admin, studio, shown)
    assert (stale.status_code, stale.json()) == (409, {"error": "version_conflict", "detail": {"expected": 2}})
    assert _delete(second, studio).status_code == 200
    anew = (_stored(studio), 1)
    replaced = _delete(admin, studio, (shown[0], 1))
    assert (replaced.status_code, replaced.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert _named(studio) == anew
    assert len(studio.audit("credential.delete")) == 1
    named = f"?record_id={anew[0]}"
    above = f"{named}&version=9007199254740992"
    for query in ("", named, "?version=1", "?record_id=x&version=1", f"{named}&version=0", f"{named}&version=x", above):
        # sent as a client that breaks the contract would send it
        malformed = admin.browser.delete(_url(studio, query), extensions={"contract": False})
        assert (malformed.status_code, malformed.json()["error"]) == (400, "request_invalid"), query
    # the contract refuses exactly what the hub refuses: the first version above the largest safe integer is no
    # request of the contract, the largest one is and reaches the version check (no opt-out)
    with pytest.raises(jsonschema.ValidationError, match="does not match"):
        admin.browser.delete(_url(studio, above))
    largest = admin.browser.delete(_url(studio, f"{named}&version=9007199254740991"))
    assert (largest.status_code, largest.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert _named(studio) == anew
    assert _delete(admin, studio, anew).status_code == 200
    [first, last] = studio.audit("credential.delete")
    assert (str(last[1]), last[4], last[5]) == (admin.id, anew[0], {"kind": KAS, "version": 1, "owner_kind": "org"})
    assert str(first[1]) == second.id


HUMAN_ONLY = {"error": "forbidden", "detail": {"reason": "human_only"}}


def _in_session(studio: Studio, agent: Actor) -> Actor:
    """`agent` paired to a platform session, as a session's device pairs one (`hub.agent.session_id` with the device
    and its signature; `agents.scope.session_paired`)."""
    studio.execute(
        "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
        uuid7(),
        studio.scene.device.id,
        bytes(64),
        agent.id,
    )
    return agent


def _rotate_as(studio: Studio, caller: Actor, epoch: int, recipients: list[Actor], records: list[Json]) -> Any:
    body = {"epoch": epoch, "wraps": [studio.wrap(caller, epoch, item) for item in recipients], "records": records}
    return caller.browser.post(f"/v1/orgs/{studio.org}/credentials/rotate", json=body)


def test_an_agent_paired_to_a_session_never_gets_or_changes_the_kas_login(desk: Any) -> None:
    """The owner's order "never to a session": an admin's agent paired to a platform session reads the organization's
    key, so the hub's routes refuse it - after the 404 rule `403 forbidden` `human_only` on every route of the KAS
    login, no `kas` item in `program_records`, and no rotation of the organization's key while the organization holds
    its KAS login (a rotation must carry it); without the KAS login its rotation is the one of before. The same agent
    paired to no session reads it, and a session's agent of a member that is no admin gets the 404 of the rule."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    agent = admin_agent(desk).actor
    readers = [scene.device, scene.other_device, admin, agent]
    session = _in_session(studio, agent)
    # without a KAS login of the organization its rotation is the one of before
    before = _rotate_as(studio, session, 2, readers, [])
    assert (before.status_code, before.json()) == (200, {"epoch": 2, "records": 0})
    record_id = _stored(studio)
    stored = admin.browser.get(_url(studio)).json()
    refused = [
        session.browser.get(_url(studio)),
        _put(session, studio, _org_record(studio, record_id, 2, session), 1),
        _delete(session, studio),
        _reveal(session, studio, 1, record_id),
        session.browser.post(
            _url(studio, "/move"), json={"record": _org_record(studio, record_id, 2, session), "expected_version": 1}
        ),
        _rotate_as(studio, session, 3, readers, []),
    ]
    assert [(response.status_code, response.json()) for response in refused] == [(403, HUMAN_ONLY)] * len(refused)
    # the list of the organization's subscriptions leaves the KAS login out for it, and only for it
    path = f"/v1/orgs/{studio.org}/subscriptions"
    assert [item["kind"] for item in admin.browser.get(path).json()["program_records"]] == [KAS]
    listed = session.browser.get(path)
    assert (listed.status_code, listed.json()["program_records"]) == (200, [])
    # nothing changed: the record, its version and the key's epoch
    assert admin.browser.get(_url(studio)).json() == stored
    assert studio.org_epoch() == 2
    assert studio.audit("credential.reveal") == []
    # the session's agent of a member that is no admin gets the 404 of the rule first
    member = _in_session(studio, _member_agent(desk, scene.reader))
    for response in (
        member.browser.get(_url(studio)),
        _delete(member, studio),
        _reveal(member, studio, 1, record_id),
        member.browser.get(path),
        _rotate_as(studio, member, 3, readers, []),
    ):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # paired to no session again, the admin's agent reads it as before
    studio.execute(
        "UPDATE hub.agent SET session_id = NULL, device_id = NULL, device_sig = NULL WHERE id = %s", agent.id
    )
    assert agent.browser.get(_url(studio)).json() == stored


def test_while_the_kas_login_is_held_no_session_makes_an_admin(desk: Any) -> None:
    """Every active admin reads the KAS login, so while the organization holds it an agent paired to a session makes
    nobody an admin: an invitation, a direct admission and a change of the role are `403 forbidden` `human_only`, and so
    is the acceptance of an admin's invitation it created before; nothing changes. Without the login it makes an admin
    as before; a member it still invites, and the person and the same agent paired to no session make an admin."""
    studio = Studio(desk)
    scene, admin, draft = studio.scene, studio.scene.admin, studio.scene.draft
    _first_key(studio)
    agent = admin_agent(desk).actor
    session = _in_session(studio, agent)
    draft.add("role", session, subject=scene.reader.id, role="admin")
    assert draft.post(session).status_code == 200
    earlier = create_invitation(draft, by=session, role="admin")
    member = create_invitation(draft, by=session)
    assert [earlier.response.status_code, member.response.status_code] == [200, 200]
    _stored(studio)
    anchors = Anchors(desk.world)
    admin_seq, stranger_seq = anchors.certify(admin), anchors.certify(scene.stranger)
    roles = "SELECT principal_id, role FROM hub.org_member WHERE org_id = %s ORDER BY principal_id"
    before = studio.rows(roles, studio.org)

    def posted(wraps: list[Json]) -> httpx.Response:
        response = draft.post(session, wraps)
        draft.drop_pending()
        return response

    refused = [create_invitation(draft, by=session, role="admin").response]
    draft.add("role", session, subject=scene.writer.id, role="admin")
    refused.append(posted([]))
    _admit(draft, session, admin_seq, scene.stranger, stranger_seq, role="admin")
    refused.append(posted(_admit_wraps(draft, session, scene.stranger)))
    refused.append(accept(draft, desk.world.user(), earlier))
    assert [(response.status_code, response.json()) for response in refused] == [(403, HUMAN_ONLY)] * 4
    assert studio.rows(roles, studio.org) == before
    assert create_invitation(draft, by=session).response.status_code == 200
    assert accept(draft, desk.world.user(), member).status_code == 200
    # the person's own invitation of an admin, and the same agent paired to no session
    invited, joined = create_invitation(draft, by=admin, role="admin"), desk.world.user()
    assert accept(draft, joined, invited).status_code == 200
    studio.execute(
        "UPDATE hub.agent SET session_id = NULL, device_id = NULL, device_sig = NULL WHERE id = %s", agent.id
    )
    draft.add("role", agent, subject=scene.writer.id, role="admin")
    assert draft.post(agent).status_code == 200
    for person in (joined, scene.writer):
        assert person.browser.get(_url(studio)).status_code == 200


def test_a_session_that_waited_for_the_first_kas_login_makes_no_admin(desk: Any) -> None:
    """The append decides it under the organization's lock: the first store of the KAS login holds that row and commits
    while the session's change of a role waits behind it."""
    studio = Studio(desk)
    scene, admin, draft = studio.scene, studio.scene.admin, studio.scene.draft
    _first_key(studio)
    session = _in_session(studio, admin_agent(desk).actor)
    record = _org_record(studio, uuid7(), 1, admin, body=STORED_BODY)
    draft.add("role", session, subject=scene.writer.id, role="admin")
    answer = _while_held(
        studio, lambda connection: _first_store(studio, connection, record), lambda: draft.post(session)
    )
    assert (answer.status_code, answer.json()) == (403, HUMAN_ONLY)


def test_a_user_moves_its_own_record_to_the_organization(desk: Any) -> None:
    """The same row and ID: the user's record disappears exactly when the organization's is stored; a repeat is
    answered with the stored version; while the organization holds a record another move changes nothing."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    own = _own(studio, admin)
    record_id = own["header"]["id"]
    # the client opens the user's record and seals the same body for the organization: nothing typed again
    moved = _org_record(studio, record_id, 2, admin, body=OWN_BODY)
    body = {"record": moved, "expected_version": 1}
    wrong = admin.browser.post(_url(studio, "/move"), json={**body, "expected_version": 2})
    assert (wrong.status_code, wrong.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    response = admin.browser.post(_url(studio, "/move"), json=body)
    assert (response.status_code, response.json()) == (200, {"version": 2})
    assert _owners(studio) == [(record_id, studio.org, "org", 2, 1)]
    assert admin.browser.get("/v1/me/credentials/kas").status_code == 404
    # the devices that hold the user's `CK` re-read the user's records, as after a delete; none for the organization
    assert studio.rows("SELECT DISTINCT owner_id::text FROM hub.credential_notice WHERE kind = 'kas'") == [(admin.id,)]
    # the second admin reads what the first moved, without the first typing anything again
    assert _opened(studio, second, second.browser.get(_url(studio)).json(), admin) == OWN_BODY
    assert admin.browser.post(_url(studio, "/move"), json=body).json() == {"version": 2}
    [deleted] = studio.audit("credential.delete")
    assert (deleted[4], deleted[5]) == (record_id, {"kind": KAS, "version": 1, "owner_kind": "user"})
    assert studio.audit("credential.put")[-1][4:] == (record_id, {"kind": KAS, "version": 2, "owner_kind": "org"})
    # the second admin's own record cannot follow while the organization holds one: it stays its owner's
    theirs = _own(studio, second)
    later = _org_record(studio, theirs["header"]["id"], 2, second)
    refused = second.browser.post(_url(studio, "/move"), json={"record": later, "expected_version": 1})
    assert (refused.status_code, refused.json()) == (409, {"error": "conflict", "detail": {"reason": "exists"}})
    assert second.browser.get("/v1/me/credentials/kas").json() == {"record": theirs}
    # a caller without a record of its own moves nothing
    unknown = {"record": _org_record(studio, uuid7(), 2, admin), "expected_version": 1}
    assert admin.browser.post(_url(studio, "/move"), json=unknown).status_code == 404
    assert second.browser.delete("/v1/me/credentials/kas").status_code == 200
    assert _owners(studio) == [(record_id, studio.org, "org", 2, 1)]


NOT_CONTRACT = {"contract": False}


def test_the_routes_take_only_a_well_formed_kas_record(desk: Any) -> None:
    """The organization's routes refuse a record of another kind (the contract allows `kas` only), a version that is
    not `expected_version` + 1, a new record under the ID of another stored record, and a move whose record names
    another ID than the caller's own; nothing changes."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    other_kind = studio.desk.record(
        studio.org_actor, "github", epoch=1, author=admin, key=studio.org_key(1), body={"login": "x"}
    )
    body = {"record": other_kind, "expected_version": 0}
    put = admin.browser.put(_url(studio), json=body, extensions=NOT_CONTRACT)
    assert (put.status_code, put.json()) == (400, {"error": "header_invalid"})
    jumped = _put(admin, studio, _org_record(studio, uuid7(), 3, admin), 0)
    assert (jumped.status_code, jumped.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/record/header/version"]}},
    )
    own = _own(studio, admin)  # another stored record: the admin's own KAS login from before
    taken = _put(admin, studio, _org_record(studio, own["header"]["id"], 1, admin), 0)
    assert (taken.status_code, taken.json()) == (409, {"error": "id_conflict"})
    moved = {"record": _org_record(studio, uuid7(), 2, admin), "expected_version": 1}
    other_id = admin.browser.post(_url(studio, "/move"), json=moved)
    assert (other_id.status_code, other_id.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/record/header/id"]}},
    )
    move_kind = {"record": other_kind, "expected_version": 1}
    refused_kind = admin.browser.post(_url(studio, "/move"), json=move_kind, extensions=NOT_CONTRACT)
    assert (refused_kind.status_code, refused_kind.json()) == (400, {"error": "header_invalid"})
    assert _owners(studio) == [(own["header"]["id"], admin.id, "user", 1, 1)]


def test_switched_on_a_user_stores_no_kas_record_and_keeps_the_one_from_before(desk: Any) -> None:
    studio = Studio(desk)
    writer = studio.scene.writer
    refused = desk.put(writer, desk.record(writer, KAS, body=_body()), 0)
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden", "detail": {"reason": "org_owned"}})
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = 'kas'") == [(0,)]
    own = _own(studio, writer)
    replaced = desk.put(writer, desk.record(writer, KAS, record_id=own["header"]["id"], version=2, body=_body()), 1)
    assert replaced.json() == {"error": "forbidden", "detail": {"reason": "org_owned"}}
    assert writer.browser.get("/v1/me/credentials/kas").json() == {"record": own}
    # the rotation of the user's key seals it again like every record of the user
    rotated = desk.record(
        writer, KAS, record_id=own["header"]["id"], version=2, epoch=2, key=desk.key_only(writer, 2), body=_body()
    )
    recipients = [writer, studio.scene.device, studio.scene.other_device]
    wraps = [desk.wrap(writer, writer, 2, recipient) for recipient in recipients]
    response = writer.browser.post("/v1/me/credentials/rotate", json={"epoch": 2, "wraps": wraps, "records": [rotated]})
    assert response.status_code == 200, response.text
    assert writer.browser.get("/v1/me/credentials/kas").json() == {"record": rotated}
    assert writer.browser.delete("/v1/me/credentials/kas").status_code == 200


def test_the_rotation_of_the_organizations_key_keeps_it_for_the_remaining_admins(desk: Any) -> None:
    """The rotation seals the `kas` record again with the organization's other records, all or nothing: without it the
    rotation changes nothing; with it the remaining admin opens it under the new epoch and a former admin gets nothing
    (here a demotion in the hub's projection of the membership, while the verified log still names its wrap)."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    former = studio.promote(scene.writer)
    _first_key(studio, former)
    record_id = _stored(studio)
    studio.execute(
        "UPDATE hub.org_member SET role = 'member' WHERE org_id = %s AND principal_id = %s", studio.org, former.id
    )
    readers = [scene.device, scene.other_device, admin, former]
    missing = _key_epoch(studio, 2, readers, [])
    assert (missing.status_code, missing.json()) == (409, {"error": "version_conflict"})
    assert _owners(studio) == [(record_id, studio.org, "org", 1, 1)]
    # the rotating client opens the stored login and seals the same body again under the new epoch
    found = _opened(studio, admin, admin.browser.get(_url(studio)).json(), admin)
    assert found == STORED_BODY
    resealed = _org_record(studio, record_id, 2, admin, epoch=2, body=found)
    rotated = _key_epoch(studio, 2, readers, [resealed])
    assert (rotated.status_code, rotated.json()) == (200, {"epoch": 2, "records": 1})
    answer = admin.browser.get(_url(studio)).json()
    assert answer["record"]["header"]["epoch"] == 2
    assert _opened(studio, admin, answer, admin) == STORED_BODY
    # a record sealed under the epoch before is stale now and stores nothing
    stale = _put(admin, studio, _org_record(studio, record_id, 3, admin, epoch=1), 2)
    assert stale.json() == {"error": "epoch_stale"}
    assert _owners(studio) == [(record_id, studio.org, "org", 2, 2)]
    assert former.browser.get(_url(studio)).status_code == 404
    # the rotation noted no change of it for a device, which never reads it
    assert studio.rows("SELECT count(*) FROM hub.credential_notice WHERE kind = 'kas'") == [(0,)]


ROTATE_FIRST = {"error": "conflict", "detail": {"reason": "org_rotate_first"}}


def demote(studio: Studio, user: Actor) -> None:
    """The scene's admin makes `user` a member again in the verified log (log entry `role`), so it reads the
    organization's key no more (`org_cred_readers`)."""
    draft = studio.scene.draft
    draft.add("role", studio.scene.admin, subject=user.id, role="member")
    response = draft.post(studio.scene.admin)
    assert response.status_code == 200, response.text


def _companies(studio: Studio) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT id::text, version, epoch FROM hub.credential WHERE owner_id = %s AND kind = 'github' ORDER BY id",
        studio.org,
    )


def test_a_company_write_waits_for_the_rotation_while_the_kas_logins_author_left(desk: Any) -> None:
    """A company write creates a new epoch of the organization's key and seals no other record again, while a client
    opens a record of an author that left only under the newest epoch it holds: so while the organization's KAS login
    has an author that is no reader of the key any more, the write is `409 conflict` `org_rotate_first` and nothing is
    stored. Without a KAS login, while its author reads the key and after an admin who stays rotated the key (which
    seals the login again under that admin's name) the write makes its epoch as before; the rotation itself is
    unchanged."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    author = studio.promote(scene.writer)
    _first_key(studio, author)
    # without a KAS login of the organization: as before (its epoch wrapped for the admins too, ADR-1892)
    company = studio.company()
    every = [scene.device, scene.other_device, admin, author]
    assert studio.put_company(company, 0, key=studio.key(2, every)).json() == {"version": 1}
    # the KAS login of an admin who reads the key, stored under the newest epoch
    record_id = uuid7()
    stored = _put(author, studio, _org_record(studio, record_id, 1, author, body=STORED_BODY), 0)
    assert (stored.status_code, stored.json()) == (200, {"version": 1})
    assert studio.org_epoch() == 2
    # its author leaves: the next company write would leave the login under an epoch below the newest one, where a
    # client opens a former author's record no more, so it is refused and nothing changes
    demote(studio, author)
    before = (_companies(studio), _owners(studio), studio.audit("credential.put"))
    second = studio.company(record_id=company["header"]["id"], version=2)
    refused = studio.put_company(second, 1)
    assert (refused.status_code, refused.json()) == (409, ROTATE_FIRST)
    new = studio.put_company(studio.company(), 0)
    assert (new.status_code, new.json()) == (409, ROTATE_FIRST)
    assert (_companies(studio), _owners(studio), studio.audit("credential.put")) == before
    assert studio.org_epoch() == 2
    # the login still lies under the newest epoch, so the admin who stays opens it (a client accepts the former author
    # there, ADR-418) and the rotation - unchanged - carries the same body, now signed by that admin
    found = _opened(studio, admin, admin.browser.get(_url(studio)).json(), author)
    assert found == STORED_BODY
    readers = [scene.device, scene.other_device, admin]
    resealed = [
        _org_record(studio, record_id, 2, admin, epoch=3, body=found),
        studio.company(record_id=company["header"]["id"], version=2, epoch=3),
    ]
    rotated = _key_epoch(studio, 3, readers, resealed)
    assert (rotated.status_code, rotated.json()) == (200, {"epoch": 3, "records": 2})
    # then the company write goes on, and the login stays readable with the body it had
    again = studio.company(record_id=company["header"]["id"], version=3)
    assert studio.put_company(again, 2).json() == {"version": 3}
    assert studio.org_epoch() == 4
    assert _opened(studio, admin, admin.browser.get(_url(studio)).json(), admin) == STORED_BODY


def test_a_company_write_before_the_kas_logins_author_leaves_is_the_documented_blocked_case(desk: Any) -> None:
    """ADR-418, "What the refusal does not cover": a company write while the login's author still reads the key is
    accepted (the hub cannot know the author will leave), so after the author leaves the login lies under an epoch below
    the newest one - a client opens such a record of a former author no more, which is blocked on the clients' side
    (`tests/platform/tool/test_org_kas.py`), and the safe order is to rotate first. The hub itself stays unable to tell
    a carried body from a new one: it accepts an admin's correctly signed replacement in the rotation, and from then on
    company writes go on."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    author = studio.promote(scene.writer)
    _first_key(studio, author)
    record_id = uuid7()
    assert _put(author, studio, _org_record(studio, record_id, 1, author, body=STORED_BODY), 0).status_code == 200
    # while the author reads the key, the company write makes its epoch: the login now lies below the newest epoch
    company = studio.company()
    assert studio.put_company(company, 0).json() == {"version": 1}
    assert studio.org_epoch() == 2
    demote(studio, author)
    # the hub refuses the next company write, but the login's epoch is already below the newest one
    refused = studio.put_company(studio.company(record_id=company["header"]["id"], version=2), 1)
    assert (refused.status_code, refused.json()) == (409, ROTATE_FIRST)
    assert admin.browser.get(_url(studio)).json()["record"]["header"]["epoch"] == 1
    # the hub accepts an admin's correctly signed replacement in the rotation (a new body: the clients could not open
    # the old one), which is no carried body - the hub sees only sealed bytes
    replacement = _body("-replaced")
    readers = [scene.device, scene.other_device, admin]
    resealed = [
        _org_record(studio, record_id, 2, admin, epoch=3, body=replacement),
        studio.company(record_id=company["header"]["id"], version=2, epoch=3),
    ]
    rotated = _key_epoch(studio, 3, readers, resealed)
    assert (rotated.status_code, rotated.json()) == (200, {"epoch": 3, "records": 2})
    assert _opened(studio, admin, admin.browser.get(_url(studio)).json(), admin) == replacement
    assert studio.put_company(studio.company(record_id=company["header"]["id"], version=3), 2).json() == {"version": 3}


def test_a_company_write_goes_on_while_an_admins_agent_wrote_the_kas_login(desk: Any) -> None:
    """The author of the KAS login may be an admin's agent; while it reads the organization's key, a company write
    makes its epoch as before."""
    studio = Studio(desk)
    _first_key(studio)
    agent = admin_agent(desk).actor
    stored = _put(agent, studio, _org_record(studio, uuid7(), 1, agent), 0)
    assert (stored.status_code, stored.json()) == (200, {"version": 1})
    assert studio.put_company(studio.company(), 0).json() == {"version": 1}


def _while_held(studio: Studio, hold: Callable[[Any], None], request: Callable[[], httpx.Response]) -> httpx.Response:
    """`request` in a thread of its own while another transaction holds the organization's row (`hold`, which locks
    it, then changes what it changes): the request is seen waiting on that row (`pg_locks`), then the holder commits,
    and the request's answer is returned."""
    answers: list[httpx.Response] = []
    worker = threading.Thread(target=lambda: answers.append(request()))
    with studio.hub.pool.connection() as connection, connection.transaction():
        hold(connection)
        mine = connection.info.backend_pid
        worker.start()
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
            assert time.monotonic() < deadline, "the request never waited on the organization's row"
            time.sleep(0.005)
        assert answers == []
    worker.join(10)
    [answer] = answers
    return answer


def _first_store(studio: Studio, connection: Any, record: Json) -> None:
    """The first store of the KAS login for `_while_held`: the organization's row as `orgkas.put` locks it, then its
    record as it inserts it."""
    connection.execute("SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE", (studio.org,))
    connection.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " owner_kind, created_at, is_primary) VALUES (%s, %s, 'kas', 1, 1, %s, %s, %s, now(), 'org', now(), true)",
        (
            record["header"]["id"],
            studio.org,
            canonical(record["header"]).decode("ascii"),
            b64u_decode(record["ct"]),
            b64u_decode(record["sig"]),
        ),
    )


WRITES = ("put", "delete", "move", "reveal")


@pytest.mark.parametrize("write", WRITES)
def test_a_write_that_waited_for_the_demotion_of_its_admin_is_refused(desk: Any, write: str) -> None:
    """Every write of the KAS login reads the admin right again under the organization's lock: a demotion of the
    caller holds that row (as the log writes it) and commits while the write waits behind it (seen in `pg_locks`), and
    the write answers the `404` of the rule - no record changes and no audit row is written."""
    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    record_id = _stored(studio)
    if write == "move":
        assert _delete(second, studio).status_code == 200
        record_id = _own(studio, second)["header"]["id"]
    before = (_owners(studio), studio.audit("credential.put"), studio.audit("credential.delete"))
    requests: dict[str, Callable[[], httpx.Response]] = {
        "put": lambda: _put(second, studio, _org_record(studio, record_id, 2, second), 1),
        "delete": lambda: _delete(second, studio),
        "move": lambda: second.browser.post(
            _url(studio, "/move"),
            json={"record": _org_record(studio, record_id, 2, second, body=OWN_BODY), "expected_version": 1},
        ),
        "reveal": lambda: _reveal(second, studio, 1, record_id),
    }
    answer = _while_held(studio, _demotion(studio, second), requests[write])
    assert (answer.status_code, answer.json()) == (404, {"error": "not_found"})
    assert (_owners(studio), studio.audit("credential.put"), studio.audit("credential.delete")) == before
    assert studio.audit("credential.reveal") == []


def _log_head(studio: Studio) -> int:
    [(seq,)] = studio.rows("SELECT log_head_seq FROM hub.org WHERE id = %s", studio.org)
    return int(seq)


def _demoted_and_replaced(studio: Studio, person: Actor, record_id: str) -> Callable[[], None]:
    """After the read checked `person`'s right: the scene's admin demotes `person` through the organization's log
    (`demote`, the real append, which updates the organization's row - its head - and the member's role) in a request
    of its own that commits, then another transaction replaces the KAS login with version 2 and commits - the
    replacement is committed after the demotion."""

    def change() -> None:
        head = _log_head(studio)
        failures: list[BaseException] = []

        def append() -> None:
            try:
                demote(studio, person)
            except BaseException as error:  # reported to the test's thread below
                failures.append(error)

        worker = threading.Thread(target=append)
        worker.start()
        worker.join(30)
        assert not worker.is_alive()
        assert failures == []
        assert _log_head(studio) > head  # the organization's row was updated after the read's snapshot began
        replacement = _org_record(studio, record_id, 2, studio.scene.admin)
        with studio.hub.pool.connection() as other, other.transaction():
            other.execute(
                "UPDATE hub.credential SET version = 2, header_text = %s, ct = %s, sig = %s WHERE id = %s",
                (
                    canonical(replacement["header"]).decode("ascii"),
                    b64u_decode(replacement["ct"]),
                    b64u_decode(replacement["sig"]),
                    record_id,
                ),
            )

    return change


@pytest.mark.parametrize("path", ["kas", "subscriptions"])
def test_a_read_never_serves_a_kas_login_stored_after_its_callers_demotion(
    desk: Any, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Both reads of the KAS login - `GET /v1/orgs/{org}/kas` and the `kas` item of `GET /v1/orgs/{org}/subscriptions`
    - check the admin right and read the record in one snapshot (`REPEATABLE READ`): when, right after the right was
    read, the caller is demoted through the organization's log (the real append, which updates the organization's row)
    and the login replaced (both committed, the replacement last), the read serves the record of its snapshot (version
    1), never the replacement, and fails with no serialization error, since no statement of it locks a row; the next
    read is the `404` of the rule."""
    studio = Studio(desk)
    second = studio.promote(studio.scene.writer)
    _first_key(studio, second)
    record_id = _stored(studio)
    change = _demoted_and_replaced(studio, second, record_id)
    pending = [change]

    def once() -> None:
        if pending:
            pending.pop()()

    if path == "kas":
        real_stored = orgkas_hub.stored

        def stored(*args: Any, **kwargs: Any) -> Any:
            once()  # between the right (`admit`) and the record, in the same transaction
            return real_stored(*args, **kwargs)

        monkeypatch.setattr(orgkas_hub, "stored", stored)
        answer = second.browser.get(_url(studio))
        assert answer.status_code == 200, answer.text
        served = answer.json()["record"]
    else:
        real_rows = subscriptions_store.rows_for

        def rows_for(*args: Any, **kwargs: Any) -> Any:
            once()  # right after the right, before every record of the answer is read
            return real_rows(*args, **kwargs)

        monkeypatch.setattr(subscriptions_store, "rows_for", rows_for)
        answer = second.browser.get(f"/v1/orgs/{studio.org}/subscriptions")
        assert answer.status_code == 200, answer.text
        [served] = [item["record"] for item in answer.json()["program_records"] if item["kind"] == KAS]
    assert pending == []  # the demotion and the replacement committed during the read
    assert (served["header"]["id"], served["header"]["version"]) == (record_id, 1)
    assert _named(studio) == (record_id, 2)
    again = second.browser.get(_url(studio) if path == "kas" else f"/v1/orgs/{studio.org}/subscriptions")
    assert (again.status_code, again.json()) == (404, {"error": "not_found"})


def test_a_session_rotation_that_waited_for_the_first_kas_login_is_refused_as_human_only(desk: Any) -> None:
    """The rotation decides a session's refusal under the organization's lock: the first store of the KAS login holds
    that row and commits while the session's rotation waits behind it, and the rotation answers `403 human_only` - not a
    version conflict over a record it was never sent."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    agent = admin_agent(desk).actor
    session = _in_session(studio, agent)
    readers = [scene.device, scene.other_device, admin, agent]
    record = _org_record(studio, uuid7(), 1, admin, body=STORED_BODY)
    answer = _while_held(
        studio,
        lambda connection: _first_store(studio, connection, record),
        lambda: _rotate_as(studio, session, 2, readers, []),
    )
    assert (answer.status_code, answer.json()) == (403, HUMAN_ONLY)
    assert studio.org_epoch() == 1


def test_the_password_never_reaches_the_hub_in_clear(desk: Any, caplog: pytest.LogCaptureFixture) -> None:
    """Every row of every table and every log line of the whole flow - store, replace, reveal, move attempt, rotation,
    delete - holds the password only sealed."""
    caplog.set_level(logging.DEBUG)
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    assert _put(admin, studio, _org_record(studio, record_id, 2, admin), 1).status_code == 200
    assert _reveal(admin, studio, 2, record_id).status_code == 200
    own = _own(studio, studio.scene.admin)
    refused = admin.browser.post(
        _url(studio, "/move"),
        json={"record": _org_record(studio, own["header"]["id"], 2, admin), "expected_version": 1},
    )
    assert refused.status_code == 409
    readers = [studio.scene.device, studio.scene.other_device, admin]
    assert _key_epoch(studio, 2, readers, [_org_record(studio, record_id, 3, admin, epoch=2)]).status_code == 200
    dump = "\n".join(database_dump(desk))
    assert PASSWORD not in dump
    assert LOGIN not in dump
    assert PASSWORD not in caplog.text
    audits = json.dumps(studio.rows("SELECT detail FROM hub.audit WHERE detail IS NOT NULL"), default=str)
    assert PASSWORD not in audits
    assert _delete(admin, studio).status_code == 200


@pytest.mark.parametrize("switches", [without("org_kas")], ids=["org-kas-off"])
def test_switched_off_none_of_it_exists(desk: Any) -> None:
    """Off, the routes do not exist and a user stores a `kas` record as before; a record of the organization stored
    while it was on is still listed for the rotation of the organization's key."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record = _org_record(studio, uuid7(), 1, admin)
    assert _put(admin, studio, record, 0).status_code == 404
    assert admin.browser.get(_url(studio)).status_code == 404
    assert _delete(admin, studio).status_code == 404
    assert _reveal(admin, studio, 1).status_code == 404
    assert admin.browser.post(_url(studio, "/move"), json={"record": record, "expected_version": 1}).status_code == 404
    writer = studio.scene.writer
    stored = desk.put(writer, desk.record(writer, KAS, body=_body()), 0)
    assert (stored.status_code, stored.json()) == (200, {"version": 1})
    # a record of the organization stored while the switch was on
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, 'kas', 1, 1, %s, %s, %s, %s, 'org', %s, true)",
        record["header"]["id"],
        studio.org,
        canonical(record["header"]).decode("ascii"),
        b64u_decode(record["ct"]),
        b64u_decode(record["sig"]),
        now,
        now,
    )
    listed = admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions").json()["program_records"]
    assert [item["kind"] for item in listed] == [KAS]


@pytest.mark.parametrize("switches", [without("org_subscriptions")], ids=["org-subscriptions-off"])
def test_without_the_organizations_subscriptions_no_admin_holds_its_key_and_nothing_answers(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    assert admin.browser.get(_url(studio)).status_code == 404
    record = studio.desk.record(studio.org_actor, KAS, epoch=1, author=admin, key=studio.org_key(1), body=_body())
    assert _put(admin, studio, record, 0).status_code == 404
    assert studio.rows("SELECT count(*) FROM hub.credential WHERE kind = 'kas'") == [(0,)]


@pytest.mark.parametrize("switches", [without("org_subscriptions")], ids=["org-subscriptions-off"])
def test_with_org_kas_on_and_org_subscriptions_off_a_user_stores_a_kas_record_as_before(desk: Any) -> None:
    """The organization's KAS login is on exactly while both switches are on (`routes.org_kas_on`): with
    `org_subscriptions` off a user stores and replaces the own `kas` record as with `org_kas` off, never `org_owned`
    (both on: `test_switched_on_a_user_stores_no_kas_record_and_keeps_the_one_from_before`)."""
    studio = Studio(desk)
    writer = studio.scene.writer
    stored = desk.put(writer, desk.record(writer, KAS, body=_body()), 0)
    assert (stored.status_code, stored.json()) == (200, {"version": 1})
    own = writer.browser.get("/v1/me/credentials/kas").json()["record"]
    replaced = desk.put(writer, desk.record(writer, KAS, record_id=own["header"]["id"], version=2, body=_body()), 1)
    assert (replaced.status_code, replaced.json()) == (200, {"version": 2})
    assert studio.rows("SELECT owner_kind, version FROM hub.credential WHERE kind = 'kas'") == [("user", 2)]
    # the organization's routes stay closed
    assert studio.scene.admin.browser.get(_url(studio)).status_code == 404
