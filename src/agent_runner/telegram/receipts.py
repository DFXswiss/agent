"""Receipt reactions of the Telegram bridge (ADR-706 section 12, the owner's order of 2026-12-10, as nanobot does it).

A prompt of a linked account that the orchestrator's session took (`inbound`, stored `accepted`) gets the reaction
`EMOJI` on the account's message (`setMessageReaction`, `mark`), so the person sees it arrived. It is taken off again
(`clear`, the reaction set to none) when the mirror delivered the next answer to that chat - nanobot's `react_emoji`
"👀", removed when the reply is sent (OpenClaw's `ackReaction` works the same way). The messages marked live in this
daemon's memory per owner (`MARKED`) and go with the owner's bridge (`forget`); after a restart a mark that was not
taken off yet stays on its message.

A reaction is best effort: a failure is logged by its kind only and not tried again (`mark`; `clear` drops the mark),
except for the bot's pause after a `429`, during which and for which `clear` keeps its marks for a later pass; a `429`
of either sets that pause like every other call, and a `401` of `clear` is `Revoked` (the mirror's path; the mark is
kept for the bot's next token). A `401` of `mark` is only
logged: the prompt is accepted already, and the poller's next call meets the same `401`. A reaction carries no text, and
no log line names a message ID.
"""

from __future__ import annotations

from typing import Any, cast

from agent_runner.telegram.bot import Revoked
from agent_runner.telegram.client import TelegramClient, TelegramError

EMOJI = "👀"
MARKED = "telegram_receipts"
"""The attribute of the daemon's context that holds, per owner, the marked messages by chat."""


def _marked(context: Any) -> dict[str, dict[int, list[int]]]:
    """Per owner, per chat the IDs of the messages that carry the receipt reaction, oldest first."""
    found = getattr(context, MARKED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, MARKED, found)
    return cast(dict[str, dict[int, list[int]]], found)


def _log(context: Any, text: str) -> None:
    context.log.write(f"runner.telegram {text}\n")
    context.log.flush()


async def mark(context: Any, owner: str, client: TelegramClient, chat_id: int, message_id: int) -> None:
    """Put the receipt reaction on a message the orchestrator took (module docstring)."""
    if message_id <= 0:
        return
    try:
        await client.set_message_reaction(chat_id, message_id, EMOJI)
    except TelegramError as error:
        _log(context, f"receipt_failed owner={owner} kind={error.kind}")
        return
    _marked(context).setdefault(owner, {}).setdefault(chat_id, []).append(message_id)


async def clear(context: Any, owner: str, client: TelegramClient, chat_id: int) -> None:
    """Take the receipt reaction off every marked message of the chat: an answer reached it (module docstring)."""
    chats = _marked(context).get(owner, {})
    while chats.get(chat_id):
        if client.paused() > 0:  # kept for a pass after the bot's pause
            return
        message_id = chats[chat_id].pop(0)
        try:
            await client.set_message_reaction(chat_id, message_id, None)
        except TelegramError as error:
            if error.kind == "unauthorized":
                chats[chat_id].insert(0, message_id)  # still on the message: for the bot's next token
                raise Revoked from None
            _log(context, f"receipt_clear_failed owner={owner} kind={error.kind}")
            if error.kind == "rate_limited":  # not taken off: kept for a pass after the pause
                chats[chat_id].insert(0, message_id)
                return
    chats.pop(chat_id, None)


def forget(context: Any, owner: str) -> None:
    """Drop the owner's marks: the owner's bridge stopped or the owner retired here."""
    _marked(context).pop(owner, None)
