"""U-HUB-credentials, ADR-4749 D5 and D6 on the base of ADR-4880: the organization's KAS login for the person's agent
with full access.

- D5: the agent proves with its own key that its client shows the password (`POST /v1/orgs/{org}/kas/reveal`): the
  same request answers the statement to sign, the request with the signature writes `credential.reveal` with
  `proof: agent_key` and the agent, and the person is told.
- D6: the person's hosted orchestrator reads, stores, moves and removes the login and rotates the organization's key
  while the login is stored, like the agent the person connected.

Attacks: the agent of an ordinary session, the agent of another person, a revoked agent (also one revoked between the
statement and the signature), a replayed proof, a proof for another record, version or organization, a signature of
another key, a person who sends a proof, and the password in a row, an audit detail, a notification or a log line."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.agents.route_parity_stage import PROFILE, paired
from tests.platform.hub.agents.test_orchestrator import execute, insert_session
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.support import database_dump
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.test_org_kas import (
    HUMAN_ONLY,
    KAS,
    LOGIN,
    PASSWORD,
    STORED_BODY,
    _delete,
    _in_session,
    _member_agent,
    _org_record,
    _own,
    _put,
    _reveal,
    _rotate_as,
    _stored,
    _url,
)
from tests.platform.hub.subscriptions.test_org_owned import _first_key

Json = dict[str, Any]
STATEMENT = {"proof_id", "act", "agent", "challenge", "content", "expires", "person", "target"}
"""The fields of the statement the hub answers (`agent_hub.agents.proof.issue`)."""


def _signature(signer: Actor, asked: Json, **changes: str) -> str:
    """The signature of `signer` over the statement the hub answered, with `changes` to it."""
    said = {**asked, **changes}
    text = agent_format.act_text(
        act=said["act"],
        agent_id=said["agent"],
        challenge=b64u_decode(said["challenge"]),
        content=b64u_decode(said["content"]),
        expires=said["expires"],
        person=said["person"],
        target=said["target"],
    )
    return agent_format.sign_text(signer.identity.sig, text)


def _asked(caller: Actor, studio: Studio, version: int, record_id: str) -> Json:
    """The statement the hub answers the agent's first request with."""
    response = _reveal(caller, studio, version, record_id)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"proof"}
    found: Json = response.json()["proof"]
    assert set(found) == STATEMENT
    return found


def _proven(  # noqa: PLR0917 - one request: who, where, which record and version, and the proof
    caller: Actor, studio: Studio, version: int, record_id: str, asked: Json, signature: str | None = None
) -> httpx.Response:
    """The agent's second request: the same record and version with the proof."""
    proof = {"proof_id": asked["proof_id"], "signature": signature or _signature(caller, asked)}
    body = {"record_id": record_id, "version": version, "proof": proof}
    return caller.browser.post(_url(studio, "/reveal"), json=body)


def _told(studio: Studio, person: Actor) -> list[str]:
    """The references of the notifications that tell `person` of an act of an agent, oldest first."""
    rows = studio.rows(
        "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change' ORDER BY id",
        person.id,
    )
    return [str(row[0]) for row in rows]


def _hosted(studio: Studio, person: Actor, agent: Actor) -> Actor:
    """`agent` as the hosted orchestrator of `person`: paired to the session of a task with the built-in profile
    `orchestrator` in the person's private organization (`route_parity_stage.staged`)."""
    world, hub = studio.desk.world, studio.hub
    private, platform = stored_org(world, person, private=True), world.device("platform")
    task, session = insert_session(hub, private, person, platform)
    execute(hub, "UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", PROFILE, task)
    paired(hub, agent.id, session)
    return agent


def _revoke(studio: Studio, agent: Actor) -> None:
    """The person revokes the agent, as `DELETE /v1/me/agents/{agent_id}` does."""
    person = studio.scene.admin
    response = person.browser.delete(f"/v1/me/agents/{agent.id}")
    assert response.status_code == 200, response.text


# --- D5: the agent shows the password on its own proof ----------------------------------------------------------------


def test_the_agent_with_full_access_shows_the_password_on_its_own_proof(
    desk: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """From the first request to the recorded reveal: the statement names exactly this record, version, organization,
    agent and person; the signed request writes the row as the agent's act for its person, never as the person's own;
    the person is told; and no row, audit detail, notification or log line holds the password."""
    caplog.set_level(logging.DEBUG)
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    agent = admin_agent(desk).actor
    asked = _asked(agent, studio, 1, record_id)
    assert (asked["act"], asked["agent"], asked["person"]) == ("kas_reveal", agent.id, admin.id)
    assert asked["target"] == f"{studio.org}/{record_id}"
    # the statement alone records nothing as shown
    assert studio.audit("credential.reveal") == []
    assert _told(studio, admin) == []
    done = _proven(agent, studio, 1, record_id, asked)
    assert (done.status_code, done.json()) == (200, {})
    [(actor_kind, actor_id, _device, target_kind, target_id, detail)] = studio.audit("credential.reveal")
    assert (actor_kind, str(actor_id), target_kind, target_id) == ("user", admin.id, "credential", record_id)
    assert detail == {"kind": KAS, "version": 1, "owner_kind": "org", "proof": "agent_key", "agent": agent.id}
    named = studio.rows("SELECT agent_id::text FROM hub.audit WHERE action = 'credential.reveal'")
    assert named == [(agent.id,)]
    steps = studio.rows(
        "SELECT detail->>'step', detail->>'agent', detail->>'act', actor_id::text FROM hub.audit"
        " WHERE action = 'agent.proof' ORDER BY seq"
    )
    assert steps == [(step, agent.id, "kas_reveal", admin.id) for step in ("issued", "signed", "acted")]
    assert _told(studio, admin) == [f"agent_act:{agent.id}:kas_reveal:"]
    dump = "\n".join(database_dump(desk))
    assert PASSWORD not in dump
    assert LOGIN not in dump
    assert PASSWORD not in caplog.text
    audits = json.dumps(studio.rows("SELECT detail FROM hub.audit WHERE detail IS NOT NULL"), default=str)
    assert PASSWORD not in audits
    assert PASSWORD not in json.dumps(_told(studio, admin))


def test_the_hosted_orchestrator_shows_the_password_on_its_own_proof(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    done = _proven(hosted, studio, 1, record_id, _asked(hosted, studio, 1, record_id))
    assert (done.status_code, done.json()) == (200, {})
    [row] = studio.audit("credential.reveal")
    assert row[5] == {"kind": KAS, "version": 1, "owner_kind": "org", "proof": "agent_key", "agent": hosted.id}
    assert _told(studio, admin) == [f"agent_act:{hosted.id}:kas_reveal:"]


def test_the_agent_is_asked_only_after_the_checks_of_its_person(desk: Any) -> None:
    """The agent gets what its person gets for a record that is gone or replaced, and no statement for it."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    agent = admin_agent(desk).actor
    for caller in (admin, agent):
        missing = _reveal(caller, studio, 1, uuid7())
        assert (missing.status_code, missing.json()) == (404, {"error": "not_found"})
    record_id = _stored(studio)
    for caller in (admin, agent):
        stale = _reveal(caller, studio, 2, record_id)
        assert (stale.status_code, stale.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
    assert studio.rows("SELECT count(*) FROM hub.agent_proof") == [(0,)]
    # a person proves nothing with the key of an agent
    asked = _asked(agent, studio, 1, record_id)
    body = {"record_id": record_id, "version": 1, "proof": {"proof_id": asked["proof_id"], "signature": "A" * 86}}
    refused = admin.browser.post(_url(studio, "/reveal"), json=body)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert studio.audit("credential.reveal") == []


def test_a_proof_shows_exactly_the_record_it_was_asked_for_and_once(desk: Any) -> None:
    """A replayed proof, one for another version or another record, and a signature over another statement or of
    another key are refused, and nothing is recorded as shown."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    agent = admin_agent(desk).actor
    asked = _asked(agent, studio, 1, record_id)
    # a signature over an altered statement, and one of another key
    for changed in ({"target": f"{studio.org}/{uuid7()}"}, {"person": uuid7()}, {"act": "kas_delete"}):
        altered = _proven(agent, studio, 1, record_id, asked, _signature(agent, asked, **changed))
        assert (altered.status_code, altered.json()["error"]) == (401, "signature_invalid"), changed
    foreign = _proven(agent, studio, 1, record_id, asked, _signature(admin, asked))
    assert (foreign.status_code, foreign.json()["error"]) == (401, "signature_invalid")
    assert studio.audit("credential.reveal") == []
    # the proof of version 1 shows no version 2: the record was replaced in between
    assert _put(admin, studio, _org_record(studio, record_id, 2, admin), 1).status_code == 200
    stale = _proven(agent, studio, 1, record_id, asked)
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict")
    other = _proven(agent, studio, 2, record_id, asked)
    assert (other.status_code, other.json()["error"]) == (400, "challenge_mismatch")
    assert studio.audit("credential.reveal") == []
    # once, and never again
    fresh = _asked(agent, studio, 2, record_id)
    assert _proven(agent, studio, 2, record_id, fresh).status_code == 200
    replayed = _proven(agent, studio, 2, record_id, fresh)
    assert (replayed.status_code, replayed.json()["error"]) == (400, "challenge_mismatch")
    assert len(studio.audit("credential.reveal")) == 1
    assert _told(studio, admin) == [f"agent_act:{agent.id}:kas_reveal:"]


def test_nobody_but_the_agent_with_full_access_of_an_admin_shows_the_password(desk: Any) -> None:
    """The agent of an ordinary session, the agent of another admin with the first agent's proof, the agent of a member
    that is no admin and a revoked agent."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    second = studio.promote(scene.writer)
    _first_key(studio, second)
    record_id = _stored(studio)
    agent = admin_agent(desk).actor
    asked = _asked(agent, studio, 1, record_id)
    # the agent of another person, an admin as well: the first agent's statement is none of its own
    other = _member_agent(desk, second)
    taken = _proven(other, studio, 1, record_id, asked)
    assert (taken.status_code, taken.json()) == (404, {"error": "not_found"})
    taken = _proven(other, studio, 1, record_id, asked, _signature(agent, asked))
    assert (taken.status_code, taken.json()) == (404, {"error": "not_found"})
    # the agent of a member that is no admin gets the 404 of the rule, with and without a proof
    member = _member_agent(desk, scene.reader)
    for response in (_reveal(member, studio, 1, record_id), _proven(member, studio, 1, record_id, asked)):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # the agent of an ordinary session, of the same admin, with a statement its own key signed while it was none
    session = _in_session(studio, agent)
    for response in (_reveal(session, studio, 1, record_id), _proven(session, studio, 1, record_id, asked)):
        assert (response.status_code, response.json()) == (403, HUMAN_ONLY)
    assert studio.audit("credential.reveal") == []
    assert _told(studio, admin) == []


def test_a_revoked_agent_shows_nothing_also_with_a_statement_it_got_before(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    agent = admin_agent(desk).actor
    asked = _asked(agent, studio, 1, record_id)
    signed = _signature(agent, asked)
    _revoke(studio, agent)
    for response in (_reveal(agent, studio, 1, record_id), _proven(agent, studio, 1, record_id, asked, signed)):
        assert (response.status_code, response.json()["error"]) == (401, "key_revoked")
    assert studio.audit("credential.reveal") == []
    # the revocation voided the statement in its own transaction
    assert studio.rows("SELECT voided_at IS NOT NULL, acted_at FROM hub.agent_proof") == [(True, None)]


# --- D6: the hosted orchestrator uses the login -----------------------------------------------------------------------


def test_the_hosted_orchestrator_uses_the_login_as_its_person_does(desk: Any) -> None:
    """It reads, replaces, lists, rotates with the login stored, moves and removes; each write is audited with the
    agent and tells the person."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    stored = admin.browser.get(_url(studio)).json()
    read = hosted.browser.get(_url(studio))
    assert (read.status_code, read.json()) == (200, stored)
    path = f"/v1/orgs/{studio.org}/subscriptions"
    assert [item["kind"] for item in hosted.browser.get(path).json()["program_records"]] == [KAS]
    replaced = _put(hosted, studio, _org_record(studio, record_id, 2, hosted), 1)
    assert (replaced.status_code, replaced.json()) == (200, {"version": 2})
    readers = [scene.device, scene.other_device, admin, hosted]
    again = _org_record(studio, record_id, 3, hosted, epoch=2)
    rotated = _rotate_as(studio, hosted, 2, readers, [again])
    assert (rotated.status_code, rotated.json()) == (200, {"epoch": 2, "records": 1})
    removed = _delete(hosted, studio)
    assert removed.status_code == 200, removed.text
    own = _own(studio, admin)
    moved = hosted.browser.post(
        _url(studio, "/move"),
        json={"record": _org_record(studio, own["header"]["id"], 2, hosted, body=STORED_BODY), "expected_version": 1},
    )
    assert (moved.status_code, moved.json()) == (200, {"version": 2})
    writes = studio.rows(
        "SELECT action, agent_id::text FROM hub.audit WHERE action IN ('credential.put', 'credential.delete')"
        " ORDER BY seq"
    )
    # the admin's store, then the orchestrator's: the replacement, the removal and the two rows of the move at least
    assert writes[0] == ("credential.put", None)
    assert {agent for _action, agent in writes[1:]} == {hosted.id}
    assert len(writes) >= 5
    told = _told(studio, admin)
    assert set(told) == {f"credential_changed:{hosted.id}:kas"}
    assert len(told) >= 3  # the replacement, the removal and the move


def test_the_agent_of_an_ordinary_session_still_gets_nothing_of_the_login(desk: Any) -> None:
    """Opening the step for the hosted orchestrator opens nothing for the agent of an ordinary session, of the same
    admin and with the same key of the organization."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    session = _in_session(studio, admin_agent(desk).actor)
    readers = [scene.device, scene.other_device, admin, session]
    refused = [
        session.browser.get(_url(studio)),
        _put(session, studio, _org_record(studio, record_id, 2, session), 1),
        _delete(session, studio),
        session.browser.post(
            _url(studio, "/move"), json={"record": _org_record(studio, record_id, 2, session), "expected_version": 1}
        ),
        _rotate_as(studio, session, 2, readers, []),
    ]
    assert [(response.status_code, response.json()) for response in refused] == [(403, HUMAN_ONLY)] * len(refused)
    listed = session.browser.get(f"/v1/orgs/{studio.org}/subscriptions")
    assert (listed.status_code, listed.json()["program_records"]) == (200, [])
    assert studio.org_epoch() == 1


def test_a_revoked_hosted_orchestrator_and_the_one_of_another_person_get_nothing(desk: Any) -> None:
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    record_id = _stored(studio)
    # the hosted orchestrator of a member that is no admin: the 404 of the rule
    member = _hosted(studio, scene.reader, _member_agent(desk, scene.reader))
    for response in (
        member.browser.get(_url(studio)),
        _put(member, studio, _org_record(studio, record_id, 2, member), 1),
        _delete(member, studio),
    ):
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    _revoke(studio, hosted)
    for response in (
        hosted.browser.get(_url(studio)),
        _put(hosted, studio, _org_record(studio, record_id, 2, hosted), 1),
        _delete(hosted, studio),
    ):
        assert (response.status_code, response.json()["error"]) == (401, "key_revoked")
    assert admin.browser.get(_url(studio)).json()["record"]["header"]["version"] == 1
