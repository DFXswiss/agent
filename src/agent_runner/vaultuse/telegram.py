"""The owner's Telegram account (`telegram.find`, `telegram.send`; ADR-904 stage S2b, rows 2d and 2e; 05-runner.md
section 12.3c): the account of an opened vault item, the hub's hold, the MTProto client and what it reads and sends.

**The account** (`account`, from an opened item of kind `telegram_account`, `contracts/vault/telegram_account.json`):
`api_id` (decimal), `api_hash` (32 hex digits) and `session` - the signed-in session in the StringSession form of the
pinned client (version `1`, data centre, IPv4 or IPv6 address, port, 256-byte authorization key). The session is
decoded here before anything connects; a field of another form, or an address that is not a public internet address
(`web.public`, as a web request: the executing device never reaches its own network with a session the vault names),
is `rights_denied`/`not_found` with the owner's remedy and nothing is connected. The fields live only in the returned
`Account` (left out of its `repr`), are never logged and never leave the device.

**The hub's hold** (`held`): the use answer of the tool `telegram` names `held_until` and `retry_after_seconds` (rule
E-76: the hub sets the schedule). Both null: act now. A time with `retry_after_seconds` 1 to `MAX_ASK_AGAIN`: the hub
holds this `telegram.send` for the owner's confirmation - the device sends nothing and asks again after that many
seconds. Any other answer is `upstream_error` with `decision_missing`; the device never falls back on a schedule of its
own (ADR-820 section 4).

**The client** (`connected`): Telethon (pinned in `pyproject.toml`) with the item's session, without updates, without
reconnecting and without its own retries or flood sleeps (`CLIENT_OPTIONS`) - a request is sent once, and what to do
after a failure is the session's decision. Everything ends within `TIMEOUT_SECONDS`.

**Chats** (`resolve`): `me` (the owner's saved messages), `@username` (Telegram resolves it) or a chat's ID as
`find_chats` answers it (a user positive, a basic group negative, a channel or supergroup `-100...`): an ID the client
does not know yet is looked up among the account's newest `MAX_DIALOGS` dialogs, else `not_found`.

**Reading** (`find_chats`, `find_messages`): the newest dialogs, or the newest messages of one chat (older than
`before_id`, containing `query` - Telegram's own search), at most `limit` (1 to 50); a text longer than `MAX_TEXT`
characters is cut and `truncated` says so, as it does when more chats or messages exist than were answered. Service
messages (a member joined, a title changed) and empty messages are left out.

**Sending** (`send`): one plain-text message, sent as it is (no formatting, no link preview), optionally as a reply.
Its length counts UTF-16 code units, as Telegram does (`utf16_length`, at most `MAX_TEXT`; the formal check refuses a
longer one). A failure before the request left the device - no connection, the sign-in refused, the chat not found -
is `NotSent`: nothing was sent. Once the request left, a connection that breaks or a time that runs out may have sent
it, and that is said and never retried (`Unsure`).

**Failures** (`failure`): Telegram's refusals by their class and name - a signed-out or revoked session
(`rights_denied`, sign in again), a chat that may not be written or read (`rights_denied`), an unknown chat, user or
message (`not_found`), a flood wait (`limit_exceeded`, with Telegram's seconds), a text Telegram refuses
(`params_invalid`), anything else `upstream_error` naming Telegram's error code (never content).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import ipaddress
import re
import struct
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from telethon import TelegramClient, errors, types, utils
from telethon.sessions import StringSession

from agent_runner.crypto.encoding import format_time
from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import web
from agent_runner.vaultuse.item import Opened

KIND = "telegram_account"
TIMEOUT_SECONDS = 30
"""Transport bound of one operation's connection and requests (as the mail operations' 30 s per command)."""
MAX_TEXT = 4096
"""Telegram's longest message text (UTF-16 code units); a longer text of a message read is cut."""
MAX_LIMIT = 50
DEFAULT_LIMIT = 20
MAX_DIALOGS = 100
"""The dialogs read to find a chat by an ID the client has not seen yet (Telegram answers at most 100 per request)."""
MAX_ASK_AGAIN = 60
"""The longest wait before asking the hub again the contract allows (`retry_after_seconds`)."""
API_ID_RE = re.compile(r"[1-9][0-9]{0,9}")
API_HASH_RE = re.compile(r"[0-9a-f]{32}")
SESSION_RE = re.compile(r"1[A-Za-z0-9_-]{340,380}={0,2}")
CHAT_RE = re.compile(r"me|@[A-Za-z][A-Za-z0-9_]{3,31}|-?[1-9][0-9]{0,19}")
CLIENT_OPTIONS: Mapping[str, Any] = {
    "receive_updates": False,
    "auto_reconnect": False,
    "connection_retries": 0,
    "request_retries": 1,
    "flood_sleep_threshold": 0,
    "timeout": TIMEOUT_SECONDS,
}
"""The options of every client: no updates, no reconnect, one attempt, no sleep on a flood wait (module docstring)."""
PUBLIC: Callable[[str], bool] = web.public
"""Whether an address of a session may be connected to (the web request's rule; a test names its double's address)."""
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

UNUSABLE = (
    "The Telegram account of the vault item cannot be used: its api_id, api_hash or session does not have the form of a"
    " signed-in account; nothing was read or sent. The owner signs in again with agent-platform vault telegram --id."
)
PRIVATE = (
    "The Telegram session of the vault item names an address that is not on the public internet; the platform connects"
    " only to public addresses. Nothing was read or sent. The owner signs in again with agent-platform vault telegram"
    " --id."
)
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
UNSURE = (
    "The connection to Telegram broke or ran out of time after the message left; it may have been sent. Read the chat"
    " (telegram.find) before you send it again."
)
SLOW = "Telegram did not answer in time; nothing was changed. Try again later."
RPC_FAILURES = ((NOT_FOUND_ERRORS, "not_found", NO_CHAT), (TEXT_ERRORS, "params_invalid", TEXT))
"""Telegram's refusals by name that are no `upstream_error` (`failure`)."""
NO_DECISION = (
    "decision_missing: the hub's answer named no decision on the Telegram account, or held the message without saying"
    " when to ask again (rule E-76); nothing was sent."
)


@dataclass(frozen=True)
class Account:
    """The opened account of an item: its ID and scope, the app's ID and hash and the session (never printed)."""

    item_id: str
    scope: str
    api_id: int
    api_hash: str = field(repr=False)
    session: str = field(repr=False)
    address: str = field(repr=False)


class NotSent(Exception):
    """Nothing left the device (module docstring): the failure says so and the operation may run again."""

    def __init__(self, failed: CheckFailed) -> None:
        super().__init__(failed.code)
        self.failed = failed


def find_check(params: Mapping[str, Any]) -> None:
    """The rule between the fields of `telegram.find` (`agent_runner.operations.checks`, step 1): `query` and
    `before_id` only with `chat` (`params_invalid` with pointers)."""
    bad = [f"/params/{name}" for name in ("query", "before_id") if name in params and "chat" not in params]
    query = params.get("query")
    if isinstance(query, str) and any(ord(char) < 32 or ord(char) == 127 for char in query):
        bad.append("/params/query")
    if bad:
        message = "telegram.find: query and before_id need a chat; no control character."
        raise CheckFailed("params_invalid", pointers=bad, message=message)


def send_check(params: Mapping[str, Any]) -> None:
    """The rule of `telegram.send`'s text (`agent_runner.operations.checks`, step 1): at most `MAX_TEXT` UTF-16 code
    units, no lone surrogate - a text Telegram could not take or UTF-8 could not carry (`params_invalid`)."""
    text = str(params.get("text", ""))
    if any(0xD800 <= ord(char) <= 0xDFFF for char in text) or utf16_length(text) > MAX_TEXT:
        raise CheckFailed(
            "params_invalid",
            pointers=["/params/text"],
            message=f"telegram.send: the text is at most {MAX_TEXT} UTF-16 code units, without a lone surrogate.",
        )


def utf16_length(text: str) -> int:
    """The length of `text` in UTF-16 code units, as Telegram counts it."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def session_address(text: str) -> str | None:
    """The server address of a StringSession text (module docstring), None for a text of another form."""
    if SESSION_RE.fullmatch(text) is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(text[1:])
    except (binascii.Error, ValueError):
        return None
    if len(raw) not in (263, 275):
        return None
    _dc, packed, port, key = struct.unpack(f">B{len(raw) - 259}sH256s", raw)
    if port == 0 or not any(key):
        return None
    return ipaddress.ip_address(packed).compressed


def account(found: Opened) -> Account:
    """The account of an opened item of kind `telegram_account` (module docstring)."""
    fields = found.fields
    api_id, api_hash, text = fields.get("api_id", ""), fields.get("api_hash", ""), fields.get("session", "")
    address = session_address(text)
    if API_ID_RE.fullmatch(api_id) is None or API_HASH_RE.fullmatch(api_hash) is None or address is None:
        raise CheckFailed("not_found", message=UNUSABLE)
    if not PUBLIC(address):
        raise CheckFailed("rights_denied", message=PRIVATE)
    return Account(found.item_id, found.scope, int(api_id), api_hash, text, address)


def held(answer: Mapping[str, Any]) -> int | None:
    """The seconds after which the hub wants to be asked again about a held send, None when the device may act now;
    `upstream_error` (`decision_missing`) otherwise (module docstring)."""
    if "held_until" not in answer:
        raise CheckFailed("upstream_error", message=NO_DECISION)
    until, again = answer["held_until"], answer.get("retry_after_seconds")
    if until is None:
        return None
    try:
        datetime.strptime(str(until), "%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        raise CheckFailed("upstream_error", message=NO_DECISION) from None
    if type(again) is not int or not 1 <= again <= MAX_ASK_AGAIN:
        raise CheckFailed("upstream_error", message=NO_DECISION)
    return again


def failure(error: Exception) -> CheckFailed:
    """The failure of an error of Telegram or of the client (module docstring); connection errors are the caller's."""
    if isinstance(error, errors.FloodWaitError):
        return CheckFailed("limit_exceeded", message=FLOOD.format(seconds=int(error.seconds)))
    if isinstance(error, errors.UnauthorizedError):
        return CheckFailed("rights_denied", message=SIGNED_OUT)
    if not isinstance(error, errors.RPCError):
        return CheckFailed("not_found", message=NO_CHAT)  # the client's ValueError: an entity it cannot find
    code = str(error.message)
    if isinstance(error, errors.ForbiddenError) or code in REFUSED_ERRORS:
        return CheckFailed("rights_denied", message=FORBIDDEN.format(code=code))
    found = next(((kind, text) for names, kind, text in RPC_FAILURES if code in names), None)
    kind, text = found or ("upstream_error", REFUSED)
    return CheckFailed(kind, message=text.format(code=code))


def new_client(session: StringSession, api_id: int, api_hash: str) -> TelegramClient:
    """A client with `CLIENT_OPTIONS` (also the agent tool's sign-in, `agent_platform.telegramlogin`)."""
    return TelegramClient(session, api_id, api_hash, **CLIENT_OPTIONS)


@asynccontextmanager
async def connected(found: Account) -> AsyncIterator[TelegramClient]:
    """A connected client of the account that is signed in (module docstring); `NotSent` when it cannot connect or the
    session is not accepted - nothing was asked of Telegram then."""
    client = new_client(StringSession(found.session), found.api_id, found.api_hash)
    try:
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                await client.connect()
                signed_in = await client.is_user_authorized()
        except (OSError, TimeoutError):
            raise NotSent(CheckFailed("timeout", message=NOT_REACHED)) from None
        except errors.RPCError as refused:
            raise NotSent(failure(refused)) from None
        if not signed_in:
            raise NotSent(CheckFailed("rights_denied", message=SIGNED_OUT))
        yield client
    finally:
        await _disconnect(client)


async def _disconnect(client: TelegramClient) -> None:
    with contextlib.suppress(OSError, TimeoutError):  # the connection is gone either way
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
    """The entity of a chat reference (module docstring); `CheckFailed` `not_found` for an unknown one."""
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


# --- sending ---


async def send(client: TelegramClient, entity: Any, text: str, reply_to: int | None) -> dict[str, Any]:
    """Send one plain-text message (module docstring); the result object of `telegram.send`."""
    sent = await client.send_message(entity, text, reply_to=reply_to, link_preview=False, parse_mode=None)
    return {"chat": chat(entity), "message_id": int(sent.id), "date": format_time(sent.date.astimezone(UTC))}
