"""One Telegram update of an owner's bot (I11, inbound): who may write, what reaches the orchestrator, what is answered.

`classify(update, bot)` - only a `message` with a `text` from a person (`from` present, `from.is_bot` false) in a
private chat (`chat.type == "private"`) whose `from.id` is a linked account of the owner's record and whose chat is that
account's chat is a prompt. A `/start` of a private chat from a person is the link (`telegram.linking`) - also from an
account that is not linked yet. An authorized private message of another kind (voice, audio, photo, document, sticker,
video, an `edited_message`, any message without text) gets the fixed text-only answer. Everything else - another
person, a group or supergroup, a `channel_post`, a bot, no `from`, any other update kind - gets no answer and is counted
`refused`.

`handle(context, poll, bot, client, update)` - True when the update is settled (the poller confirms its offset), False
when it must wait (the poller stops the batch there and offers it again):

- **prompt**: the orchestrator's session (`telegram_poll.session_id`) ended - stopped, failed, stopping, no longer
  known on this device, or running without a claimed orchestrator (`runner.orchestrator` not relaying) - : the fixed
  "not running" text, nothing is started. Paused (`suspended`): resumed by the existing path (`prompts.resume` under the
  delivery's lock, as `modes.drivers` wakes a session) and kept. Starting or resuming: kept. Running: the update is
  stored `delivering`, then the guest's agent tool signs the text as a prompt of its own task
  (`guestlink.orchestrator_telegram`, I7): an answer stores `accepted` with the prompt's `event_id`; `state_conflict` or
  `not_found` keeps it; `request_invalid` (nothing was sent, and this text never will be) gets the fixed "not
  delivered" text; anything else - a timeout, an unreachable guest, `unavailable` - stores `uncertain` and sends the
  fixed "may not have arrived" text, and the text is never sent again by itself. An update found `delivering` (the
  daemon stopped after the hand-over) is `uncertain` the same way. A kept update gets `MAX_HOLDS` passes, then the fixed
  "not delivered" text.
- the fixed texts are sent once, best effort; a `403` counts a blocked chat, a `401` raises `Revoked` (the poller stops
  until the record changes).

The text of an update is never stored or logged; the rows hold IDs and states only.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.orgs.db import session
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.resume import vm_running
from agent_runner.sessions import records
from agent_runner.telegram import linking, store, texts
from agent_runner.telegram.bot import Bot, Revoked
from agent_runner.telegram.client import TelegramClient, TelegramError
from agent_runner.telegram.store import Poll

REFUSE, TEXT_ONLY, START, PROMPT = "refuse", "text_only", "start", "prompt"
MAX_HOLDS = 60
"""Passes an update waits for the orchestrator (a resume, a start, a guest that is not ready) before the fixed "not
delivered" text; the poller offers a kept update again every `bridge.HOLD_S` seconds."""
KEEP = frozenset({"state_conflict", "not_found"})
"""Refusals of the guest route that leave the update for a later pass (the session is not the claimed running one)."""
RUNNING = frozenset({"working", "idle"})
ENDED = frozenset({*records.FINAL, "stopping"})


@dataclass(frozen=True)
class Verdict:
    action: str
    user_id: int = 0
    chat_id: int = 0
    text: str = ""


def _id(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _is_start(text: str) -> bool:
    first = text.split(maxsplit=1)[0] if text.strip() else ""
    return first == "/start" or first.startswith("/start@")


def classify(update: Mapping[str, Any], bot: Bot) -> Verdict:
    """What the update is (module docstring)."""
    message, edited = update.get("message"), update.get("edited_message")
    found = message if isinstance(message, Mapping) else edited if isinstance(edited, Mapping) else None
    if found is None:
        return Verdict(REFUSE)
    chat, sender = found.get("chat"), found.get("from")
    if not isinstance(chat, Mapping) or chat.get("type") != "private":
        return Verdict(REFUSE)
    if not isinstance(sender, Mapping) or sender.get("is_bot") is not False:
        return Verdict(REFUSE)
    user_id, chat_id = _id(sender.get("id")), _id(chat.get("id"))
    if user_id is None or chat_id is None:
        return Verdict(REFUSE)
    text = found.get("text") if found is message else None
    if isinstance(text, str) and _is_start(text):
        return Verdict(START, user_id, chat_id, text)
    account = bot.account(user_id)
    if account is None or account.chat_id != chat_id:
        return Verdict(REFUSE)
    if not isinstance(text, str) or not text.strip():
        return Verdict(TEXT_ONLY, user_id, chat_id)
    return Verdict(PROMPT, user_id, chat_id, text)


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.telegram {text}\n")
    context.log.flush()


async def send_fixed(context: Any, owner: str, client: TelegramClient, chat_id: int, text: str) -> None:
    """One fixed text, best effort (module docstring)."""
    try:
        await client.send_message(chat_id, text)
    except TelegramError as error:
        if error.kind == "unauthorized":
            raise Revoked from None
        _line(context, f"fixed_text_failed owner={owner} kind={error.kind}")
        if error.kind == "forbidden":
            async with session(context.pool) as conn:
                await store.count(conn, owner, blocked=1)


async def _mark(context: Any, owner: str, update_id: int, state: str, event_id: str | None = None) -> None:
    async with session(context.pool) as conn:
        await store.mark(conn, owner, update_id, state, event_id=event_id)


async def _settle(context: Any, owner: str, update_id: int, state: str, refused: int = 0) -> bool:
    async with session(context.pool) as conn:
        await store.mark(conn, owner, update_id, state)
        if refused:
            await store.count(conn, owner, refused=refused)
    return True


async def _answer(context: Any, owner: str, client: TelegramClient, update_id: int, chat_id: int, text: str) -> bool:
    """Store `answered`, then send the fixed text (a crash in between sends nothing twice)."""
    await _mark(context, owner, update_id, store.ANSWERED)
    await send_fixed(context, owner, client, chat_id, text)
    return True


async def _uncertain(context: Any, owner: str, client: TelegramClient, update_id: int, chat_id: int) -> bool:
    await _mark(context, owner, update_id, store.UNCERTAIN)
    _line(context, f"uncertain owner={owner} update_id={update_id}")
    await send_fixed(context, owner, client, chat_id, texts.MAY_NOT_HAVE_ARRIVED)
    return True


def _event_id(answer: object) -> str | None:
    found = answer.get("event_id") if isinstance(answer, Mapping) else None
    try:
        return str(uuid.UUID(found)) if isinstance(found, str) else None
    except ValueError:
        return None


async def _start(context: Any, poll: Poll, bot: Bot, client: TelegramClient, update_id: int, verdict: Verdict) -> bool:
    owner = poll.owner_id
    outcome = await linking.on_start(context, owner, verdict.text, verdict.user_id, verdict.chat_id)
    if outcome == linking.LINKED:
        await _mark(context, owner, update_id, store.ANSWERED)
        async with session(context.pool) as conn:
            first = await store.noticed(conn, owner, verdict.user_id)
        if first:
            await send_fixed(context, owner, client, verdict.chat_id, texts.NOTICE)
        return True
    if outcome == linking.FAILED or (outcome == linking.NO_REQUEST and bot.account(verdict.user_id) is not None):
        return await _settle(context, owner, update_id, store.ANSWERED)
    return await _settle(context, owner, update_id, store.REFUSED, refused=1)


async def _prompt(
    context: Any, poll: Poll, client: TelegramClient, update_id: int, attempts: int, verdict: Verdict
) -> bool:
    owner, sid = poll.owner_id, poll.session_id
    deliverer = deliverer_for(context)
    if deliverer is None:
        return await _hold(context, poll, client, update_id, attempts, verdict)
    env = deliverer.env
    async with env.transaction() as conn:
        current = await records.get(conn, sid)
        pairing = await orchestrator_store.get(conn, sid)
    if current is None or current.state in ENDED:
        return await _answer(context, owner, client, update_id, verdict.chat_id, texts.NOT_RUNNING)
    if current.state == "suspended":
        async with deliverer.lock(sid):
            outcome = await deliverer.resumer.resume(current)
        _line(context, f"resume owner={owner} session_id={sid} outcome={outcome}")
        return await _hold(context, poll, client, update_id, attempts, verdict)
    if current.state not in RUNNING:
        return await _hold(context, poll, client, update_id, attempts, verdict)
    if pairing is None or pairing.state not in orchestrator_store.RELAYING:
        return await _answer(context, owner, client, update_id, verdict.chat_id, texts.NOT_RUNNING)
    row = await vm_running(env, current)
    if row is None:
        return await _hold(context, poll, client, update_id, attempts, verdict)
    await _mark(context, owner, update_id, store.DELIVERING)
    try:
        async with await env.client(row) as guest:
            answer = await guest.orchestrator_telegram(sid, verdict.text)
    except GuestRefused as refused:
        if refused.error in KEEP:
            return await _hold(context, poll, client, update_id, attempts, verdict)
        if refused.error == "request_invalid":  # nothing was sent, and this text never will be
            return await _answer(context, owner, client, update_id, verdict.chat_id, texts.NOT_DELIVERED)
        return await _uncertain(context, owner, client, update_id, verdict.chat_id)
    except (GuestError, RunnerError):
        return await _uncertain(context, owner, client, update_id, verdict.chat_id)
    except Exception as exc:  # an outcome nobody can tell: never sent again by itself
        _line(context, f"deliver_error owner={owner} error={type(exc).__name__}")
        return await _uncertain(context, owner, client, update_id, verdict.chat_id)
    await _mark(context, owner, update_id, store.ACCEPTED, _event_id(answer))
    return True


async def _hold(
    context: Any, poll: Poll, client: TelegramClient, update_id: int, attempts: int, verdict: Verdict
) -> bool:
    """Keep the update for a later pass; after `MAX_HOLDS` passes the fixed "not delivered" text settles it."""
    if attempts + 1 >= MAX_HOLDS:
        return await _answer(context, poll.owner_id, client, update_id, verdict.chat_id, texts.NOT_DELIVERED)
    await _mark(context, poll.owner_id, update_id, store.HELD)
    return False


async def handle(context: Any, poll: Poll, bot: Bot, client: TelegramClient, update: Mapping[str, Any]) -> bool:
    """Handle one update (module docstring); True when settled."""
    owner, update_id = poll.owner_id, int(update["update_id"])
    async with session(context.pool) as conn:
        found = await store.update(conn, owner, update_id)
    if found is not None and found[0] in store.SETTLED:
        return True  # a duplicate delivery of an update handled before
    verdict = classify(update, bot)
    if found is not None and found[0] == store.DELIVERING:
        # handed over before the daemon stopped: the outcome is unknown (an account removed meanwhile gets nothing)
        if verdict.action != PROMPT:
            return await _settle(context, owner, update_id, store.UNCERTAIN)
        return await _uncertain(context, owner, client, update_id, verdict.chat_id)
    if verdict.action == REFUSE:
        return await _settle(context, owner, update_id, store.REFUSED, refused=1)
    if verdict.action == START:
        return await _start(context, poll, bot, client, update_id, verdict)
    if verdict.action == TEXT_ONLY:
        return await _answer(context, owner, client, update_id, verdict.chat_id, texts.TEXT_ONLY)
    return await _prompt(context, poll, client, update_id, 0 if found is None else found[1], verdict)
