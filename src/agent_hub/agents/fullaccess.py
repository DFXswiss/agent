"""The one check of an agent with full access inside the act (ADR-4880).

An agent to which its person gave full access may do on the platform what the person may. The request gate decides on
the state of the agent when the request came in; an act that needs the person decides again inside its own transaction,
because the person may have revoked the agent in between. `require_active_full` is that decision, and every such act
calls it, so no act has a rule of its own.

It passes only an agent that

- signed this request (a principal of kind `agent`),
- is `active` and was confirmed (`confirmed_at`),
- belongs to the person the request acts for, whose account is not disabled,
- has full access: a local agent, or the hosted orchestrator. An agent paired to any other session acts as a session
  and never passes,
- holds no certificate that says otherwise: a certificate that names the limits of a session (`access: session`,
  `agent_hub.crypto.agent.cert_access`) never passes, whatever the row says. A certificate of an older form names no
  kind; the hub's row decides for it.

A revoked agent and a disabled account are `401 key_revoked`, everything else is `403 forbidden`: the refusals these
requests get today.

**Locks.** The row is locked `FOR SHARE` until the act's transaction ends. A revocation needs the row alone, so it
either came first and the act is refused, or it waits until the act is committed. The check takes the hub's global audit
lock before the row: the end of a session holds that lock when it revokes the session's orchestrator
(`agents.orchestrator.end_session`), so the other order would close a cycle. An act therefore locks its own rows first,
then calls this check, then writes and audits. A revocation takes the same two locks in the same order (`lock_audit`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.auth.keys import Principal
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.profiles.model import ORCHESTRATOR

Connection = psycopg.Connection[Any]

_KIND = (
    "CASE WHEN a.session_id IS NULL OR EXISTS (SELECT 1 FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.id = a.session_id AND t.agent_profile->>'name' = %s) THEN 'full' ELSE 'session' END"
)
"""The kind of access of a row: `full` for a local agent and the hosted orchestrator (the profile snapshot of its task,
as `agents.keys.resolve_agent` reads it), `session` for an agent of any other session."""
_AGENT_READ = (
    f"SELECT a.state, a.user_id, a.confirmed_at IS NOT NULL, {_KIND}, u.disabled_at IS NOT NULL, a.own_identity,"
    " a.gen, a.cert, a.kem_pub, a.sig_pub, i.sig_pub"
    " FROM hub.agent a LEFT JOIN hub.principal u ON u.id = a.user_id"
    " LEFT JOIN hub.user_identity i ON i.user_id = a.user_id WHERE a.id = %s"
)
_AGENT = _AGENT_READ + " FOR SHARE OF a"


@dataclass(frozen=True)
class FullAgent:
    """An active agent with full access and the person it acts for, held until the transaction ends."""

    agent_id: UUID
    user_id: UUID
    sig_pub: bytes
    """The agent's own signing key (`agent_hub.agents.proof` checks its signature with it)."""


def lock_audit(connection: Connection) -> None:
    """The hub's global audit lock, held until the transaction ends (module docstring, **Locks**)."""
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))


def kind_of(connection: Connection, agent_id: UUID) -> str:
    """The kind of access the hub's row gives the agent (`_KIND`): what its certificate may name."""
    row = connection.execute(f"SELECT {_KIND} FROM hub.agent a WHERE a.id = %s", (ORCHESTRATOR, agent_id)).fetchone()
    if row is None:
        raise HubError("not_found")
    return str(row[0])


def _certified(row: tuple[Any, ...], agent_id: UUID) -> str | None:
    """The kind the agent's certificate names, None for one that names none; `403 forbidden` for a certificate that is
    not its person's."""
    gen, cert, kem_pub, sig_pub, user_sig = row[6:]
    if user_sig is None or cert is None:
        raise HubError("forbidden")
    try:
        return agent_format.cert_access(
            bytes(user_sig),
            b64u_encode(bytes(cert)),
            agent_id=str(agent_id),
            pub={"kem": b64u_encode(bytes(kem_pub)), "sig": b64u_encode(bytes(sig_pub))},
            user_id=str(row[1]),
            gen=gen,
        )
    except CryptoError:
        raise HubError("forbidden") from None


def require_active_full(connection: Connection, principal: Principal) -> FullAgent:
    """The agent that signed the request, active and with full access, locked until the act's transaction ends (module
    docstring); `401 key_revoked` for a revoked agent or a disabled account, `403 forbidden` for everybody else."""
    agent_id, user = principal.attributes.get("agent_id"), principal.principal_id
    if principal.kind != "agent" or not isinstance(agent_id, UUID) or not isinstance(user, UUID):
        raise HubError("forbidden")
    return still_full(connection, agent_id, user)


def still_full(connection: Connection, agent_id: UUID, person: UUID) -> FullAgent:
    """`require_active_full` without a request: the agent `agent_id` of `person` is still active and has full access.
    For an act the hub completes later on an approval the agent gave before (`agent_hub.agents.proof.act_on`)."""
    lock_audit(connection)
    return _judged(connection.execute(_AGENT, (ORCHESTRATOR, agent_id)).fetchone(), agent_id, person)


def has_full(connection: Connection, agent_id: UUID, person: UUID) -> bool:
    """Whether the agent `agent_id` of `person` is active and has full access now, read without a lock: only for a
    check that lifts a working rule between the person's own agents and opens no step of the person (the lead of an
    orchestrator, `agent_hub.orchestration.gate`, ADR-5431). An act that needs the person calls
    `require_active_full`."""
    try:
        _judged(connection.execute(_AGENT_READ, (ORCHESTRATOR, agent_id)).fetchone(), agent_id, person)
    except HubError:
        return False
    return True


def _judged(row: tuple[Any, ...] | None, agent_id: UUID, person: UUID) -> FullAgent:
    """The decision of the module docstring over the row of the agent."""
    if row is None:
        raise HubError("forbidden")
    state, user, confirmed, kind, disabled, own_identity = row[:6]
    if state == "revoked" or disabled:
        raise HubError("key_revoked")
    if state != "active" or not confirmed or user != person or kind != agent_format.ACCESS_FULL:
        raise HubError("forbidden")
    if own_identity and _certified(tuple(row), agent_id) not in (None, agent_format.ACCESS_FULL):
        raise HubError("forbidden")
    return FullAgent(agent_id=agent_id, user_id=user, sig_pub=bytes(row[9]))
