"""The hub's notices of the kind `telegram`: a monitor's message sent to the owner's Telegram chats (ADR-1495 section 2;
05-runner.md section 17.8).

The hub lists such a notice to the device of the newest main session of the owner's hosted orchestrator, whatever that
session's state, with that session as `session_id` and its plain text. No model turn takes part: this device sends the
text as a fixed text (`agent_runner.telegram.inbound.send_fixed`, the sending of the bridge's own fixed texts) to every
linked chat of the owner's bot, and reports the outcome (`send`):

- the owner is the one of the bridge's row (`runner.telegram_poll`) whose session is the notice's session, and only
  while this device serves that row (`served`, the hub took its status; not retired): else `held`, and a later fetch
  tries again;
- no cached `telegram_bot` record, or a bot the record does not name (`mismatch`) -> `refused` `no_bot`; a token
  Telegram refused (`token_revoked`, also a `401` of this send, which sets the row's state as every send does) ->
  `refused` `token_revoked`; a record without a linked account -> `refused` `no_linked_chat`;
- a record version `getMe` has not confirmed yet, the bot's pause after a `429` (`bot.pause_of`, shared with the
  poller and the mirror), or a `429` of this send before any chat took it -> `held`;
- sent to at least one linked chat -> `delivered`; every chat refused it otherwise (a blocked chat, a server error that
  may have delivered it: not sent again) -> `refused` `send_failed`.

Log lines name the owner, the notice and the outcome, never the text (`runner.notices`).
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.orgs.db import session
from agent_runner.telegram import bot, inbound, store
from agent_runner.telegram.bot import Revoked

KIND = "telegram"
DELIVERED, HELD, REFUSED = "delivered", "held", "refused"
NO_BOT, NO_LINKED_CHAT, TOKEN_REVOKED, SEND_FAILED = "no_bot", "no_linked_chat", "token_revoked", "send_failed"


async def _row(context: Any, session_id: str) -> store.Poll | None:
    async with session(context.pool) as conn:
        found = await store.polls(conn)
    return next((poll for poll in found if poll.session_id == session_id), None)


async def _has_record(context: Any, owner: str) -> bool:
    async with session(context.pool) as conn:
        return await cache.cached(conn, owner, bot.KIND) is not None


async def send(context: Any, session_id: str, text: str) -> tuple[str, str | None]:
    """Send the text to every linked chat of the owner whose bridge row names `session_id` (module docstring):
    `(outcome, code)`, the code only with `refused`."""
    poll = await _row(context, session_id)
    if poll is None:
        return HELD, None
    blocked = _blocked(poll, await _has_record(context, poll.owner_id))
    if blocked is not None:
        return blocked
    try:
        async with bot.opened(context, poll.owner_id) as (found, client):
            if (found.version, found.record_id) != (poll.confirmed_version, poll.record_id) or client.paused() > 0:
                return HELD, None  # `getMe` has not confirmed this record's token (yet), or the bot's pause
            if not found.accounts:
                return REFUSED, NO_LINKED_CHAT
            return await _send_all(context, poll.owner_id, found, client, text)
    except CredentialUnavailable as unavailable:
        return (REFUSED, NO_BOT) if unavailable.reason == "missing" else (HELD, None)


def _blocked(poll: store.Poll, record: bool) -> tuple[str, str | None] | None:
    """The outcome before the record is opened (module docstring), None when it is to be opened."""
    if not record or poll.state == "mismatch":
        return REFUSED, NO_BOT
    if poll.state == "token_revoked":
        return REFUSED, TOKEN_REVOKED
    return (HELD, None) if not poll.served or poll.retired else None


async def _send_all(context: Any, owner: str, found: bot.Bot, client: Any, text: str) -> tuple[str, str | None]:
    sent = later = 0
    try:
        for account in found.accounts:
            outcome = await inbound.send_fixed(context, owner, client, account.chat_id, text)
            if outcome == inbound.SENT:
                sent += 1
            elif outcome == inbound.LATER:
                later += 1
                break  # the bot's pause: the other chats wait as well
    except Revoked:
        async with session(context.pool) as conn:
            await store.set_state(conn, owner, "token_revoked", (found.version, found.record_id))
        if not sent:
            return REFUSED, TOKEN_REVOKED
    if sent:
        return DELIVERED, None
    return (HELD, None) if later else (REFUSED, SEND_FAILED)
