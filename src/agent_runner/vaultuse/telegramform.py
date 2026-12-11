"""The forms of the owner's Telegram account and of its operations, without the MTProto client (ADR-904 stage S2b):
what the formal checks of every runner (`agent_runner.operations.checks`) and the agent tool's vault commands need, so
neither imports the client library.

- `API_ID_RE`, `API_HASH_RE`, `SESSION_RE`: the fields of a `telegram_account` item (`contracts/vault/
  telegram_account.json`); `session_address` decodes a session text (StringSession version `1`: data centre, IPv4 or
  IPv6 address, port and a 256-byte authorization key that is not all zero) and answers its server address, None for
  any other text.
- `CHAT_RE`: a chat reference of `telegram.find` and `telegram.send` (`me`, `@username`, a chat's ID).
- `account`: the checked account of an opened item (`PUBLIC`: its address must be a public internet address); `held`:
  the hub's hold of a send (`held_until`, `retry_after_seconds`, rule E-76; `decision_missing` otherwise).
- `find_check`, `send_check`: the rules between the fields that the schemas cannot express (step 1 of the formal
  checks, `params_invalid` with pointers): `query` and `before_id` only with `chat`, no control character in `query`;
  a text of at most `MAX_TEXT` UTF-16 code units (Telegram's own count, `utf16_length`) without a lone surrogate.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import re
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import web
from agent_runner.vaultuse.item import Opened

KIND = "telegram_account"
MAX_TEXT = 4096
"""Telegram's longest message text (UTF-16 code units); a longer text of a message read is cut."""
MAX_LIMIT = 50
DEFAULT_LIMIT = 20
MAX_QUERY = 200
API_ID_RE = re.compile(r"[1-9][0-9]{0,9}")
API_HASH_RE = re.compile(r"[0-9a-f]{32}")
SESSION_RE = re.compile(r"1[A-Za-z0-9_-]{340,380}={0,2}")
CHAT_RE = re.compile(r"me|@[A-Za-z][A-Za-z0-9_]{3,31}|-?[1-9][0-9]{0,19}")
SESSION_BYTES = {263: 4, 275: 16}
"""The decoded length of a session and the length of its address (IPv4, IPv6): 1 + address + 2 + 256 bytes."""
MAX_ASK_AGAIN = 60
"""The longest wait before asking the hub again the contract allows (`retry_after_seconds`)."""
PUBLIC: Callable[[str], bool] = web.public
"""Whether the device may connect to an address: the web request's rule (a public internet address only). Checked for
the session's address when the item is opened (`account`) and again before every connection of the client, to any
data centre (`agent_runner.vaultuse.telegram`); a test names its double's address."""
UNUSABLE = (
    "The Telegram account of the vault item cannot be used: its api_id, api_hash or session does not have the form of a"
    " signed-in account; nothing was read or sent. The owner signs in again with agent-platform vault telegram --id."
)
PRIVATE = (
    "The Telegram session of the vault item names an address that is not on the public internet; the platform connects"
    " only to public addresses. Nothing was read or sent. The owner signs in again with agent-platform vault telegram"
    " --id."
)
NO_DECISION = (
    "decision_missing: the hub's answer named no decision on the Telegram account, or held the message without saying"
    " when to ask again (rule E-76); nothing was sent."
)


def utf16_length(text: str) -> int:
    """The length of `text` in UTF-16 code units, as Telegram counts it."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def session_address(text: str) -> str | None:
    """The server address of a session text (module docstring), None for a text of another form."""
    if SESSION_RE.fullmatch(text) is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(text[1:])
    except (binascii.Error, ValueError):
        return None
    size = SESSION_BYTES.get(len(raw))
    if size is None:
        return None
    _dc, packed, port, key = struct.unpack(f">B{size}sH256s", raw)
    if port == 0 or not any(key):
        return None
    return ipaddress.ip_address(packed).compressed


@dataclass(frozen=True)
class Account:
    """The opened account of an item: its ID and scope, the app's ID and hash and the session (never printed)."""

    item_id: str
    scope: str
    api_id: int
    api_hash: str = field(repr=False)
    session: str = field(repr=False)
    address: str = field(repr=False)


def account(found: Opened) -> Account:
    """The account of an opened item of kind `telegram_account` (module docstring): every field of its form and the
    session's address a public internet address (`PUBLIC`), else nothing connects."""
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
    `upstream_error` (`decision_missing`) for an answer without `held_until`, with a malformed one, or one that holds
    without a `retry_after_seconds` of 1 to `MAX_ASK_AGAIN` (rule E-76: the schedule is the hub's)."""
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


def find_check(params: Mapping[str, Any]) -> None:
    """The rules between the fields of `telegram.find` (module docstring)."""
    bad = [f"/params/{name}" for name in ("query", "before_id") if name in params and "chat" not in params]
    query = params.get("query")
    if isinstance(query, str) and any(ord(char) < 32 or ord(char) == 127 for char in query):
        bad.append("/params/query")
    if bad:
        message = "telegram.find: query and before_id need a chat; no control character."
        raise CheckFailed("params_invalid", pointers=bad, message=message)


def send_check(params: Mapping[str, Any]) -> None:
    """The rule of `telegram.send`'s text (module docstring)."""
    text = str(params.get("text", ""))
    if any(0xD800 <= ord(char) <= 0xDFFF for char in text) or utf16_length(text) > MAX_TEXT:
        raise CheckFailed(
            "params_invalid",
            pointers=["/params/text"],
            message=f"telegram.send: the text is at most {MAX_TEXT} UTF-16 code units, without a lone surrogate.",
        )
