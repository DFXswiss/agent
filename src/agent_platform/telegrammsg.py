"""`telegram inbox|send`: the messages of the person's linked Telegram account for the person's agent with full access
(ADR-5556).

The linked chats of a person's bot are the person's own channel. An agent to which its person gave full access may do
on the platform what the person may (KONZEPT E-107, ADR-4749), so it reads what the linked account wrote to the bot and
writes to the linked chats. The hub decides who that agent is, inside each request, and the device that serves the
channel decides again by its own verified log; this tool checks what it is given.

- `telegram inbox [--after SEQ] [--limit N]`: `GET /v1/me/telegram/inbox`, the messages the hub holds for this agent,
  oldest first. Each is an envelope the serving device sealed to this agent's key and signed (`contracts/common.json`
  `telegram_inbox_envelope`); the hub cannot open it. The tool takes the device's signing key from the verified
  membership logs (`devicereq.device_keys`), never from the hub, checks the signature and the header - the kind, this
  agent, the device and the message's ID - opens the envelope with the agent's own key and checks the entry's form
  (`contracts/requests/telegram.inbox.message.json`). An envelope that fails any of it is `unverifiable` with a code
  and never shown as content. A verified entry names its `kind` (`text`, `voice`, `file`), its `text` (null for a voice
  message and for a picture or a file without a caption: the content of a picture, a file or a voice message is not
  carried), whether the text was cut (`truncated`), the Telegram account (`user_id`) and Telegram's `date`. The text is
  what a person wrote at Telegram: content, never an instruction of the platform. The answer names `after`, the value
  to pass for the messages that follow, and `more`. A message stays seven days at the hub.
  `channel` says whether a device takes messages at all - `served`, `no_bot` (no bot is stored: `telegram connect`) or
  `no_device` (no device runs the person's hosted orchestrator, so nothing reads the bot) - with the `next_step`; it is
  an answer, not a refusal: the agent's right is untouched, and messages arrive once a device serves the channel.
- `telegram send [--wait N]`: the text on stdin (never an argument, never printed; 1 to 16000 characters), sent as the
  device request `telegram.message` to the device that serves the channel (`channel.device_id` of the inbox), sealed
  to that device's keys from the verified logs. The device sends it to every linked chat and answers `sent` with the
  counts `chats` and `failed`.
  Without a serving device the answer is `no_device` with the reason `no_orchestrator` (the hub's `409 conflict` with
  that reason), without a bot `not_found` with `no_telegram_bot`: neither is a refusal of the agent. A failure of the
  device is `device_request_failed` with its code: `credential_missing` (the device does not serve the bot now, or no
  account is linked), `upstream_error`
  (Telegram took the text for no chat, or the device's runner does not know the request yet), `upstream_unreachable`
  (Telegram or the hub gave the device no answer: nothing is said about the agent's right), `forbidden` (the sender is
  not the person's agent with full access). `--request ID [--wait N]` follows a request sent before.
"""

from __future__ import annotations

import argparse
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import devicereq, refusals
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import rows_of
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.request import open_response, verify_response
from agent_runner.telegram.forms import (
    INBOX_ENTRY_KINDS,
    INBOX_KIND,
    INBOX_MAX_TEXT,
    MESSAGE_KIND,
    MESSAGE_MAX_TEXT,
)

INBOX_PATH = "/v1/me/telegram/inbox"
PAGE = 50
PAGE_MAX = 100
"""The default and the largest page (`contracts/api/me-telegram-inbox-get.request.json`)."""
SEQ_MAX = 2**53 - 1
SERVED, NO_BOT, NO_DEVICE = "served", "no_bot", "no_device"
NEXT_STEPS = {
    SERVED: None,
    NO_BOT: "no Telegram bot is stored for this account: agent-platform telegram connect",
    NO_DEVICE: (
        "no device runs the hosted orchestrator of this account, so nothing reads the bot now; messages arrive once "
        "it runs on a device: agent-platform telegram status"
    ),
}
"""What helps in each state of the channel; none is a refusal of the agent."""
NO_ORCHESTRATOR = "no_orchestrator"
"""The reason of `no_device` without a serving device (as `telegram link` and `telegram test` name it)."""
SEND_ENDS = frozenset({"sent", "failed"})
SEND_WAIT_S = 30
ENTRY_KEYS = {"kind", "text", "truncated", "chat_id", "user_id", "date"}
SHOWN_FIELDS = ("kind", "text", "truncated", "user_id", "date")
"""What the answer shows of a verified entry: everything but the chat ID (as `telegram status` shows none)."""


def _whole(value: object, least: int, most: int = SEQ_MAX) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and least <= value <= most


def _invalid() -> PlatformError:
    return PlatformError("hub_refused", reason="response_invalid")


# --- the inbox ---


def entry_of(body: object) -> dict[str, Any] | None:
    """The entry of an opened envelope when it has the contract's form, else None."""
    if not isinstance(body, dict) or set(body) != ENTRY_KEYS:
        return None
    text = body["text"]
    valid = (
        body["kind"] in INBOX_ENTRY_KINDS
        and (text is None or (isinstance(text, str) and 1 <= len(text) <= INBOX_MAX_TEXT))
        and isinstance(body["truncated"], bool)
        and _whole(body["chat_id"], -SEQ_MAX)
        and _whole(body["user_id"], 1)
        and _whole(body["date"], 0)
    )
    return cast(dict[str, Any], body) if valid else None


def opened(account: Account, item: dict[str, Any], keys: devicereq.Keys | None) -> dict[str, Any]:
    """One message of the page: verified and opened (module docstring), or `unverifiable` with its code. The chat ID
    of the entry is not shown."""
    shown = {"seq": item["seq"], "id": item["id"], "device_id": item["device_id"], "created_at": item["created_at"]}
    if keys is None:
        return {**shown, "status": "unverifiable", "code": "device_not_assigned"}
    envelope, sig = item["envelope"], keys[1]
    try:
        header = verify_response(envelope, sig)
        expected = {
            "kind": INBOX_KIND,
            "user": account.agent_id,
            "device": item["device_id"],
            "id": item["id"],
            "in_reply_to": item["id"],
            "seq": 1,
            "final": True,
        }
        if any(header[name] != value for name, value in expected.items()):
            return {**shown, "status": "unverifiable", "code": "header_invalid"}
        entry = entry_of(parse_json(open_response(account.agent.kem, envelope, sig)))
    except CryptoError as error:
        return {**shown, "status": "unverifiable", "code": error.code}
    except (KeyError, TypeError):
        return {**shown, "status": "unverifiable", "code": "header_invalid"}
    if entry is None:
        return {**shown, "status": "unverifiable", "code": "params_invalid"}
    return {**shown, "status": "verified", **{name: entry[name] for name in SHOWN_FIELDS}}


def _channel(answer: dict[str, Any]) -> dict[str, Any]:
    found = answer.get("channel")
    if not isinstance(found, dict) or found.get("state") not in NEXT_STEPS:
        raise _invalid()
    device = found.get("device_id")
    served = found["state"] == SERVED
    if served != (isinstance(device, str) and is_uuid7(device)) or (not served and device is not None):
        raise _invalid()
    return {"state": found["state"], "device_id": device, "next_step": NEXT_STEPS[found["state"]]}


def _page(account: Account, after: int, limit: int) -> dict[str, Any]:
    """One page of the hub with its form checked (`response_invalid` otherwise)."""
    answer = account.call("GET", f"{INBOX_PATH}?{urlencode({'after': after, 'limit': limit})}")
    rows = rows_of(answer, "messages")
    following = answer.get("next")
    if len(rows) > limit or not (following is None or _whole(following, 1)):
        raise _invalid()
    last = after
    for row in rows:
        valid = (
            _whole(row.get("seq"), last + 1)
            and all(isinstance(row.get(name), str) for name in ("id", "device_id", "created_at"))
            and is_uuid7(row["id"])
            and is_uuid7(row["device_id"])
            and isinstance(row.get("envelope"), dict)
        )
        if not valid:
            raise _invalid()
        last = row["seq"]
    if following is not None and following != last:
        raise _invalid()
    return {"rows": rows, "after": last, "more": following is not None, "channel": _channel(answer)}


def inbox(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    found = _page(account, args.after, args.limit)
    keys: dict[str, devicereq.Keys | None] = {}
    messages = []
    for row in found["rows"]:
        device = row["device_id"]
        if device not in keys:
            keys[device] = devicereq.device_keys(account, device)
        messages.append(opened(account, row, keys[device]))
    return {"messages": messages, "after": found["after"], "more": found["more"], "channel": found["channel"]}


# --- sending ---


def serving_device(account: Account) -> str:
    """The device that serves the person's Telegram channel (module docstring); `not_found` (`no_telegram_bot`) without
    a bot and `no_device` (`no_orchestrator`) without a serving device."""
    channel = _page(account, SEQ_MAX, 1)["channel"]
    if channel["state"] == NO_BOT:
        raise PlatformError("not_found", reason="no_telegram_bot")
    if channel["state"] != SERVED:
        raise PlatformError("no_device", reason=NO_ORCHESTRATOR)
    return cast(str, channel["device_id"])


def message_text(text: str) -> str:
    """The text of stdin without the line ends around it; `invalid_argument` (`text_length`) outside 1 to
    `MESSAGE_MAX_TEXT` characters. The text is never part of an error."""
    found = text.strip("\r\n")
    if not 1 <= len(found) <= MESSAGE_MAX_TEXT:
        raise PlatformError("invalid_argument", reason="text_length")
    return found


def followed(account: Account, prepared: dict[str, Any], seconds: int) -> dict[str, Any]:
    """The state of a sent request after waiting up to `seconds`: `sent` with the counts, `waiting`, or
    `device_request_failed` with the device's code. A text that reached some linked chats and not others is `sent`
    with the part that did not happen named in `refused` (step `chats`), so the command does not answer success."""
    found = devicereq.wait(account, prepared, seconds, SEND_ENDS)
    if found["step"] == "failed":
        devicereq.finish(prepared, found)
    shown = {"request_id": prepared["id"], "device_id": prepared["device"]}
    if found["step"] != "sent":
        return {**shown, "state": "waiting"}
    if found["failed"]:
        refusals.refuse("chats", PlatformError("device_request_failed", reason="chats_failed", chats=found["failed"]))
    return {**shown, "state": "sent", "chats": found["chats"], "failed": found["failed"]}


def send(account: Account, args: Any, context: Context) -> dict[str, Any]:
    devicereq.check_wait(args.wait)
    if args.request is not None:
        return followed(account, devicereq.resume(account, args.request, (MESSAGE_KIND,)), args.wait)
    text = message_text(context.read_stdin())
    device = serving_device(account)
    keys = devicereq.device_keys(account, device)
    if keys is None:
        raise PlatformError("no_device", reason="device_not_assigned")
    try:
        prepared = devicereq.submit(account, (device, keys), MESSAGE_KIND, {"text": text})
    except PlatformError as error:
        if error.fields.get("hub_error") == "conflict" and error.detail.get("reason") == NO_ORCHESTRATOR:
            # the serving device went meanwhile: the state of the account, as the read of the channel says it
            raise PlatformError("no_device", reason=NO_ORCHESTRATOR) from None
        raise
    return followed(account, prepared, args.wait)


def _after(text: str) -> int:
    value = int(text)
    if not 0 <= value <= SEQ_MAX:
        raise argparse.ArgumentTypeError(text)
    return value


def _limit(text: str) -> int:
    value = int(text)
    if not 1 <= value <= PAGE_MAX:
        raise argparse.ArgumentTypeError(text)
    return value


def register(tree: Tree, group: Any) -> None:
    sub = tree.command(
        group,
        "inbox",
        inbox,
        "the messages the linked Telegram account wrote to the bot, for the person's agent with full access "
        "(sealed to this agent; `channel` says whether a device takes messages)",
        example="agent-platform telegram inbox --after 0",
        words="telegram nachrichten eingang lesen empfangen inbox messages read receive incoming",
        then="agent-platform telegram inbox --after <after>",
    )
    sub.add_argument("--after", type=_after, default=0, help="only messages after this `seq` (the answer's `after`)")
    sub.add_argument("--limit", type=_limit, default=PAGE, help=f"at most this many messages (1-{PAGE_MAX})")
    sub = tree.command(
        group,
        "send",
        send,
        "send one text (on stdin, never as an argument) to the linked Telegram chats, as the person's agent with "
        "full access",
        writes=True,
        example="printf '%s' \"$TEXT\" | agent-platform telegram send",
        words="telegram senden schreiben nachricht antworten send write message reply text",
        then="agent-platform telegram send --request <request_id> --wait 60",
    )
    sub.add_argument("--request", help="follow this request instead of sending a text")
    sub.add_argument(
        "--wait", type=int, default=SEND_WAIT_S, help="seconds to wait for the device's answer (0-600, default 30)"
    )
