"""Questions of the hosted orchestrator as Telegram polls or answer buttons, and their answers (ADR-993).

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision) holds here as for the whole bridge: the runner
device that serves the hosted orchestrator sends and reads these messages with the bot's token, and handles the
question, its options and the chosen answer in plaintext.

**Out** (`send`, the mirror's last part of an assistant message that holds a question block, `questionform.parse`): the
question goes to the chat as a poll (`sendPoll`: not anonymous, one answer) or as a text with one answer button per
option (`sendMessage` with an inline keyboard), as the block says. Telegram's message ID and date, the poll's ID and the
question and options - sealed with the device's storage key (purpose `telegram_question`, context
`storage.question_context`: the row's key) - are stored in `runner.telegram_question`, one row per chat it went to.
Telegram refusing the poll or the buttons (`400`) gets the question as written with its options numbered
(`questionform.plain`), so the person can still answer in a text; every other refusal is the mirror's (`mirror.send`).

**In** (`answer_of`, for the `poll_answer` and `callback_query` updates `inbound.handle` hands here): a vote (Telegram
names the voter of a non-anonymous poll) or a press of a button counts only from a linked account of the owner's record
that is a person (`is_bot` false), only for a question of this bot that went to that account's own chat (a press: in its
private chat), and only as the question's first answer in any of the chats it went to (`store.claim_answer`): then it
becomes a prompt (`ANSWER`) whose text names the question and the chosen option as the orchestrator wrote them
(`questionform.answer_text`) - the user's instruction like a typed text, handed over and signed by the orchestrator's
own tool as every Telegram text (ADR-706 section 4), with the event ID of the update and the question's message date.
Any other sender is refused silently and counted (`REFUSE`). A vote taken back (no option) or a button of another form
is settled without an answer (`IGNORE`). A vote or press on a question that was answered before, that is not known here
(another device sent it, or its row was pruned) or whose texts do not open gets the fixed text that the question is
closed and the answer should be written as a text (`CLOSED`, `texts.QUESTION_CLOSED`). A typed text is a prompt as
before: the person may always answer in their own words.

**Closing** (`close_owed`, every pass of the mirror and after an answer settled): every message of an answered question
is closed once - its poll stopped (`stopPoll`) or its buttons taken off (`editMessageReplyMarkup`) - so nobody votes in
it any more; a `400` (closed before, or gone) counts as closed. Best effort: any other failure is logged by its kind
and tried again at a later pass, at most `CLOSE_ATTEMPTS` times; nothing while the bot's pause holds, a `429` sets it,
a `401` is `Revoked`. A press is answered once, at its first handling (`acknowledge`: the person's app stops waiting
and shows the chosen label, or that the question is closed); a stranger's press gets no answer.

No log line names a text or a chat; the rows hold IDs, states and the sealed texts only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.storage import open_local, question_context, seal_local
from agent_runner.orgs.db import session
from agent_runner.telegram import questionform, store
from agent_runner.telegram.bot import Bot, Revoked
from agent_runner.telegram.client import CALLBACK_PREFIX, TelegramClient, TelegramError, integer, split_text

PURPOSE = "telegram_question"
"""The storage purpose of a question's sealed texts (`crypto.storage.PURPOSES`)."""
ANSWER, REFUSE, IGNORE, CLOSED = "answer", "refuse", "ignore", "closed"
"""What a vote or a press is (module docstring)."""
KINDS = ("poll_answer", "callback_query")
"""The update kinds of an answer."""
CLOSE_ATTEMPTS = 8
"""Failed attempts after which a message of an answered question is no longer closed: the one-answer rule
(`store.claim_answer`) holds without it."""
CLOSED_NOTICE = "This question is closed. / Diese Frage ist geschlossen."
"""What the app shows briefly for a press on a closed question (`answerCallbackQuery`); the chat gets
`texts.QUESTION_CLOSED` as well."""


@dataclass(frozen=True)
class Answer:
    """What a vote or a press is (`action`), for the linked account `user_id` in its chat `chat_id`: with `ANSWER` the
    prompt's `text` and the `date` of the question's message (the time of the prompt's event ID), and the `label` the
    app shows; `callback_id` names a press to answer (`acknowledge`)."""

    action: str
    user_id: int = 0
    chat_id: int = 0
    text: str = field(default="", repr=False)
    date: int = 0
    callback_id: str | None = None
    label: str = field(default="", repr=False)


def is_answer(update: Mapping[str, Any]) -> bool:
    """Whether the update is a vote or a press (`KINDS`)."""
    return any(isinstance(update.get(kind), Mapping) for kind in KINDS)


def _person(sender: object) -> int | None:
    """The ID of a person (`is_bot` false), None for a bot or another form."""
    if not isinstance(sender, Mapping) or sender.get("is_bot") is not False:
        return None
    return integer(sender.get("id"))


def _seal(storage_key: bytes, owner: str, chat_id: int, message_id: int, question: questionform.Question) -> bytes:
    body = {"question": question.question, "options": list(question.options), "labels": list(question.labels)}
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    return seal_local(storage_key, PURPOSE, question_context(owner, chat_id, message_id), raw)


def _opened(storage_key: bytes, asked: store.Asked) -> tuple[str, list[str], list[str]] | None:
    """The question, options and labels of a row; None when they do not open."""
    try:
        raw = open_local(
            storage_key, PURPOSE, question_context(asked.owner_id, asked.chat_id, asked.message_id), asked.texts_ct
        )
        body = json.loads(raw)
    except (CryptoError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    question, options, labels = body.get("question"), body.get("options"), body.get("labels")
    if not isinstance(question, str) or not isinstance(options, list) or not isinstance(labels, list):
        return None
    if len(options) != len(labels) or not all(isinstance(item, str) for item in [*options, *labels]):
        return None
    return question, options, labels


async def send(
    context: Any,
    owner: str,
    client: TelegramClient,
    *,
    storage_key: bytes,
    session_id: str,
    draft_id: str,
    chat_id: int,
    question: questionform.Question,
) -> None:
    """Send the question to one chat and record it (module docstring); a refusal other than `400` raises as a part of
    the mirror does."""
    try:
        if question.kind == questionform.POLL:
            sent = await client.send_poll(chat_id, question.title, question.labels)
        else:
            sent = await client.send_buttons(chat_id, question.title, question.labels)
    except TelegramError as error:
        if error.kind != "bad_request":
            raise
        context.log.write(f"runner.telegram question_refused owner={owner} kind={question.kind}\n")
        context.log.flush()
        for part in split_text(questionform.plain(question)):
            await client.send_message(chat_id, part)
        return
    asked = store.Asked(
        owner_id=owner,
        chat_id=chat_id,
        message_id=sent.message_id,
        session_id=session_id,
        draft_id=draft_id,
        bot_id=client.bot_id,
        kind=question.kind,
        poll_id=sent.poll_id,
        sent_date=sent.date,
        texts_ct=_seal(storage_key, owner, chat_id, sent.message_id, question),
        answer_update=None,
        closed=False,
        close_attempts=0,
    )
    async with session(context.pool) as conn:
        await store.ask(conn, asked)


async def answer_of(context: Any, owner: str, bot: Bot, storage_key: bytes, update: Mapping[str, Any]) -> Answer:
    """What a vote or a press of the update is (module docstring)."""
    update_id = int(update["update_id"])
    vote, press = update.get("poll_answer"), update.get("callback_query")
    if isinstance(vote, Mapping):
        return await _vote(context, owner, bot, storage_key=storage_key, update_id=update_id, vote=vote)
    found = press if isinstance(press, Mapping) else {}
    return await _press(context, owner, bot, storage_key=storage_key, update_id=update_id, press=found)


async def _vote(
    context: Any, owner: str, bot: Bot, *, storage_key: bytes, update_id: int, vote: Mapping[str, Any]
) -> Answer:
    user_id = _person(vote.get("user"))
    account = None if user_id is None else bot.account(user_id)
    poll_id = vote.get("poll_id")
    if account is None or not isinstance(poll_id, str) or not poll_id:
        return Answer(REFUSE)
    chosen = vote.get("option_ids")
    if not isinstance(chosen, list) or len(chosen) != 1:  # taken back (none), or more than one answer
        return Answer(IGNORE, account.user_id, account.chat_id)
    async with session(context.pool) as conn:
        asked = await store.asked_poll(conn, owner, bot.bot_id, poll_id)
    base = Answer(CLOSED, account.user_id, account.chat_id)
    if asked is None or asked.chat_id != account.chat_id:
        return base
    return await _option_answer(context, storage_key, asked, update_id=update_id, index=integer(chosen[0]), base=base)


async def _press(
    context: Any, owner: str, bot: Bot, *, storage_key: bytes, update_id: int, press: Mapping[str, Any]
) -> Answer:
    user_id, found = _person(press.get("from")), press.get("message")
    message: Mapping[str, Any] = found if isinstance(found, Mapping) else {}
    chat = message.get("chat")
    account = None if user_id is None else bot.account(user_id)
    if account is None or not isinstance(chat, Mapping) or chat.get("type") != "private":
        return Answer(REFUSE)
    if integer(chat.get("id")) != account.chat_id:
        return Answer(REFUSE)
    named = press.get("id")
    callback_id = named if isinstance(named, str) and named else None
    data = press.get("data")
    index = data.removeprefix(CALLBACK_PREFIX) if isinstance(data, str) and data.startswith(CALLBACK_PREFIX) else ""
    message_id = integer(message.get("message_id"))
    if not index.isascii() or not index.isdigit() or message_id is None:
        return Answer(IGNORE, account.user_id, account.chat_id, callback_id=callback_id)
    async with session(context.pool) as conn:
        asked = await store.asked_message(conn, owner, bot.bot_id, account.chat_id, message_id)
    base = Answer(CLOSED, account.user_id, account.chat_id, callback_id=callback_id)
    if asked is None:
        return base
    return await _option_answer(context, storage_key, asked, update_id=update_id, index=int(index), base=base)


async def _option_answer(
    context: Any, storage_key: bytes, asked: store.Asked, *, update_id: int, index: int | None, base: Answer
) -> Answer:
    """The answer of option `index` of the question - the option the person voted for or pressed; the runner picks
    nothing -, when it is its first answer (`store.claim_answer`)."""
    opened = _opened(storage_key, asked)
    if opened is None:
        return base
    question, options, labels = opened
    if index is None or not 0 <= index < len(options):
        return Answer(IGNORE, base.user_id, base.chat_id, callback_id=base.callback_id)
    async with session(context.pool) as conn:
        first = await store.claim_answer(conn, asked, update_id)
    if not first:
        return base
    return Answer(
        ANSWER,
        base.user_id,
        base.chat_id,
        text=questionform.answer_text(question, options[index]),
        date=asked.sent_date,
        callback_id=base.callback_id,
        label=labels[index],
    )


async def acknowledge(context: Any, owner: str, client: TelegramClient, answer: Answer) -> None:
    """Answer a press of a linked account once (module docstring); best effort, a failure is logged by its kind."""
    if answer.callback_id is None or answer.action == REFUSE or client.paused() > 0:
        return
    notice = None
    if answer.action == ANSWER:
        notice = f"✓ {answer.label}"
    elif answer.action == CLOSED:
        notice = CLOSED_NOTICE
    try:
        await client.answer_callback(answer.callback_id, notice)
    except TelegramError as error:
        context.log.write(f"runner.telegram callback_failed owner={owner} kind={error.kind}\n")
        context.log.flush()


async def close_owed(context: Any, owner: str, client: TelegramClient) -> None:
    """Close the messages of the owner's answered questions (module docstring)."""
    async with session(context.pool) as conn:
        owed = await store.to_close(conn, owner, client.bot_id, CLOSE_ATTEMPTS)
    for asked in owed:
        if client.paused() > 0:  # the first pass after the pause closes the rest
            return
        done = True
        try:
            if asked.kind == questionform.POLL:
                await client.stop_poll(asked.chat_id, asked.message_id)
            else:
                await client.remove_buttons(asked.chat_id, asked.message_id)
        except TelegramError as error:
            if error.kind == "unauthorized":
                raise Revoked from None
            context.log.write(f"runner.telegram question_close_failed owner={owner} kind={error.kind}\n")
            context.log.flush()
            if error.kind == "rate_limited":
                return
            done = error.kind == "bad_request"  # closed before, or the message is gone
        async with session(context.pool) as conn:
            await store.closed(conn, asked, done=done)
