"""Receipt reactions of the Telegram bridge (ADR-706 section 12, the owner's order of 2026-12-10, as nanobot does it).

A prompt of a linked account that the orchestrator's session took (`inbound`, stored `accepted`, also after the hub
named it taken before) gets the reaction `EMOJI` on the account's message (`setMessageReaction`, `mark`), so the person
sees it arrived. When the mirror delivered a message to that chat (`answered`; not one blocked or failed), the reactions
of the messages marked until then are owed to come off (nanobot's `react_emoji` "👀", removed when the reply is sent;
OpenClaw's `ackReaction` works the same way), and every pass of the mirror takes off what is owed (`clear_owed`, the
reaction set to none) - also after a pass that ended in the bot's pause or a `429`, at the first pass after it, without
waiting for a further answer. A message marked after the answer stays marked until the next one. The marks and what is
owed live in this daemon's memory per owner and bot (`MARKED`; message IDs are per bot), at most `MARKED_MAX` per chat
(an older mark beyond it is forgotten and stays on its message), and go with the owner's bridge (`forget`); after a
restart a mark that was not taken off yet stays on its message.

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
"""The attribute of the daemon's context that holds, per owner and bot, the marked messages and what is owed."""
MARKED_MAX = 100
"""The most marks kept per chat: a bound of the daemon's memory, not a rule (a chat rarely holds more than a few)."""


@dataclass
class Receipts:
    """One owner's receipts of one bot: per chat the marked messages (oldest first) and how many of the first of them
    an answer owes to take off."""

    marked: dict[int, list[int]] = field(default_factory=dict)
    owed: dict[int, int] = field(default_factory=dict)


def of(context: Any, owner: str, bot_id: int) -> Receipts:
    """The receipts of the owner's bot in this daemon's memory (`MARKED`)."""
    found = getattr(context, MARKED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, MARKED, found)
    return cast(dict[tuple[str, int], Receipts], found).setdefault((owner, bot_id), Receipts())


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
    receipts = of(context, owner, client.bot_id)
    marked = receipts.marked.setdefault(chat_id, [])
    marked.append(message_id)
    if len(marked) > MARKED_MAX:  # the oldest is forgotten (it stays on its message), and owed no more
        del marked[0]
        if receipts.owed.get(chat_id):
            receipts.owed[chat_id] -= 1


def answered(context: Any, owner: str, bot_id: int, chat_id: int) -> None:
    """The mirror delivered a message to the chat: every message marked until now is owed to lose its reaction."""
    receipts = of(context, owner, bot_id)
    count = len(receipts.marked.get(chat_id, []))
    if count:
        receipts.owed[chat_id] = count


async def clear_owed(context: Any, owner: str, client: TelegramClient) -> None:
    """Take off the reactions an answer owes (module docstring), chat by chat; nothing while the bot's pause holds."""
    receipts = of(context, owner, client.bot_id)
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
    """Drop the owner's receipts of every bot: the owner's bridge stopped or the owner retired here."""
    found = getattr(context, MARKED, None)
    if isinstance(found, dict):
        for key in [key for key in found if key[0] == owner]:
            del found[key]
