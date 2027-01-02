"""U-HUB-agents (ADR-5003): the steps on agents, sign-in and keys the person's agent with full access takes
(`agent_hub.agents.steps`, `agents.scope.FULL_ACCESS_STEPS`, `orgs.routes.person_steps`).

The parity cases play each step (`route_parity_cases.py`); `test_agent_person_parity_routes.py` compares the outcome
with the person's and sends each request as a revoked agent, as another user's agent and as the agent of an ordinary
session. Here, for the same cases:

- every step is audited with the agent's own proof, for the person, and the person is told;
- an agent revoked after the hub's entry let its request in takes none, and nothing is kept;
- the same request sent again, and one changed on the way, take none;
- no step waits for a confirmation of the person, with the feature `step_confirmation` on or off.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.agents import scope
from agent_hub.agents.notify import KIND
from agent_hub.auth.keys import Principal
from agent_hub.http import pipeline
from agent_hub.orgs import routes as org_routes
from tests.platform.hub.agents import route_parity_cases as cases
from tests.platform.hub.agents.route_parity_stage import Side, Stage, paired, session_agent, staged
from tests.platform.hub.agents.support import agent_row, revoke_after_gate, rows, stored_agent
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.appointing import APPOINTING, Appointment

STEPS: Mapping[str, tuple[str, ...]] = {
    "admin_appoint": (org_routes.APPOINT,),
    "admin_invite": (org_routes.APPOINT,),
    "agent_connect": ("agent_confirm",),
    "agent_revoke": ("agent_revoke", "agents_revoke"),
    "bundle_replace": ("bundle_replace",),
    "confirmation_settings": ("vault_vm", "vault_send", "mailbox_write"),
    "credentials_rotate": ("credentials_rotate",),
    "message_confirm": ("vault_confirm",),
    "orchestrator_make": ("session_orchestrator", "agent_confirm", "orchestrator_handover"),
    "organization_trust": (org_routes.TRUST,),
    "passkey_add": ("passkey_offer", "passkey_add"),
    "passkey_remove": ("passkey_remove",),
    "recovery_begin": ("recovery_new",),
    "session_confirm": ("vault_session_confirm",),
    "step_confirm": ("step_confirm",),
}
"""The acts of each parity case, in the order it takes them."""
SILENT = frozenset({"passkey_offer"})
"""The acts that change nothing yet: the next one tells the person."""
PROVEN = "step_confirm"
"""The case whose act has a challenge of its own (`agent_hub.stepconfirm.agent`), signed before the hub acts on it."""
SIDES: tuple[Side, ...] = ("local", "hosted")
PROOFS = (
    "SELECT detail->>'act', actor_kind, actor_id::text, agent_id::text, detail->>'agent', detail->>'proof',"
    " detail->>'step' FROM hub.audit WHERE action = 'agent.proof' ORDER BY seq"
)
TOLD = "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = %s"
HEADERS = ("agent-key", "agent-time", "agent-nonce", "agent-signature", "content-type")
HUMAN_ONLY = {"error": "forbidden", "detail": {"reason": "human_only"}}


def sent(stage: Stage, monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Every request of the one who acts, as it went over the wire, from now on."""
    kept: list[httpx.Request] = []
    plain = stage.client.request

    def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
        response = plain(method, url, **kwargs)
        kept.append(response.request)
        return response

    monkeypatch.setattr(stage.client, "request", request)
    return kept


def again(hub: HubHarness, request: httpx.Request, *, content: bytes | None = None, url: str | None = None) -> Any:
    """The same signed request once more, with another body or address where given (then outside the contract)."""
    known = {"contract": content is None and url is None}
    headers = {name: request.headers[name] for name in HEADERS if name in request.headers}
    body = request.content if content is None else content
    answer = hub.base.request(request.method, url or str(request.url), headers=headers, content=body, extensions=known)
    return answer.status_code, answer.json()["error"]


def test_the_list_of_the_steps_is_complete() -> None:
    """Every route of `FULL_ACCESS_STEPS` and both steps of an organization are played here, each under its own act."""
    played = {act for acts in STEPS.values() for act in acts}
    assert played == {*scope.FULL_ACCESS_STEPS.values(), org_routes.APPOINT, org_routes.TRUST}
    assert len(set(scope.FULL_ACCESS_STEPS.values())) == len(scope.FULL_ACCESS_STEPS)


@pytest.mark.parametrize("side", SIDES)
@pytest.mark.parametrize("name", sorted(STEPS))
def test_a_step_carries_the_agents_own_proof_and_the_person_is_told(
    name: str, side: Side, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = cases.CASES[name]
    with staged(case.by, side) as stage:
        hub, person, agent = stage.hub, stage.person.id, stage.agent.id
        requests = sent(stage, monkeypatch)
        case.play(stage)
        assert [call.status for call in stage.client.calls if call.status >= 300] == []
        # the act of the agent for its person, never a gesture of the person
        stages = ("issued", "signed", "acted") if name == PROVEN else ("acted",)
        assert rows(hub, PROOFS) == [
            (act, "user", person, agent, agent, "agent_key", step) for act in STEPS[name] for step in stages
        ]
        told = rows(hub, TOLD, KIND)
        assert {recipient for recipient, _ref in told} == {person}
        assert len([ref for _recipient, ref in told if f":{agent}:" in ref]) >= len(set(STEPS[name]) - SILENT)
        # no confirmation of the person was asked for, and none reads as the person's gesture
        confirmed = [(None, UUID(agent))] if name == PROVEN else []
        assert rows(hub, "SELECT proven_by, proven_agent FROM hub.step_confirmation") == confirmed
        # the signature holds for one request: neither again nor for another body or target. An agent that revoked
        # itself has no key any more
        expected = {(401, "nonce_replayed"), *([(401, "key_revoked")] if name == "agent_revoke" else [])}
        before = rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'agent.proof'")
        for request in requests:
            assert again(hub, request) in expected, request.url
            if name != "agent_revoke":
                assert again(hub, request, content=request.content + b" ") == (401, "signature_invalid")
                assert again(hub, request, url=f"{request.url}?x=1") == (401, "signature_invalid")
        assert rows(hub, "SELECT count(*) FROM hub.audit WHERE action = 'agent.proof'") == before


@pytest.mark.parametrize("name", sorted(set(STEPS) - {PROVEN}))  # its revocation: `stepconfirm/test_agent_proof.py`
def test_an_agent_revoked_after_the_gate_takes_no_step(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The person revokes the agent between the hub's entry and the step: the step reads the agent's row in its own
    transaction, refuses, and keeps nothing."""
    case = cases.CASES[name]
    with staged(case.by, "local") as stage:
        revoked = revoke_after_gate(monkeypatch)
        try:
            case.play(stage)
        except Exception:  # the steps need the answer that is refused here
            assert stage.client.calls
        assert set(revoked) == {UUID(stage.agent.id)}
        # a sealed record asks for the key of an active author before the step asks for the agent
        refused = (403, "forbidden") if name == "credentials_rotate" else (401, "key_revoked")
        assert {(call.status, call.body["error"]) for call in stage.client.calls} == {refused}
        kept = "SELECT action FROM hub.audit WHERE agent_id = %s AND result = 'ok' AND action <> 'agent.claim'"
        assert rows(stage.hub, kept, stage.agent.id) == []
        assert rows(stage.hub, TOLD, KIND) == []


@pytest.mark.parametrize("kind", APPOINTING)
def test_an_agent_makes_an_admin_and_a_session_does_not(kind: str) -> None:
    """Each of the three entries that make an admin: nothing is appended for the agent of an ordinary session and for
    an orchestrator made from a session (rule E-72), and the person's agent appends it at once."""
    with staged("admin", "local") as stage:
        made = Appointment(stage.checkpoints, kind, by=stage.actor)
        session = session_agent(stage.hub, stage.person, stage.private, stage.world.device("platform"))
        refused = made.send(session.client(stage.hub))
        assert (refused.status_code, refused.json()) == (403, HUMAN_ONLY)
        assert made.appended() == 0
        response = made.send(stage.actor.browser)
        assert response.status_code == 200, response.text
        assert made.appended() == 1


@pytest.mark.parametrize("kind", ["invite", "admit"])
def test_a_session_still_adds_a_member(kind: str) -> None:
    with staged("admin", "local") as stage:
        made = Appointment(stage.checkpoints, kind, role="member")
        session = session_agent(stage.hub, stage.person, stage.private, stage.world.device("platform"))
        response = made.send(session.client(stage.hub))
        assert response.status_code == 200, response.text
        assert rows(stage.hub, PROOFS) == []


def test_the_steps_of_a_batch_are_read_from_its_entries() -> None:
    """An entry of any other shape is no step of the person: the rules of the log judge it."""
    principal = Principal(kind="agent", key_id="agent." + "0" * 32, principal_id=None, actor_kind="user", attributes={})
    admin = {"body": {"type": "role", "role": "admin"}}
    trust = {"body": {"type": "trust"}}
    assert org_routes.person_steps(principal, [admin, trust, admin]) == (org_routes.APPOINT, org_routes.TRUST)
    others: list[list[dict[str, Any]]] = [[], [{}], [{"body": None}], [{"body": {"type": ["role"], "role": "admin"}}]]
    for bodies in others:
        assert org_routes.person_steps(principal, bodies) == ()
    assert org_routes.person_steps(principal, [{"body": {"type": "role", "role": "member"}}]) == ()
    # the statement of an agent's kind of access is a step with rules of its own (`test_statement.py`)
    stated = {"body": {"type": "agent_access"}}
    assert org_routes.person_steps(principal, [stated, trust]) == (org_routes.TRUST, org_routes.ACCESS)


def test_an_agent_that_revokes_itself_stays_revoked(hub: HubHarness) -> None:
    """An agent may end its own access, and nothing it holds brings it back."""
    agent = stored_agent(hub)
    other = stored_agent(hub, agent.user_id)
    own = f"/v1/me/agents/{agent.agent_id}"
    assert agent.client(hub).delete(own).status_code == 200
    for answer in (agent.client(hub).delete(own), agent.client(hub).get("/v1/agent/me")):
        assert (answer.status_code, answer.json()["error"]) == (401, "key_revoked")
    for target, state in ((agent, "revoked"), (other, "active")):
        row = agent_row(hub, target.agent_id)
        assert row is not None
        assert row["state"] == state


def test_an_agent_paired_to_a_session_after_the_gate_takes_no_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """The step asks for full access again in its own transaction, whatever the hub's entry saw."""
    with staged("writer", "local") as stage:
        hub, person = stage.hub, UUID(stage.person.id)
        made = session_agent(hub, stage.person, stage.private, stage.world.device("platform"))
        [(session,)] = rows(hub, "SELECT session_id::text FROM hub.agent WHERE id = %s", made.agent_id)
        agent, other = stored_agent(hub, person), stored_agent(hub, person)
        monkeypatch.setattr(pipeline, "touch", lambda _context, agent_id: paired(hub, agent_id, session))
        refused = agent.client(hub).delete(f"/v1/me/agents/{other.agent_id}")
        assert (refused.status_code, refused.json()) == (403, {"error": "forbidden"})
        row = agent_row(hub, other.agent_id)
        assert row is not None
        assert row["state"] == "active"
