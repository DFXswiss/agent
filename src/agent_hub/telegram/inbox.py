"""The messages of a person's linked Telegram account for the person's agents with full access (ADR-5556).

The device that serves a person's Telegram channel hands every incoming message of a linked account to the person's
hosted orchestrator (ADR-706). An agent to which the person gave full access may do what the person may (KONZEPT E-107,
ADR-4749, ADR-4880), so the same device hands the same message to each such local agent as well - through the hub, which
only carries it:

- The device seals one envelope per message and agent to the X25519 key of that agent and signs it with its device key
  (`contracts/common.json` `telegram_inbox_envelope`: the form of a device response with the kind `KIND`). The hub
  holds no key that opens it. It checks the signature and the header and stores the envelope as text
  (`hub.telegram_inbox`); it never reads, logs, audits or notifies a text.
- `store` takes envelopes only from the device and session that serve the owner's channel (the caller checks
  `agent_hub.agents.hosted.channel`) and only for an agent that is, inside this transaction, an active local agent with
  full access of the owner: a row of `local_agents` that passes `agent_hub.agents.fullaccess.still_full`, the one check
  of ADR-4880, which holds the agent's row until the commit. A message for any other agent is dropped and counted. The
  hosted orchestrator gets its messages from the bridge itself and is no recipient here.
- `page` answers the envelopes of exactly the agent that signed the request, after `require_active_full` in the same
  transaction: a revoked agent gets `401 key_revoked`, everybody else - an agent of a session, another person's agent,
  a browser session - `403 forbidden`. `channel` says whether a device takes the messages at all, so an agent whose
  person has no bot or no serving device reads that, not a refusal and not an empty list without a reason.
- A row goes `KEEP` after the hub stored it (`expire`, the job `telegram.inbox_expire`) and with the revocation of its
  agent, in the transaction of the revocation (`agent_hub.agents.inboxend`). `hub.row_history` keeps what a removed row
  was without its envelope (`agent_hub.storage.history`).

**Locks.** `store` and `page` call the check of `fullaccess` before they write or read: it takes the hub's audit lock
and then the agent's row, the order a revocation takes them in. `store` locks the agents in the order of their IDs.
`expire` takes the audit lock before it deletes, for its audit rows.

**Audit and notice.** `telegram.inbox` with counts only (`stored` per agent and request, `expired` per agent and pass,
`revoked` per agent). The first message the hub stores for an agent while it holds none for it tells the person:
`agent.account_change` with `agent_act:<agent>:telegram_inbox:<device>`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import fullaccess, hosted
from agent_hub.agents.notify import agent_act
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.keys import Principal
from agent_hub.credentials.records import device_key
from agent_hub.crypto import request as request_format
from agent_hub.crypto.encoding import canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification
from agent_hub.telegram import store as bots

Connection = psycopg.Connection[Any]
KIND = "telegram.inbox"
"""The kind in the header of an inbox envelope; no device request has it, so no reader takes one for the other."""
ACT = "telegram_inbox"
"""The act of the notice `agent_act` that tells the person of the first stored message (module docstring)."""
KEEP = timedelta(days=7)
"""How long the hub keeps a stored message."""
MAX_MESSAGES = 50
"""The most envelopes of one hand-over (`contracts/api/device-telegram-inbox-post.request.json`)."""
MAX_CT_CHARS = 87382
"""The `ct` limit of `contracts/common.json` `telegram_inbox_envelope` (64 KiB)."""
MAX_AGENTS = 64
"""The most agents the hub names to a device (`inbox_agents` of `contracts/api/device-telegram-put.response.json`)."""
PAGE = 50
"""The size of a page of `page` without `limit`."""
PAGE_MAX = 100
"""The largest page (`contracts/api/me-telegram-inbox-get.request.json`)."""
EXPIRE_BATCH = 500
"""The most rows one pass of `expire` removes."""
SERVED, NO_BOT, NO_DEVICE = "served", "no_bot", "no_device"
"""`channel.state` of `page` (`contracts/api/me-telegram-inbox-get.response.json`)."""

_LOCAL = (
    "SELECT id FROM hub.agent WHERE user_id = %s AND state = 'active' AND confirmed_at IS NOT NULL"
    " AND session_id IS NULL ORDER BY created_at, id LIMIT %s"
)
_INSERT = (
    "INSERT INTO hub.telegram_inbox (agent_id, id, user_id, device_id, envelope, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (agent_id, id) DO NOTHING RETURNING seq"
)
_HELD = "SELECT EXISTS (SELECT 1 FROM hub.telegram_inbox WHERE agent_id = %s)"
_PAGE = (
    "SELECT seq, id, device_id, created_at, envelope FROM hub.telegram_inbox"
    " WHERE agent_id = %s AND seq > %s ORDER BY seq LIMIT %s"
)
_DUE = (
    "DELETE FROM hub.telegram_inbox WHERE seq IN (SELECT seq FROM hub.telegram_inbox WHERE created_at <= %s"
    " ORDER BY created_at, seq LIMIT %s) RETURNING agent_id, user_id"
)


@dataclass(frozen=True)
class Message:
    """One envelope of a hand-over: the agent it names and the envelope as the device sent it."""

    agent_id: UUID
    envelope: dict[str, Any]


@dataclass
class Stored:
    """What `store` did with a hand-over: the counts of its answer and the notices to publish after the commit."""

    stored: int = 0
    known: int = 0
    dropped: int = 0
    notices: list[Notification] = field(default_factory=list)

    def answer(self) -> dict[str, int]:
        return {"stored": self.stored, "known": self.known, "dropped": self.dropped}


def local_agents(connection: Connection, owner: UUID) -> list[UUID]:
    """The owner's active local agents with full access, oldest first (at most `MAX_AGENTS`), read without a lock: what
    a device may seal a message to (`inbox_agents`). `store` decides again for each, under the lock."""
    rows = connection.execute(_LOCAL, (owner, MAX_AGENTS)).fetchall()
    return [row[0] for row in rows if fullaccess.has_full(connection, row[0], owner)]


def _checked(sig_pub: bytes, device: UUID, message: Message, index: int) -> tuple[UUID, str]:
    """The event ID and the stored text of one envelope: signed by the device, addressed to the named agent, of the
    kind `KIND`, one final part whose ID is the event's (`400 request_invalid` with the message's pointer)."""
    refusal = HubError("request_invalid", detail={"pointers": [f"/messages/{index}/envelope"]})
    ct = message.envelope.get("ct")
    if not isinstance(ct, str) or len(ct) > MAX_CT_CHARS:
        raise refusal
    try:
        header = request_format.verify_response(message.envelope, sig_pub)
    except CryptoError:
        raise refusal from None
    expected = (str(device), str(message.agent_id), KIND, header["id"], 1, True)
    found = (header["device"], header["user"], header["kind"], header["in_reply_to"], header["seq"], header["final"])
    if found != expected:
        raise refusal
    return UUID(str(header["id"])), canonical(message.envelope).decode("ascii")


def store(connection: Connection, owner: UUID, device: UUID, messages: Sequence[Message], now: datetime) -> Stored:
    """Store the envelopes of one hand-over of the serving device (module docstring); the caller decided that `device`
    serves the owner's channel. A message of an agent that is not an active local agent with full access of the owner
    now is dropped; one stored before under the same agent and ID is known. Nothing of a hand-over with a malformed
    envelope is stored."""
    sig_pub = device_key(connection, device)
    by_agent: dict[UUID, list[tuple[UUID, str]]] = {}
    for index, message in enumerate(messages):
        by_agent.setdefault(message.agent_id, []).append(_checked(sig_pub, device, message, index))
    local = set(connection.execute(_LOCAL, (owner, MAX_AGENTS)).fetchall())
    outcome = Stored()
    for agent in sorted(by_agent):
        rows = by_agent[agent]
        if (agent,) not in local or not _still_full(connection, agent, owner):
            outcome.dropped += len(rows)
            continue
        before = connection.execute(_HELD, (agent,)).fetchone()
        held = before is not None and bool(before[0])
        new = 0
        for event_id, text in rows:
            new += connection.execute(_INSERT, (agent, event_id, owner, device, text, now)).fetchone() is not None
        outcome.stored += new
        outcome.known += len(rows) - new
        if not new:
            continue
        _audit(connection, now, agent, "stored", new, actor_kind="device", actor_id=device, device_id=device)
        if not held:
            outcome.notices += agent_act(connection, owner, agent, ACT, str(device), now)
    return outcome


def _still_full(connection: Connection, agent: UUID, owner: UUID) -> bool:
    """`fullaccess.still_full` as a decision: the agent's row is held until the commit when it passes."""
    try:
        fullaccess.still_full(connection, agent, owner)
    except HubError:
        return False
    return True


def _audit(  # noqa: PLR0913 - the parts of one audit row
    connection: Connection,
    now: datetime,
    agent: UUID,
    event: str,
    messages: int,
    *,
    actor_kind: str,
    actor_id: UUID | None = None,
    device_id: UUID | None = None,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor_id,
            action="telegram.inbox",
            result="ok",
            device_id=device_id,
            target_kind="agent",
            target_id=str(agent),
            detail={"event": event, "messages": messages},
        ),
    )


def channel(connection: Connection, owner: UUID) -> dict[str, Any]:
    """Whether a device takes the owner's Telegram messages (`channel` of `page`): `NO_BOT` without a `telegram_bot`
    record, `NO_DEVICE` while no device runs a main session of the owner's hosted orchestrator, else `SERVED` with the
    device."""
    if bots.status(connection, owner) is None:
        return {"state": NO_BOT, "device_id": None}
    device = hosted.newest_main_device(connection, owner)
    if device is None:
        return {"state": NO_DEVICE, "device_id": None}
    return {"state": SERVED, "device_id": str(device)}


def page(connection: Connection, principal: Principal, after: int, limit: int) -> dict[str, Any]:
    """`GET /v1/me/telegram/inbox`: the envelopes of the agent that signed the request with a `seq` above `after`,
    oldest first, at most `limit`; `next` while more follow. Only the person's active agent with full access passes
    (`fullaccess.require_active_full`, module docstring)."""
    agent = fullaccess.require_active_full(connection, principal)
    rows = connection.execute(_PAGE, (agent.agent_id, after, limit + 1)).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    messages = [
        {
            "seq": int(seq),
            "id": str(event_id),
            "device_id": str(device),
            "created_at": format_time(created),
            "envelope": json.loads(envelope),
        }
        for seq, event_id, device, created, envelope in rows
    ]
    return {
        "messages": messages,
        "next": messages[-1]["seq"] if more else None,
        "channel": channel(connection, agent.user_id),
    }


def expire(connection: Connection, now: datetime) -> int:
    """Remove up to `EXPIRE_BATCH` rows the hub stored `KEEP` ago or earlier, audited per agent; the number removed."""
    fullaccess.lock_audit(connection)
    counts: dict[UUID, int] = {}
    for agent, _user in connection.execute(_DUE, (now - KEEP, EXPIRE_BATCH)).fetchall():
        counts[agent] = counts.get(agent, 0) + 1
    for agent in sorted(counts):
        _audit(connection, now, agent, "expired", counts[agent], actor_kind="hub")
    return sum(counts.values())
