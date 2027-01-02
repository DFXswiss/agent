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
- `acted`: what those agents made with their own keys, for the same route (`agent_acts`): the view in which the person
  sees it, takes a device over or revokes the agent.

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


ACTS_MOST = 50
"""The most rows of each kind `acted` answers; one more is read and says that more exist."""
_OF_PERSON = "a.user_id = %s AND a.state = 'active'"
_DEVICES = (
    "SELECT t.made_by_agent, t.id, t.org_id, t.wg_id, t.created_at, t.version FROM hub.agent a"
    " JOIN hub.deploy_target t ON t.made_by_agent = a.id AND t.taken_over_at IS NULL"
    f" WHERE {_OF_PERSON} AND a.gen IS NOT DISTINCT FROM t.made_by_gen AND t.retired_at IS NULL"
    " ORDER BY t.created_at DESC, t.id DESC LIMIT %s"
)
_APPROVALS = (
    "SELECT p.agent_id, r.org_id, r.wg_id, r.number, r.request_id, p.fingerprint, p.at, r.state FROM hub.agent a"
    " JOIN hub.release_approval p ON p.agent_id = a.id AND p.person_id = a.user_id"
    " JOIN hub.release_request r ON r.id = p.release_id"
    f" WHERE {_OF_PERSON} AND a.gen IS NOT DISTINCT FROM p.agent_gen ORDER BY p.at DESC, p.id DESC LIMIT %s"
)
_SIGNATURES = (
    "SELECT e.by_agent, e.target_id, e.org_id, e.wg_id, e.request, e.fingerprint, e.received_at, e.seq FROM hub.agent a"
    " JOIN hub.deploy_entry e ON e.by_agent = a.id AND e.by_user = a.user_id"
    f" WHERE {_OF_PERSON} AND a.gen IS NOT DISTINCT FROM e.by_gen"
    " ORDER BY e.received_at DESC, e.target_id DESC, e.seq DESC LIMIT %s"
)
"""What the person's active agents made (`acted`): each statement starts at the agents of the person and reads the
rows bound to one of them through the index of the agent column of its table (`deploy_target_made_by_agent`,
`release_approval_agent`, `deploy_entry_by_agent`), newest first, with a fixed limit. A row counts only while its
agent is active with the generation the row names, so a revoked agent has none."""


def _device(row: tuple[Any, ...]) -> dict[str, Any]:
    agent, target, org, wg, at, version = row
    return {
        "agent_id": str(agent),
        "target_id": str(target),
        "org_id": str(org),
        "wg_id": str(wg),
        "created_at": format_time(at),
        "version": int(version),
    }


def _approval(row: tuple[Any, ...]) -> dict[str, Any]:
    agent, org, wg, number, request, fingerprint, at, state = row
    return {
        "agent_id": str(agent),
        "org_id": str(org),
        "wg_id": str(wg),
        "number": int(number),
        "request_id": str(request),
        "fingerprint": str(fingerprint),
        "at": format_time(at),
        "state": str(state),
    }


def _signature(row: tuple[Any, ...]) -> dict[str, Any]:
    agent, target, org, wg, request, fingerprint, at, seq = row
    return {
        "agent_id": str(agent),
        "target_id": str(target),
        "org_id": str(org),
        "wg_id": str(wg),
        "request_id": str(request),
        "fingerprint": str(fingerprint),
        "at": format_time(at),
        "seq": int(seq),
    }


_KINDS = ("devices", "approvals", "signatures")


def nothing() -> dict[str, Any]:
    """The form of `acted` without a row: what every page but the first names."""
    return {key: value for name in _KINDS for key, value in ((name, []), (f"{name}_more", False))}


def acted(connection: Connection, person: UUID, limit: int = ACTS_MOST) -> dict[str, Any]:
    """What the active agents of `person` made for production with their own keys (ADR-5312), for `GET
    /v1/me/approval-passkeys` (`agent_acts`): the deploy devices bound to them, the release approvals they gave and the
    deploy signatures they stored, newest first, at most `limit` of each, and whether more of a kind exist. Only rows
    of the person's own agents, each named with its agent; never a row of another person or of a revoked agent."""
    answer: dict[str, Any] = {}
    for name, statement, shown in (
        ("devices", _DEVICES, _device),
        ("approvals", _APPROVALS, _approval),
        ("signatures", _SIGNATURES, _signature),
    ):
        rows = connection.execute(statement, (person, limit + 1)).fetchall()
        answer[name] = [shown(tuple(row)) for row in rows[:limit]]
        answer[f"{name}_more"] = len(rows) > limit
    return answer
