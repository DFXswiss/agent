"""The mirror of the hosted orchestrator's conversation to the linked Telegram chats (ADR-706 section 5, outbound).

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.

Every assistant text message of the served main session (`telegram_poll.session_id`, only while the row is `served`:
the hub took this device's status with that session, `bridge.serving`; and only with the cached record whose version
`getMe` confirmed, `telegram_poll.confirmed_version` and `record_id`: a newer token, or the token of a record connected
again, sends nothing before the poller checked it) - a `session.output` record of
the guest: role assistant, text only; tool calls and tool results are other kinds and never mirrored - goes at least
once to
every linked chat of the owner's record, in order, also the answers to prompts of the web client and the texts the
orchestrator writes by itself. The one exception is the fixed answer of a pass that found nothing (`NOTHING_NEW`), which
goes to no chat. A chat gets the messages written from its `linked_at` on.

The texts are read at send time from the session's local event drafts (`sync.outbox.event_drafts`, as
`subagents.results` reads a child's final text; sealed with the storage key): `runner.telegram_out` holds only the
message ID, the chat, the state and how many parts went out. A message is rendered from Markdown to Telegram HTML and
split with `telegram.markup.parts` (4096 UTF-16 units a part, never inside a tag or a fenced code block; ADR-706 section
5 as amended on 2026-12-10) and sent part by part (`_deliver`): each part as Telegram HTML, and the same part as written
when Telegram refuses its HTML as unparsable (`client.unparsable`, `400` "can't parse entities": the owner's order of
2026-12-10, as OpenClaw and nanobot do; logged `mirror_unparsable`), within the same attempt; `parts_sent` is stored
after each part, so a part whose sending was stored
is never sent again and a part that failed is sent again at a later pass - each part goes at least once: a crash
between Telegram's answer and storing `parts_sent` sends that one part again at the next pass (Telegram has no
idempotency key). The drafts are read newest first until a message that is settled for every chat it is due to, and
never one older than the mirror rows are kept (`store.OUT_RETAIN_S` less `MARGIN`): the outbox may keep a draft longer
(what the hub has not acknowledged, its newest item), and a message whose row was pruned would otherwise go out again
at a read from the session's start (after a restart, which forgets the high-water mark).

**High-water mark.** A pass that ends with every message it read settled for every chat it is due to keeps, in this
daemon's memory per owner and session, the outbox position taken right before its read (`Mark`: the highest
`origin_seq` and the numbering, `sync.outbox.position`) and the linked chats it served. While no row of a linked chat
is open, the chats are the same and the numbering has not changed, the next pass reads only the numbered drafts above
that `origin_seq` and the drafts waiting in scope queues: an item gets its number under the outbox lock its writer
holds until the commit, so every draft committed after the position - also one whose transaction began long before,
whose `created_at` is that start - has a higher number, and a queued draft is read whatever its ID. So a pass without
new output decrypts no numbered draft, and none committed later is skipped. A renumbering (`hold`, `realign`, ...)
changes the numbering; then, as after an open row, another chat or another link time, and after every pass that does
not end that way, the read starts at the session's start or the first link again. A restart forgets the marks.

**Gaps.** A draft lives one hour after the hub took it (`sync.outbox.prune`). A pending row of a linked chat whose
message is no longer among the drafts read (the read went on to the oldest draft without finding it: the draft is gone,
or older than the read window `store.OUT_RETAIN_S` less `MARGIN`, which counts as gone) is marked `failed`,
and that chat gets the fixed gap text (`texts.GAP`) once per gap, chat by chat (`_gaps`): a chat's rows are marked
right before its text goes, so a crash in between sends nothing twice, and a text that fails otherwise is not tried
again, like every fixed text (`inbound.send_fixed`). The bot's pause loses no gap text: while it holds, the pass stops
before the next chat and leaves its rows `pending`; a gap text Telegram refused with `429` (or before any request, for
a pause set meanwhile) was not delivered, so that chat's rows go back to `pending` as they were and the next pass after
the pause sends it. Where no row exists, nothing is sent (05-runner.md section 17.8 item 4). A pending row of a link the
chat had before it was unlinked and linked again is no gap: its message is not due to the chat's current link, so the
row fails without a text and keeps no high-water mark from being taken (`pending`, `Due.former`).

Answers of Telegram: `429` keeps the message pending and pauses the whole bot for `retry_after` seconds (`mirror_once`
returns the wait; `bot.pause_of`: the poller and the fixed texts wait as well, and a pause the poller or a fixed text
got makes the next pass return its remaining wait before it reads or sends anything, as does a pause that ends the gap
texts); `403` marks the message
`blocked` for that chat and counts it; `401` sets the state `token_revoked` (the bridge stops polling and sending until
the record changes); `400` fails the message for that chat (it would fail every time); a server error, a timeout or an
unreachable Telegram keeps the message pending and waits `sync.backoff.Backoff` for that chat until its draft is gone
or older than the read window (then a gap); an answer of the wrong form or a conflict waits the same way and fails
the message for that chat at the `MAX_ATTEMPTS`-th attempt, without a gap text (the web conversation is the record),
like a `400`.
The later messages of a waiting chat wait behind it, so the order holds.

**Typing** (ADR-706 section 5 as amended on 2026-12-10): while the served session works on a turn (`WORKING`: a prompt
is being delivered, or the agent thinks, runs tools or waits for subagents - any turn, also one the web started or the
orchestrator began by itself), every pass that got this far shows "typing…" in every linked chat (`sendChatAction`
`typing`, `_typing`), after the messages it sent (a message ends the indicator at Telegram, so a pass that delivered
one renews it at once), and renews it when the next pass would come after Telegram stopped showing it
(`TYPING_SHOWN_S`; with a pass every 2 s that is every 4 s, as OpenClaw and nanobot renew it). It needs nothing but
the session's local state, which the pass reads anyway: no hub request. It stops with the turn (the session leaves
`WORKING`), when the row is no longer served or its record not confirmed, and when the bridge stops serving the
owner - nothing renews it, and Telegram ends it within five seconds. The bot's pause after a `429` sends none, a `429`
of it sets the pause like any other, a `401` is `Revoked` as for a message, a `403` (the chat blocked the bot) is
logged once and that chat gets none for the rest of the turn; any other failure is logged (`typing_failed`, the kind
only) and the next renewal tries again. A chat action carries no text, and the times live
in this daemon's memory only.

**Questions** (ADR-993): a message that holds one question block of the orchestrator (`questionform.parse`, written
with `agent-platform telegram ask`) goes as the text around the block, then the question as a poll or as answer buttons
(`questions.send`), as its last part, counted in `parts_sent` like every other part; any other message goes as written.
Every pass that gets this far also closes the polls and buttons of answered questions (`questions.close_owed`).

**Receipts** (ADR-706 section 12): when a pass delivers a message to a chat (`DONE`; not one blocked or failed,
`GIVEN_UP`), the receipt reactions of that chat's prompts marked until then are owed to come off
(`receipts.answered`), and every pass that gets this far takes off what is owed (`receipts.clear_owed`) - also what a
pass ended by the bot's pause or a `429` owed.
"""

from __future__ import annotations

from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from agent_runner.orgs.db import session
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.results import BATCH, MARGIN
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.outbox import event_drafts, position
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, inbound, markup, questionform, questions, receipts, store, texts
from agent_runner.telegram.bot import Account, Revoked
from agent_runner.telegram.client import TelegramClient, TelegramError, unparsable

OUTPUT = "session.output"
NOTHING_NEW = "Nothing new in this pass."
"""The whole answer of a pass the platform started that found nothing (`agent_hub.orchestration.delivery`, the same
words): it goes to no chat, or every linked chat would get it several times an hour."""
MAX_ATTEMPTS = 8
"""Attempts after which a send failing with an answer of the wrong form or a conflict fails the message."""
KEEP_PENDING = frozenset({"server", "unreachable"})
"""Failures of a send (a `5xx`, a timeout, an unreachable Telegram) that keep the message pending with backoff until
its draft is gone or older than the read window (module docstring); `429` keeps it pending as well and pauses the
bot."""
DONE, RETRY, GIVEN_UP = "done", "retry", "given_up"
"""What `send` reports for a chat: every part went out (`DONE`), the chat waits (`RETRY`), or the message is settled
without reaching the chat - blocked (`403`) or failed (`400`; `GIVEN_UP`)."""
MARKS = "_telegram_mirror_marks"
"""The attribute of the daemon's context that holds the high-water marks (module docstring)."""
TYPED = "_telegram_typed"
"""The attribute of the daemon's context that holds when "typing…" last went out (`_typing`)."""
TYPING_BLOCKED = "_telegram_typing_blocked"
"""The attribute of the daemon's context that holds the chats that blocked the bot in the current turn (`_typing`)."""
WORKING = frozenset({"prompt_delivering", "working"})
"""The session states of a turn in progress (`sessions.records`): a prompt is being delivered or the agent works on it -
thinking, tools, subagents. Every other state (`idle`, paused, ended) shows nothing."""
TYPING_SHOWN_S = 5.0
"""How long Telegram shows "typing…" after one `sendChatAction` (the Bot API: "5 seconds or less"; OpenClaw renews it
every 4 s, nanobot every 4 s): a pass renews it when the next pass would come after it ended."""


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


@dataclass(frozen=True)
class Mark:
    """A high-water mark (module docstring): the outbox position (`seq`, `numbering`) taken right before the read of a
    pass that settled everything, and for which linked chats `(chat_id, linked_at)`."""

    seq: int
    numbering: int
    chats: frozenset[tuple[int, str]]


def _chats(chats: tuple[Account, ...]) -> frozenset[tuple[int, str]]:
    return frozenset((account.chat_id, account.linked_at) for account in chats)


def _marks(context: Any) -> dict[tuple[str, str], Mark]:
    """The marks of this daemon per `(owner, session_id)`."""
    found = getattr(context, MARKS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, MARKS, found)
    return cast(dict[tuple[str, str], Mark], found)


@dataclass(frozen=True)
class Due:
    """What a pass has to do: the messages still due to a chat (oldest first), the open rows `(message_id,
    chat_id)` of linked chats whose draft is gone, and the outbox position taken before the read (`seq`, `numbering`:
    those of a new `Mark`)."""

    messages: list[Message]
    gone: frozenset[tuple[str, int]]
    seq: int
    numbering: int
    former: frozenset[tuple[str, int]] = frozenset()
    """Open rows of a link the chat had before it was unlinked and linked again: the message is not due to the chat's
    current link, so the row fails without a text (no gap text: nothing of the current link is missing)."""


def _output(draft: dict[str, Any], session_id: str) -> Message | None:
    """The assistant text of a draft of the session, else None."""
    header, body = draft["header"], draft["body"]
    if header["session"] != session_id or header["kind"] != OUTPUT:
        return None
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or text.strip() == NOTHING_NEW:
        return None
    return Message(str(body.get("message_id", "")), str(header["ts"]), text)


async def pending(
    context: Any, storage_key: bytes, current: LocalSession, chats: tuple[Account, ...], mark: Mark | None = None
) -> Due:
    """The messages of the session that are still due to a chat, oldest first, and the open rows whose draft is gone
    (module docstring). The drafts are read newest first until a message that is settled for every chat it is due to,
    but on to the oldest draft while an open row's message was not seen: only a complete read proves a draft gone.
    `mark` (the high-water mark of the last pass) reads only the numbered drafts above its position while no row is
    open, the chats are the same and the numbering has not changed.

    A row of a link the chat had before it was unlinked and linked again (`Due.former`) is never due again: a message
    read that is not due to the chat's current link, or a row not read whose last write is older than that link (less
    `MARGIN`), is `former` - neither `gone` (no false gap text) nor open at the next pass's high-water mark."""
    by_chat = {account.chat_id: account for account in chats}
    async with session(context.pool) as conn:
        written = {row: at for row, at in (await store.open_out(conn, current.id)).items() if row[1] in by_chat}
        # before the read: every draft committed after it has a higher number (module docstring)
        seq, numbering = await position(conn)
    unseen = set(written)
    former: set[tuple[str, int]] = set()
    found: list[Message] = []
    since = max(current.created_at, datetime.fromisoformat(min(a.linked_at for a in chats))) - MARGIN
    # never a draft older than the mirror rows are kept (`store.OUT_RETAIN_S`): its row may be pruned, and it would go
    # out again (module docstring)
    since = max(since, datetime.now(UTC) - timedelta(seconds=store.OUT_RETAIN_S) + MARGIN)
    after = None
    if mark is not None and not unseen and mark.chats == _chats(chats) and mark.numbering == numbering:
        after = mark.seq
    # one pool connection only (HOT-42, 05-runner `STORE_CONNECTIONS`): the rows are read on the connection and in the
    # transaction of the drafts' server-side cursor, between its fetches
    async with session(context.pool) as conn, aclosing(event_drafts(conn, storage_key, since, BATCH, after)) as drafts:
        async for draft in drafts:
            message = _output(draft, current.id)
            if message is None:
                continue
            seen = {row for row in unseen if row[0] == message.message_id}
            former |= {row for row in seen if not _due(message, by_chat[row[1]])}
            unseen -= seen
            if await _settled(conn, current.id, message, chats):
                if not unseen:
                    break
                continue
            found.append(message)
    found.reverse()
    # not read: a row last written before the chat's current link belongs to a former link of the chat
    former |= {row for row in unseen if written[row] < datetime.fromisoformat(by_chat[row[1]].linked_at) - MARGIN}
    return Due(found, frozenset(unseen - former), seq, numbering, frozenset(former))


async def _gaps(
    context: Any, owner: str, client: TelegramClient, session_id: str, gone: frozenset[tuple[str, int]]
) -> float | None:
    """Fail the open rows whose draft is gone and send the fixed gap text once to every chat that had one (module
    docstring), chat by chat; the seconds of the bot's pause when it stopped there, else None."""
    chats: dict[int, list[str]] = {}
    for message_id, chat_id in sorted(gone):
        chats.setdefault(chat_id, []).append(message_id)
    for chat_id, messages in sorted(chats.items()):
        if client.paused() > 0:  # this chat's rows and the rest stay `pending` for a pass after the pause
            return client.paused()
        failed: list[tuple[str, store.Out]] = []
        async with session(context.pool) as conn:
            for message_id in messages:
                row = await store.out(conn, session_id, message_id, chat_id)
                if row is not None and await store.fail_out(conn, session_id, message_id, chat_id):
                    failed.append((message_id, row))
        if not failed:
            continue
        context.log.write(f"runner.telegram mirror_gap owner={owner} rows={len(failed)}\n")
        context.log.flush()
        try:
            outcome = await inbound.send_fixed(context, owner, client, chat_id, texts.GAP)
        except Revoked:  # `401`: not delivered either - pending again for the bot's next token
            await _restore(context, session_id, chat_id, failed)
            raise
        if outcome == inbound.LATER:
            await _restore(context, session_id, chat_id, failed)
            return client.paused() or 1.0
    return None


async def _restore(context: Any, session_id: str, chat_id: int, failed: list[tuple[str, store.Out]]) -> None:
    """A gap text that was not delivered: the chat's rows `pending` again, as they were (`_gaps`)."""
    async with session(context.pool) as conn:
        for message_id, row in failed:
            await store.put_out(
                conn,
                session_id,
                message_id,
                chat_id,
                state=store.PENDING,
                parts_sent=row.parts_sent,
                attempts=row.attempts,
                next_at=row.next_at,
            )


def _retry_at(now: datetime, attempts: int) -> datetime:
    backoff = Backoff()
    backoff.failures = attempts - 1
    return now + timedelta(seconds=backoff.next())


async def _put(context: Any, session_id: str, message: Message, chat_id: int, **fields: Any) -> None:
    async with session(context.pool) as conn:
        await store.put_out(conn, session_id, message.message_id, chat_id, **fields)


async def _deliver(context: Any, owner: str, client: TelegramClient, chat_id: int, part: markup.Part) -> None:
    """One part to one chat: its Telegram HTML, and the part as written when Telegram refuses that HTML as unparsable
    (`client.unparsable`) or when it has none (`markup.parts`). Every other refusal is the caller's."""
    if part.html is not None:
        refused = False
        try:
            await client.send_message(chat_id, part.html, html=True)
        except TelegramError as error:
            if not unparsable(error):
                raise
            refused = True
        if not refused:
            return
        context.log.write(f"runner.telegram mirror_unparsable owner={owner}\n")
        context.log.flush()
    await client.send_message(chat_id, part.plain)


def _parts(text: str) -> tuple[list[markup.Part], questionform.Question | None]:
    """The text parts of a message and its question (ADR-993): a message with one question block of the right form
    (`questionform.parse`) is the text around the block, then the question as its last part; any other message is its
    text as written."""
    found = questionform.parse(text)
    if found is None:
        return markup.parts(text), None
    rest, question = found
    return (markup.parts(rest) if rest else []), question


async def send(
    context: Any,
    owner: str,
    client: TelegramClient,
    session_id: str,
    *,
    message: Message,
    chat_id: int,
    row: Any,
    storage_key: bytes,
) -> str | float:
    """Send the parts of one message to one chat that did not go out yet (`markup.parts`, `_deliver`; a question as
    its poll or buttons, `questions.send`, sealed with `storage_key`): `done`, `retry` (the chat waits) or the seconds
    the whole bot must wait (`429`)."""
    parts, question = _parts(message.text)
    total = len(parts) + (0 if question is None else 1)
    sent = 0 if row is None else row.parts_sent
    attempts = 0 if row is None else row.attempts
    now = datetime.now(UTC)
    for index in range(sent, total):
        try:
            if index < len(parts):
                await _deliver(context, owner, client, chat_id, parts[index])
            else:
                await questions.send(
                    context,
                    owner,
                    client,
                    storage_key=storage_key,
                    session_id=session_id,
                    draft_id=message.message_id,
                    chat_id=chat_id,
                    question=cast(questionform.Question, question),
                )
        except TelegramError as error:
            if error.kind == "unauthorized":
                raise Revoked from None
            if error.kind == "forbidden":
                await _put(context, session_id, message, chat_id, state=store.BLOCKED, parts_sent=index)
                async with session(context.pool) as conn:
                    await store.count(conn, owner, blocked=1)
                return GIVEN_UP
            if error.kind == "rate_limited":
                wait = float(error.retry_after or 1)
                later = now + timedelta(seconds=wait)
                fields = {"state": store.PENDING, "parts_sent": index, "attempts": attempts, "next_at": later}
                await _put(context, session_id, message, chat_id, **fields)
                return wait
            if error.kind == "bad_request":
                await _put(context, session_id, message, chat_id, state=store.FAILED, parts_sent=index)
                return GIVEN_UP
            attempts += 1
            kept = error.kind in KEEP_PENDING or attempts < MAX_ATTEMPTS  # until the draft is gone (module docstring)
            state = store.PENDING if kept else store.FAILED
            fields = {"state": state, "parts_sent": index, "attempts": attempts, "next_at": _retry_at(now, attempts)}
            await _put(context, session_id, message, chat_id, **fields)
            context.log.write(f"runner.telegram mirror_retry owner={owner} kind={error.kind} attempts={attempts}\n")
            context.log.flush()
            return RETRY
        state = store.SENT if index + 1 == total else store.PENDING
        await _put(context, session_id, message, chat_id, state=state, parts_sent=index + 1, attempts=attempts)
    return DONE


async def mirror_once(context: Any, owner: str, idle: float, every: float) -> float:
    """One pass for an owner; the seconds until the next (`idle` when there is nothing to mirror to, `every` after a
    pass, the wait of a `429`). `Revoked` names the record whose token Telegram refused; the bridge sets the state
    `token_revoked` only while the row belongs to that record."""
    sync = runtime(context)
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
        current = None if poll is None else await records.get(conn, poll.session_id)
    if sync is None or poll is None or current is None or not poll.served or poll.state in store.STOPPED:
        return idle
    async with bot.opened(context, owner) as (found, client):
        if (found.version, found.record_id) != (poll.confirmed_version, poll.record_id):
            return idle  # `getMe` has not confirmed this record's token (yet): nothing goes out with it
        if not found.accounts:
            return idle
        paused = bot.pause_of(context, owner, found.bot_id).remaining()
        if paused > 0:  # the bot waits after a `429` (also one of the poller): nothing is read, no gap text is lost
            return paused
        try:
            delivered: set[int] = set()
            delay = await _mirror(
                context,
                owner,
                client,
                storage_key=sync.storage_key,
                current=current,
                chats=found.accounts,
                every=every,
                delivered=delivered,
            )
            # a message ends the indicator at Telegram: renewed at once after one
            await _typing(context, owner, client, current, chats=found.accounts, every=every, renew=bool(delivered))
            await receipts.clear_owed(context, owner, client)  # also what a pass ended by a pause owed
            await questions.close_owed(context, owner, client)  # the polls and buttons of answered questions
        except Revoked:
            raise Revoked((found.version, found.record_id)) from None
        return delay


def _typed(context: Any) -> dict[tuple[str, str], float]:
    """Per `(owner, session_id)` when "typing…" last went out (`TYPED`, on the host's monotonic clock)."""
    found = getattr(context, TYPED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, TYPED, found)
    return cast(dict[tuple[str, str], float], found)


def _typing_blocked(context: Any) -> dict[tuple[str, str], set[int]]:
    """Per `(owner, session_id)` the chats that refused "typing…" with `403` in the current turn (`TYPING_BLOCKED`)."""
    found = getattr(context, TYPING_BLOCKED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, TYPING_BLOCKED, found)
    return cast(dict[tuple[str, str], set[int]], found)


async def _typing(
    context: Any,
    owner: str,
    client: TelegramClient,
    current: LocalSession,
    *,
    chats: tuple[Account, ...],
    every: float,
    renew: bool,
) -> None:
    """Show "typing…" in every linked chat while the session works on a turn (`WORKING`; module docstring); `renew`:
    the pass delivered a message, which ended the indicator, so it goes again at once."""
    typed, blocked = _typed(context), _typing_blocked(context)
    key = (owner, current.id)
    if current.state not in WORKING:
        typed.pop(key, None)
        blocked.pop(key, None)
        return
    last = typed.get(key)
    now = context.host.clock()
    if (not renew and last is not None and now - last + every < TYPING_SHOWN_S) or client.paused() > 0:
        return
    typed[key] = now
    for account in chats:
        if account.chat_id in blocked.get(key, set()):
            continue
        try:
            await client.send_chat_action(account.chat_id)
        except TelegramError as error:
            if error.kind == "unauthorized":
                raise Revoked from None
            context.log.write(f"runner.telegram typing_failed owner={owner} kind={error.kind}\n")
            context.log.flush()
            if error.kind == "forbidden":  # the chat blocked the bot: not again in this turn
                blocked.setdefault(key, set()).add(account.chat_id)
            if error.kind == "rate_limited":  # the bot's pause holds now (`client.Pause`): nothing more until it ends
                return


def _settle_chat(
    context: Any,
    owner: str,
    client: TelegramClient,
    chat_id: int,
    *,
    outcome: str,
    waiting: set[int],
    delivered: set[int],
) -> None:
    """What a `send` to a chat leaves for the rest of the pass: a chat that waits (`RETRY`) holds its later messages;
    an answer that reached it (`DONE`) renews "typing…" and owes the receipts of its prompts (`receipts.answered`); a
    message blocked or failed (`GIVEN_UP`) does neither."""
    if outcome == RETRY:
        waiting.add(chat_id)
    elif outcome == DONE:
        delivered.add(chat_id)
        receipts.answered(context, owner, client.bot_id, chat_id)


async def _mirror(
    context: Any,
    owner: str,
    client: TelegramClient,
    *,
    storage_key: bytes,
    current: LocalSession,
    chats: tuple[Account, ...],
    every: float,
    delivered: set[int],
) -> float:
    """Send what is due to the linked chats (module docstring): `every`, or the wait of a `429`; `delivered` receives
    the chats a message was settled for in this pass. Only a pass that settles everything it read keeps a new
    high-water mark; every other pass leaves none."""
    marks = _marks(context)
    due = await pending(context, storage_key, current, chats, marks.pop((owner, current.id), None))
    if due.former:  # rows of a former link of the chat: failed without a text (`pending`)
        async with session(context.pool) as conn:
            for message_id, chat_id in sorted(due.former):
                await store.fail_out(conn, current.id, message_id, chat_id)
    if due.gone:
        paused = await _gaps(context, owner, client, current.id, due.gone)
        if paused is not None:
            return paused
    waiting: set[int] = set()
    now = datetime.now(UTC)
    for message in due.messages:
        for account in chats:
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
                context,
                owner,
                client,
                current.id,
                message=message,
                chat_id=account.chat_id,
                row=row,
                storage_key=storage_key,
            )
            if isinstance(outcome, float):
                return outcome
            _settle_chat(context, owner, client, account.chat_id, outcome=outcome, waiting=waiting, delivered=delivered)
    if not waiting:  # every message read is settled for every chat it is due to
        marks[(owner, current.id)] = Mark(due.seq, due.numbering, _chats(chats))
    return every
