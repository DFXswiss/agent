"""Receipt reactions of the Telegram bridge (ADR-706 section 12, the owner's order of 2026-12-10, as nanobot does it).

A prompt of a linked account that the orchestrator's session took (`inbound`, stored `accepted`) gets the reaction
`EMOJI` on the account's message (`setMessageReaction`, `mark`), so the person sees it arrived. When the mirror settled
a message for that chat (`answered`), the reactions of the messages marked until then are owed to come off (nanobot's
`react_emoji` "👀", removed when the reply is sent; OpenClaw's `ackReaction` works the same way), and every pass of the
mirror takes off what is owed (`clear_owed`, the reaction set to none) - also after a pass that ended in the bot's pause
or a `429`, at the first pass after it, without waiting for a further answer. A message marked after the answer stays
marked until the next one. The marks and what is owed live in this daemon's memory per owner (`MARKED`) and go with the
owner's bridge (`forget`); after a restart a mark that was not taken off yet stays on its message.

A reaction is best effort: a failure is logged by its kind only and not tried again (`mark`; `clear_owed` drops the
mark), except for the bot's pause after a `429`, during which and for which `clear_owed` keeps what it owes; a `429` of
either sets that pause like every other call, and a `401` of `clear_owed` is `Revoked` (the mirror's path; the mark
stays owed for the bot's next token). A `401` of `mark` is only logged: the prompt is accepted already, and the
poller's next call meets the same `401`. A reaction carries no text, and no log line names a message ID.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.telegram.bot import Revoked
from agent_runner.telegram.client import TelegramClient, TelegramError

EMOJI = "👀"
MARKED = "telegram_receipts"
"""The attribute of the daemon's context that holds, per owner, the marked messages and what is owed (`Receipts`)."""


@dataclass
class Receipts:
    """One owner's receipts: per chat the marked messages (oldest first) and how many of the first of them an answer
    owes to take off."""

    marked: dict[int, list[int]] = field(default_factory=dict)
    owed: dict[int, int] = field(default_factory=dict)


def of(context: Any, owner: str) -> Receipts:
    """The owner's receipts in this daemon's memory (`MARKED`)."""
    found = getattr(context, MARKED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, MARKED, found)
    return cast(dict[str, Receipts], found).setdefault(owner, Receipts())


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
    of(context, owner).marked.setdefault(chat_id, []).append(message_id)


def answered(context: Any, owner: str, chat_id: int) -> None:
    """The mirror settled a message for the chat: every message marked until now is owed to lose its reaction."""
    receipts = of(context, owner)
    count = len(receipts.marked.get(chat_id, []))
    if count:
        receipts.owed[chat_id] = count


async def clear_owed(context: Any, owner: str, client: TelegramClient) -> None:
    """Take off the reactions an answer owes (module docstring), chat by chat; nothing while the bot's pause holds."""
    receipts = of(context, owner)
    for chat_id in sorted(receipts.owed):
        marked = receipts.marked.get(chat_id, [])
        while receipts.owed[chat_id] > 0 and marked:
            if client.paused() > 0:  # owed still: the first pass after the pause takes it off
                return
            message_id = marked.pop(0)
            try:
                await client.set_message_reaction(chat_id, message_id, None)
            except TelegramError as error:
                if error.kind == "unauthorized":
                    marked.insert(0, message_id)  # still on the message: owed for the bot's next token
                    raise Revoked from None
                _log(context, f"receipt_clear_failed owner={owner} kind={error.kind}")
                if error.kind == "rate_limited":  # not taken off: owed for a pass after the pause
                    marked.insert(0, message_id)
                    return
            receipts.owed[chat_id] -= 1
        del receipts.owed[chat_id]
        if not marked:
            receipts.marked.pop(chat_id, None)


def forget(context: Any, owner: str) -> None:
    """Drop the owner's receipts: the owner's bridge stopped or the owner retired here."""
    found = getattr(context, MARKED, None)
    if isinstance(found, dict):
        found.pop(owner, None)
