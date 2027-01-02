"""The device request `telegram.message` (ADR-5556): one text through the owner's bot to every linked chat.

The linked chats of a person's bot are the person's own channel. The hosted orchestrator writes to them through the
mirror (`telegram.mirror`, ADR-706 section 5); the person, and an agent to which the person gave full access, write to
them with this request (`contracts/requests/telegram.message.request.json`: `{text}`).

Who: the person itself (`Flow.person`), or the person's agent with full access by this device's own verified log of
the person's private organization (`Flow.full_agent`, `requests.service.full_agent_of`: an active agent of that person
with the kind of access `full` that no verified log shows revoked). An agent of a session, a subagent, an agent whose
log proves no kind, the agent of another person and a revoked agent get `failed` `forbidden` (log line `message
refused`). The hub stores such a request of an agent only while the agent has full access
(`agent_hub.requests.store.FULL_ACCESS_KINDS`); the device decides again by itself.

Before the send of an agent's request the device asks the hub once more whether it still serves the request
(`Flow.confirm`, ADR-4880 section 8): a request the hub no longer serves - its agent was revoked since - sends nothing
and ends `forbidden`; without an answer of the hub nothing is sent either, answered `upstream_unreachable`, which says
nothing about the sender's right.

What goes out: the text, rendered and split as the mirror's messages (`markup.parts`, `mirror._deliver`), to every
linked chat of the record, only while this device serves the owner's channel with the record version `getMe` confirmed
(`telegram_poll.served`, `confirmed_version`; `credential_missing` otherwise, also without a record or a linked chat).
The answer counts the chats Telegram took the whole text for and those it did not (`sent` with `chats` and `failed`);
when it took it for none, the answer is `failed` `upstream_error`, or `upstream_unreachable` when Telegram could not be
reached for any. A request is sent at most once: a failed part is not tried again, so no chat gets a text twice.

The text is never logged, audited or stored: the log lines name the owner, the request, counts and codes only.
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.orgs.db import session
from agent_runner.requests.service import RequestClosed
from agent_runner.telegram import bot, inbound, markup, mirror, store
from agent_runner.telegram.client import TelegramClient, TelegramError
from agent_runner.telegram.forms import MESSAGE_KIND, MESSAGE_MAX_TEXT

KIND = MESSAGE_KIND
MAX_TEXT = MESSAGE_MAX_TEXT
"""The longest text of a request (`contracts/requests/telegram.message.request.json`)."""
UNREACHABLE_KINDS = frozenset({"unreachable", "rate_limited", "server"})
"""The error kinds of a send that say nothing about the chat: Telegram could not be reached or asked to wait."""


async def _fail(flow: Any, code: str, reason: str) -> None:
    inbound.log_line(flow.context, f"message failed owner={flow.user} request_id={flow.id} code={code} reason={reason}")
    await flow.respond({"step": "failed", "code": code}, final=True)


async def _still_served(flow: Any) -> str | None:
    """None when the hub still serves the request of an agent (`Flow.confirm`), else the code of the answer; the
    person's own request needs no question."""
    if flow.person:
        return None
    try:
        await flow.confirm()
    except RequestClosed as closed:
        return "upstream_unreachable" if closed.unanswered else "forbidden"
    return None


async def _closed(flow: Any, poll: Any, found: Any) -> tuple[str, str] | None:
    """None when the opened record is the one the hub confirmed, names an account and the hub still serves the request,
    else the code and the reason of the answer. The hub is asked last, right before the send."""
    if (found.version, found.record_id) != (poll.confirmed_version, poll.record_id) or not found.accounts:
        return "credential_missing", "record"
    code = await _still_served(flow)
    return None if code is None else (code, "hub")


async def _send(context: Any, owner: str, client: TelegramClient, chats: list[int], text: str) -> tuple[int, int, bool]:
    """Send every part of the text to each chat: `(chats that took all parts, chats that did not, whether every failure
    was one that says nothing about the chat)`."""
    parts = markup.parts(text)
    sent, unreachable = 0, True
    for chat_id in chats:
        try:
            for part in parts:
                await mirror._deliver(context, owner, client, chat_id, part)  # the mirror's one send
        except TelegramError as error:
            unreachable = unreachable and error.kind in UNREACHABLE_KINDS
            inbound.log_line(context, f"message chat_failed owner={owner} kind={error.kind}")
            if error.kind == "unauthorized":  # Telegram refuses the token: no further chat is tried with it
                break
            continue
        sent += 1
    return sent, len(chats) - sent, unreachable


async def handle(flow: Any) -> None:
    """The handler of `telegram.message` (module docstring)."""
    context, owner = flow.context, flow.user
    text = flow.body.get("text")
    if set(flow.body) != {"text"} or not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT:
        await _fail(flow, "upstream_error", "body")
        return
    if not (flow.person or flow.full_agent()):
        inbound.log_line(context, f"message refused owner={owner} request_id={flow.id}")
        await _fail(flow, "forbidden", "sender")
        return
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
    if poll is None or not poll.served:
        await _fail(flow, "credential_missing", "not_served")
        return
    try:
        async with bot.opened(context, owner) as (found, client):
            closed = await _closed(flow, poll, found)
            if closed is not None:
                await _fail(flow, *closed)
                return
            chats = [account.chat_id for account in found.accounts]
            sent, failed, unreachable = await _send(context, owner, client, chats, text)
    except CredentialUnavailable as unavailable:
        await _fail(flow, "credential_missing", unavailable.reason)
        return
    if not sent:
        await _fail(flow, "upstream_unreachable" if unreachable else "upstream_error", "telegram")
        return
    inbound.log_line(context, f"message sent owner={owner} request_id={flow.id} chats={sent} failed={failed}")
    await flow.respond({"step": "sent", "chats": sent, "failed": failed}, final=True)
