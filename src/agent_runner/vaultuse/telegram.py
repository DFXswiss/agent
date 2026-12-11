"""The owner's Telegram account (`telegram.find`, `telegram.send`; ADR-904 stage S2b, rows 2d and 2e; 05-runner.md
section 12.3e): the MTProto client and what it reads and sends. The account's form, its first address check and the
hub's hold are `agent_runner.vaultuse.telegramform` (no client library); this module is imported only when such an
operation runs (`agent_runner.vaultuse.executors`), so a device without the library loads every other executor.

**The client** (`executor_client`): Telethon (pinned in `pyproject.toml`) with the item's session, without updates,
without reconnecting, without its own retries or flood sleeps (`CLIENT_OPTIONS`; `raise_last_call_error`: a server error
surfaces as itself, after the library's fixed two-second pause, which it offers no switch for) - a request is sent once,
and what to do after a failure is the session's decision. Every connection the client opens, to the session's data
centre or any other, checks its address first (`CheckedConnection`, the rule `telegramform.PUBLIC`; `PrivateAddress`
otherwise, nothing connects), and the client never moves to another data centre (`MigrationRefused` on a
`USER_MIGRATE`; Telegram's `PHONE_MIGRATE`/`NETWORK_MIGRATE` of a signed-in account come back as its refusal): an
address from Telegram's own configuration is never reached. Each client has a class of its own, so the library's
configuration cache (`_config`, kept on the class) is never shared between clients or owners. Everything ends within
`TIMEOUT_SECONDS`.

**Chats** (`resolve`): `me` (the owner's saved messages), `@username` (Telegram resolves it) or a chat's ID as
`find_chats` answers it (a user positive, a basic group negative, a channel or supergroup `-100...`): an ID the client
does not know yet is looked up among the account's newest `MAX_DIALOGS` dialogs, else `not_found`.

**Reading** (`run_find`): the newest dialogs, or the newest messages of one chat (older than `before_id`, containing
`query` - Telegram's own search), at most `limit` (1 to 50); a text longer than `MAX_TEXT` UTF-16 code units is cut and
`truncated` says so, as it does when more chats or messages exist than were answered. Service messages and empty
messages are left out. Any failure of the transport or a server error of Telegram is retryable: a read changes nothing.

**Sending** (`run_send`): one plain-text message, sent as it is (no formatting, no link preview), optionally as a reply.
A failure before the request left the device - no connection, the session refused, the chat not found - says that
nothing was sent (`before`, retryable only for the transport). Once the request left, every end of the transport (a
reset, a clean close, `EOFError`/`asyncio.IncompleteReadError`, `OSError`, a time that ran out) and a server error of
Telegram (500, `-503` timeout: it may have been carried out) say that it may have been sent and are never retried
(`UNSURE`, `UNSURE_SERVER`); a refusal of Telegram (an `RPCError` of a 4xx class) means it was not sent.

**Failures** (`failure`): Telegram's refusals by their class and name - a signed-out or revoked session
(`rights_denied`, sign in again), a chat that may not be written or read (`rights_denied`), an unknown chat, user or
message (`not_found`), a flood wait (`limit_exceeded`, with Telegram's seconds), a text Telegram refuses
(`params_invalid`), anything else `upstream_error` naming Telegram's error code (never content). Every outcome is a
`Failed` with the code, the sentence and whether a retry may help.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from telethon import TelegramClient, errors, types, utils
from telethon.network import ConnectionTcpFull
from telethon.sessions import StringSession

from agent_runner.crypto.encoding import format_time
from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import telegramform
from agent_runner.vaultuse.telegramform import MAX_TEXT, Account, utf16_length

TIMEOUT_SECONDS = 30
"""Transport bound of one operation's connection and requests (as the mail operations' 30 s per command)."""
MAX_DIALOGS = 100
"""The dialogs read to find a chat by an ID the client has not seen yet (Telegram answers at most 100 per request)."""
CLIENT_OPTIONS: Mapping[str, Any] = {
    "receive_updates": False,
    "auto_reconnect": False,
    "connection_retries": 0,
    "request_retries": 0,
    "flood_sleep_threshold": 0,
    "raise_last_call_error": True,
    "timeout": TIMEOUT_SECONDS,
}
"""The options of every client: no updates, no reconnect, one attempt, no sleep on a flood wait, a server error raised
as itself (module docstring)."""
NOT_FOUND_ERRORS = frozenset(
    {
        "PEER_ID_INVALID",
        "USERNAME_NOT_OCCUPIED",
        "USERNAME_INVALID",
        "CHANNEL_PRIVATE",
        "CHANNEL_INVALID",
        "CHAT_ID_INVALID",
        "MSG_ID_INVALID",
        "USER_ID_INVALID",
        "INPUT_USER_DEACTIVATED",
    }
)
TEXT_ERRORS = frozenset({"MESSAGE_TOO_LONG", "MESSAGE_EMPTY", "ENTITY_BOUNDS_INVALID"})
REFUSED_ERRORS = frozenset(
    {"USER_IS_BLOCKED", "YOU_BLOCKED_USER", "PRIVACY_PREMIUM_REQUIRED", "USER_PRIVACY_RESTRICTED"}
)
TRANSPORT_ERRORS: tuple[type[Exception], ...] = (OSError, EOFError, TimeoutError)
"""Every end of the transport: a reset or refused connection (`OSError`, `ConnectionError`), a clean close
(`EOFError`, of which `asyncio.IncompleteReadError` is one) and a time that ran out."""
SERVER_ERRORS: tuple[type[Exception], ...] = (
    errors.ServerError,
    errors.TimedOutError,
    errors.RpcCallFailError,
    errors.RpcMcgetFailError,
    errors.InterdcCallErrorError,
    errors.InterdcCallRichErrorError,
)
"""Telegram's own failures (500, `-503`): the request may or may not have been carried out."""

SIGNED_OUT = (
    "Telegram does not accept the account's session any more (signed out, revoked or expired); nothing was read or"
    " sent. The owner signs in again with agent-platform vault telegram --id."
)
NO_CHAT = "Telegram knows no such chat for this account (an unknown @username or ID); nothing was read or sent."
FORBIDDEN = "Telegram does not let the account read or write in this chat ({code}); nothing was read or sent."
FLOOD = "Telegram asks the account to wait {seconds} seconds before the next request; nothing was read or sent."
TEXT = "Telegram refused the message's text ({code}); nothing was sent."
REFUSED = "Telegram refused the request ({code}); nothing was read or sent."
NOT_REACHED = "Telegram could not be reached; nothing was read or sent. Try again later."
SERVER_FAILED = (
    "Telegram failed internally before the request was carried out; nothing was read or sent. Try again later."
)
READ_SERVER_FAILED = "Telegram failed internally while answering; nothing was changed. Try again later."
MIGRATED = (
    "Telegram asks the account to move to another data centre, which the platform does not do for an account of the"
    " vault; nothing was read or sent. The owner signs in again with agent-platform vault telegram --id."
)
UNSURE = (
    "The connection to Telegram broke or ran out of time after the message left; it may have been sent. Read the chat"
    " (telegram.find) before you send it again."
)
UNSURE_SERVER = (
    "Telegram failed internally after the message left; it may have been sent. Read the chat (telegram.find) before"
    " you send it again."
)
SLOW = "Telegram did not answer in time or the connection ended; nothing was changed. Try again later."
GENERIC_ERRORS = frozenset(
    {
        "RPCError",
        "InvalidDCError",
        "BadRequestError",
        "UnauthorizedError",
        "ForbiddenError",
        "NotFoundError",
        "AuthKeyError",
        "FloodError",
        "ServerError",
        "TimedOutError",
    }
)
"""The library's classes of an error it does not know by name (`error_code` then reads the error's `message`)."""
RPC_FAILURES = ((NOT_FOUND_ERRORS, "not_found", NO_CHAT), (TEXT_ERRORS, "params_invalid", TEXT))
"""Telegram's refusals by name that are no `upstream_error` (`failure`)."""


class Failed(Exception):
    """The outcome of a failed operation: its code, sentence and whether a retry may help (module docstring)."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.message = message
        self.retryable = retryable


class PrivateAddress(Exception):
    """A connection of the client to an address that is not a public internet address (never made)."""


class MigrationRefused(Exception):
    """Telegram asked the client to move to another data centre (never done)."""


class CheckedConnection(ConnectionTcpFull):  # type: ignore[misc]
    """The library's default transport, with the address of every connection checked first (module docstring)."""

    async def connect(self, timeout: Any = None, ssl: Any = None) -> None:
        if not telegramform.PUBLIC(str(self._ip)):
            raise PrivateAddress
        await super().connect(timeout=timeout, ssl=ssl)


class ExecutorClient(TelegramClient):  # type: ignore[misc]
    """The executor's client: it never moves to another data centre (module docstring)."""

    async def _switch_dc(self, new_dc: int) -> None:
        raise MigrationRefused(new_dc)


def executor_client(session: StringSession, api_id: int, api_hash: str) -> TelegramClient:
    """A client of the executor, of a class of its own (no configuration shared with any other client) and with the
    checked transport (module docstring)."""
    own = type("ExecutorClient", (ExecutorClient,), {"_config": None, "_cdn_config": None})
    return own(session, api_id, api_hash, connection=CheckedConnection, **CLIENT_OPTIONS)


def new_client(session: StringSession, api_id: int, api_hash: str) -> TelegramClient:
    """The agent tool's sign-in client on the owner's computer (`agent_platform.telegramlogin`): the same options, and
    the moves between data centres a sign-in needs (a number registered at another data centre)."""
    return TelegramClient(session, api_id, api_hash, **CLIENT_OPTIONS)


def error_code(error: errors.RPCError) -> str:
    """Telegram's name of an error (`CHAT_WRITE_FORBIDDEN`): the library's class of a known error carries it in its
    name (its `message` is the code class, `FORBIDDEN`), an unknown one in its `message`."""
    name = type(error).__name__
    if name in GENERIC_ERRORS:
        return str(error.message)
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name.removesuffix("Error")).upper()


def failure(error: Exception) -> CheckFailed:
    """The failure of a refusal of Telegram or of the client's `ValueError` (an entity it cannot find)."""
    if isinstance(error, errors.FloodWaitError):
        return CheckFailed("limit_exceeded", message=FLOOD.format(seconds=int(error.seconds)))
    if isinstance(error, errors.UnauthorizedError):
        return CheckFailed("rights_denied", message=SIGNED_OUT)
    if not isinstance(error, errors.RPCError):
        return CheckFailed("not_found", message=NO_CHAT)
    code = error_code(error)
    if isinstance(error, errors.ForbiddenError) or code in REFUSED_ERRORS:
        return CheckFailed("rights_denied", message=FORBIDDEN.format(code=code))
    found = next(((kind, text) for names, kind, text in RPC_FAILURES if code in names), None)
    kind, text = found or ("upstream_error", REFUSED)
    return CheckFailed(kind, message=text.format(code=code))


def before(error: Exception) -> Failed:
    """A failure before anything was asked of Telegram that could change something (module docstring)."""
    if isinstance(error, PrivateAddress):
        return Failed("rights_denied", telegramform.PRIVATE)
    if isinstance(error, MigrationRefused):
        return Failed("upstream_error", MIGRATED)
    if isinstance(error, TRANSPORT_ERRORS):
        return Failed("timeout", NOT_REACHED, retryable=True)
    if isinstance(error, SERVER_ERRORS):
        return Failed("upstream_error", SERVER_FAILED, retryable=True)
    found = failure(error)
    return Failed(found.code, str(found.message))


MAPPED: tuple[type[Exception], ...] = (
    PrivateAddress,
    MigrationRefused,
    errors.RPCError,
    ValueError,
    *TRANSPORT_ERRORS,
)
"""The errors `before` maps (`SERVER_ERRORS` are `RPCError`s)."""


@asynccontextmanager
async def connected(found: Account) -> AsyncIterator[TelegramClient]:
    """A connected client of the account that is signed in (module docstring); `Failed` (`before`) when it cannot
    connect or the session is not accepted - nothing was asked of Telegram then."""
    client = executor_client(StringSession(found.session), found.api_id, found.api_hash)
    try:
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                await client.connect()
                signed_in = await client.is_user_authorized()
        except MAPPED as broken:
            raise before(broken) from None
        if not signed_in:
            raise Failed("rights_denied", SIGNED_OUT)
        yield client
    finally:
        await _disconnect(client)


async def _disconnect(client: TelegramClient) -> None:
    with contextlib.suppress(*TRANSPORT_ERRORS):  # the connection is gone either way
        await asyncio.wait_for(client.disconnect(), TIMEOUT_SECONDS)


# --- chats ---


def _kind(entity: Any) -> str:
    if isinstance(entity, types.User):
        return "self" if entity.is_self else "user"
    if isinstance(entity, types.Channel) and entity.broadcast:
        return "channel"
    return "group"


def _title(entity: Any) -> str:
    if isinstance(entity, types.User):
        name = " ".join(part for part in (entity.first_name, entity.last_name) if part)
        return (name or "Deleted account")[:256]
    return str(getattr(entity, "title", "") or "")[:256]


def chat(entity: Any, *, unread: int | None = None, last: datetime | None = None) -> dict[str, Any]:
    """The `telegram_chat` object of an entity (`contracts/ops/objects.json`)."""
    username = getattr(entity, "username", None)
    return {
        "id": str(utils.get_peer_id(entity)),
        "kind": _kind(entity),
        "title": _title(entity),
        "username": username if isinstance(username, str) and username else None,
        "unread": unread,
        "last_date": None if last is None else format_time(last.astimezone(UTC)),
    }


async def resolve(client: TelegramClient, wanted: str) -> Any:
    """The entity of a chat reference (module docstring); the client's `ValueError` or Telegram's refusal for an
    unknown one."""
    if wanted == "me":
        return await client.get_me()
    if wanted.startswith("@"):
        return await client.get_entity(wanted[1:])
    try:
        return await client.get_entity(int(wanted))
    except ValueError:
        pass  # not seen yet: the dialogs teach the client the chats of the account
    await client.get_dialogs(limit=MAX_DIALOGS)
    return await client.get_entity(int(wanted))


# --- reading ---


def _cut(text: str) -> tuple[str, bool]:
    if utf16_length(text) <= MAX_TEXT:
        return text, False
    raw = text.encode("utf-16-le", "surrogatepass")[: MAX_TEXT * 2]
    return raw.decode("utf-16-le", "ignore"), True


def message(found: Any) -> tuple[dict[str, Any], bool]:
    """The `telegram_message` object of a message and whether its text was cut."""
    text, cut = _cut(str(found.message or ""))
    sender = found.sender_id
    return (
        {
            "id": int(found.id),
            "date": format_time(found.date.astimezone(UTC)),
            "out": bool(found.out),
            "from_id": None if sender is None else str(sender),
            "text": text,
            "media": found.media is not None,
            "reply_to": found.reply_to_msg_id,
        },
        cut,
    )


def _more(found: Any, answered: int) -> bool:
    total = getattr(found, "total", None)
    return isinstance(total, int) and total > answered


async def find_chats(client: TelegramClient, limit: int) -> dict[str, Any]:
    """The newest dialogs of the account (module docstring)."""
    dialogs = await client.get_dialogs(limit=limit)
    chats = [chat(dialog.entity, unread=int(dialog.unread_count), last=dialog.date) for dialog in dialogs]
    return {"chat": None, "chats": chats, "messages": [], "truncated": _more(dialogs, len(chats))}


async def find_messages(
    client: TelegramClient, entity: Any, *, limit: int, query: str | None, before_id: int | None
) -> dict[str, Any]:
    """The newest messages of one chat (module docstring)."""
    found = await client.get_messages(entity, limit=limit, search=query, offset_id=before_id or 0)
    shown: list[dict[str, Any]] = []
    cut = False
    for item in found:
        if not isinstance(item, types.Message):
            continue  # a service message or an empty one
        entry, shortened = message(item)
        shown.append(entry)
        cut = cut or shortened
    return {"chat": chat(entity), "chats": [], "messages": shown, "truncated": cut or _more(found, len(found))}


async def run_find(found: Account, params: Mapping[str, Any]) -> dict[str, Any]:
    """`telegram.find` with the account (module docstring); `Failed` otherwise."""
    limit = int(params.get("limit", telegramform.DEFAULT_LIMIT))
    async with connected(found) as client:
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                if "chat" not in params:
                    return await find_chats(client, limit)
                entity = await resolve(client, str(params["chat"]))
                query, before_id = params.get("query"), params.get("before_id")
                return await find_messages(client, entity, limit=limit, query=query, before_id=before_id)
        except TRANSPORT_ERRORS:
            raise Failed("timeout", SLOW, retryable=True) from None  # a read: nothing changed
        except SERVER_ERRORS:
            raise Failed("upstream_error", READ_SERVER_FAILED, retryable=True) from None
        except MAPPED as refused:
            raise before(refused) from None


# --- sending ---


async def send(client: TelegramClient, entity: Any, text: str, reply_to: int | None) -> dict[str, Any]:
    """Send one plain-text message (module docstring); the result object of `telegram.send`."""
    sent = await client.send_message(entity, text, reply_to=reply_to, link_preview=False, parse_mode=None)
    return {"chat": chat(entity), "message_id": int(sent.id), "date": format_time(sent.date.astimezone(UTC))}


async def run_send(found: Account, params: Mapping[str, Any]) -> dict[str, Any]:
    """`telegram.send` with the account (module docstring); `Failed` otherwise - after the request left, every end of
    the transport and every server error says that the message may have been sent, never retried."""
    async with connected(found) as client:
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                entity = await resolve(client, str(params["chat"]))
        except MAPPED as broken:
            raise before(broken) from None
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                return await send(client, entity, str(params["text"]), params.get("reply_to"))
        except TRANSPORT_ERRORS:
            raise Failed("timeout", UNSURE) from None
        except SERVER_ERRORS:
            raise Failed("upstream_error", UNSURE_SERVER) from None
        except (PrivateAddress, MigrationRefused, errors.RPCError) as refused:  # refused before it was carried out
            raise before(refused) from None
