"""The agent's own proof in the place of the person's step confirmation (ADR-5003 section 8, step A10).

A step confirmation binds a gesture of the person to one request of an agent. The person's agent with full access has no
gesture and never gives the person's; for a step of `agents.scope.AGENT_PROVEN_STEPS` it proves the request with its own
key (`agent_hub.agents.proof`, ADR-4880):

1. The step is refused `403 confirmation_required` as before, which stores the confirmation.
2. `issue` (`POST /v1/agent/step-confirmations/{confirmation_id}/proof`): a fresh challenge over this very confirmation.
   The signed content names the confirmation, its method and target and the SHA-256 of the exact body, all read from the
   hub's row (`ask_of`), so a changed request needs a new confirmation and a new proof.
3. `confirm` (`POST /v1/me/step-confirmations/{confirmation_id}/confirm {proof}`): the signature. The confirmation is
   decided with `proven_agent` and `proof_id`; `proven_by`, the person's passkey, stays empty, so the row never reads as
   a gesture of the person.
4. The agent repeats the step; the gate uses the confirmation and the proof in one transaction, once (`spend`), and the
   person is told (`agent_act`, `step_confirm`).

The attack this closes: an agent that could confirm any step would open every step of the person at once, among them
those that leave something behind when the agent is revoked. So the list of the steps is closed and each entry says why
it is safe; a challenge holds for five minutes, one agent and one request; and a revocation ends the open ones
(`agents.proofend`) and every confirmation its agent has not used. An agent of a session is refused at the gate, and the
confirmation of another agent is unknown to this one.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import proof
from agent_hub.agents.scope import AGENT_PROVEN_STEPS
from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]
ACT = "step_confirm"
_ROW = (
    "SELECT method, route, target, request_sha256, outcome, expires_at FROM hub.step_confirmation"
    " WHERE id = %s AND user_id = %s AND agent_id = %s FOR UPDATE"
)
_DECIDE = (
    "UPDATE hub.step_confirmation SET decided_at = %s, outcome = 'confirmed', proven_agent = agent_id, proof_id = %s"
    " WHERE id = %s"
)


def ask_of(ident: UUID, method: str, target: str, request_sha256: bytes) -> proof.Ask:
    """What the agent signs for the confirmation `ident`: exactly the request it is about."""
    content = {
        "confirmation": str(ident),
        "method": method,
        "request_sha256": b64u_encode(bytes(request_sha256)),
        "target": target,
    }
    return proof.Ask.of(ACT, str(ident), canonical(content))


def open_ask(connection: Connection, principal: Principal, ident: UUID, now: datetime) -> tuple[proof.Ask, str, str]:
    """The ask of an open confirmation of this very agent, locked, with its method and route: `404 not_found` for any
    other one, `409 conflict` for a decided or expired one, `403 forbidden` for a step the person alone confirms."""
    row = connection.execute(_ROW, (ident, principal.principal_id, principal.attributes.get("agent_id"))).fetchone()
    if row is None:
        raise HubError("not_found")
    method, route, target, digest, outcome, expires = row
    if outcome is not None or expires <= now:
        raise HubError("conflict")
    if (method, route) not in AGENT_PROVEN_STEPS:
        raise HubError("forbidden", detail={"reason": "human_only"})
    return ask_of(ident, method, target, bytes(digest)), method, route


def issue(connection: Connection, principal: Principal, ident: UUID, now: datetime) -> dict[str, Any]:
    """The challenge of the confirmation `ident`: the fields of the statement the agent signs."""
    ask, _method, _route = open_ask(connection, principal, ident, now)
    return proof.issue(connection, principal, ask, now)


def decide(  # noqa: PLR0917 - whose, which confirmation, which proof, the signature and the time
    connection: Connection, principal: Principal, ident: UUID, proof_id: UUID, signature: str, now: datetime
) -> tuple[str, str]:
    """Confirm the step with the signed proof; its method and route, for the audit row of the caller."""
    ask, method, route = open_ask(connection, principal, ident, now)
    proof.prove(connection, principal, proof_id, ask, signature, now)
    connection.execute(_DECIDE, (now, proof_id, ident))
    return method, route


def spend(  # noqa: PLR0917 - whose, which confirmation and proof, and what the request is
    connection: Connection,
    user: UUID,
    ident: UUID,
    row: tuple[UUID, UUID],
    request: tuple[str, str, bytes],
    now: datetime,
) -> list[Notification]:
    """The agent `row[0]` takes the step it confirmed on its proof `row[1]`: once, and only while it is active."""
    agent, proof_id = row
    return proof.act_on(connection, agent, user, proof_id, ask_of(ident, *request), now)
