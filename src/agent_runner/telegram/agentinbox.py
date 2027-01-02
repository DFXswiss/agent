"""The incoming messages of the linked Telegram account for the owner's agents with full access (ADR-5556).

The bridge hands every message of a linked account to the owner's hosted orchestrator (`telegram.inbound`, ADR-706).
An agent to which its person gave full access may do what the person may (KONZEPT E-107, ADR-4749), so the bridge hands
the same message to each such local agent as well. The agent is not on this device: the message travels through the
hub, which cannot open it.

- **Who.** The hub names the owner's active local agents with full access in the answer of every status it takes
  (`inbox_agents`, `take_agents`). The device seals a message only to those of them that its own verified log of the
  owner's private organization proves to be an agent with full access of the owner (`requests.service.full_agent_of`:
  active, the kind of access `full`, revoked in no verified log), with the X25519 key that log names. A word of the hub
  alone opens nothing: an agent of a session, an agent whose log proves no kind, another person's agent and a revoked
  agent get no message.
- **What.** One entry per handed-over update (`contracts/requests/telegram.inbox.message.json`): its `kind` (`text`,
  `voice`, `file`), its text - the prompt text of a written message with the messages forwarded with it, the caption of
  a picture or file, null for a voice message, whose transcript the device does not hold -, the chat, the account and
  Telegram's date. An entry is written for every kind, so the agent learns that something came. The content of a
  picture, a file or a voice message is not carried.
- **How.** The entry is sealed to the agent and signed with the device key in the form of a device response with the
  kind `KIND` (`crypto.request.seal_response`; ID and `in_reply_to` are the update's event ID, `inbound.prompt_id`) and
  posted to `POST /v1/device/telegram/{owner}/inbox`. The hub stores one row per agent and event ID, so a message
  offered again - a held update, a restart - is stored once.
- **When the hub gives no answer.** The sealed envelopes wait in this daemon's memory (`PENDING_MAX` per owner, the
  oldest dropped beyond it, logged) and go out with the next message or the next status the hub takes (`flush`). The
  log line says `inbox_unreachable`; nothing is treated as a refusal. A refusal of the hub that is a decision (`4xx`
  other than a rate limit) drops the batch: it is not sent again. A restart of the daemon forgets what waited.

A hand-over to the agents never holds the hand-over to the orchestrator back: `offer` and `flush` raise nothing.

No text is logged: the lines name the owner, counts and codes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto import request as request_format
from agent_runner.crypto.encoding import b64u_decode, body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.fields import uuid as check_uuid
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.telegram.forms import INBOX_ENTRY_KINDS, INBOX_KIND, INBOX_MAX_TEXT
from agent_runner.sync.runtime import runtime

KIND = INBOX_KIND
"""The kind in the header of an inbox envelope (`contracts/common.json` `telegram_inbox_envelope`)."""
TEXT, VOICE, FILE = INBOX_ENTRY_KINDS
"""The kinds of an entry."""
FIELD = "inbox_agents"
"""The field of the hub's answer to a status that names the owner's local agents with full access."""
STATE = "telegram_agent_inbox"
"""The attribute of the daemon's context that holds, per owner, what this module keeps in memory (`_Owner`)."""
MAX_AGENTS = 64
"""The most agents the hub names (`contracts/api/device-telegram-put.response.json`)."""
MAX_TEXT = INBOX_MAX_TEXT
"""The longest text of an entry (`contracts/requests/telegram.inbox.message.json`); a longer one is cut."""
BATCH = 50
"""The most envelopes of one hand-over (`contracts/api/device-telegram-inbox-post.request.json`)."""
PENDING_MAX = 200
"""The most envelopes that wait per owner for a hub that gave no answer."""
SEEN_MAX = 2000
"""The most event IDs per owner this daemon remembers as sealed (the hub stores a repeat once anyway)."""
TRANSIENT = frozenset({429})
"""The refusals below 500 that are no decision about the hand-over."""


@dataclass
class _Owner:
    agents: tuple[str, ...] = ()
    """The agents the hub named with its last taken status."""
    seen: dict[str, None] = field(default_factory=dict)
    """The event IDs sealed already, oldest first."""
    pending: list[dict[str, object]] = field(default_factory=list)
    """The sealed messages the hub has not taken yet, oldest first."""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _owner(context: Any, owner: str) -> _Owner:
    found = getattr(context, STATE, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, STATE, found)
    return cast(dict[str, _Owner], found).setdefault(owner, _Owner())


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.telegram {text}\n")
    context.log.flush()


def take_agents(context: Any, owner: str, answer: object) -> None:
    """Keep the agents the hub names in the answer of a status it took (`FIELD`): none for an answer without a
    well-formed list (a hub of before)."""
    found = answer.get(FIELD) if isinstance(answer, Mapping) else None
    agents: list[str] = []
    if isinstance(found, list) and len(found) <= MAX_AGENTS:
        for item in found:
            try:
                check_uuid(item)
            except CryptoError:
                agents = []
                break
            agents.append(str(item))
    _owner(context, owner).agents = tuple(dict.fromkeys(agents))


def forget(context: Any, owner: str) -> None:
    """Drop what is kept for an owner this device no longer serves."""
    found = getattr(context, STATE, None)
    if isinstance(found, dict):
        found.pop(owner, None)


async def recipients(context: Any, owner: str) -> list[tuple[str, bytes]]:
    """`(agent, X25519 key)` of the named agents that this device's own verified log proves to be agents with full
    access of the owner (module docstring, **Who**)."""
    from agent_runner.requests.service import (  # noqa: PLC0415 - the request service imports this area's forms
        full_agent_of,
        own_org,
    )

    named = _owner(context, owner).agents
    if not named:
        return []
    book = book_for(context)
    async with session(context.pool) as conn:
        await book.ensure_loaded(conn)
    place = own_org(book, owner)
    log = None if place is None else book.log(place)
    if log is None:
        return []
    found: list[tuple[str, bytes]] = []
    for agent in named:
        principal = log.state.member(agent)
        if principal is None or not full_agent_of(book, agent, owner):
            continue
        found.append((agent, b64u_decode(principal.kem)))
    return found


def entry(kind: str, text: str | None, chat_id: int, user_id: int, date: int | None) -> dict[str, object]:
    """The plaintext of one entry (`contracts/requests/telegram.inbox.message.json`)."""
    carried = text if text else None
    truncated = carried is not None and len(carried) > MAX_TEXT
    return {
        "kind": kind,
        "text": carried[:MAX_TEXT] if carried is not None else None,
        "truncated": truncated,
        "chat_id": chat_id,
        "user_id": user_id,
        "date": max(date or 0, 0),
    }


def seal(
    context: Any, sync: Any, recipient: tuple[str, bytes], event_id: str, body: Mapping[str, object]
) -> dict[str, object]:
    """One entry sealed to the agent `recipient` (its ID and X25519 key) and signed by this device (module docstring,
    **How**)."""
    agent, kem = recipient
    header = {
        "v": request_format.VERSION,
        "id": event_id,
        "user": agent,
        "device": str(context.identity.device.device_id),
        "kind": KIND,
        "in_reply_to": event_id,
        "seq": 1,
        "final": True,
        "ts": time_text(sync.wall()),
        "enc_alg": request_format.ENC_ALG,
    }
    return request_format.seal_response(header, kem, body_json(dict(body)), context.identity.keys.signing_key())


async def offer(context: Any, owner: str, session_id: str, event_id: str, body: Mapping[str, object]) -> None:
    """Hand the entry of one handed-over update (`event_id`) to the owner's agents with full access, once per daemon,
    then send what waits (`flush`). Raises nothing."""
    try:
        sync = runtime(context)
        kept = _owner(context, owner)
        if sync is not None and event_id and event_id not in kept.seen:
            found = await recipients(context, owner)
            if found:
                kept.seen[event_id] = None
                while len(kept.seen) > SEEN_MAX:
                    kept.seen.pop(next(iter(kept.seen)))
                for recipient in found:
                    sealed = seal(context, sync, recipient, event_id, body)
                    kept.pending.append({"agent_id": recipient[0], "envelope": sealed})
                dropped = len(kept.pending) - PENDING_MAX
                if dropped > 0:
                    del kept.pending[:dropped]
                    _line(context, f"inbox_dropped owner={owner} count={dropped}")
        await flush(context, owner, session_id)
    except Exception as error:  # noqa: BLE001 - the hand-over to the orchestrator never waits for this one
        _line(context, f"inbox_failed owner={owner} error={type(error).__name__}")


async def flush(context: Any, owner: str, session_id: str) -> None:
    """Post the sealed messages that wait for the owner, oldest first (module docstring, **When the hub gives no
    answer**)."""
    sync = runtime(context)
    kept = _owner(context, owner)
    if sync is None or not kept.pending:
        return
    async with kept.lock:
        while kept.pending:
            batch = kept.pending[:BATCH]
            body = {"session_id": session_id, "messages": batch}
            try:
                answer = await sync.client.request("POST", f"/v1/device/telegram/{owner}/inbox", body)
            except HubTransportError as error:
                _line(context, f"inbox_unreachable owner={owner} waiting={len(kept.pending)} reason={error.reason}")
                return
            except HubRefusal as refusal:
                if refusal.status >= 500 or refusal.status in TRANSIENT:  # noqa: PLR2004 - the server's own failures
                    _line(context, f"inbox_unreachable owner={owner} waiting={len(kept.pending)} code={refusal.code}")
                    return
                del kept.pending[: len(batch)]
                _line(context, f"inbox_refused owner={owner} code={refusal.code} count={len(batch)}")
                continue
            del kept.pending[: len(batch)]
            _line(context, f"inbox_stored owner={owner} {_counts(answer)}")


def _counts(answer: Mapping[str, object]) -> str:
    """The hub's three counts of a hand-over for the log line; `-` for a value that is no whole number."""
    found = []
    for name in ("stored", "known", "dropped"):
        value = answer.get(name)
        found.append(f"{name}={value if isinstance(value, int) and not isinstance(value, bool) else '-'}")
    return " ".join(found)
