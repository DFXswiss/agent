"""The renewal of an agent's full access (`PUT /v1/me/agents/{id}/renewal`, 04-crypto.md section 4.20, ADR-4880).

A verifier that does not trust the hub (a device, the gate of a deploy target) learns of a revocation only from the
hub's log. So that a hub that keeps a revocation back gains a day at most, the person's own client signs a short-lived
renewal with the identity key, and every such verifier needs one that is not over (`crypto.agent.require_fresh`). The
hub only stores and hands out the newest one: it cannot make one, and no agent can (an agent with an own identity holds
no key of its person). The hub's own acts never ask for it: it decides them in the transaction that locks the agent's
row (`agents.fullaccess`), where a revocation counts at once.

The hub checks what it stores, so a broken client is told at once: the person's own active agent with an own identity
(`404 not_found` otherwise, also for a revoked one, whose stored renewal `store.revoke` cleared), and the renewal
against the person's registered identity at the hub's clock (`400 access_not_fresh`, `401 signature_invalid`). One that
ends no later than the stored one changes nothing. The row is locked alone, without the audit lock: nothing here
appends an audit row (the pipeline writes the request's own).
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from agent_hub.agents.store import Connection
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_decode, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError


def renew(connection: Connection, user: UUID, agent_id: UUID, renewal: dict[str, str], now: datetime) -> None:
    """Store the person's renewal `{"fresh_until", "issued_at", "sig"}` for its agent (module docstring)."""
    row = connection.execute(
        "SELECT a.sig_pub, a.gen, a.fresh_until, i.sig_pub FROM hub.agent a"
        " JOIN hub.user_identity i ON i.user_id = a.user_id"
        " WHERE a.id = %s AND a.user_id = %s AND a.state = 'active' AND a.own_identity FOR UPDATE OF a",
        (agent_id, user),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    try:
        until = agent_format.require_fresh(
            bytes(row[3]),
            renewal,
            agent_id=str(agent_id),
            agent_sig=bytes(row[0]),
            gen=row[1],
            now=now,
            user_id=str(user),
        )
    except CryptoError as refused:
        raise HubError(refused.code) from None
    if row[2] is not None and row[2] >= until:
        unchanged()
        return
    connection.execute(
        "UPDATE hub.agent SET fresh_issued_at = %s, fresh_until = %s, fresh_sig = %s WHERE id = %s",
        (parse_time(renewal["issued_at"]), until, b64u_decode(renewal["sig"]), agent_id),
    )
