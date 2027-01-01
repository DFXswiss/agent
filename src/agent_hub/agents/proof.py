"""The agent's own proof for an act that a person proves with a passkey (ADR-4880).

A person confirms such an act with a gesture on their authenticator. An agent has no authenticator, and nobody copies
the person's. An agent with full access proves the act with its own key instead: it signs a statement about exactly this
act. The hub never records that as a gesture of the person: every audit row of it says `proof: agent_key` and names the
agent and the person (`DETAIL`).

One proof is one row of `hub.agent_proof` and goes this way, each step in the transaction of its caller:

1. `issue`: the agent asks for an act; the hub draws a random challenge (32 bytes, `TTL`) and keeps what it was asked:
   the act, its target and the SHA-256 of its content. The answer holds every field of the statement. The statement
   has no field for an organization: an act that belongs to one names it in its target (`Ask.in_org`).
2. `prove`: the agent signs `agent_hub.crypto.agent.act_text` over these fields with its own key. The hub builds the
   statement from its row, never from what the agent sends along, so a changed act, target or content, another agent,
   another person or a later time does not verify. A challenge is used once.
3. `act_on`: the act itself. It takes the proven row once and marks it acted. An act that follows at once calls it in
   the same transaction as `prove`; one the hub completes later (an approval that waits for something) calls it then,
   within `VALID` of the proof.

Every step asks `agent_hub.agents.fullaccess` first, which locks the agent's row: only the person's active agent with
full access gets through, and a revocation waits for a step that runs or stops the next one. The revocation also voids
the open rows of the agent (`agents.proofend.void`), so nothing it left behind is acted on. `act_on` gives back the
notification of the person (`agent_hub.agents.notify.agent_act`); the caller publishes it after its commit
(`publish_rows`), so informing the person neither delays nor stops the act.

This module opens no step: an act uses it once its own change calls it. The hub never deletes a row (rule E-66).
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.fullaccess import FullAgent, require_active_full, still_full
from agent_hub.agents.notify import agent_act
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.keys import Principal
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]
TTL = timedelta(minutes=5)
"""How long a challenge may be signed: as long as a person has for a step (`agent_hub.stepconfirm.gate.TTL`)."""
VALID = timedelta(hours=24)
"""How long a proven act may wait for the hub to complete it: as long as an approval of a deploy (ADR-849)."""
AUDIT = "agent.proof"
AGENT_KEY = "agent_key"
DETAIL: Mapping[str, str] = {"proof": AGENT_KEY}
"""What every audit row of an act proven this way carries, so it is never taken for a gesture of the person."""
ACT = re.compile(r"[a-z][a-z0-9_]{0,63}")
TARGET = re.compile(r"[!-~]{1,256}")


@dataclass(frozen=True)
class Ask:
    """One act: its name, what it changes and the SHA-256 of its exact content (the request body, or the text a person
    would confirm)."""

    act: str
    target: str
    content: bytes

    @classmethod
    def of(cls, act: str, target: str, content: bytes) -> Ask:
        """The act over the bytes `content`; a name or target out of form is `400 request_invalid`."""
        if ACT.fullmatch(act) is None or TARGET.fullmatch(target) is None:
            raise HubError("request_invalid")
        return cls(act=act, target=target, content=hashlib.sha256(content).digest())

    @classmethod
    def in_org(cls, act: str, org: UUID, name: str, content: bytes) -> Ask:
        """The act `act` on `name` in the organization `org`: its target is `<org>/<name>`
        (`agent_hub.crypto.agent.act_target`). Every act that belongs to an organization is asked this way, so its
        proof holds in that organization alone, here and at a receiver outside the hub (`log.wraps.require_full_act`);
        a name out of form is `400 request_invalid`."""
        try:
            target = agent_format.act_target(str(org), name)
        except CryptoError:
            raise HubError("request_invalid") from None
        return cls.of(act, target, content)


_INSERT = (
    "INSERT INTO hub.agent_proof (id, agent_id, user_id, act, target, content_sha256, challenge, created_at,"
    " expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
_REPLACE = (
    "UPDATE hub.agent_proof SET voided_at = %s WHERE agent_id = %s AND act = %s AND target = %s"
    " AND signed_at IS NULL AND acted_at IS NULL AND voided_at IS NULL"
)
"""A new challenge for an act ends the unsigned ones of the same agent for it, so repeats never pile up."""
_ROW = (
    "SELECT act, target, content_sha256, challenge, expires_at, signed_at, acted_at, voided_at FROM hub.agent_proof"
    " WHERE id = %s AND agent_id = %s AND user_id = %s FOR UPDATE"
)


def _audit(  # noqa: PLR0917 - the parts of one audit row
    connection: Connection, agent: FullAgent, ident: UUID, ask: Ask, step: str, now: datetime
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=agent.user_id,
            action=AUDIT,
            result="ok",
            target_kind="agent_proof",
            target_id=str(ident),
            detail={**DETAIL, "agent": str(agent.agent_id), "act": ask.act, "step": step},
            agent_id=agent.agent_id,
        ),
    )


def issue(connection: Connection, principal: Principal, ask: Ask, now: datetime) -> dict[str, Any]:
    """A fresh challenge for `ask` (module docstring, step 1): the fields of the statement the agent signs."""
    agent = require_active_full(connection, principal)
    ident, challenge = UUID(uuid7(int(now.timestamp() * 1000))), secrets.token_bytes(agent_format.CHALLENGE_BYTES)
    expires = now + TTL
    connection.execute(_REPLACE, (now, agent.agent_id, ask.act, ask.target))
    connection.execute(
        _INSERT, (ident, agent.agent_id, agent.user_id, ask.act, ask.target, ask.content, challenge, now, expires)
    )
    _audit(connection, agent, ident, ask, "issued", now)
    return {
        "proof_id": str(ident),
        "act": ask.act,
        "agent": str(agent.agent_id),
        "challenge": b64u_encode(challenge),
        "content": b64u_encode(ask.content),
        "expires": format_time(expires),
        "person": str(agent.user_id),
        "target": ask.target,
    }


def _open(connection: Connection, agent: FullAgent, ident: UUID, ask: Ask) -> tuple[Any, ...]:
    """The agent's row for exactly this act that was neither acted on nor voided, locked: `404 not_found` for an
    unknown one or one of another agent, `400 challenge_mismatch` for another act or one that is used up."""
    row = connection.execute(_ROW, (ident, agent.agent_id, agent.user_id)).fetchone()
    if row is None:
        raise HubError("not_found")
    if (row[0], row[1], bytes(row[2])) != (ask.act, ask.target, ask.content) or row[6:] != (None, None):
        raise HubError("challenge_mismatch")
    return tuple(row)


def prove(  # noqa: PLR0917 - one proof: who, which challenge, which act, the signature and the time
    connection: Connection, principal: Principal, ident: UUID, ask: Ask, signature: str, now: datetime
) -> FullAgent:
    """The agent's signature over the statement of the challenge `ident` for `ask` (module docstring, step 2):
    `401 signature_invalid` for any other signature, `400 challenge_mismatch` for one used, replaced or expired."""
    agent = require_active_full(connection, principal)
    row = _open(connection, agent, ident, ask)
    if row[5] is not None or row[4] <= now:
        raise HubError("challenge_mismatch")
    text = agent_format.act_text(
        act=ask.act,
        agent_id=str(agent.agent_id),
        challenge=bytes(row[3]),
        content=ask.content,
        expires=format_time(row[4]),
        person=str(agent.user_id),
        target=ask.target,
    )
    try:
        agent_format.verify_text(agent.sig_pub, signature, text)
    except CryptoError:
        raise HubError("signature_invalid") from None
    connection.execute(
        "UPDATE hub.agent_proof SET signed_at = %s, signature = %s WHERE id = %s", (now, signature, ident)
    )
    _audit(connection, agent, ident, ask, "signed", now)
    return agent


def act_on(  # noqa: PLR0917 - one proof: whose, which challenge, which act and the time
    connection: Connection, agent_id: UUID, person: UUID, ident: UUID, ask: Ask, now: datetime
) -> list[Notification]:
    """The act happens in this transaction on the proof `ident` (module docstring, step 3): once, within `VALID`, and
    only while the agent is still active. The notification of the person, to publish after the commit."""
    agent = still_full(connection, agent_id, person)
    row = _open(connection, agent, ident, ask)
    if row[5] is None or row[5] + VALID <= now:
        raise HubError("challenge_mismatch")
    connection.execute("UPDATE hub.agent_proof SET acted_at = %s WHERE id = %s", (now, ident))
    _audit(connection, agent, ident, ask, "acted", now)
    return agent_act(connection, person, agent_id, ask.act, ask.target, now)
