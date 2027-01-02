"""Test support of the Telegram bridge suites (ADR-706 sections 4 to 6): a double of the Bot API behind
`httpx.MockTransport`, a credential hub with the status route, the owner's records sealed under the owner's `CK`, local
sessions of the hosted orchestrator and the guest's doubles.

The Bot API double answers as Telegram does: `POST /bot<token>/<method>` with a JSON body, `{"ok": true, "result": ...}`
or `{"ok": false, "error_code": ..., "description": ...}` with the HTTP status, `parameters.retry_after` on `429`,
`getUpdates` confirms every update below `offset` and answers the others; the runner's own client
(`agent_runner.telegram.client`) talks to it. Fixtures hold no personal data; the token is an obvious fake of the
Telegram form.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from agent_runner.credentials import cache
from agent_runner.crypto import request as request_format
from agent_runner.crypto.ids import uuid7
from agent_runner.guestlink.client import JournalRecord
from agent_runner.orchestrator import store as orchestrator_store
from agent_runner.profiles import state as profiles
from agent_runner.prompts import deliver
from agent_runner.prompts import resume as resume_module
from agent_runner.sessions import journal, records
from agent_runner.subagents import guest_features
from agent_runner.sync import outbox
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, inbound, store, texts
from agent_runner.telegram.client import TEXT_MAX_UNITS, units

from ..credentials import kit
from ..credentials.kit import ALICE, BOB, CredHub, Env, kit_env, make_record, pid
from ..reconcile.rig import HUB_URL, World, org_log, wrap_for

TOKEN = "123456789:FAKE-test-token-not-real-000000000000"
BOT_ID = 123456789
OTHER_TOKEN = "987654321:FAKE-other-token-not-real-0000000000"
OTHER_BOT_ID = 987654321
USER, CHAT = 5001, 5001
SECOND_USER, SECOND_CHAT = 5002, 5002
ORG = pid("a/org")
WG = pid("a/wg/default")
BOB_ORG = pid("b/org")
BOB_WG = pid("b/wg/default")
TASK = "0193000c-0000-7000-8000-0000000000a1"
MAIN = "0193000c-0000-7000-8000-0000000000a2"
NEWER = "0193000c-0000-7000-8000-0000000000a3"
BOB_TASK = "0193000c-0000-7000-8000-0000000000b1"
BOB_MAIN = "0193000c-0000-7000-8000-0000000000b2"
PAIRING = "0193000c-0000-7000-8000-0000000000a4"


def pairing_of(sid: str) -> str:
    """The pairing that claims a session's orchestrator: `PAIRING` for `MAIN`, a distinct one for every other session
    (`runner.orchestrator.pairing_id` is unique)."""
    return PAIRING if sid == MAIN else str(uuid.uuid5(uuid.UUID(PAIRING), sid))


EVENT = "0193000c-0000-7000-8000-0000000000a5"
LINKED_AT = "2026-11-21T12:00:00.000Z"
OUTPUT_TS = "2026-11-25T10:00:00.000Z"
VM = "vm-00000001"
ORCHESTRATOR = {"name": "orchestrator", "operations": [], "reads": "all"}
CONFIRMED = ("bot_id", "record_id", "record_version")
"""The fields a report carries besides the status: the record it belongs to (with every state) and, with `ok`, the
confirmed bot."""
Json = dict[str, Any]


def page(text: str) -> str:
    """A fixed text as the bridge sends it: one that sends the owner to the page "Orchestrator" with its link."""
    return texts.with_page(text, HUB_URL)


NORMAL = "normal"


def ok(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def refusal(status: int, description: str = "refused", retry_after: int | None = None) -> httpx.Response:
    body: Json = {"ok": False, "error_code": status, "description": description}
    if retry_after is not None:
        body["parameters"] = {"retry_after": retry_after}
    return httpx.Response(status, json=body)


@dataclass
class FakeBot:
    """One bot of the Bot API double."""

    bot_id: int
    updates: list[Json] = field(default_factory=list)
    sent: list[tuple[int, str]] = field(default_factory=list)
    modes: list[str | None] = field(default_factory=list)
    """The `parse_mode` of every text in `sent` (None: plain text)."""
    replies: list[Json | None] = field(default_factory=list)
    """The `reply_parameters` of every text in `sent` (None: a text that replies to no message)."""
    actions: list[tuple[int, str]] = field(default_factory=list)
    """Every `sendChatAction` Telegram took: `(chat_id, action)`."""
    reactions: list[tuple[int, int, str | None]] = field(default_factory=list)
    """Every `setMessageReaction` Telegram took: `(chat_id, message_id, emoji)`, None for a reaction taken off."""
    menus: list[tuple[str | None, list[Json]]] = field(default_factory=list)
    """Every `setMyCommands` Telegram took: `(language_code, commands)`."""
    offsets: list[int | None] = field(default_factory=list)
    limits: list[int | None] = field(default_factory=list)
    """The `limit` of every `getUpdates`."""
    strict: bool = True
    """`getUpdates` honours `limit` and `allowed_updates`, as Telegram does; False: a server that sends every pending
    update, for the bridge's own checks of what it was not asked for."""
    calls: list[str] = field(default_factory=list)
    scripted: dict[str, list[httpx.Response | str]] = field(default_factory=dict)
    """Per method, answers in order instead of the normal one; `"unreachable"` breaks the connection, `"timeout"` lets
    the request time out, `NORMAL` is the normal answer."""
    me_id: int | None = None
    me_is_bot: bool = True
    """`is_bot` of `getMe`: false for the token of a user account rather than a bot's."""
    files: dict[str, bytes] = field(default_factory=dict)
    """The files the bot can download, by `file_id` (ADR-835): `getFile` names `voice/<file_id>.oga` and its size, the
    download (`GET /file/bot<token>/<path>`, method name `download` in `calls` and `scripted`) answers its bytes."""
    polls: list[Json] = field(default_factory=list)
    """Every poll Telegram took (`sendPoll`, ADR-993): `{chat_id, question, options, message_id, poll_id}`."""
    buttons: list[tuple[int, int, list[Json]]] = field(default_factory=list)
    """Every message with answer buttons Telegram took: `(chat_id, message_id, buttons)`, one button per row."""
    stopped: list[tuple[int, int]] = field(default_factory=list)
    """Every poll closed (`stopPoll`): `(chat_id, message_id)`."""
    unbuttoned: list[tuple[int, int]] = field(default_factory=list)
    """Every message whose buttons were taken off (`editMessageReplyMarkup`): `(chat_id, message_id)`."""
    callbacks: list[tuple[str, str | None]] = field(default_factory=list)
    """Every press answered (`answerCallbackQuery`): `(callback_query_id, text)`."""
    renumbered: bool = False
    """Telegram numbered the pending updates afresh (no update for a week: the next ID is chosen at random, also below
    the IDs before): an offset beyond the new numbering (above every pending update and the one after the highest)
    confirms none of them, and they are returned all the same, until a request's offset falls within the new
    numbering. Simplified: the Bot API server returns them only for an offset more than ten above its last ID and
    takes them as confirmed in between (`bridge._renumbered`); the tests use offsets far above."""


TELEGRAM_TAGS = frozenset(
    {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a", "blockquote", "tg-spoiler", "span"}
)
"""The tags of Telegram's HTML parse mode."""


class _EntityParser(HTMLParser):
    """Telegram's HTML parse mode as the Bot API documents it: only `TELEGRAM_TAGS`, every tag closed in order, `a`
    with an `href`, and only the named entities `&lt;`, `&gt;`, `&amp;`, `&quot;` (and numeric ones). `visible` is the
    text after parsing, which Telegram's length bound counts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.open: list[str] = []
        self.visible: list[str] = []
        self.error: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in TELEGRAM_TAGS or (tag == "a" and not dict(attrs).get("href")):
            self.error = self.error or f'unsupported start tag "{tag}"'
        self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self.open or self.open.pop() != tag:
            self.error = self.error or f'can\'t find end tag corresponding to start tag "{tag}"'

    def handle_data(self, data: str) -> None:
        if "<" in data or ">" in data:
            self.error = self.error or "unexpected character"
        self.visible.append(data)

    def handle_entityref(self, name: str) -> None:
        if name not in ("lt", "gt", "amp", "quot"):
            self.error = self.error or f'unsupported entity "{name}"'
        self.visible.append(html.unescape(f"&{name};"))

    def handle_charref(self, name: str) -> None:
        self.visible.append(html.unescape(f"&#{name};"))


def telegram_html(text: str) -> str | None:
    """The visible text of `text` in Telegram's HTML parse mode, None when Telegram cannot parse it."""
    parser = _EntityParser()
    parser.feed(text)
    parser.close()
    if parser.error is not None or parser.open or parser.rawdata:
        return None
    return "".join(parser.visible)


def _send_message(found: FakeBot, params: Json) -> httpx.Response:
    """`sendMessage` as Telegram answers it: an empty (or whitespace-only) text and one above 4096 UTF-16 code units are
    `400`; with `parse_mode` `HTML` the text is parsed first (`telegram_html`: markup Telegram cannot parse is `400`
    "can't parse entities", markup around no visible text is an empty text) and the bound counts its visible text; else
    the text is sent."""
    text = params.get("text")
    if not isinstance(text, str) or not text.strip():
        return refusal(400, "Bad Request: message text is empty")
    visible: str | None = text
    if params.get("parse_mode") == "HTML":
        visible = telegram_html(text)
        if visible is None:
            return refusal(400, "Bad Request: can't parse entities: Unsupported start tag at byte offset 0")
        if not visible.strip():  # markup around nothing: Telegram sees an empty text
            return refusal(400, "Bad Request: message text is empty")
    if units(visible or "") > TEXT_MAX_UNITS:
        return refusal(400, "Bad Request: message is too long")
    markup = params.get("reply_markup")
    if markup is not None:
        rows = markup["inline_keyboard"]
        if not all(1 <= len(str(button["callback_data"]).encode()) <= 64 for row in rows for button in row):
            return refusal(400, "Bad Request: BUTTON_DATA_INVALID")
    found.sent.append((params["chat_id"], text))
    found.modes.append(params.get("parse_mode"))
    found.replies.append(params.get("reply_parameters"))
    if markup is not None:
        found.buttons.append((params["chat_id"], len(found.sent), [row[0] for row in markup["inline_keyboard"]]))
    return ok({"message_id": len(found.sent), "date": 1795000100, "chat": {"id": params["chat_id"]}})


POLL_MESSAGES = 1000
"""The first message ID of a poll of the double (the texts count from 1)."""


def _send_poll(found: FakeBot, params: Json) -> httpx.Response:
    """`sendPoll` as Telegram answers it (ADR-993): a question of 1 to 300 characters and 2 to 10 options of 1 to 100
    characters each."""
    options = [item["text"] for item in params["options"]]
    if not 1 <= units(params["question"]) <= 300 or not 2 <= len(options) <= 10:
        return refusal(400, "Bad Request: POLL_QUESTION_INVALID")
    if not all(1 <= units(option) <= 100 for option in options):
        return refusal(400, "Bad Request: POLL_OPTION_INVALID")
    assert params["is_anonymous"] is False
    assert params["allows_multiple_answers"] is False
    message_id = POLL_MESSAGES + len(found.polls)
    poll_id = f"poll-{message_id}"
    found.polls.append(
        {
            "chat_id": params["chat_id"],
            "question": params["question"],
            "options": options,
            "message_id": message_id,
            "poll_id": poll_id,
        }
    )
    return ok({"message_id": message_id, "date": 1795000200, "poll": {"id": poll_id, "question": params["question"]}})


def _question(found: FakeBot, method: str, params: Json) -> httpx.Response:
    """`stopPoll`, `editMessageReplyMarkup` and `answerCallbackQuery` as Telegram answers them (ADR-993): a poll stopped
    twice, or the buttons of a message without buttons, are `400`."""
    key = (int(params.get("chat_id", 0)), int(params.get("message_id", 0)))
    closed = {"stopPoll": found.stopped, "editMessageReplyMarkup": found.unbuttoned}.get(method)
    if closed is None:
        found.callbacks.append((params["callback_query_id"], params.get("text")))
        return ok(True)
    if key in closed:
        return refusal(400, "Bad Request: poll has already been closed or the message is not modified")
    closed.append(key)
    return ok({"id": "poll", "is_closed": True} if method == "stopPoll" else {"message_id": key[1]})


def _file(found: FakeBot, method: str, params: Json) -> httpx.Response:
    """`getFile` and the download as Telegram answers them for the bot's `files` (an unknown file: `400`, `404`)."""
    if method == "getFile":
        file_id = str(params["file_id"])
        if file_id not in found.files:
            return refusal(400, "Bad Request: invalid file_id")
        return ok({"file_id": file_id, "file_size": len(found.files[file_id]), "file_path": f"voice/{file_id}.oga"})
    file_id = str(params["path"]).removeprefix("voice/").removesuffix(".oga")
    if file_id not in found.files:
        return refusal(404, "Not Found")
    return httpx.Response(200, content=found.files[file_id])


@dataclass
class Telegram:
    """The Bot API double: bots by token."""

    bots: dict[str, FakeBot] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def add(self, token: str, bot_id: int) -> FakeBot:
        self.bots[token] = FakeBot(bot_id)
        return self.bots[token]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        params: Json
        if request.method == "GET":  # the download of a file (ADR-835): /file/bot<token>/<path>
            _, file_part, segment, path = request.url.path.split("/", 3)
            assert file_part == "file"
            method, params = "download", {"path": path}
        else:
            assert request.method == "POST"
            _, segment, method = request.url.path.split("/")
            params = json.loads(request.content) if request.content else {}
        found = self.bots.get(segment.removeprefix("bot"))
        if found is None:
            return refusal(401, "Unauthorized")
        found.calls.append(method)
        queued = found.scripted.get(method)
        answer = queued.pop(0) if queued else NORMAL
        if answer == "unreachable":
            raise httpx.ConnectError("connection refused")
        if answer == "timeout":
            raise httpx.ReadTimeout("timed out")
        if isinstance(answer, httpx.Response):
            return answer
        return _normal(found, method, params)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _normal(found: FakeBot, method: str, params: Json) -> httpx.Response:
    """The normal answer of `method`, as Telegram gives it."""
    if method in ("getFile", "download"):
        return _file(found, method, params)
    if method == "getMe":
        me = found.bot_id if found.me_id is None else found.me_id
        return ok({"id": me, "is_bot": found.me_is_bot, "username": "fake_test_bot"})
    if method == "getUpdates":
        return _get_updates(found, params)
    if method == "deleteWebhook":
        assert params == {"drop_pending_updates": False}  # the pending updates are kept
        return ok(True)
    if method in ("sendChatAction", "setMessageReaction", "setMyCommands"):
        return _chat_setting(found, method, params)
    return _sent(found, method, params)


def _sent(found: FakeBot, method: str, params: Json) -> httpx.Response:
    """The normal answer of a message, a poll or a step of a question (ADR-993)."""
    if method == "sendPoll":
        return _send_poll(found, params)
    if method in ("stopPoll", "editMessageReplyMarkup", "answerCallbackQuery"):
        return _question(found, method, params)
    assert method == "sendMessage"
    return _send_message(found, params)


STANDARD_REACTIONS = frozenset(
    "👍👎❤🔥🥰👏😁🤔🤯😱🤬😢🎉🤩🤮💩🙏👌🕊🤡🥱🥴😍🐳🌚🌭💯🤣⚡🍌🏆💔🤨😐🍓🍾💋🖕😈😴😭🤓👻👀🎃🙈😇😨🤝🤗🎅🎄☃💅🤪🗿🆒💘🙉🦄😘💊🙊😎👾🤷😡"
)
"""The emoji the Bot API takes as a reaction (`ReactionTypeEmoji`, its list of standard reactions, single characters
only here); any other is `400 REACTION_INVALID`."""
_COMMAND_NAME_RE = re.compile(r"[a-z0-9_]{1,32}")
"""A bot command's name as the Bot API takes it: 1 to 32 lowercase letters, digits or underscores."""


def _chat_setting(found: FakeBot, method: str, params: Json) -> httpx.Response:
    """`sendChatAction` (`typing`), `setMessageReaction` (at most one emoji, as for a bot) and `setMyCommands` (at most
    100 commands, descriptions of 1 to 256 characters) as Telegram answers them."""
    if method == "sendChatAction":
        assert params["action"] in ("typing",)
        found.actions.append((params["chat_id"], params["action"]))
        return ok(True)
    if method == "setMessageReaction":
        return _reaction(found, params)
    commands = params["commands"]
    if len(commands) > 100 or not all(1 <= len(item["description"]) <= 256 for item in commands):
        return refusal(400, "Bad Request: BOT_COMMAND_DESCRIPTION_INVALID")
    if not all(_COMMAND_NAME_RE.fullmatch(item["command"]) for item in commands):
        return refusal(400, "Bad Request: BOT_COMMAND_INVALID")
    found.menus.append((params.get("language_code"), commands))
    return ok(True)


def _reaction(found: FakeBot, params: Json) -> httpx.Response:
    """`setMessageReaction` as Telegram answers a bot: at most one reaction, an emoji of the standard list."""
    reaction = params["reaction"]
    if len(reaction) > 1 or any(item.get("type") != "emoji" for item in reaction):
        return refusal(400, "Bad Request: REACTIONS_TOO_MANY")
    if any(item.get("emoji") not in STANDARD_REACTIONS for item in reaction):
        return refusal(400, "Bad Request: REACTION_INVALID")
    found.reactions.append((params["chat_id"], params["message_id"], reaction[0]["emoji"] if reaction else None))
    return ok(True)


def _get_updates(found: FakeBot, params: Json) -> httpx.Response:
    """`getUpdates` as Telegram answers it (`FakeBot.strict`, `FakeBot.renumbered`)."""
    offset = params.get("offset")
    found.offsets.append(offset)
    found.limits.append(params.get("limit"))
    # as Telegram: at most `limit` updates (100 without one), only the kinds of `allowed_updates`
    limit = int(params.get("limit", 100)) if found.strict else len(found.updates)
    allowed = params.get("allowed_updates") if found.strict else None
    kept = [u for u in found.updates if allowed is None or any(kind in u for kind in allowed)]
    if found.renumbered and offset is not None and all(u["update_id"] + 1 < offset for u in found.updates):
        return ok(kept[:limit])  # an offset of the former numbering confirms nothing
    found.renumbered = False
    if offset is not None:
        found.updates = [u for u in found.updates if u["update_id"] >= offset]
        kept = [u for u in kept if u["update_id"] >= offset]
    return ok(kept[:limit])


def message(
    update_id: int,
    text: str | None = "hello",
    *,
    user: int | None = USER,
    chat: int = CHAT,
    chat_type: str = "private",
    is_bot: bool | None = False,
    kind: str = "message",
    extra: Json | None = None,
) -> Json:
    """An update with a message of `kind` (`message`, `edited_message`, `channel_post`)."""
    body: Json = {"message_id": update_id, "date": 1795000000, "chat": {"id": chat, "type": chat_type}}
    if user is not None:
        sender: Json = {"id": user, "first_name": "Test"}
        if is_bot is not None:
            sender["is_bot"] = is_bot
        body["from"] = sender
    if text is not None:
        body["text"] = text
    body.update(extra or {})
    return {"update_id": update_id, kind: body}


def age(rig: Rig, seconds: float) -> None:
    """Set the device's wall clock `seconds` after the date of the double's messages (`message`)."""
    sync = runtime(rig.context)
    assert sync is not None
    now = float(message(1)["message"]["date"]) + seconds
    sync.wall = lambda: now


def bot_of(bot_id: int = BOT_ID, token: str = TOKEN) -> bot.Bot:
    """The opened record's metadata of the bot of `token` as `bot.opened` yields it (with its prompt key)."""
    return bot.Bot(version=1, bot_id=bot_id, accounts=(), prompt_key=bot.prompt_key(token))


def bot_body(token: str = TOKEN, bot_id: int = BOT_ID, accounts: list[Json] | None = None) -> Json:
    return {
        "token": token,
        "bot_id": bot_id,
        "bot_username": "fake_test_bot",
        "accounts": [{"user_id": USER, "chat_id": CHAT, "linked_at": LINKED_AT}] if accounts is None else accounts,
        "notice_confirmed_at": LINKED_AT,
    }


def world() -> World:
    """Org `a` private with alice its only user, org `b` private with bob its only user; the device serves both."""
    found = World()
    for label, founder in (("a", "alice"), ("b", "bob")):
        spec = found.add_org(org_log(label, founder=founder, extra_wg=False))
        found.wraps.append(wrap_for(spec.founder, "wg", spec.default_wg, 1))
        found.wraps.append(wrap_for(spec.founder, "org", spec.org, 1))
    return found


REQUESTED_AT = "2026-11-25T10:00:00.000Z"


def connection(
    sid: str = MAIN,
    *,
    requested: bool = False,
    pairing: str | None = None,
    state: str = "open",
    claim: str | None = None,
    legacy: bool = False,
) -> Json:
    """The hub's answer of `GET /v1/device/sessions/{id}/orchestrator` (`device_view`): whether a request of the owner's
    browser waits for keys, and the session's live pairing (`pairing`: its ID, None for none) with the hub's stored
    `claim` in the session's VM (`legacy`: a hub before that field, which names none)."""
    live: Json | None = None
    if pairing is not None:
        live = {"pairing_id": pairing, "state": state, "expires_at": REQUESTED_AT, "handover": None}
        if not legacy:
            live["claim"] = claim
    return {
        "session_id": sid,
        "user_id": ALICE,
        "requested_at": REQUESTED_AT if requested or pairing is not None else None,
        "requested": requested,
        "pairing": live,
    }


class TelegramHub(CredHub):
    """The credential hub with `PUT /v1/device/telegram/{owner}` (ADR-706 section 6): `statuses` the taken reports
    without their session, `bot_id` and record, `sessions` the session, `confirmed` the `bot_id` and `checked_records`
    the record and version of every report (also a refused one); `serving` (when set) the session the hub names - a
    report of another one is `403 device_not_assigned`, a report for an owner without a record (no `bot_ids` entry)
    `404 not_found`, a report of any state for another record or another version than the stored one `409
    version_conflict`, and an `ok` whose `bot_id` is not the stored one `400 request_invalid`, as the hub's rules
    answer them. The request contract (`device-telegram-put.request.json`, checked first) requires `record_id` and
    `record_version` with every state and `bot_id` with `ok` only."""

    routed: list[tuple[str, str]]
    """Every request the hub double answered, `(method, path)`."""
    statuses: list[tuple[str, Json]]
    status_refusals: list[tuple[int, Json]]
    sessions: list[str]
    confirmed: list[int | None]
    """The `bot_id` of every report (None without one); an `ok` must name the owner's stored one (`bot_ids`)."""
    checked_records: list[tuple[str | None, int | None]]
    """The `(record_id, record_version)` of every report; a report of another record or another version than the
    stored one is `409 version_conflict` (`record_outdated`) whatever its state, as the hub answers it."""
    serving: str | None
    forwarded_group: Json | None
    """The `forwarded_group` a taken status is answered with (ADR-911; checked against the response contract), or None:
    the empty answer of a hub of before, which the device takes as `decision_missing` (it groups nothing)."""
    orchestrator_views: dict[str, Json]
    """Per session the answer of `GET /v1/device/sessions/{id}/orchestrator` (`connection`; checked against its
    contract); a session without one is `404 not_found`."""
    view_refusals: list[tuple[int, Json]]
    """Answers of that route before the stored one, in order; a status 0 is an answer that does not verify (a transport
    error for the runner), as `CredHub.get_refusals`."""

    inbox_local: set[str] | None
    """The agents the hub holds as active local agents with full access (ADR-5556): a message for any other is
    dropped; None: every agent is one."""
    inbox: list[tuple[str, str, Json]]
    """Every message the hub took with `POST /v1/device/telegram/{owner}/inbox`: `(owner, agent, envelope)`."""
    inbox_sessions: list[str]
    """The `session_id` of every such hand-over, also a refused one."""
    inbox_refusals: list[tuple[int, Json]]
    """Answers of that route before the normal one, in order; a status 0 is an answer that does not verify."""

    def setup(self) -> None:
        super().setup()
        self.statuses, self.status_refusals, self.sessions, self.serving = [], [], [], None
        self.confirmed, self.routed, self.checked_records = [], [], []
        self.forwarded_group = None
        self.orchestrator_views, self.view_refusals = {}, []
        self.inbox_local, self.inbox, self.inbox_sessions, self.inbox_refusals = None, [], [], []

    def route(self, method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        self.routed.append((method, urlsplit(target).path))
        parts = urlsplit(target).path.strip("/").split("/")
        if parts[:3] == ["v1", "device", "telegram"] and len(parts) == 4 and method == "PUT":
            return self._telegram_status(parts[3], body)
        if parts[:3] == ["v1", "device", "telegram"] and parts[4:] == ["inbox"] and method == "POST":
            return self._telegram_inbox(parts[3], body)
        if parts[:3] == ["v1", "device", "sessions"] and parts[4:] == ["orchestrator"] and method == "GET":
            return self._orchestrator_view(parts[3])
        return super().route(method, target, body)

    def _taken(self) -> Json:
        """The answer to a taken status: the hub's `forwarded_group` (checked against the response contract), or the
        empty answer of a hub of before (`forwarded_group` None)."""
        if self.forwarded_group is None:
            return {}
        answer: Json = {"forwarded_group": self.forwarded_group}
        self.check("api/device-telegram-put.response.json", answer)
        return answer

    def _telegram_inbox(self, owner: str, body: Any) -> tuple[int, dict[str, Any]]:
        """`POST /v1/device/telegram/{owner}/inbox` (ADR-5556) as the hub answers it: the request checked against its
        contract, every envelope's signature and header against the caller and its named agent (`400 request_invalid`
        with the pointer of the message), a message stored before under the same agent and ID counted `known`, one of
        an agent the hub does not hold as a local agent with full access (`inbox_local`) counted `dropped`."""
        self.check("api/device-telegram-inbox-post.request.json", body)
        self.inbox_sessions.append(body["session_id"])
        if self.inbox_refusals:
            refused = self.inbox_refusals.pop(0)
            if refused[0] == 0:
                self.tamper.insert(0, "bad_signature")
                return 200, {}
            return refused
        if self.serving is not None and body["session_id"] != self.serving:
            return 403, {"error": "device_not_assigned"}
        counts = {"stored": 0, "known": 0, "dropped": 0}
        for index, item in enumerate(body["messages"]):
            header = request_format.verify_response(item["envelope"], self.device_public)
            named = (header["device"], header["user"]) == (self.device_id, item["agent_id"])
            if not named or header["id"] != header["in_reply_to"] or header["kind"] != "telegram.inbox":
                return 400, {"error": "request_invalid", "detail": {"pointers": [f"/messages/{index}/envelope"]}}
            if self.inbox_local is not None and item["agent_id"] not in self.inbox_local:
                counts["dropped"] += 1
            elif any((o, a, e["header"]["id"]) == (owner, item["agent_id"], header["id"]) for o, a, e in self.inbox):
                counts["known"] += 1
            else:
                self.inbox.append((owner, item["agent_id"], item["envelope"]))
                counts["stored"] += 1
        self.check("api/device-telegram-inbox-post.response.json", counts)
        return 200, counts

    def _telegram_status(self, owner: str, body: Any) -> tuple[int, dict[str, Any]]:
        """`PUT /v1/device/telegram/{owner}` (the class docstring)."""
        self.check("api/device-telegram-put.request.json", body)
        self.sessions.append(body["session_id"])
        self.confirmed.append(body.get("bot_id"))
        self.checked_records.append((body.get("record_id"), body.get("record_version")))
        if self.status_refusals:
            return self.status_refusals.pop(0)
        if self.serving is not None and body["session_id"] != self.serving:
            return 403, {"error": "device_not_assigned"}
        if owner not in self.bot_ids:  # the serving device of an owner without a `telegram_bot` record
            return 404, {"error": "not_found"}
        refused = self._status_refused(owner, body)
        if refused is not None:
            return refused
        kept = {key: value for key, value in body.items() if key not in ("session_id", *CONFIRMED)}
        self.statuses.append((owner, kept))
        return 200, self._taken()

    def _orchestrator_view(self, sid: str) -> tuple[int, dict[str, Any]]:
        """`GET /v1/device/sessions/{id}/orchestrator`: the next of `view_refusals`, else the stored answer."""
        if self.view_refusals:
            refused = self.view_refusals.pop(0)
            if refused[0] == 0:
                self.tamper.insert(0, "bad_signature")
                return 200, {}
            return refused
        found = self.orchestrator_views.get(sid)
        if found is None:
            return 404, {"error": "not_found"}
        self.check("api/device-session-orchestrator-get.response.json", found)
        return 200, found

    def _status_refused(self, owner: str, body: Json) -> tuple[int, dict[str, Any]] | None:
        """The hub's answer to a status it does not take: of another record or another version than the stored one,
        whatever its state (`409 version_conflict`), or an `ok` naming another bot than the stored one (`400
        request_invalid` `/bot_id`); without the record (deleted at the hub) `404 not_found`."""
        record = self.records.get((owner, bot.KIND))
        if record is None:
            return 404, {"error": "not_found"}
        stored = record["header"]
        if (body["record_id"], body["record_version"]) != (stored["id"], int(stored["version"])):
            detail = {"expected": int(stored["version"]), "reason": "record_outdated"}
            return 409, {"error": "version_conflict", "detail": detail}
        if body["state"] == "ok" and body["bot_id"] != self.bot_ids[owner]:
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/bot_id"]}}
        return None


@dataclass
class Rig:
    env: Env
    telegram: Telegram
    bot: FakeBot

    @property
    def context(self) -> Any:
        return self.env.context

    @property
    def hub(self) -> TelegramHub:
        hub = self.env.hub
        assert isinstance(hub, TelegramHub)
        return hub

    async def record(
        self, body: Json | None = None, *, owner: str = ALICE, version: int = 1, author: str = "alice"
    ) -> None:
        """The owner's `telegram_bot` record at the hub with its `bot_id` mirror, read into the device's cache."""
        written = body or bot_body()
        self.hub.records[(owner, bot.KIND)] = make_record(
            written, owner=owner, kind=bot.KIND, version=version, author=author
        )
        self.hub.bot_ids[owner] = int(written["bot_id"])
        await cache.fetch(self.context, owner, bot.KIND)

    async def served(self, owner: str = ALICE) -> None:
        """The owner's row as a pass of the poller leaves it once the hub took its status: the cached record taken
        (`store.set_record`), its version confirmed by `getMe`, the state `ok` and the row `served`."""
        cached = await bot.cached(self.context, owner)
        assert cached is not None
        version, record_id = cached
        async with self.env.pool.connection() as conn:
            await store.set_record(conn, owner, version, self.hub.bot_ids[owner], record_id)
            await store.confirm_bot(conn, owner, version)
            await store.set_state(conn, owner, "ok")
            row = await store.poll(conn, owner)
            assert row is not None
            assert await store.reported(conn, row, ("ok", 0, 0))

    async def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        return await self.env.rows(sql, *params)

    async def session(
        self,
        sid: str = MAIN,
        *,
        state: str = "idle",
        owner: str = ALICE,
        task: str = TASK,
        org: str = ORG,
        wg: str = WG,
        created: datetime | None = None,
        profile: Json | None = ORCHESTRATOR,
        claimed: bool = True,
        depth: int = 0,
    ) -> None:
        """A local main session of the owner's hosted orchestrator (its profile listed, its orchestrator claimed)."""
        async with self.env.pool.connection() as conn:
            await records.insert(
                conn,
                session_id=sid,
                task_id=task,
                org_id=org,
                wg_id=wg,
                parent_id=None if depth == 0 else MAIN,
                depth=depth,
                owner_id=owner,
                created_at=created or datetime(2026, 11, 25, tzinfo=UTC),
            )
            await records.update(conn, sid, state=state, vm_id=VM)
            if claimed:  # registered and handed over, as `orchestrator.work.handover` leaves a claimed one
                await orchestrator_store.register(conn, sid, pairing_of(sid), datetime(2026, 11, 25, tzinfo=UTC))
                await orchestrator_store.handed_over(conn, sid, datetime(2026, 11, 25, tzinfo=UTC))
            found = await profiles._section(conn)
            listed = dict(found["sessions"]) if found is not None else {}
            listed[sid] = profile
            await profiles.store(conn, {profiles.SECTION: {"api": 1, "sessions": listed, "workgroups": {}}})

    async def state(self, sid: str, state: str) -> None:
        async with self.env.pool.connection() as conn:
            await records.update(conn, sid, state=state)

    async def agent_ready(self, sid: str = MAIN) -> list[tuple[str, object]]:
        """The guest reports the session's resumed agent ready (`session.state` `prompt_delivering`) through the real
        journal rule (`sessions.journal.session_state`); the transitions it wrote, `(state, reason)`."""
        written = _Transitions()
        reader = _Reader(written)
        record = JournalRecord(
            seq=1,
            ts=OUTPUT_TS,
            session_id=sid,
            kind="session.state",
            body={"state": "prompt_delivering", "at": OUTPUT_TS},
        )
        async with self.env.pool.connection() as conn:
            await journal.session_state(reader, conn, record)
        return written.items

    async def output(self, text: str, message_id: str, *, sid: str = MAIN, ts: str = OUTPUT_TS) -> None:
        """An assistant message of the session as the session area keeps it: a sealed event draft of the outbox."""
        body = {"message_id": message_id, "role": "assistant", "text": text, "turn": 1}
        await self._draft(sid, "session.output", body, ts)

    async def tool(self, sid: str = MAIN, ts: str = OUTPUT_TS) -> None:
        body = {"tool_use_id": "tool-1", "name": "Bash", "input_summary": "ls", "result_summary": "secret output"}
        await self._draft(sid, "session.tool", body, ts)

    async def _draft(self, sid: str, kind: str, body: Json, ts: str) -> None:
        sync = runtime(self.context)
        assert sync is not None
        draft = outbox.event_draft(
            id=uuid7(), org=ORG, scope="wg", scope_id=WG, wg=WG, task=TASK, session=sid, kind=kind, ts=ts, body=body
        )
        async with self.env.pool.connection() as conn, conn.transaction():
            await outbox.enqueue(conn, sync.storage_key, "event", draft)


class _Transitions:
    """The outbox `records.advance` writes a session's transition to: the `(state, reason)` of each."""

    def __init__(self) -> None:
        self.items: list[tuple[str, object]] = []

    async def enqueue(self, _conn: Any, item_kind: str, body: Any) -> int:
        assert item_kind == "session_transition"
        self.items.append((body["state"], body.get("reason")))
        return len(self.items)


class _Reader:
    """What the journal rule reads of its VM's journal reader (`sessions.consume.VmJournal`): the session of the record
    (every session of these tests runs on this VM), the device time, the outbox and no observers."""

    def __init__(self, outbox: _Transitions) -> None:
        self.env = SimpleNamespace(at=lambda: OUTPUT_TS, outbox=outbox, context=None, log=lambda _line: None)
        self.vm = SimpleNamespace(id=VM)
        self.observers: list[Any] = []
        self.states: list[tuple[str, str]] = []

    async def session(self, conn: Any, record: JournalRecord) -> Any:
        return await records.get(conn, str(record.session_id))

    def reached(self, session_id: str, target: str) -> None:
        self.states.append((session_id, target))


@asynccontextmanager
async def rig_env(dsn: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Rig]:
    telegram = Telegram()
    fake = telegram.add(TOKEN, BOT_ID)
    monkeypatch.setattr(bot, "TRANSPORT", telegram.transport())
    monkeypatch.setattr(kit, "CredHub", TelegramHub)
    async with kit_env(dsn, world()) as env:
        await env.add_ck(ALICE)
        await env.add_ck(BOB)
        yield Rig(env=env, telegram=telegram, bot=fake)


def run(dsn: str, monkeypatch: pytest.MonkeyPatch, body: Callable[[Rig], Awaitable[None]]) -> None:
    async def main() -> None:
        async with rig_env(dsn, monkeypatch) as rig:
            await body(rig)

    asyncio.run(main())


# -- the guest's doubles (the delivery's parts the bridge uses, as `tests/platform/runner/modes` has them) -------------


class Guest:
    def __init__(self, env: GuestEnv) -> None:
        self.env = env

    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def orchestrator_telegram(self, session_id: str, text: str, prompt_id: str) -> dict[str, Any]:
        self.env.handed.append((session_id, text))
        self.env.prompt_ids.append(prompt_id)
        if self.env.failures:
            raise self.env.failures.pop(0)
        return {"event_id": self.env.event_id, "scope_seq": len(self.env.handed), "session_id": session_id}

    async def orchestrator_telegram_voice(self, session_id: str, audio: bytes, prompt_id: str) -> dict[str, Any]:
        self.env.voices.append((session_id, audio))
        self.env.prompt_ids.append(prompt_id)
        for action in self.env.during_voice:  # what happens elsewhere while the guest transcribes
            action()
        if self.env.failures:
            raise self.env.failures.pop(0)
        return {"event_id": self.env.event_id, "scope_seq": len(self.env.voices), "session_id": session_id}

    async def orchestrator_telegram_file(
        self, session_id: str, data: bytes, described: Mapping[str, Any], prompt_id: str
    ) -> dict[str, Any]:
        self.env.files.append((session_id, data, dict(described)))
        self.env.prompt_ids.append(prompt_id)
        if self.env.failures:
            raise self.env.failures.pop(0)
        return {"event_id": self.env.event_id, "scope_seq": len(self.env.files), "session_id": session_id}


class GuestEnv:
    """`SessionEnv`'s parts: the store's transaction, a guest client per VM, and what `billing.pause.deferred` reads (no
    model pause, no credit section in the desired state: nothing is deferred)."""

    def __init__(self, pool: Any) -> None:
        self.pool = pool
        self.context: Any = None
        self.desired: dict[str, Any] | None = None
        self.device_kind = "org"
        self.handed: list[tuple[str, str]] = []
        self.voices: list[tuple[str, bytes]] = []
        """The voice messages handed to the guest's voice route (ADR-835), with their audio."""
        self.files: list[tuple[str, bytes, dict[str, Any]]] = []
        """The pictures and files handed to the guest's file route (ADR-908): their bytes and `{name, type, caption,
        album}`."""
        self.prompt_ids: list[str] = []
        self.failures: list[BaseException] = []
        self.during_voice: list[Callable[[], None]] = []
        """Actions run during each voice hand-over, before the guest answers (the hub moving the owner, a `forget`)."""
        self.event_id: object = EVENT

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async with self.pool.connection() as conn:
            yield conn

    async def client(self, _row: Any) -> Guest:
        return Guest(self)


class Deliverer:
    """The delivery's parts: its env, the resumer (its outcome: `resumed`, `retry` or a failure reason; `resumed_state`
    the session's state after it, as `prompts.resume` leaves a `retry` after the guest call `resuming`; `attempts` as
    `Resumer.attempts`, `resume` below), the session lock with the delivery's own
    `wanting` and `wanted`, and the backoff (`backoff` records a session and `backing_off` holds it until the test
    clears `waiting`, the time `Deliverer.not_before` of `prompts.deliver` names)."""

    wanting = deliver.Deliverer.wanting
    """The delivery's own: the lock, counted in `wanted` while waiting for it."""

    def __init__(self, env: GuestEnv, rig: Rig, outcome: str = "resumed", resumed_state: str | None = None) -> None:
        self.env = env
        self.rig = rig
        self.resumer = self
        self.outcome = outcome
        self.resumed_state = resumed_state
        self.resumed: list[str] = []
        self.reasons: list[str | None] = []
        self.locks: dict[str, asyncio.Lock] = {}
        self.wanted: dict[str, int] = {}
        self.backoffs: list[str] = []
        self.waiting: set[str] = set()
        self.attempts: dict[str, int] = {}

    def lock(self, session_id: str) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())

    def backoff(self, session_id: str) -> None:
        self.backoffs.append(session_id)
        self.waiting.add(session_id)

    def backing_off(self, session_id: str) -> bool:
        return session_id in self.waiting

    async def resume(self, session: Any, amend: Any = None, reason: str | None = None) -> str:
        """As `prompts.resume.Resumer.resume`: a `retry` counts an attempt, except a wait for room (outcome
        `vm_full`, answered `retry` and not counted); `resumed` and a failure reason clear the count; `ended` (the
        session ended or is stopping) leaves it, as the real one does. The `resuming` state it leaves keeps `reason` as
        the session's `resume_reason`, which the real journal rule reads (`Rig.agent_ready`)."""
        assert amend is None
        self.resumed.append(session.id)
        self.reasons.append(reason)
        if self.resumed_state is not None:
            async with self.rig.env.pool.connection() as conn:
                await records.update(conn, session.id, state=self.resumed_state, resume_reason=reason)
        if self.outcome == resume_module.VM_FULL:
            return resume_module.RETRY
        if self.outcome == resume_module.RETRY:
            self.attempts[session.id] = self.attempts.get(session.id, 0) + 1
        elif self.outcome != resume_module.ENDED:
            self.attempts.pop(session.id, None)
        return self.outcome


def guest(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    *,
    vm: bool = True,
    current: bool | None = True,
    voice: bool | None = None,
    files: bool | None = None,
    **options: Any,
) -> Deliverer:
    """Install the delivery's doubles for the inbound path; `vm=False`: the session's VM does not run; `current`: the
    VM's golden has the guest change `ADR-706` (None: the real check, which takes the unknown VM of these tests for an
    older guest); `voice`: it has the change `ADR-835` too (None: as `current`); `files`: it has the change `ADR-908`
    too (None: as `current`)."""
    env = GuestEnv(rig.env.pool)
    found = Deliverer(env, rig, **options)
    monkeypatch.setattr(inbound, "deliverer_for", lambda _context: found)

    async def vm_running(_env: Any, _session: Any) -> Any:
        return object() if vm else None

    monkeypatch.setattr(inbound, "vm_running", vm_running)
    if current is not None:

        async def current_guest(_db: Any, _vm_id: str | None, version: Any) -> bool:
            assert version in (inbound.GUEST, inbound.VOICE_GUEST, inbound.FILES_GUEST)
            if version == inbound.VOICE_GUEST and voice is not None:
                return voice
            if version == inbound.FILES_GUEST and files is not None:
                return files
            return current

        monkeypatch.setattr(guest_features, "current_guest", current_guest)
    return found
