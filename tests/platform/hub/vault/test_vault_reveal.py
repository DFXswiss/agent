"""U-HUB-vault, ADR-4749 D7 on the base of ADR-4880 (`agent_hub.vault.reveal`): what the agent tool asks before it
gives out one value of an item of the caller's own personal collection.

The person's own identity is answered `{}`. The person's agent with full access - the one the person connected and the
hosted orchestrator - proves the act with its own key: the statement, then the signed request, which is audited as
`agent.proof` with the agent and the person and tells the person.

Attacks: the agent of an ordinary session, the agent of another person (with its own request and with the first
agent's proof), a revoked agent (also one revoked between the statement and the signature), a replayed proof, a proof
for another item, version or field, a signature of another key or over an altered statement, a person who sends a
proof, an item of a workgroup the caller reads, and a value in a row, an audit detail, a notification or a log line."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.support import CANARY, database_dump
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.test_org_kas import HUMAN_ONLY, _in_session, _member_agent
from tests.platform.hub.subscriptions.test_org_kas_full_access import STATEMENT, _hosted, _revoke, _signature, _told
from tests.platform.hub.vault.test_vault import _put, _record, _stored

Json = dict[str, Any]
NOT_FOUND = (404, {"error": "not_found"})
UNCHECKED = {"contract": False}
"""A request the contract does not allow, sent to see the hub refuse it."""


def _url(item: str) -> str:
    return f"/v1/vault/items/{item}/reveal"


def _reveal(caller: Actor, item: str, version: int = 1, field: str = "password", **more: Any) -> httpx.Response:
    return caller.browser.post(_url(item), json={"version": version, "field": field, **more})


def _asked(caller: Actor, item: str, version: int = 1, field: str = "password") -> Json:
    """The statement the hub answers the agent's first request with."""
    response = _reveal(caller, item, version, field)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"proof"}
    found: Json = response.json()["proof"]
    assert set(found) == STATEMENT
    return found


def _proven(  # noqa: PLR0917 - one request: who, which item, version and field, and the proof
    caller: Actor, item: str, asked: Json, signature: str | None = None, version: int = 1, field: str = "password"
) -> httpx.Response:
    """The agent's second request: the same item, version and field with the proof."""
    proof = {"proof_id": asked["proof_id"], "signature": signature or _signature(caller, asked)}
    return _reveal(caller, item, version, field, proof=proof)


def _personal(person: Actor) -> str:
    """An item of the person's own personal collection, stored by the person; its ID."""
    return _stored(person, _record(person, "cred", person.id))


def _steps(studio: Studio) -> list[tuple[Any, ...]]:
    return studio.rows(
        "SELECT detail->>'step', detail->>'agent', detail->>'act', actor_id::text, agent_id::text FROM hub.audit"
        " WHERE action = 'agent.proof' ORDER BY seq"
    )


def test_the_agent_with_full_access_is_let_give_out_a_value_on_its_own_proof(
    desk: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """From the first request to the answer that lets the value out: the statement names exactly this item, version,
    field, agent and person; the signed request is audited as the agent's act for its person, never as the person's
    own; the person is told; and no row, audit detail, notification or log line holds a value."""
    caplog.set_level(logging.DEBUG)
    studio = Studio(desk)
    admin = studio.scene.admin
    item = _personal(admin)
    agent = admin_agent(desk).actor
    asked = _asked(agent, item)
    assert (asked["act"], asked["agent"], asked["person"]) == ("vault_reveal", agent.id, admin.id)
    assert asked["target"] == item
    # the statement alone lets nothing out and tells nobody
    assert _steps(studio) == [("issued", agent.id, "vault_reveal", admin.id, agent.id)]
    assert _told(studio, admin) == []
    done = _proven(agent, item, asked)
    assert (done.status_code, done.json()) == (200, {})
    assert _steps(studio) == [
        (step, agent.id, "vault_reveal", admin.id, agent.id) for step in ("issued", "signed", "acted")
    ]
    proofs = studio.rows("SELECT act, target, acted_at IS NOT NULL FROM hub.agent_proof")
    assert proofs == [("vault_reveal", item, True)]
    assert _told(studio, admin) == [f"agent_act:{agent.id}:vault_reveal:{item}"]
    assert CANARY not in "\n".join(database_dump(desk))
    assert CANARY not in caplog.text
    audits = json.dumps(studio.rows("SELECT detail FROM hub.audit WHERE detail IS NOT NULL"), default=str)
    assert CANARY not in audits
    assert CANARY not in json.dumps(_told(studio, admin))


def test_the_hosted_orchestrator_is_let_give_out_a_value_on_its_own_proof(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    item = _personal(admin)
    hosted = _hosted(studio, admin, admin_agent(desk).actor)
    done = _proven(hosted, item, _asked(hosted, item))
    assert (done.status_code, done.json()) == (200, {})
    assert [row[0] for row in _steps(studio)] == ["issued", "signed", "acted"]
    assert _told(studio, admin) == [f"agent_act:{hosted.id}:vault_reveal:{item}"]


def test_the_person_is_answered_at_once_and_proves_nothing(desk: Any) -> None:
    """The person's own identity shows a value without a record, as the web view does; a proof from a person is
    refused."""
    studio = Studio(desk)
    admin = studio.scene.admin
    item = _personal(admin)
    done = _reveal(admin, item)
    assert (done.status_code, done.json()) == (200, {})
    assert studio.rows("SELECT count(*) FROM hub.agent_proof") == [(0,)]
    assert _told(studio, admin) == []
    asked = _asked(admin_agent(desk).actor, item)
    refused = _reveal(admin, item, proof={"proof_id": asked["proof_id"], "signature": "A" * 86})
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


def test_the_agent_is_asked_only_for_what_its_person_is_answered(desk: Any) -> None:
    """An unknown item, an item of a workgroup the caller reads, another person's personal item and another version:
    the agent gets what its person gets, and no statement."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    agent = admin_agent(desk).actor
    shared = _stored(scene.writer, _record(scene.writer, "wg", scene.wg))
    foreign = _personal(scene.writer)
    for caller in (admin, agent):
        for item in (uuid7(), shared, foreign):
            missing = _reveal(caller, item)
            assert (missing.status_code, missing.json()) == NOT_FOUND, item
        malformed = caller.browser.post(_url("no-id"), json={"version": 1, "field": "password"}, extensions=UNCHECKED)
        assert (malformed.status_code, malformed.json()) == NOT_FOUND
    item = _personal(admin)
    for caller in (admin, agent):
        stale = _reveal(caller, item, 2)
        assert (stale.status_code, stale.json()) == (409, {"error": "version_conflict", "detail": {"expected": 1}})
        body = {"version": 1, "field": "password", "value": "x"}
        valued = caller.browser.post(_url(item), json=body, extensions=UNCHECKED)
        assert (valued.status_code, valued.json()["error"]) == (400, "request_invalid")
    assert studio.rows("SELECT count(*) FROM hub.agent_proof") == [(0,)]


def test_a_proof_lets_out_exactly_what_it_was_asked_for_and_once(desk: Any) -> None:
    """A replayed proof, one for another field, version or item, and a signature over another statement or of another
    key are refused, and nobody is told."""
    studio = Studio(desk)
    admin = studio.scene.admin
    item, other = _personal(admin), _personal(admin)
    agent = admin_agent(desk).actor
    asked = _asked(agent, item)
    for changed in ({"target": other}, {"person": uuid7()}, {"act": "kas_reveal"}):
        altered = _proven(agent, item, asked, _signature(agent, asked, **changed))
        assert (altered.status_code, altered.json()["error"]) == (401, "signature_invalid"), changed
    foreign = _proven(agent, item, asked, _signature(admin, asked))
    assert (foreign.status_code, foreign.json()["error"]) == (401, "signature_invalid")
    # the proof of `password` lets out no other field, and the proof of this item no other item
    field = _proven(agent, item, asked, field="username")
    assert (field.status_code, field.json()["error"]) == (400, "challenge_mismatch")
    moved = _proven(agent, other, asked)
    assert (moved.status_code, moved.json()["error"]) == (400, "challenge_mismatch")
    # the proof of version 1 lets out no version 2: the item was changed in between
    again = _record(admin, "cred", admin.id, item_id=item, version=2)
    assert _put(admin, again).status_code == 200
    stale = _proven(agent, item, asked)
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict")
    newer = _proven(agent, item, asked, version=2)
    assert (newer.status_code, newer.json()["error"]) == (400, "challenge_mismatch")
    assert _told(studio, admin) == []
    # once, and never again
    fresh = _asked(agent, item, 2)
    assert _proven(agent, item, fresh, version=2).status_code == 200
    replayed = _proven(agent, item, fresh, version=2)
    assert (replayed.status_code, replayed.json()["error"]) == (400, "challenge_mismatch")
    assert _told(studio, admin) == [f"agent_act:{agent.id}:vault_reveal:{item}"]


def test_nobody_but_the_persons_agent_with_full_access_is_let_give_out_a_value(desk: Any) -> None:
    """The agent of another person, with its own request and with the first agent's statement, and the agent of an
    ordinary session of the same person."""
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    item = _personal(admin)
    agent = admin_agent(desk).actor
    asked = _asked(agent, item)
    other = _member_agent(desk, scene.writer)
    taken = [_reveal(other, item), _proven(other, item, asked), _proven(other, item, asked, _signature(agent, asked))]
    assert [(response.status_code, response.json()) for response in taken] == [NOT_FOUND] * 3
    # the agent of an ordinary session, of the same person, with a statement its own key signed while it was none
    session = _in_session(studio, agent)
    for response in (_reveal(session, item), _proven(session, item, asked)):
        assert (response.status_code, response.json()) == (403, HUMAN_ONLY)
    assert [row[0] for row in _steps(studio)] == ["issued"]
    assert _told(studio, admin) == []


def test_a_revoked_agent_is_let_give_out_nothing_also_with_a_statement_it_got_before(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    item = _personal(admin)
    agent = admin_agent(desk).actor
    asked = _asked(agent, item)
    signed = _signature(agent, asked)
    _revoke(studio, agent)
    for response in (_reveal(agent, item), _proven(agent, item, asked, signed)):
        assert (response.status_code, response.json()["error"]) == (401, "key_revoked")
    # the revocation voided the statement in its own transaction
    assert studio.rows("SELECT voided_at IS NOT NULL, acted_at FROM hub.agent_proof") == [(True, None)]
    assert [row for row in _told(studio, admin) if "vault_reveal" in row] == []
