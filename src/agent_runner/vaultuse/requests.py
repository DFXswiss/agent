"""Device request `telegram.signin` (`<area>/requests.py:HANDLERS`; ADR-4749 section 4, ADR-904 stage S2b;
`contracts/requests/telegram.signin.*`): the sign-in of the owner's Telegram account for the agent vault in phases, each
one call of the agent tool (`agent-platform vault telegram`), so the caller needs no terminal that stays open.

**Who.** The hub admits a request of this kind and every follow-up to one only from the person's own identity or the
person's agent with active full access (`agent_hub.agents.fullaccess.require_active_full`). The device adds what it can
prove itself: an agent whose verified log entry names a session's access is answered `failed` `forbidden`
(`Flow.session_agent`), and a follow-up is served only from the sender of its root - one of another sender is left
unanswered (journal line `follow_ignored`), so nobody but the sender hands in the code or the password.

**Phase one** (the root, body `{api_id, api_hash, phone, item}`): the app's `api_id` and `api_hash` and the account's
phone number (`telegramform`); `item` is the tool's own note of the vault item the sign-in belongs to, which the device
only hands back. The device asks the hub once more whether it still serves the request (`Flow.confirm`), connects the
sign-in client (`telegram.new_client`, the tool's own: it follows Telegram's move to the account's home data centre at
the code request), asks Telegram for the code and answers `{step: "code"}`. The connected client stays in memory for the
request's lifetime: the code belongs to the connection that asked for it.

**Phase two** (a follow-up, body `{code}`): the code Telegram sent to the owner's other devices. The device signs in
and answers the follow-up, final, with `{step: "done", fields: {api_id, api_hash, session}, item}` - the tool seals the
item -, or, for an account with a two-step password, `{step: "password"}`. **Phase three** (a follow-up, body
`{password}`) then signs in with it and answers `done` the same way. A code or password Telegram refuses ends the
sign-in, as it does in one process.

**Failures** (`{step: "failed", code, reason}`, final): `forbidden` (above); `flow_unavailable` with `library_missing`
(this device has no Telegram client library: another device serves the sign-in, or the owner's computer);
`upstream_error` with `request` (a body out of form or out of turn) or Telegram's refusal by `telegramsignin` (`phone`,
`app`, `flood`, `refused`); `code_invalid` with `code` or `password`; `upstream_unreachable`; `timeout` when nothing
arrived in time.

That Telegram sends the code to the owner's devices and asks the owner's password is Telegram's condition and stays
(ADR-4749 section 6): the device reads no message of the account and guesses nothing. No phone number, code, password,
session or app secret is written to a log line, an exception or an audit row: the journal lines below carry the
request's ID and a fixed word.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.vaultuse import telegramform

KIND = "telegram.signin"
MARGIN_S = 45.0
"""Seconds of the request's lifetime kept for the sign-in and its answer."""
MAX_NOTE = 8192
"""The longest `item` note handed back, as JSON text."""
DATA_CENTRE: tuple[int, str, int] | None = None
"""The data centre the sign-in starts at (`(dc, IPv4 address, port)`); None: the client library's default, Telegram's.
A test names its double."""
REFUSED_CODES: Mapping[str, str] = {"code": "code_invalid", "password": "code_invalid"}
"""The failure code of a refusal's reason (the rest: `upstream_error`)."""


class Unavailable(Exception):
    """This device has no Telegram client library."""


def _line(flow: Any, text: str) -> None:
    flow.context.log.write(f"runner.telegram_signin {text} request_id={flow.id}\n")
    flow.context.log.flush()


def library() -> tuple[Any, Any, Any, Any]:
    """The client (`telegram`), the refusal mapping (`telegramsignin`), the library's errors and its session class -
    imported only when a sign-in runs, so a device without the library loads every other handler; `Unavailable` there."""
    try:
        from telethon import errors  # noqa: PLC0415 - module docstring
        from telethon.sessions import StringSession  # noqa: PLC0415

        from agent_runner.vaultuse import telegram, telegramsignin  # noqa: PLC0415
    except ImportError:
        raise Unavailable from None
    return telegram, telegramsignin, errors, StringSession


def valid_root(body: Mapping[str, Any]) -> bool:
    """Whether `body` is a root's body (module docstring)."""
    item = body.get("item")
    return (
        set(body) == {"api_id", "api_hash", "phone", "item"}
        and isinstance(body["api_id"], str)
        and telegramform.API_ID_RE.fullmatch(body["api_id"]) is not None
        and isinstance(body["api_hash"], str)
        and telegramform.API_HASH_RE.fullmatch(body["api_hash"]) is not None
        and isinstance(body["phone"], str)
        and telegramform.PHONE_RE.fullmatch(body["phone"]) is not None
        and isinstance(item, dict)
        and len(json.dumps(item)) <= MAX_NOTE
    )


def answer_of(body: Mapping[str, Any]) -> tuple[str, str] | None:
    """`(name, value)` of a follow-up's body - `code` or `password` in its form -, None for any other body."""
    if set(body) == {"code"}:
        code = body["code"]
        valid = isinstance(code, str) and telegramform.CODE_RE.fullmatch(code) is not None
        return ("code", code) if valid else None
    if set(body) == {"password"}:
        password = body["password"]
        valid = isinstance(password, str) and 1 <= len(password) <= telegramform.MAX_PASSWORD
        return ("password", password) if valid else None
    return None


async def _fail(flow: Any, code: str, reason: str, *, to: Any = None) -> None:
    """The final `failed` of the sign-in with its fixed reason (never a value of the sign-in)."""
    _line(flow, f"failed code={code} reason={reason}")
    await flow.respond({"step": "failed", "code": code, "reason": reason}, final=True, to=to)


async def _follow(flow: Any) -> Any:
    """The next follow-up of the root's sender within the request's lifetime, None when it ran out."""
    while True:
        follow = await flow.wait_follow_up(flow.remaining() - MARGIN_S)
        if follow is None or follow.request.user == flow.requester:
            return follow
        _line(flow, f"follow_ignored follow_id={follow.request.id}")  # only the root's sender answers Telegram


@dataclass
class Turn:
    """Whose turn the sign-in is at: the newest follow-up of the root's sender, which every later answer goes to (None:
    the root)."""

    follow: Any = None


async def _answered(flow: Any, client: Any, errors: Any, timeout: float, turn: Turn) -> str | None:
    """Phases two and three on the connected client: the session text after a sign-in, None after a final `failed` was
    answered. An exception of the client is the caller's (`telegramsignin.outcome`), answered to `turn.follow`."""
    phone = flow.body["phone"]
    asked = "code"
    while True:
        follow = await _follow(flow)
        if follow is None:
            await _fail(flow, "timeout", "timeout", to=turn.follow)
            return None
        turn.follow = follow
        found = answer_of(follow.request.body)
        if found is None or found[0] != asked:
            await _fail(flow, "upstream_error", "request", to=follow)
            return None
        await flow.confirm(to=follow)  # nothing is signed in for an agent revoked meanwhile (ADR-4880)
        if asked == "password":
            async with asyncio.timeout(timeout):
                await client.sign_in(password=found[1])
            return str(client.session.save())
        try:
            async with asyncio.timeout(timeout):
                await client.sign_in(phone=phone, code=found[1])
        except errors.SessionPasswordNeededError:
            asked = "password"
            await flow.respond({"step": "password"}, to=follow)
            _line(flow, "password")
            continue
        return str(client.session.save())


async def telegram_signin(flow: Any) -> None:
    """The handler of `telegram.signin` (module docstring)."""
    if flow.session_agent:
        _line(flow, "refused reason=session_agent")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    body = flow.body
    if not valid_root(body):
        await _fail(flow, "upstream_error", "request")
        return
    try:
        telegram, telegramsignin, errors, session_class = library()
    except Unavailable:
        await _fail(flow, "flow_unavailable", "library_missing")
        return
    await flow.confirm()  # Telegram sends the owner no code for an agent revoked meanwhile (ADR-4880)
    session = session_class()
    if DATA_CENTRE is not None:
        session.set_dc(*DATA_CENTRE)
    client = telegram.new_client(session, int(body["api_id"]), body["api_hash"])
    turn = Turn()
    try:
        try:
            async with asyncio.timeout(telegram.TIMEOUT_SECONDS):
                await client.connect()
                await client.send_code_request(body["phone"])
            await flow.respond({"step": "code"})
            _line(flow, "code")
            text = await _answered(flow, client, errors, telegram.TIMEOUT_SECONDS, turn)
        except (errors.RPCError, *telegram.TRANSPORT_ERRORS, *telegram.PROTOCOL_ERRORS) as broken:
            found = telegramsignin.outcome(broken)
            if found is not None and found[0] == telegramsignin.REFUSED:
                reason = str(found[1])
                await _fail(flow, REFUSED_CODES.get(reason, "upstream_error"), reason, to=turn.follow)
            else:
                await _fail(flow, "upstream_unreachable", "unreachable", to=turn.follow)
            return
        if text is None:
            return
        fields = {"api_id": body["api_id"], "api_hash": body["api_hash"], "session": text}
        _line(flow, "done")
        await flow.respond({"step": "done", "fields": fields, "item": body["item"]}, final=True, to=turn.follow)
    finally:
        await telegram._disconnect(client)


HANDLERS: dict[str, Callable[..., Any]] = {KIND: telegram_signin}
