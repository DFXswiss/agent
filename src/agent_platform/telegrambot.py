"""`telegram status|connect|link|unlink|disconnect|test`: the user's own Telegram bot of the hosted orchestrator
(ADR-706; twin of `web/src/core/credentials/telegram.ts`, settings section "Telegram").

The bot is the credential record `telegram_bot` (`contracts/credentials/telegram_bot.json`), sealed under the user's
`CK` like every record (`credentials.put_record`/`read_record`, the body check `credentials.valid_telegram_bot`); the
hub never sees the token. A command of the user's agent; since ADR-1528 the hosted orchestrator runs them for its
user as well (none is in `relay.SESSION_REFUSED`).

- `telegram status`: the stored bot as far as it may be shown - bot ID, username, the linked accounts (Telegram user
  ID and link time), the time of the notice's confirmation and the record's version, never the token or a chat ID
  (`verified` false with the reason `unverifiable` when the record does not open, `params_invalid` when it opens to a
  body of another form; `link` and `unlink` then answer `no_telegram_bot`) - and the hub's state of the bot (`GET
  /v1/me/telegram`: `state`, `state_at`, `refused`, `blocked`; null without a bot), shown as it is.
- `telegram connect --confirm-notice [--username NAME]`: the user or the user's own agent, on a command line or through
  the connector's `run` (owner rule of 2026-12-10: what the user can do on the platform, the user's own agent can do;
  the token may reach the agent from its user in any way). The token from stdin only (trimmed; never an argument,
  never printed, never on stderr or in a log line), checked for the form `<bot ID>:<30-64 characters>`;
  `--confirm-notice` states that the user read `NOTICE` and agreed (without it nothing is stored: an agent passes it
  only after its user agreed); a new body, `PUT /v1/me/credentials/telegram_bot`
  with the plaintext `bot_id` (a stored record is replaced): a new token of the same bot keeps the linked accounts of
  the stored record, another bot - or a record that does not open - starts without accounts (`kept_accounts`, the web
  client's rule); a record that changed meanwhile is read again. Another user's bot is `bot_in_use` (the hub's
  `409 id_conflict` with reason `bot_in_use`).
- `telegram link`: needs the stored bot and the user's hosted orchestrator running, connecting or paused
  with a device (`GET /v1/me/orchestrator`; otherwise `no_device` with reason `no_orchestrator`); draws the
  8-character Crockford-32 code (40 random bits), sends the device request `telegram.link {code_hash}` with `code_hash =
  b64u(SHA-256("telegram-link\\0" || code))` to that device (`devicereq.submit`: sealed to the device's keys from the
  verified logs) and answers the code, the line `/start <code>` to send to the bot, the deep link
  `https://t.me/<username>?start=<code>` - only while the hub's state of the bot (`hub_state`, read before the request
  is sent) is `ok`; null without a username or in every other state - and the request's expiry; the code, the line to
  send and the deep link are named in
  `secret_fields` and never written to stderr. It answers at once: a wait before the answer would hold back the code
  the user must send, so `--wait` without `--request` is `invalid_argument` (`wait_needs_request`).
  `--request ID [--wait N]` follows a link request: `state`
  `linked` (the device wrote the record's next version with the account), `waiting` or `expired`; another failure of
  the device is `device_request_failed`. Wrong codes never end the request: the device bars a Telegram account after
  five of them, so no stranger who writes to the bot ends the user's link.
- `telegram unlink TELEGRAM_USER_ID`: the stored record opened, the account left out and sealed again as the next
  version (`not_found` with reason `account_not_linked` when it is not linked); a record that changed meanwhile is read
  again, so a concurrent link is never lost. The write names the stored bot again, so a bot another account's claim
  holds meanwhile is `bot_in_use`, as for `connect`.
- `telegram disconnect`: `DELETE /v1/me/credentials/telegram_bot` (a missing record counts as done).
- `telegram test`: `POST /v1/me/telegram/test` (ADR-1495 section 4): the hub orders one test message
  `Testnachricht: Monitor-Meldungen kommen an.`, which the user's hosted orchestrator passes on to the linked chats as
  the monitors' dead-man alert goes (the hub places its session again when it has ended); answers `{message_id,
  ordered}` (`ordered` false while a test message is still open); `no_device` with reason `no_orchestrator` without a
  hosted orchestrator.
- `telegram inbox` and `telegram send`: the messages of the linked account for the person's agent with full access
  (ADR-5556, `agent_platform.telegrammsg`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import quote

from agent_platform import devicereq, refusals, telegrammsg
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.credentials import (
    MAX_TELEGRAM_ACCOUNTS,
    TELEGRAM_TOKEN_RE,
    TELEGRAM_USERNAME_RE,
    ReadFirst,
    put_record,
    read_record,
    valid_telegram_bot,
)
from agent_platform.errors import PlatformError
from agent_platform.subscriptions import is_count
from agent_runner.crypto.agent import crockford32
from agent_runner.crypto.encoding import format_time, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.telegram.forms import BOT_KIND, LINK_KIND, MAX_BOT_ID, STATES, code_hash

KIND = BOT_KIND
PATH = f"/v1/me/credentials/{KIND}"
LINK_CODE_BYTES = 5
"""40 random bits: 8 Crockford-32 characters."""
LINK_PHASES = ("running", "connecting", "paused")
"""The phases of the hosted orchestrator whose main session takes a link (`status.phase` of
`GET /v1/me/orchestrator`)."""
LINK_ENDS = frozenset({"done", "failed"})
LINK_FAILURES = {"timeout": "expired"}
NOTICE = (
    "Telegram bot chats are not end-to-end encrypted. Everything written to the bot and every answer of the "
    "orchestrator passes through Telegram's servers in a form Telegram can read. The end-to-end protection of this "
    "platform ends at Telegram."
)
WRITE_ATTEMPTS = 2
COUNTER_MAX = 2147483647
"""The bound of `$defs/telegram_counter` (`contracts/common.json`, the hub's integer columns): the same value as the
hub's and the runner's `COUNTER_MAX`, compared with both by `tests/platform/hub/telegram/test_status.py`."""


# --- the form ---


def parse_token(text: str) -> tuple[str, int]:
    """The trimmed token and the bot ID before its colon (the number, leading zeros too); `invalid_argument`
    (`invalid_token`) for another form or the ID 0, which no bot has (the contract's `bot_id` is at least 1). The token
    is never part of an error."""
    token = text.strip()
    match = TELEGRAM_TOKEN_RE.fullmatch(token)
    # at most 15 digits: the pattern alone keeps the bot ID below `MAX_BOT_ID`, but not above 0
    if match is None or int(match.group(1)) < 1:
        raise PlatformError("invalid_argument", reason="invalid_token")
    return token, int(match.group(1))


def parse_username(text: str | None) -> str | None:
    """The username without a leading `@` (None: none); `invalid_argument` (`invalid_username`) for another form."""
    name = "" if text is None else text.strip().removeprefix("@")
    if not name:
        return None
    if TELEGRAM_USERNAME_RE.fullmatch(name) is None:
        raise PlatformError("invalid_argument", reason="invalid_username")
    return name


def new_link_code() -> str:
    return crockford32(os.urandom(LINK_CODE_BYTES))


def deep_link(username: str | None, code: str) -> str | None:
    return None if username is None else f"https://t.me/{quote(username, safe='')}?start={quote(code, safe='')}"


# --- reading ---


def _read(account: Account) -> tuple[Mapping[str, Any] | None, dict[str, Any] | None, str]:
    """The stored record, its body only when it opens and has the contract's form (`valid_telegram_bot`, as
    `rules.stored` and `kas_mailbox` check theirs), and why the body is None: `unverifiable` (it does not open) or
    `params_invalid` (it opened to another form). A body of another form is never shown, linked or written on."""
    record, body = read_record(account, KIND)
    if body is None:
        return record, None, "unverifiable"
    if not valid_telegram_bot(body):
        return record, None, "params_invalid"
    return record, body, ""


def shown(
    record: Mapping[str, Any] | None, body: Mapping[str, Any] | None, reason: str = "unverifiable"
) -> dict[str, Any] | None:
    """What may be shown of the stored bot (module docstring): never the token, never a chat ID."""
    if record is None:
        return None
    if body is None:
        return {"verified": False, "reason": reason}
    return {
        "verified": True,
        "version": record["header"]["version"],
        "bot_id": body["bot_id"],
        "bot_username": body["bot_username"],
        "accounts": [{"user_id": item["user_id"], "linked_at": item["linked_at"]} for item in body["accounts"]],
        "notice_confirmed_at": body["notice_confirmed_at"],
    }


def _time_or_none(value: object) -> bool:
    """`state_at`: null, or a timestamp of the contract's form (`format_time`)."""
    if value is None:
        return True
    try:
        parse_time(value)
    except CryptoError:
        return False
    return True


def _counter(value: object) -> bool:
    """A counter of `$defs/telegram_counter`: 0 to `COUNTER_MAX`."""
    return is_count(value) and cast(int, value) <= COUNTER_MAX


def hub_state(account: Account) -> dict[str, Any] | None:
    """`GET /v1/me/telegram` as the hub keeps it; `hub_refused` (`response_invalid`) for another shape."""
    answer = account.call("GET", "/v1/me/telegram")
    if "telegram" not in answer:
        raise PlatformError("hub_refused", reason="response_invalid")
    found = answer["telegram"]
    if found is None:
        return None
    if (
        not isinstance(found, dict)
        or not is_count(found.get("bot_id"))
        or not 1 <= found["bot_id"] <= MAX_BOT_ID  # `$defs/positive`
        or found.get("state") not in STATES
        or "state_at" not in found  # required (null before the first report): never a `KeyError` below
        or not _time_or_none(found["state_at"])
        or not _counter(found.get("refused"))
        or not _counter(found.get("blocked"))
    ):
        raise PlatformError("hub_refused", reason="response_invalid")
    return {key: found[key] for key in ("bot_id", "state", "state_at", "refused", "blocked")}


def status(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    record, body, reason = _read(account)
    return {"bot": shown(record, body, reason), "state": hub_state(account)}


# --- writing ---


def _refused_bot(error: PlatformError) -> PlatformError:
    if error.fields.get("hub_error") == "id_conflict" and error.detail.get("reason") == "bot_in_use":
        return PlatformError("bot_in_use")
    return error


CHANGED: dict[str, Any] = {"changed": True}
"""The guard's answer when the stored record is no longer the one the new version was built on."""


def kept_accounts(base: Mapping[str, Any] | None, bot_id: int) -> list[Any]:
    """The linked accounts a new token keeps: those of the stored record when it opens, has the contract's form and
    names the same bot; none for another bot, without a record or for a record that does not open (the rule of
    `connectTelegram` in the web client)."""
    if base is None or not valid_telegram_bot(dict(base)) or base["bot_id"] != bot_id:
        return []
    return list(base["accounts"])


def _connect_once(account: Account, fields: dict[str, Any], bot_id: int, first: ReadFirst) -> dict[str, Any]:
    """One attempt: the new body with the accounts `kept_accounts` keeps of the record just read, written only on that
    record (a record that changed meanwhile is read again, so a concurrent link is never lost;
    `first` over all attempts)."""
    record, base = read_record(account, KIND)
    first.hold(record)

    def same_base(_new: Mapping[str, Any], _stored: object, current: Mapping[str, Any] | None) -> dict[str, Any] | None:
        return CHANGED if current != base else None

    body = {**fields, "accounts": kept_accounts(base, bot_id)}
    try:
        return put_record(account, KIND, body, same_base, lambda: {"bot_id": bot_id}, first=first)
    finally:
        body.clear()  # the token leaves the body with the write, as `credentials set-kas` clears its body


def connect(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if not args.confirm_notice:
        raise PlatformError("invalid_argument", reason="notice_not_confirmed")
    username = parse_username(args.username)
    token, bot_id = parse_token(context.read_stdin())
    fields = {
        "token": token,
        "bot_id": bot_id,
        "bot_username": username,
        "notice_confirmed_at": format_time(datetime.now(UTC)),
    }
    first = ReadFirst()
    try:
        for _attempt in range(WRITE_ATTEMPTS):
            stored = _connect_once(account, fields, bot_id, first)
            if stored is not CHANGED:
                return {**stored, "bot_id": bot_id, "bot_username": username, "notice": NOTICE}
    except PlatformError as error:
        raise _refused_bot(error) from None
    finally:
        fields.clear()  # the token leaves the command's fields with the write, whatever its outcome
    raise PlatformError("hub_refused", hub_error="version_conflict")


def _unlink_once(account: Account, telegram_user: int) -> dict[str, Any]:
    """One attempt: the next version without the account, written only on the version it was built on."""
    _record, base, _reason = _read(account)
    if base is None:
        raise PlatformError("not_found", reason="no_telegram_bot")
    accounts = [item for item in base["accounts"] if item["user_id"] != telegram_user]
    if len(accounts) == len(base["accounts"]):
        raise PlatformError("not_found", reason="account_not_linked")

    def same_base(_new: Mapping[str, Any], _stored: object, current: Mapping[str, Any] | None) -> dict[str, Any] | None:
        # the record changed since it was read (a concurrent link): built again on the stored one
        return CHANGED if current != base else None

    bot_id = base["bot_id"]
    body = {**base, "accounts": accounts}
    try:
        return put_record(account, KIND, body, same_base, lambda: {"bot_id": bot_id})
    finally:
        body.clear()  # the token leaves the command's bodies with the write, whatever its outcome (as `connect`)


def unlink(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    telegram_user = args.telegram_user_id
    try:
        for _attempt in range(WRITE_ATTEMPTS):
            stored = _unlink_once(account, telegram_user)
            if stored is not CHANGED:
                return {**stored, "unlinked": telegram_user}
    except PlatformError as error:
        # the write names the stored bot again: when another account's device confirmed that bot after this record
        # stored it unclaimed, that account's claim holds it and the hub refuses the write as for `connect`
        raise _refused_bot(error) from None
    raise PlatformError("hub_refused", hub_error="version_conflict")


def disconnect(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    try:
        account.call("DELETE", PATH)
    except PlatformError as error:
        if error.fields.get("hub_error") != "not_found":
            raise
        refusals.settled(error)  # no bot is connected: the answer names that state
    return {"status": "disconnected"}


TEST_PATH = "/v1/me/telegram/test"


def test(account: Account, _args: Any, _context: Context) -> dict[str, Any]:
    """`telegram test` (module docstring): `POST /v1/me/telegram/test`; the hub's `409 conflict` with reason
    `no_orchestrator` is `no_device` with that reason (as `telegram link` without an orchestrator)."""
    try:
        answer = account.call("POST", TEST_PATH, {})
    except PlatformError as error:
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == "no_orchestrator":
            raise PlatformError("no_device", reason="no_orchestrator") from None
        raise
    message, ordered = answer.get("message_id"), answer.get("ordered")
    if not isinstance(message, str) or not isinstance(ordered, bool):
        raise PlatformError("hub_refused", reason="response_invalid")
    return {"message_id": message, "ordered": ordered}


# --- linking an account ---


def link_device(account: Account) -> str:
    """The device of the hosted orchestrator's newest main session (module docstring)."""
    answer = account.call("GET", "/v1/me/orchestrator")
    found = answer.get("orchestrator")
    session = found.get("session") if isinstance(found, dict) else None
    current = found.get("status") if isinstance(found, dict) else None
    phase = current.get("phase") if isinstance(current, dict) else None
    device = session.get("device_id") if isinstance(session, dict) else None
    if not isinstance(device, str) or phase not in LINK_PHASES:
        raise PlatformError("no_device", reason="no_orchestrator")
    return device


def followed(account: Account, prepared: dict[str, Any], seconds: int) -> dict[str, Any]:
    """The state of a link request after waiting up to `seconds` (module docstring)."""
    found = devicereq.wait(account, prepared, seconds, LINK_ENDS)
    state = "linked" if found["step"] == "done" else LINK_FAILURES.get(str(found.get("code")))
    if found["step"] == "failed" and state is None:
        devicereq.finish(prepared, found)
    return {"request_id": prepared["id"], "device_id": prepared["device"], "state": state or "waiting"}


def link(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    # before anything is sent: a new request would replace the open link, whose code then never reaches the user
    devicereq.check_wait(args.wait)
    if args.request is not None:
        return followed(account, devicereq.resume(account, args.request, (LINK_KIND,)), args.wait)
    if args.wait:
        # a wait here would hold back the code the user must send to the bot until it ended: a new link answers at
        # once with the code, and `--request <id> --wait N` follows it afterwards
        raise PlatformError("invalid_argument", reason="wait_needs_request")
    _record, body, _reason = _read(account)
    if body is None:
        raise PlatformError("not_found", reason="no_telegram_bot")
    if len(body["accounts"]) >= MAX_TELEGRAM_ACCOUNTS:
        raise PlatformError("invalid_argument", reason="accounts_full")
    device = link_device(account)
    keys = devicereq.device_keys(account, device)
    if keys is None:
        raise PlatformError("no_device", reason="device_not_assigned")
    # read before the request is sent, so a refused read never loses a code already on its way: a deep link only to a
    # bot the device reported `ok`; another state (not yet checked, revoked, a conflict) leads to a bot that may never
    # answer, so the user gets only the line to send
    serving = hub_state(account)
    code = new_link_code()
    prepared = devicereq.submit(account, (device, keys), LINK_KIND, {"code_hash": code_hash(code)})
    expires = devicereq.read(account, prepared)["expires_at"]
    shown_link = deep_link(body["bot_username"], code) if serving is not None and serving["state"] == "ok" else None
    # the code is a bearer secret: only in the answer, under `secret_fields`, never on stderr
    return {
        **followed(account, prepared, 0),
        "code": code,
        "send": f"/start {code}",
        "link": shown_link,
        "expires_at": expires,
        "secret_fields": ["code", "send", "link"],
    }


def _positive(text: str) -> int:
    value = int(text)
    if not 1 <= value <= 2**53 - 1:
        raise ValueError(text)
    return value


def register(tree: Tree) -> None:
    group = tree.group("telegram", "the own Telegram bot of the hosted orchestrator (ADR-706)")
    tree.command(
        group,
        "status",
        status,
        "the connected Telegram bot, its linked accounts and the state the platform reports (never the token)",
        example="agent-platform telegram status",
        words="telegram bot zustand verknüpft konten status state linked accounts",
        then="agent-platform telegram link",
    )
    sub = tree.command(
        group,
        "connect",
        connect,
        "connect an own Telegram bot (token on stdin, never as an argument) to the hosted orchestrator; "
        "--confirm-notice only after the user agreed that Telegram bot chats are not end-to-end encrypted",
        writes=True,
        example="printf '%s' \"$TOKEN\" | agent-platform telegram connect --username my_orchestrator_bot "
        "--confirm-notice",
        words="telegram verbinden bot token botfather hinterlegen connect store",
        then="agent-platform telegram link",
    )
    sub.add_argument("--username", help="the bot's username (optional, for the link to the bot)")
    sub.add_argument(
        "--confirm-notice",
        action="store_true",
        help="the user read and agreed to the notice: Telegram bot chats are not end-to-end encrypted",
    )
    sub = tree.command(
        group,
        "link",
        link,
        "link a Telegram account to the bot with a one-time code (telegram.link to the orchestrator's device)",
        writes=True,
        example="agent-platform telegram link",
        words="telegram verknüpfen konto code koppeln link account pair code",
        then="agent-platform telegram link --request <request_id> --wait 60",
    )
    sub.add_argument("--request", help="follow this link request instead of starting one")
    sub.add_argument(
        "--wait",
        type=int,
        default=0,
        help="with --request: seconds to wait for the bot to receive the code (0-600); a new link answers at once",
    )
    sub = tree.command(
        group,
        "unlink",
        unlink,
        "remove a linked Telegram account from the bot",
        writes=True,
        example="agent-platform telegram unlink <telegram_user_id>",
        words="telegram entfernen konto trennen unlink remove account",
    )
    sub.add_argument("telegram_user_id", type=_positive, help="the Telegram user ID (from `telegram status`)")
    tree.command(
        group,
        "disconnect",
        disconnect,
        "disconnect the Telegram bot: its token and every linked account are deleted",
        writes=True,
        example="agent-platform telegram disconnect",
        words="telegram trennen löschen bot disconnect delete remove",
    )
    tree.command(
        group,
        "test",
        test,
        "send one test message of the monitors' alerts to the linked Telegram chats (at most one open at a time)",
        writes=True,
        example="agent-platform telegram test",
        words="telegram test testnachricht monitor meldung alarm probe test message alert",
        then="agent-platform telegram status",
    )
    telegrammsg.register(tree, group)  # `telegram inbox|send` (ADR-5556)
