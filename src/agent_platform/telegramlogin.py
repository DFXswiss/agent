"""The one-time sign-in of the owner's Telegram account for the agent vault (ADR-904 stage S2b; 11-agent-access.md
section 8.4).

`telegram.find` and `telegram.send` act as the owner's own Telegram account, which only the MTProto API serves. Its
credential is a vault item of kind `telegram_account` (`contracts/vault/telegram_account.json`): the app's `api_id` and
`api_hash` (the owner registers an app once at my.telegram.org) and a signed-in session. The session comes from a
sign-in that needs the owner: the code Telegram sends to the owner's other devices, and the two-step password where the
account has one. This module does that sign-in on the owner's computer, never in a session or on a platform device -
`agent-platform vault telegram` (`agent_platform.vault`) then seals the fields into the vault like `vault add`/`rotate`.

It is a program of its own, `python -m agent_platform.telegramlogin` (`main`), which `vault telegram` starts on the
owner's computer with its standard input and error (`vault.telegram_sign_in`); no entry point of the agent tool imports
it. So neither this module nor the client library is in the import closure of the tool, and the tool in a VM image
(key-model.md KM-37: its wheels are `cryptography`, `httpx` and their dependencies) neither has nor needs them - a
session refuses `vault telegram` anyway (`relay.refused_in_session`). `main` writes one JSON line to standard output:
`{"fields": {...}}` after a sign-in, `{"error": <code>, "reason": <reason>}` after a failure below (exit code 1).

`sign_in(stream, environ)` reads, one per line from stdin, the `api_id`, the `api_hash` and the phone number; it asks
Telegram for a code (`send_code_request`), reads the code from the next line and signs in; when Telegram asks for the
two-step password (`SessionPasswordNeededError`) it reads it from the next line. A prompt for each line goes to stderr;
nothing it reads is printed, logged or put into an error. The client is the sign-in client of the executor's code
(`agent_runner.vaultuse.telegram.new_client`, the same pinned library; one more attempt per request, so at the code
request it follows Telegram's `PHONE_MIGRATE_<dc>` to the account's home data centre and asks for the code there again;
a later move is not followed: at the code step it ends `telegram_refused` `code`, at the password step
`telegram_refused` `password`, and in both cases the owner starts the sign-in again), against Telegram's default data
centre (the library's) or the one `AGENT_PLATFORM_TELEGRAM_DC` names (`<dc>:<IPv4 address>:<port>`, for a test
server). The answer is the item's three fields; the session text is the client's own StringSession form - with the
home data centre the sign-in ended at -, which `vault` checks against the item's contract before it seals it.

Failures (`PlatformError`): a line of the wrong form - `invalid_argument` with `reason` `api_id`, `api_hash`, `phone`,
`code`, `password` or `dc`; Telegram's refusal - `telegram_refused` with `reason` `code` (a wrong or expired code),
`password` (a wrong password), `phone` (an unknown or banned number), `app` (api_id and api_hash refused), `flood`
(Telegram asks to wait, also its transport error -429) or `refused` (anything else, also the transport error -404 of
an auth key Telegram does not know); Telegram not reachable, the connection reset or closed, a time that ran out or
another transport or protocol failure (the executor's `telegram.TRANSPORT_ERRORS` and `PROTOCOL_ERRORS`) -
`telegram_unreachable`.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any, TextIO

from telethon import errors
from telethon.client.telegrambaseclient import DEFAULT_DC_ID, DEFAULT_IPV4_IP, DEFAULT_PORT
from telethon.sessions import StringSession

from agent_platform.errors import PlatformError
from agent_runner.vaultuse import telegram, telegramform

DC_ENV = "AGENT_PLATFORM_TELEGRAM_DC"
PHONE_RE = re.compile(r"\+[1-9][0-9]{6,15}")
CODE_RE = re.compile(r"[0-9]{4,8}")
DC_RE = re.compile(r"([1-9][0-9]{0,2}):([0-9.]{7,15}):([1-9][0-9]{0,4})")
MAX_LINE = 1024
MAX_PASSWORD = 256
PROMPTS = {
    "api_id": "api_id (my.telegram.org): ",
    "api_hash": "api_hash: ",
    "phone": "phone number (+<country><number>): ",
    "code": "the code Telegram sent: ",
    "password": "the two-step password: ",
}
REFUSALS: tuple[tuple[type[Exception], str], ...] = (
    (errors.PhoneCodeInvalidError, "code"),
    (errors.PhoneCodeExpiredError, "code"),
    (errors.PhoneCodeEmptyError, "code"),
    (errors.PasswordHashInvalidError, "password"),
    (errors.PhoneNumberInvalidError, "phone"),
    (errors.PhoneNumberBannedError, "phone"),
    (errors.PhoneNumberUnoccupiedError, "phone"),
    (errors.ApiIdInvalidError, "app"),
    (errors.ApiIdPublishedFloodError, "app"),
    (errors.FloodWaitError, "flood"),
)
"""Telegram's refusals of a sign-in and the `reason` of `telegram_refused` each gets (the rest: `refused`)."""


def _line(stream: TextIO, name: str, pattern: re.Pattern[str] | None, *, limit: int = MAX_LINE) -> str:
    """One line of stdin after its prompt on stderr, without its line end; `invalid_argument` (`reason` `name`) for
    one that does not match `pattern` (or is empty, or longer than `limit`)."""
    sys.stderr.write(PROMPTS[name])
    sys.stderr.flush()
    text = stream.readline(limit + 1).removesuffix("\n").removesuffix("\r")
    if not text or len(text) > limit or (pattern is not None and pattern.fullmatch(text) is None):
        raise PlatformError("invalid_argument", reason=name)
    return text


def data_centre(environ: Any) -> tuple[int, str, int]:
    """The data centre of `DC_ENV` (module docstring), the client library's default (Telegram's) without it;
    `invalid_argument` `dc` for another form."""
    text = environ.get(DC_ENV)
    if not text:
        return DEFAULT_DC_ID, DEFAULT_IPV4_IP, DEFAULT_PORT
    found = DC_RE.fullmatch(text)
    if found is None:
        raise PlatformError("invalid_argument", reason="dc")
    try:
        address = str(ipaddress.IPv4Address(found.group(2)))
    except ValueError:
        raise PlatformError("invalid_argument", reason="dc") from None
    return int(found.group(1)), address, int(found.group(3))


def _refused(error: Exception) -> PlatformError:
    reason = next((name for kind, name in REFUSALS if isinstance(error, kind)), "refused")
    return PlatformError("telegram_refused", reason=reason)


def _transport(error: Exception) -> PlatformError:
    """A transport error code or protocol failure of the client (`telegram.PROTOCOL_ERRORS`): -429 is Telegram asking
    to wait (`telegram_refused` `flood`), -404 an auth key Telegram does not know (`telegram_refused` `refused`: sign in
    again), anything else the connection that failed (`telegram_unreachable`)."""
    failed = telegram.protocol(error)
    if failed.code == "limit_exceeded":
        return PlatformError("telegram_refused", reason="flood")
    if failed.code == "rights_denied":
        return PlatformError("telegram_refused", reason="refused")
    return PlatformError("telegram_unreachable")


async def _signed_in(
    api_id: int,
    api_hash: str,
    phone: str,
    *,
    dc: tuple[int, str, int],
    ask: Callable[[str], str],
) -> str:
    """The session text of a sign-in (module docstring)."""
    session = StringSession()
    session.set_dc(*dc)
    client = telegram.new_client(session, api_id, api_hash)
    try:
        await client.connect()
        await client.send_code_request(phone)
        try:
            await client.sign_in(phone=phone, code=ask("code"))
        except errors.SessionPasswordNeededError:
            await client.sign_in(password=ask("password"))
        return str(client.session.save())
    finally:
        await client.disconnect()


def sign_in(stream: TextIO, environ: Mapping[str, str]) -> dict[str, str]:
    """The fields of a `telegram_account` item after the owner's sign-in (module docstring)."""
    api_id = _line(stream, "api_id", telegramform.API_ID_RE)
    api_hash = _line(stream, "api_hash", telegramform.API_HASH_RE)
    phone = _line(stream, "phone", PHONE_RE)
    dc = data_centre(environ)
    patterns = {"code": CODE_RE, "password": None}
    limits = {"code": MAX_LINE, "password": MAX_PASSWORD}

    def ask(name: str) -> str:
        return _line(stream, name, patterns[name], limit=limits[name])

    try:
        session = asyncio.run(_signed_in(int(api_id), api_hash, phone, dc=dc, ask=ask))
    except errors.RPCError as refused:
        raise _refused(refused) from None
    except telegram.TRANSPORT_ERRORS:  # a reset, a clean close (`EOFError`) or a time that ran out
        raise PlatformError("telegram_unreachable") from None
    except telegram.PROTOCOL_ERRORS as broken:
        raise _transport(broken) from None
    return {"api_id": api_id, "api_hash": api_hash, "session": session}  # the item's form check follows (`vault`)


def main() -> int:
    """The program (module docstring): the sign-in on this process's standard input, its one answer line on standard
    output."""
    try:
        fields = sign_in(sys.stdin, os.environ)
    except PlatformError as failed:
        reason = failed.fields.get("reason")
        sys.stdout.write(json.dumps({"error": failed.code, **({"reason": reason} if reason else {})}) + "\n")
        return 1
    sys.stdout.write(json.dumps({"fields": fields}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
