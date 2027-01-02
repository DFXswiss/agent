"""The approval key of an agent with full access (ADR-5312 section 4; the routes of `auth.approval_passkeys`).

A person approves with a passkey. Their agent with full access approves with its own signing key, the one its
certificate names: it makes no new key and holds none of the person. The routes of the approval passkeys take the
agent's form:

- `begin` (`POST /v1/me/approval-passkeys/register/begin {own_key: true}`): a challenge of `agent_hub.agents.proof`
  over the agent, its key line and its person (`ask_of`), in the place of creation options.
- `finish` (`POST /v1/me/approval-passkeys/register/finish {proof_id, signature}`): the agent's signature over that
  challenge, once; the agent's own key is its approval key from then on (`agents.production.register_key`). The person
  is told (`agent_act`, `approval_key_add`), and the audit rows `agent.proof` carry `proof: agent_key`.
- `retire`: the key with the credential ID of `agents.production.key_id` is no approval key any more.
- `listed`: the keys of the person's active agents, for `GET /v1/me/approval-passkeys` (`agent_keys`).
- `require_reader`: who reads that list. The person reads it in the browser; an agent that asks for it passes only
  through `agents.fullaccess.require_active_full`, the one access rule of every list of what the person's agents made.

The key is bound to its agent by standing in the agent's row, so it ends with the agent's revocation. It counts only
once the receiving device lists it (`release.trust`), as every approval key.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_core.signing import b64url_encode
from agent_hub.agents import production, proof
from agent_hub.agents.fullaccess import FullAgent, require_active_full
from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import canonical, format_time
from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]


def ask_of(agent: FullAgent) -> proof.Ask:
    """What the agent signs to register its key: itself, its key line and its person."""
    content = {"agent": str(agent.agent_id), "key": production.key_line(agent.sig_pub), "person": str(agent.user_id)}
    return proof.Ask.of(production.KEY_ADD, str(agent.agent_id), canonical(content))


def begin(connection: Connection, principal: Principal, now: datetime) -> dict[str, Any]:
    """The challenge of the agent's registration: the fields of the statement it signs."""
    agent = require_active_full(connection, principal)
    return {"proof": proof.issue(connection, principal, ask_of(agent), now)}


def finish(
    connection: Connection, principal: Principal, proof_id: UUID, signature: str, now: datetime
) -> tuple[dict[str, Any], list[Notification]]:
    """Register the agent's key on its signed proof; the answer and the notification of the person."""
    agent = require_active_full(connection, principal)
    ask = ask_of(agent)
    proof.prove(connection, principal, proof_id, ask, signature, now)
    notices = proof.act_on(connection, agent.agent_id, agent.user_id, proof_id, ask, now)
    production.register_key(connection, production.bound_of(connection, agent), proof_id, now)
    return {"credential_id": b64url_encode(production.key_id(agent.sig_pub))}, notices


def require_reader(connection: Connection, principal: Principal) -> None:
    """Who reads the approval keys of the person's agents (`listed`): the person's browser session, or the person's
    active agent with full access, judged in the transaction of the read (`require_active_full`: `401 key_revoked` for
    a revoked agent or a disabled account, `403 forbidden` for every other agent, such as the agent of a session)."""
    if principal.kind == "agent":
        require_active_full(connection, principal)


def listed(connection: Connection, person: UUID, limit: int) -> list[dict[str, Any]]:
    """The approval keys of the person's active agents as the list shows them, oldest first."""
    return [
        {
            "agent_id": str(agent_id),
            "credential_id": b64url_encode(production.key_id(sig_pub)),
            "key": production.key_line(sig_pub),
            "fingerprint": production.fingerprint(sig_pub),
            "created_at": format_time(at),
        }
        for agent_id, sig_pub, at in production.keys_of(connection, person, limit)
    ]
