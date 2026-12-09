"""The owner's `telegram_bot` record for one use (`contracts/credentials/telegram_bot.json`, ADR-706 section 2) and the
Telegram client of its token.

`opened(context, owner)` yields the record's metadata (`Bot`: version, `bot_id`, linked accounts, username) and a client
(`telegram.client`, 05-runner.md section 17.8) for the duration of one block: the body exists only inside
`credentials.cache.opened` and is cleared after it; the token goes into the client and nowhere else - never into a row,
a log line, an exception or the status. Every client of one owner's bot shares the bot's pause after a `429`
(`pause_of`). A record whose body does not have the form of the contract is `CredentialUnavailable("invalid")`, as a
record that does not open.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.orgs.db import session
from agent_runner.telegram import client as telegram_client
from agent_runner.telegram.forms import BOT_KIND, MAX_ACCOUNTS, MAX_BOT_ID

KIND = BOT_KIND
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
"""The contracts' `time` (`2026-11-21T12:00:00.000Z`): the form the mirror compares with the drafts' times."""
TRANSPORT: httpx.AsyncBaseTransport | None = None
"""The transport of every Telegram client of the bridge (None: the network; tests put an `httpx.MockTransport`)."""
PAUSES = "telegram_pauses"
"""The attribute of the daemon's context that holds the bots' pauses (`pause_of`)."""


class Revoked(Exception):
    """Telegram refused the bot's token (`401`): the bridge stops polling and sending until the record changes.
    `record`: `(version, record ID)` of the record whose token was refused, when the raiser names it (the mirror: its
    state is then set only while the row belongs to that record, `store.set_state`)."""

    def __init__(self, record: tuple[int, str] | None = None) -> None:
        super().__init__()
        self.record = record


@dataclass(frozen=True)
class Account:
    user_id: int
    chat_id: int
    linked_at: str


@dataclass(frozen=True)
class Bot:
    version: int
    bot_id: int
    accounts: tuple[Account, ...]
    username: str | None = None
    """The record's `bot_username` (None: the record names none); a `/start@<username>` is addressed to this bot."""
    prompt_key: bytes = field(default=b"", repr=False)
    """The key of the prompt IDs of this bot's updates (`prompt_key` of the token; in memory only, for the block)."""
    record_id: str = ""
    """The ID of the record (a record deleted and connected again starts at version 1 under another ID)."""

    def account(self, user_id: object) -> Account | None:
        return next((found for found in self.accounts if found.user_id == user_id), None)


def _positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def accounts_of(body: Mapping[str, Any]) -> tuple[Account, ...]:
    """The linked accounts of a body (the contract's form; anything else is `invalid`)."""
    found = body.get("accounts")
    if not isinstance(found, list) or len(found) > MAX_ACCOUNTS:
        raise CredentialUnavailable("invalid")
    accounts: list[Account] = []
    for item in found:
        if not isinstance(item, Mapping) or not all(_positive(item.get(key)) for key in ("user_id", "chat_id")):
            raise CredentialUnavailable("invalid")
        linked_at = item.get("linked_at")
        if not isinstance(linked_at, str) or TIME_RE.fullmatch(linked_at) is None:
            raise CredentialUnavailable("invalid")
        if any(a.user_id == item["user_id"] for a in accounts):
            raise CredentialUnavailable("invalid")
        accounts.append(Account(int(item["user_id"]), int(item["chat_id"]), str(item["linked_at"])))
    return tuple(accounts)


def checked(body: Mapping[str, Any]) -> tuple[str, int, tuple[Account, ...]]:
    """`(token, bot_id, accounts)` of a body whose `bot_id` is its token's numeric prefix, at most `MAX_BOT_ID`."""
    token, bot_id = body.get("token"), body.get("bot_id")
    match = telegram_client.TOKEN_RE.fullmatch(token) if isinstance(token, str) else None
    if match is None or not _positive(bot_id) or int(match.group(1)) != bot_id or cast(int, bot_id) > MAX_BOT_ID:
        raise CredentialUnavailable("invalid")
    return str(token), cast(int, bot_id), accounts_of(body)


def username_of(body: Mapping[str, Any]) -> str | None:
    """The body's `bot_username`, None when it names none."""
    found = body.get("bot_username")
    return found if isinstance(found, str) else None


def prompt_key(token: str) -> bytes:
    """The HMAC key of the prompt IDs of the token's bot (`telegram.inbound.prompt_id`): derived from the token, so
    every device that holds it derives the same IDs and nobody without it can guess one."""
    return hmac.new(token.encode(), b"telegram-prompt-id", hashlib.sha256).digest()


def pause_of(context: Any, owner: str, bot_id: int) -> telegram_client.Pause:
    """The pause of the owner's bot (`telegram.client.Pause`, ADR-706 section 6): one per owner and bot in this daemon's
    memory, shared by the clients of the poller, the mirror and the fixed texts, on the host's monotonic clock. Another
    bot of the owner has a pause of its own; a restart forgets it (Telegram answers `429` again while it lasts)."""
    found = getattr(context, PAUSES, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, PAUSES, found)
    pauses = cast(dict[tuple[str, int], telegram_client.Pause], found)
    if (owner, bot_id) not in pauses:
        pauses[(owner, bot_id)] = telegram_client.Pause(clock=context.host.clock)
    return pauses[(owner, bot_id)]


def make_client(token: str, pause: telegram_client.Pause | None = None) -> telegram_client.TelegramClient:
    return telegram_client.TelegramClient(token, telegram_client.TelegramOptions(transport=TRANSPORT, pause=pause))


async def version(context: Any, owner: str) -> int | None:
    """The version of the owner's cached record (None without one)."""
    found = await cached(context, owner)
    return None if found is None else found[0]


async def cached(context: Any, owner: str) -> tuple[int, str] | None:
    """`(version, record ID)` of the owner's cached record (None without one)."""
    async with session(context.pool) as conn:
        found = await cache.cached(conn, owner, KIND)
    return None if found is None else (found[0], str(found[1]["header"]["id"]))


@asynccontextmanager
async def opened(context: Any, owner: str) -> AsyncIterator[tuple[Bot, telegram_client.TelegramClient]]:
    """The owner's record and a client of its token for one block (module docstring). The version and ID are those of
    the record the body was opened from (`cache.opened_header`): a fetch that lands in between never pairs a newer
    version with the older token."""
    async with cache.opened_header(context, owner, KIND) as (header, body):
        token, bot_id, accounts = checked(body)
        client = make_client(token, pause_of(context, owner, bot_id))
        key = prompt_key(token)
        del token
        try:
            found = Bot(
                version=int(header["version"]),
                bot_id=bot_id,
                accounts=accounts,
                username=username_of(body),
                prompt_key=key,
                record_id=str(header["id"]),
            )
            yield found, client
        finally:
            await client.aclose()
