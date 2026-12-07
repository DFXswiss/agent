"""The mirror of the hosted orchestrator's conversation to the linked Telegram chats (I11, outbound).

Every assistant text message of the served main session (`telegram_poll.session_id`) - a `session.output` record of
the guest: role assistant, text only; tool calls and tool results are other kinds and never mirrored - goes once to
every linked chat of the owner's record, in order, also the answers to prompts of the web client and the texts the
orchestrator writes by itself. A chat gets the messages written from its `linked_at` on.

The texts are read at send time from the session's local event drafts (`sync.outbox.event_drafts`, as
`subagents.results` reads a child's final text; sealed with the storage key): `runner.telegram_out` holds only the
message ID, the chat, the state and how many parts went out. A message is split with `telegram.client.split_text`
(4096 UTF-16 units) and sent part by part; a part that went out is never sent again, a part that failed is sent again
at a later pass. The drafts are read newest first until a message that is settled for every chat it is due to.

Answers of Telegram: `429` pauses the bot for `retry_after` seconds (`mirror_once` returns the wait); `403` marks the
message `blocked` for that chat and counts it; `401` sets the state `token_revoked` (the bridge stops polling and
sending until the record changes); `400` fails the message for that chat (it would fail every time); a server error,
an unreachable Telegram or an answer of the wrong form waits `sync.backoff.Backoff` for that chat (its later messages
wait behind it) and fails the message after `MAX_ATTEMPTS`.
"""

from __future__ import annotations

from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.orgs.db import session
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.results import BATCH, MARGIN
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.outbox import event_drafts
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, store
from agent_runner.telegram.bot import Account, Revoked
from agent_runner.telegram.client import TelegramClient, TelegramError, split_text

OUTPUT = "session.output"
MAX_ATTEMPTS = 8
DONE, RETRY = "done", "retry"


@dataclass(frozen=True)
class Message:
    message_id: str
    ts: str
    text: str


def _due(message: Message, account: Account) -> bool:
    return message.ts >= account.linked_at


async def _settled(conn: Any, session_id: str, message: Message, chats: tuple[Account, ...]) -> bool:
    """The message is settled for every chat it is due to."""
    for account in chats:
        if _due(message, account):
            row = await store.out(conn, session_id, message.message_id, account.chat_id)
            if row is None or row.state not in store.OUT_FINAL:
                return False
    return True


async def pending(context: Any, storage_key: bytes, current: LocalSession, chats: tuple[Account, ...]) -> list[Message]:
    """The messages of the session that are still due to a chat, oldest first (module docstring)."""
    found: list[Message] = []
    since = max(current.created_at, datetime.fromisoformat(min(a.linked_at for a in chats))) - MARGIN
    async with (
        session(context.pool) as conn,
        session(context.pool) as rows,
        aclosing(event_drafts(conn, storage_key, since, BATCH)) as drafts,
    ):
        async for draft in drafts:
            header, body = draft["header"], draft["body"]
            if header["session"] != current.id or header["kind"] != OUTPUT:
                continue
            text = body.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            message = Message(str(body.get("message_id", "")), str(header["ts"]), text)
            if await _settled(rows, current.id, message, chats):
                break
            found.append(message)
    found.reverse()
    return found


def _retry_at(now: datetime, attempts: int) -> datetime:
    backoff = Backoff()
    backoff.failures = attempts - 1
    return now + timedelta(seconds=backoff.next())


async def _put(context: Any, session_id: str, message: Message, chat_id: int, **fields: Any) -> None:
    async with session(context.pool) as conn:
        await store.put_out(conn, session_id, message.message_id, chat_id, **fields)


async def send(
    context: Any, owner: str, client: TelegramClient, session_id: str, *, message: Message, chat_id: int, row: Any
) -> str | float:
    """Send the parts of one message to one chat that did not go out yet: `done`, `retry` (the chat waits) or the
    seconds the whole bot must wait (`429`)."""
    parts = split_text(message.text)
    sent = 0 if row is None else row.parts_sent
    attempts = 0 if row is None else row.attempts
    now = datetime.now(UTC)
    for index in range(sent, len(parts)):
        try:
            await client.send_message(chat_id, parts[index])
        except TelegramError as error:
            if error.kind == "unauthorized":
                raise Revoked from None
            if error.kind == "forbidden":
                await _put(context, session_id, message, chat_id, state=store.BLOCKED, parts_sent=index)
                async with session(context.pool) as conn:
                    await store.count(conn, owner, blocked=1)
                return DONE
            if error.kind == "rate_limited":
                wait = float(error.retry_after or 1)
                later = now + timedelta(seconds=wait)
                fields = {"state": store.PENDING, "parts_sent": index, "attempts": attempts, "next_at": later}
                await _put(context, session_id, message, chat_id, **fields)
                return wait
            if error.kind == "bad_request":
                await _put(context, session_id, message, chat_id, state=store.FAILED, parts_sent=index)
                return DONE
            attempts += 1
            state = store.FAILED if attempts >= MAX_ATTEMPTS else store.PENDING
            fields = {"state": state, "parts_sent": index, "attempts": attempts, "next_at": _retry_at(now, attempts)}
            await _put(context, session_id, message, chat_id, **fields)
            context.log.write(f"runner.telegram mirror_retry owner={owner} kind={error.kind} attempts={attempts}\n")
            context.log.flush()
            return RETRY
        state = store.SENT if index + 1 == len(parts) else store.PENDING
        await _put(context, session_id, message, chat_id, state=state, parts_sent=index + 1, attempts=attempts)
    return DONE


async def mirror_once(context: Any, owner: str, idle: float, every: float) -> float:
    """One pass for an owner; the seconds until the next (`idle` when there is nothing to mirror to, `every` after a
    pass, the wait of a `429`). `Revoked` sets the state `token_revoked`."""
    sync = runtime(context)
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
        current = None if poll is None else await records.get(conn, poll.session_id)
    if sync is None or poll is None or current is None or poll.retired or poll.state in store.STOPPED:
        return idle
    async with bot.opened(context, owner) as (found, client):
        if not found.accounts:
            return idle
        messages = await pending(context, sync.storage_key, current, found.accounts)
        waiting: set[int] = set()
        now = datetime.now(UTC)
        for message in messages:
            for account in found.accounts:
                if account.chat_id in waiting or not _due(message, account):
                    continue
                async with session(context.pool) as conn:
                    row = await store.out(conn, current.id, message.message_id, account.chat_id)
                if row is not None and row.state in store.OUT_FINAL:
                    continue
                if row is not None and row.next_at is not None and row.next_at > now:
                    waiting.add(account.chat_id)  # its later messages wait behind it: the order holds
                    continue
                outcome = await send(
                    context, owner, client, current.id, message=message, chat_id=account.chat_id, row=row
                )
                if isinstance(outcome, float):
                    return outcome
                if outcome == RETRY:
                    waiting.add(account.chat_id)
    async with session(context.pool) as conn:
        await store.prune_out(conn)
    return every
