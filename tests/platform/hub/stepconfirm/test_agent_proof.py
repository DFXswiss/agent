"""U-HUB-stepconfirm (ADR-5003 section 8, step A10): the agent with full access confirms its own request with the proof
of its own key, on the steps of `agents.scope.AGENT_PROVEN_STEPS` and on no other.

Attacks: a stolen key that confirms a step which registers something, a proof used twice, a changed request, a proof
of another agent or of an agent of a session, one signed over another statement, a late one, and an agent revoked
between its proof and its step."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_core.signing import b64url_encode
from agent_hub.agents import proof
from agent_hub.agents.scope import AGENT_PROVEN_STEPS, ORCHESTRATOR_EXCEPTIONS
from agent_hub.stepconfirm import gate
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import hosted_client, local_client, session_client
from tests.platform.hub.stepconfirm.test_step_confirmation import (
    Person,
    approval_key_path,
    person,
    required,
    rows,
    step_proof,
    victim,
)

CONFIRMED = "SELECT outcome, proven_by, proven_agent, used_at IS NOT NULL FROM hub.step_confirmation WHERE id = %s"


def confirm(client: Any, ident: str, signed: dict[str, str]) -> Any:
    return client.post(f"/v1/me/step-confirmations/{ident}/confirm", json={"proof": signed})


def error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def test_the_list_is_closed_and_short() -> None:
    """A step that registers a key, a target or an act of the person is never on it: a stolen key would keep it."""
    assert set(AGENT_PROVEN_STEPS) == {("DELETE", "/v1/me/approval-passkeys/{credential_id}")}
    assert set(AGENT_PROVEN_STEPS) < set(ORCHESTRATOR_EXCEPTIONS)
    assert all(reason.strip() for reason in AGENT_PROVEN_STEPS.values())


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_the_agent_takes_the_step_on_its_own_proof_once(checkpoints: Checkpoints, side: str) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    agent = (local_client if side == "local" else hosted_client)(checkpoints, owner.user_id)
    acting = agent.key.principal.attributes["agent_id"]
    path = approval_key_path(checkpoints, owner.user_id)
    ident = required(agent.delete(path), proof=True)
    signed = step_proof(agent, ident)
    answer = confirm(agent, ident, signed)
    assert (answer.status_code, answer.json()["outcome"]) == (200, "confirmed")
    # the row names the agent and never a passkey of the person
    assert rows(hub, CONFIRMED, UUID(ident)) == [("confirmed", None, acting, False)]
    assert error(confirm(agent, ident, signed)) == (409, "conflict")
    assert agent.delete(path).status_code == 200
    assert rows(hub, CONFIRMED, UUID(ident)) == [("confirmed", None, acting, True)]
    told = rows(hub, "SELECT recipient_id::text, ref FROM hub.notification WHERE ref LIKE 'agent_act:%%'")
    assert told == [(owner.user_id, f"agent_act:{acting}:step_confirm:{ident}")]
    audited = rows(
        hub,
        "SELECT detail->>'step', agent_id FROM hub.audit WHERE action = %s AND target_id = %s ORDER BY seq",
        *(gate.AUDIT, ident),
    )
    assert audited == [(step, acting) for step in ("requested", "confirmed", "used")]
    # the same request again needs a new confirmation and a new proof
    again = required(agent.delete(path), proof=True)
    assert again != ident
    assert error(confirm(agent, again, signed)) == (400, "challenge_mismatch")


def test_a_step_that_is_not_listed_keeps_the_person(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    path = victim(owner.hub, owner.user_id)
    ident = required(agent.delete(path))
    refused = agent.post(f"/v1/agent/step-confirmations/{ident}/proof", json={})
    assert (refused.status_code, refused.json()) == (403, {"error": "forbidden", "detail": {"reason": "human_only"}})
    # a proof of a listed step does not reach over to it
    listed = required(agent.delete(approval_key_path(checkpoints, owner.user_id)), proof=True)
    assert error(confirm(agent, ident, step_proof(agent, listed))) == (403, "forbidden")
    assert rows(owner.hub, CONFIRMED, UUID(ident)) == [(None, None, None, False)]
    assert owner.confirm(ident).status_code == 200  # the person's gesture as before


def test_the_proof_holds_for_exactly_this_request(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    path, other = (approval_key_path(checkpoints, owner.user_id) for _ in range(2))
    ident, second = required(agent.delete(path), proof=True), required(agent.delete(other), proof=True)
    for name, value in {
        "target": second,
        "content": b64url_encode(bytes(32)),
        "act": "passkey_add",
        "challenge": b64url_encode(bytes(32)),
    }.items():
        wrong = step_proof(agent, ident, **{name: value})
        assert error(confirm(agent, ident, wrong)) == (401, "signature_invalid"), name
    signed = step_proof(agent, ident)
    assert error(confirm(agent, second, signed)) == (400, "challenge_mismatch")
    assert confirm(agent, ident, signed).status_code == 200
    required(agent.delete(other), proof=True)
    required(agent.request("DELETE", path, json={}, extensions={"contract": False}), proof=True)
    assert agent.delete(path).status_code == 200


def test_nobody_else_uses_the_confirmation_or_the_proof(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    hub, user = owner.hub, owner.user_id
    agent = local_client(checkpoints, user)
    path = approval_key_path(checkpoints, user)
    ident = required(agent.delete(path), proof=True)
    signed = step_proof(agent, ident)
    stranger = checkpoints.scene.admin
    for client in (local_client(checkpoints, user), local_client(checkpoints, stranger.id)):
        assert error(client.post(f"/v1/agent/step-confirmations/{ident}/proof", json={})) == (404, "not_found")
        assert error(confirm(client, ident, signed)) == (404, "not_found")
    session = session_client(checkpoints, user)
    assert error(confirm(session, ident, signed)) == (403, "forbidden")
    assert session.post(f"/v1/agent/step-confirmations/{ident}/proof", json={}).status_code in (403, 404)
    # a browser session gives a gesture and no proof, an agent a proof and no gesture
    assert error(confirm(owner.browser, ident, signed)) == (403, "forbidden")
    gesture = {"assertion": Person(hub, user, owner.browser).assertion()}
    tried = agent.post(f"/v1/me/step-confirmations/{ident}/confirm", json=gesture)
    assert error(tried) == (403, "forbidden")
    assert rows(hub, CONFIRMED, UUID(ident)) == [(None, None, None, False)]
    assert confirm(agent, ident, signed).status_code == 200


def test_a_late_proof_confirms_nothing(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    path = approval_key_path(checkpoints, owner.user_id)
    ident = required(agent.delete(path), proof=True)
    signed = step_proof(agent, ident)
    owner.hub.clock.advance(proof.TTL.total_seconds())
    assert error(confirm(agent, ident, signed)) == (409, "conflict")
    ident = required(agent.delete(path), proof=True)
    assert confirm(agent, ident, step_proof(agent, ident)).status_code == 200
    owner.hub.clock.advance(gate.TTL.total_seconds())
    assert required(agent.delete(path), proof=True) != ident


def test_a_revocation_ends_the_confirmation_of_its_agent(checkpoints: Checkpoints) -> None:
    """The attack: the thief confirms the step, the person revokes the agent, the thief's request arrives after it, or
    had passed the hub's entry just before."""
    owner = person(checkpoints)
    hub = owner.hub
    agent = local_client(checkpoints, owner.user_id)
    acting = agent.key.principal.attributes["agent_id"]
    path = approval_key_path(checkpoints, owner.user_id)
    ident = required(agent.delete(path), proof=True)
    assert confirm(agent, ident, step_proof(agent, ident)).status_code == 200
    bound = rows(hub, "SELECT method, target, request_sha256 FROM hub.step_confirmation WHERE id = %s", UUID(ident))[0]
    assert owner.browser.delete(f"/v1/me/agents/{acting}").status_code == 200
    assert error(agent.delete(path)) == (401, "key_revoked")
    request = (hub.clock(), UUID(owner.user_id), acting, *bound, hub.clock())
    assert rows(hub, gate._CONSUME, *request) == []
    assert rows(hub, "SELECT acted_at, voided_at IS NOT NULL FROM hub.agent_proof") == [(None, True)]
    assert rows(hub, "SELECT count(*) FROM hub.approval_passkey WHERE retired_at IS NOT NULL") == [(0,)]


def test_a_row_is_never_both_the_persons_and_the_agents(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    path = approval_key_path(checkpoints, owner.user_id)
    ident = required(agent.delete(path), proof=True)
    assert confirm(agent, ident, step_proof(agent, ident)).status_code == 200
    for change in ("proven_by = 'x'", "proof_id = NULL", "proven_agent = user_id"):
        with pytest.raises(psycopg.errors.CheckViolation), owner.hub.pool.connection() as connection:
            connection.execute(f"UPDATE hub.step_confirmation SET {change} WHERE id = %s", (UUID(ident),))
