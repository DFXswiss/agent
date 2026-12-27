"""The runner's Telegram Bot API client (05-runner.md section 17.8, "Client"): the only code that talks to
`<API_URL>/bot<token>/<method>`.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.

These methods and no other: `getMe` (`get_me`), `getUpdates` (`get_updates`, long polling), `sendMessage`
(`send_message`, plain text or, for the mirror, Telegram HTML: `telegram.markup`; ADR-706 section 5 as amended on
2026-12-10), `sendChatAction` (`send_chat_action`, "typing…" while the orchestrator works), `setMessageReaction`
(`set_message_reaction`, the receipt of a prompt) and `setMyCommands` (`set_my_commands`, the command menu; ADR-706
section 12), `deleteWebhook` (`delete_webhook`, keeping the pending
updates: a webhook set for the bot elsewhere makes every `getUpdates` a `409`, ADR-706 section 6) and `getFile`
(`get_file`, ADR-835: the path of a file a linked account sent); since ADR-993 four more methods for the orchestrator's
questions: `sendPoll` (`send_poll`), `sendMessage` with answer buttons (`send_buttons`), `stopPoll` (`stop_poll`),
`editMessageReplyMarkup` (`remove_buttons`, the buttons taken off) and `answerCallbackQuery` (`answer_callback`); and
the download of such a path (`download`, `GET
<API_URL>/file/bot<token>/<path>`, read with a hard cap: a larger file is `FileTooLarge` and its bytes are not kept;
`Accept-Encoding: identity`, and a bound on the whole download, `DOWNLOAD_MAX_S`). Every method call is a `POST` with a
JSON body through one `httpx.AsyncClient` per bot (`verify=tls_context()`, one TLS context per process; redirects never
followed; no proxy or certificate variables of the environment). The long poll's HTTP timeout is its poll timeout plus
`POLL_MARGIN_S`; it asks only for the update kinds of `ALLOWED_UPDATES`, so the bridge can refuse every other kind.
Every request asks for the bytes as stored (`Accept-Encoding: identity`), and the body of an answer that is no `2xx` is
read as it arrives, never decoded.

The token is checked against `TOKEN_RE` once, kept in the client until `aclose` and used only to build the request URL.
It never reaches an exception (`str`, `repr`, `args`, `__cause__`, `__context__`: a transport error is classified
after its `except` block, so no httpx exception with the URL is chained), a log line or a `repr`. This module
adds a filter to the `httpx` logger, which logs every request URL at INFO: its records that name the Bot API host or a
token are dropped, every other record passes, and no logger's level changes. The `httpcore` loggers name a request's
host and method only, never its URL path with the token, so they need no filter. This module logs only the method, the
HTTP status and the error kind.

Answers are classified into `TelegramError` with a closed `kind`; the client never calls `raise_for_status`:

| Answer | `kind` |
|---|---|
| timeout, connection or protocol error | `unreachable` |
| `400` | `bad_request` |
| `401` (token revoked or unknown) | `unauthorized` |
| `403` (e.g. the bot was blocked by the user) | `forbidden` |
| `409` (another `getUpdates` or a webhook) | `conflict` |
| `429` | `rate_limited` with `retry_after` (below) |
| `5xx` | `server` |
| any other status (also a redirect), a body that is no JSON object, `ok` missing, no `result` | `invalid` |
| a `2xx` whose `result` is not of the form the method returns | `invalid` |

A `2xx` with `ok: false` takes the kind of its `error_code` (`invalid` when it names none of the table), and the code
as its `status`. A `2xx` of `getFile` without a usable `file_path` is `FileUnavailable` (kind `invalid`). `retry_after`
is the body's `parameters.retry_after`, else the `Retry-After` header (`quota.reader.retry_after`: seconds or an HTTP
date), else `DEFAULT_RETRY_AFTER_S`, and at most `MAX_RETRY_AFTER_S`. A body larger than `MAX_BODY_BYTES` is
`invalid`; a `2xx` of `getUpdates` that large is `AnswerTooLarge` (kind `invalid`, with the `update_id` of its first
update when its start names it), and `getUpdates` asks for at most `UPDATE_LIMIT` updates, so that stays rare.
`description` is Telegram's description with everything that looks like a bot token replaced, printable characters
only, at most `MAX_DESCRIPTION_CHARS`.

**Pause** (ADR-706 section 6: a `429` pauses the whole bot): the clients of one bot share one `Pause`
(`TelegramOptions.pause`). A `rate_limited` answer to any of them holds it for its `retry_after`; while it holds, every
call of every client that shares it raises `rate_limited` with the remaining seconds as `retry_after` before any
request, so the poller, the mirror and the fixed texts all wait, whichever of them Telegram answered with `429`;
`paused()` names the seconds it still holds, so a caller can keep its work for later before it starts it.

`split_text` cuts a long text into parts Telegram accepts (`TEXT_MAX_UNITS` UTF-16 code units each); `unparsable` tells
a `400` that refused a text's formatting (Telegram's "can't parse entities") from every other `400`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

import httpx

from agent_runner.httpshare import AsyncClient, tls_context
from agent_runner.quota.reader import retry_after as header_retry_after
from agent_runner.telegram.forms import TOKEN_PATTERN

API_HOST = "api.telegram.org"
API_URL = f"https://{API_HOST}"
METHODS = frozenset(
    {
        "getMe",
        "getUpdates",
        "sendMessage",
        "sendChatAction",
        "setMessageReaction",
        "setMyCommands",
        "deleteWebhook",
        "getFile",
        "sendPoll",
        "stopPoll",
        "editMessageReplyMarkup",
        "answerCallbackQuery",
    }
)
"""The Bot API methods this client can call; there is no other."""
CALLBACK_PREFIX = "a:"
"""The start of a button's `callback_data` (`send_buttons`): `a:<index of the option>`."""
CALLBACK_TEXT_MAX = 200
"""Telegram's bound of the notice of `answerCallbackQuery` (0-200 characters)."""
FILE_MAX_BYTES = 20 * 1024 * 1024
"""Telegram's own bound of a file a bot may download (the Bot API's 20 MB; below `attachment.MAX_BYTES`, so the bound
of a prompt's file is Telegram's, ADR-835 section 5): `download` reads at most this many bytes."""
DOWNLOAD_TIMEOUT_S = 120.0
"""Timeout of each step of a download (connect, every read): httpx's timeouts bound each read, not the whole
download."""
DOWNLOAD_MAX_S = 180.0
"""The whole download from the request to its last byte (`unreachable` beyond it): a file of `FILE_MAX_BYTES` at about
1 Mbit/s, so a server that sends a byte now and then cannot hold the bridge for `DOWNLOAD_TIMEOUT_S` per read."""
FILE_ID_MAX_CHARS = 256
"""The longest `file_id` this client asks for (Telegram's are under 100 characters)."""
FILE_PATH_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}){0,3}")
"""A `file_path` of `getFile` (`voice/file_7.oga`): plain segments without `..` or a leading dot, so it names a file
below the bot's download path and nothing else."""
ALLOWED_UPDATES = ("message", "edited_message", "poll_answer", "callback_query")
"""The update kinds the long poll asks for: a `message` carries a text, a voice message or a file (ADR-706 step 1,
ADR-835 step 2), and an `edited_message` gets the text-only answer; a `poll_answer` (a vote in a poll the bot sent) and
a `callback_query` (a press of one of its answer buttons) answer a question of the orchestrator (ADR-993). No
`channel_post`: a channel never reaches the orchestrator, so asking for it would only fetch what is refused; one that
arrives anyway is refused by `inbound.classify` like every other kind."""
USER_AGENT = "agent-runner"
TIMEOUT_S = 30.0
"""Timeout of a method call (`TelegramOptions.timeout`): of `getMe`, `sendMessage` and `deleteWebhook` per phase of the
request (connect, write, each read), and of `getFile` as a whole; not of `getUpdates` (its poll timeout and
`POLL_MARGIN_S`) or the download (`DOWNLOAD_TIMEOUT_S`, `DOWNLOAD_MAX_S`)."""
POLL_MARGIN_S = 10.0
"""What the HTTP timeout of a long poll adds to its poll timeout."""
MAX_POLL_TIMEOUT_S = 50
"""Upper bound of the poll timeout `get_updates` accepts."""
MAX_BODY_BYTES = 4 * 1024 * 1024
"""Upper bound of an answer (4 MiB)."""
UPDATE_LIMIT = 20
"""The most updates one `getUpdates` asks for (`limit`; Telegram's default is 100), so the worst case of a long poll
stays well below `MAX_BODY_BYTES`: a text of `TEXT_MAX_UNITS` (4096) UTF-16 code units, each escaped as `\\uXXXX`
(6 bytes), is about 24 KiB of JSON; a reply carries the replied-to message with its own text, and the entities (at most
100 per text, under 100 bytes each) add about 10 KiB per text - about 70 KiB per update, so 20 updates are about
1.4 MiB. An answer over the cap all the same is `AnswerTooLarge`, which the bridge asks again for one update."""
PREFIX_BYTES = 1024
"""How much of an answer over `MAX_BODY_BYTES` is kept to read the `update_id` of its first update."""
_UPDATE_ID_RE = re.compile(rb'"update_id"\s*:\s*([0-9]{1,19})')
TEXT_MAX_UNITS = 4096
"""Telegram's bound of one message text, in UTF-16 code units."""
DEFAULT_RETRY_AFTER_S = 30.0
MAX_RETRY_AFTER_S = 3600.0
MAX_DESCRIPTION_CHARS = 300
TOKEN_RE = re.compile(f"^{TOKEN_PATTERN}$")
"""A bot token: the bot's numeric ID (group 1), a colon and the secret - the bounds of the record's contract
(`contracts/credentials/telegram_bot.json`), the agent tool and the web client; the one pattern of the runner."""
TOKEN_LIKE_RE = re.compile(r"[0-9]{3,}:[A-Za-z0-9_-]{20,}")
"""Anything in a description that looks like a bot token."""
REDACTED = "[redacted]"
KINDS = frozenset(
    {"rate_limited", "unauthorized", "forbidden", "conflict", "bad_request", "server", "unreachable", "invalid"}
)
_STATUS_KINDS = {400: "bad_request", 401: "unauthorized", 403: "forbidden", 409: "conflict", 429: "rate_limited"}
_PARAGRAPH, _LINE, _SPACE = "\n\n", "\n", " "

logger = logging.getLogger(__name__)


_TOKEN_ANYWHERE = re.compile(TOKEN_PATTERN)


class _NoBotApiRecords(logging.Filter):
    """Drops the records of the `httpx` logger that name the Bot API host or a token (httpx logs the request URL,
    with the token, at INFO); every other record passes, and no logger's level changes. A logger's filter runs only
    for the records logged to that logger itself, and httpx logs to `httpx`, so the filter sits there."""

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        return API_HOST not in text and _TOKEN_ANYWHERE.search(text) is None


logging.getLogger("httpx").addFilter(_NoBotApiRecords())


class TelegramError(Exception):
    """A refused or failed Bot API request: closed `kind`, `retry_after` seconds of `rate_limited` and Telegram's
    `description` without anything that looks like a token, and the `status` of a refusal - its HTTP status, or the
    `error_code` of a `2xx` with `ok: false` (None for a failure without one): a `404` of `getFile` or of a download is
    `invalid` like any other unknown status, and only its status tells it apart (`inbound._audio`). `args` holds the
    kind only."""

    def __init__(
        self, kind: str, retry_after: float | None = None, description: str | None = None, status: int | None = None
    ) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown Telegram error kind: {kind!r}")
        super().__init__(kind)
        self.kind = kind
        self.retry_after = retry_after
        self.description = description
        self.status = status


class AnswerTooLarge(TelegramError):
    """A `2xx` answer of `getUpdates` larger than `MAX_BODY_BYTES` (kind `invalid` for every caller that does not tell
    it apart): `first_update_id` is the `update_id` of its first update, read from its first `PREFIX_BYTES` bytes
    (Telegram writes `update_id` first), or None when it is not there."""

    def __init__(self, first_update_id: int | None) -> None:
        super().__init__("invalid", description="answer_too_large")
        self.first_update_id = first_update_id


class FileTooLarge(TelegramError):
    """A file larger than the bound of `download` (kind `bad_request`, as Telegram's own refusal of a file over its
    limit): its bytes were not kept."""

    def __init__(self) -> None:
        super().__init__("bad_request", description="file_too_large")


class FileUnavailable(TelegramError):
    """A `2xx` of `getFile` without a usable `file_path` (none, or not of `FILE_PATH_RE`; kind `invalid` for every
    caller that does not tell it apart): Telegram names no file this client may download, so asking again gives the
    same answer (`inbound._audio` answers it as a file Telegram will not give)."""

    def __init__(self) -> None:
        super().__init__("invalid", description="file_unavailable")


@dataclass(frozen=True)
class File:
    """The answer of `getFile`: the path to download and the size Telegram names (None when it names none)."""

    path: str
    size: int | None


@dataclass(frozen=True)
class Sent:
    """A message with a question the bot sent (`send_poll`, `send_buttons`): its ID, its `date` (Unix seconds) and the
    poll's ID (None for buttons)."""

    message_id: int
    date: int
    poll_id: str | None


def _sent(result: object) -> tuple[int, int] | None:
    """The `message_id` and `date` of a sent message, None for another form."""
    if not isinstance(result, dict):
        return None
    message_id, date = integer(result.get("message_id")), integer(result.get("date"))
    return None if message_id is None or date is None or date < 0 else (message_id, date)


@dataclass(frozen=True)
class _TooLarge:
    """The start of a body larger than `MAX_BODY_BYTES` (`_exchange`)."""

    prefix: bytes


@dataclass(frozen=True)
class Bot:
    """The answer of `getMe`."""

    id: int
    username: str
    is_bot: bool


@dataclass
class Pause:
    """One bot's pause after a `429` (module docstring): no request until `until` on the monotonic `clock`."""

    clock: Callable[[], float] = time.monotonic
    until: float = 0.0

    def remaining(self) -> float:
        """Seconds until the bot may call Telegram again (0: now)."""
        return max(0.0, self.until - self.clock())

    def hold(self, seconds: float) -> None:
        """Pause the bot for `seconds` from now; an end further away stays."""
        self.until = max(self.until, self.clock() + seconds)


@dataclass(frozen=True)
class TelegramOptions:
    """The HTTP transport (None: the network), the timeouts, the wall clock that reads an HTTP date of `Retry-After`
    (test injection) and the bot's shared `Pause` (None: none)."""

    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = TIMEOUT_S
    poll_margin: float = POLL_MARGIN_S
    wall: Callable[[], float] = time.time
    pause: Pause | None = None


def units(text: str) -> int:
    """The length of `text` in UTF-16 code units, as Telegram counts it: a character outside the BMP counts 2."""
    return len(text) + sum(1 for char in text if ord(char) > 0xFFFF)


def cut_at(window: str) -> int:
    """Where to end a part that is at most `window`: after the last blank line, else after the last line break, else
    after the last space, each only when text comes before it; else the whole window (a hard cut)."""
    for separator in (_PARAGRAPH, _LINE, _SPACE):
        index = window.rfind(separator)
        if index > 0 and window[:index].strip():
            return index + len(separator)
    return len(window)


def split_text(text: str, limit: int = TEXT_MAX_UNITS) -> list[str]:
    """`text` in parts of at most `limit` UTF-16 code units, in order. A part ends preferably after a blank line, then
    after a line break, then after a space, else at the limit; a character is never cut (no surrogate pair is split),
    no part is empty, and an empty text has no part. A part of whitespace only - a stretch of whitespace longer than the
    limit, or whitespace left over after the last cut - is left out: Telegram refuses it (`400`) and it shows nothing.
    Joined, the parts give `text` less those parts."""
    if limit < 2:
        raise ValueError("the limit must hold a character outside the BMP")
    parts: list[str] = []
    rest = text
    while units(rest) > limit:
        used = end = 0
        while used + units(rest[end]) <= limit:
            used += units(rest[end])
            end += 1
        cut = cut_at(rest[:end])
        parts.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        parts.append(rest)
    return [part for part in parts if not part.isspace()]


_UNPARSABLE_RE = re.compile(r"can't parse entities|parse entities|find end of the entity", re.IGNORECASE)
"""Telegram's description of a `400` that refused the formatting of a text, not the text itself (OpenClaw's
`PARSE_ERR_RE`, `rich-plain-fallback.ts`)."""


def unparsable(error: TelegramError) -> bool:
    """Telegram refused a message's formatting (`400` "can't parse entities"): the same text goes again without a parse
    mode (`mirror.send`)."""
    return error.kind == "bad_request" and _UNPARSABLE_RE.search(error.description or "") is not None


def _redacted(description: object, token: str) -> str | None:
    if not isinstance(description, str):
        return None
    clean = TOKEN_LIKE_RE.sub(REDACTED, description.replace(token, REDACTED))
    return "".join(char for char in clean if char.isprintable())[:MAX_DESCRIPTION_CHARS]


def integer(value: object) -> int | None:
    """`value` when it is a JSON integer (not a boolean), else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def integer_text(value: str | None) -> int | None:
    """The whole number a header names (`Content-Length`: ASCII digits only), else None."""
    return int(value) if value is not None and value.isascii() and value.isdigit() else None


def _status_kind(code: object) -> str:
    number = integer(code)
    if number is None:
        return "invalid"
    if 500 <= number <= 599:
        return "server"
    return _STATUS_KINDS.get(number, "invalid")


class TelegramClient:
    """One bot's requests to the Bot API; close it with `aclose` or `async with`."""

    def __init__(self, token: str, options: TelegramOptions | None = None) -> None:
        if not TOKEN_RE.fullmatch(token):
            raise ValueError("not a Telegram bot token")
        self._token: str | None = token
        self.bot_id = int(token.split(":", 1)[0])
        """The bot's ID: the token's numeric prefix (the credential's `bot_id`)."""
        self._options = options or TelegramOptions()
        self._client = AsyncClient(
            transport=self._options.transport,
            follow_redirects=False,
            timeout=self._options.timeout,
            trust_env=False,
            # every request asks for the bytes as stored: an error body is read raw (`_raw`) and so stays readable
            headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "identity"},
            verify=tls_context(trust_env=False),  # one per process, not one per client (HOT-63)
        )

    def __repr__(self) -> str:
        return f"TelegramClient(bot_id={self.bot_id})"

    def paused(self) -> float:
        """Seconds the bot's shared `Pause` still holds (0: none, or no pause shared): every call raises `rate_limited`
        until then (module docstring), so a caller can keep its work for later before it starts it."""
        pause = self._options.pause
        return 0.0 if pause is None else pause.remaining()

    async def aclose(self) -> None:
        self._token = None
        await self._client.aclose()

    async def __aenter__(self) -> TelegramClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def get_me(self) -> Bot:
        """The bot of the token (`getMe`); `is_bot` as Telegram says it, the caller refuses an account that is none."""
        result = await self._call("getMe", None, self._options.timeout)
        if not isinstance(result, dict):
            raise TelegramError("invalid")
        bot_id, username, is_bot = integer(result.get("id")), result.get("username"), result.get("is_bot")
        if bot_id is None or not isinstance(username, str) or not username or not isinstance(is_bot, bool):
            raise TelegramError("invalid")
        return Bot(id=bot_id, username=username, is_bot=is_bot)

    async def get_updates(self, offset: int | None, timeout: int, limit: int = UPDATE_LIMIT) -> list[dict[str, Any]]:
        """The next updates after confirming those below `offset` (`getUpdates`, long polling for `timeout` seconds,
        at most `limit` updates, only `ALLOWED_UPDATES`); every update is an object with an integer `update_id`. An
        answer over `MAX_BODY_BYTES` is `AnswerTooLarge`."""
        if not 0 <= timeout <= MAX_POLL_TIMEOUT_S:
            raise ValueError(f"the poll timeout must be 0 to {MAX_POLL_TIMEOUT_S} seconds")
        if not 1 <= limit <= UPDATE_LIMIT:
            raise ValueError(f"the limit must be 1 to {UPDATE_LIMIT} updates")
        params: dict[str, object] = {"timeout": timeout, "limit": limit, "allowed_updates": list(ALLOWED_UPDATES)}
        if offset is not None:
            params["offset"] = offset
        result = await self._call("getUpdates", params, timeout + self._options.poll_margin)
        if not isinstance(result, list):
            raise TelegramError("invalid")
        updates: list[dict[str, Any]] = []
        for update in result:
            if not isinstance(update, dict) or integer(update.get("update_id")) is None:
                raise TelegramError("invalid")
            updates.append(update)
        return updates

    async def delete_webhook(self) -> None:
        """Remove the bot's webhook (`deleteWebhook` without `drop_pending_updates`: Telegram keeps the updates for the
        next `getUpdates`)."""
        result = await self._call("deleteWebhook", {"drop_pending_updates": False}, self._options.timeout)
        if result is not True:
            raise TelegramError("invalid")

    async def send_message(self, chat_id: int, text: str, *, html: bool = False, reply_to: int = 0) -> int:
        """Send `text` (`sendMessage`): as plain text, or with `html` as Telegram HTML (`parse_mode` `HTML`, the
        mirror's `telegram.markup`); the message's ID. A text that is empty or longer than `TEXT_MAX_UNITS` UTF-16 code
        units is refused before any request (`split_text` and `markup.parts` cut it). No link preview: Telegram would
        fetch every address of the text (turning it on is an open decision of the owner, ADR-706 section 11). With
        `reply_to` (a message ID of the chat) the text replies to that message (`reply_parameters`), and is sent all the
        same when that message is gone (`allow_sending_without_reply`)."""
        if not text or units(text) > TEXT_MAX_UNITS:
            raise ValueError(f"a message text has 1 to {TEXT_MAX_UNITS} UTF-16 code units")
        # `link_preview_options` replaces the deprecated `disable_web_page_preview` (Bot API 7.0)
        params: dict[str, object] = {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
        if html:
            params["parse_mode"] = "HTML"
        if reply_to > 0:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        result = await self._call("sendMessage", params, self._options.timeout)
        message_id = integer(result.get("message_id")) if isinstance(result, dict) else None
        if message_id is None:
            raise TelegramError("invalid")
        return message_id

    async def send_chat_action(self, chat_id: int) -> None:
        """Show "typing…" in the chat (`sendChatAction` with the action `typing`): Telegram shows it for about five
        seconds, or until the bot's next message arrives there."""
        result = await self._call("sendChatAction", {"chat_id": chat_id, "action": "typing"}, self._options.timeout)
        if result is not True:
            raise TelegramError("invalid")

    async def set_message_reaction(self, chat_id: int, message_id: int, emoji: str | None) -> None:
        """Put the reaction `emoji` on a message of the chat, or take the bot's reaction off it (None;
        `setMessageReaction`, ADR-706 section 12: the receipt of a prompt the orchestrator took)."""
        reaction: list[dict[str, str]] = [] if emoji is None else [{"type": "emoji", "emoji": emoji}]
        params = {"chat_id": chat_id, "message_id": message_id, "reaction": reaction}
        result = await self._call("setMessageReaction", params, self._options.timeout)
        if result is not True:
            raise TelegramError("invalid")

    async def set_my_commands(self, commands: Sequence[tuple[str, str]], language: str | None) -> None:
        """The bot's command menu (`setMyCommands`, ADR-706 section 12): `(command, description)` pairs, for the
        language code `language`, or for every language without its own menu (None)."""
        params: dict[str, object] = {"commands": [{"command": name, "description": text} for name, text in commands]}
        if language is not None:
            params["language_code"] = language
        result = await self._call("setMyCommands", params, self._options.timeout)
        if result is not True:
            raise TelegramError("invalid")

    async def send_poll(self, chat_id: int, question: str, options: Sequence[str]) -> Sent:
        """Send a poll (`sendPoll`, ADR-993): not anonymous, so Telegram names the voter of each answer
        (`poll_answer`), and one answer per voter; the message's ID and date and the poll's ID. The bounds of the
        question and the options are the caller's (`questionform.checked`)."""
        params: dict[str, object] = {
            "chat_id": chat_id,
            "question": question,
            "options": [{"text": option} for option in options],
            "is_anonymous": False,
            "type": "regular",
            "allows_multiple_answers": False,
        }
        result = await self._call("sendPoll", params, self._options.timeout)
        found = _sent(result)
        poll = result.get("poll") if isinstance(result, dict) else None
        poll_id = poll.get("id") if isinstance(poll, dict) else None
        if found is None or not isinstance(poll_id, str) or not poll_id:
            raise TelegramError("invalid")
        return Sent(found[0], found[1], poll_id)

    async def send_buttons(self, chat_id: int, text: str, labels: Sequence[str]) -> Sent:
        """Send `text` with one answer button per label, one per row (`sendMessage` with an inline keyboard, ADR-993):
        a press comes back as a `callback_query` with the data `a:<index>` (`CALLBACK_PREFIX`); the message's ID and
        date. Plain text: the text is the question's title as the orchestrator wrote it."""
        if not text or units(text) > TEXT_MAX_UNITS:
            raise ValueError(f"a message text has 1 to {TEXT_MAX_UNITS} UTF-16 code units")
        keyboard = [
            [{"text": label, "callback_data": f"{CALLBACK_PREFIX}{index}"}] for index, label in enumerate(labels)
        ]
        params: dict[str, object] = {
            "chat_id": chat_id,
            "text": text,
            "link_preview_options": {"is_disabled": True},
            "reply_markup": {"inline_keyboard": keyboard},
        }
        found = _sent(await self._call("sendMessage", params, self._options.timeout))
        if found is None:
            raise TelegramError("invalid")
        return Sent(found[0], found[1], None)

    async def stop_poll(self, chat_id: int, message_id: int) -> None:
        """Close a poll the bot sent (`stopPoll`): nobody can vote in it any more."""
        result = await self._call("stopPoll", {"chat_id": chat_id, "message_id": message_id}, self._options.timeout)
        if not isinstance(result, dict):
            raise TelegramError("invalid")

    async def remove_buttons(self, chat_id: int, message_id: int) -> None:
        """Take the answer buttons off a message the bot sent (`editMessageReplyMarkup` without a markup)."""
        params = {"chat_id": chat_id, "message_id": message_id}
        result = await self._call("editMessageReplyMarkup", params, self._options.timeout)
        if result is not True and not isinstance(result, dict):
            raise TelegramError("invalid")

    async def answer_callback(self, callback_id: str, text: str | None) -> None:
        """Answer a button press (`answerCallbackQuery`): the person's app stops waiting and shows `text` briefly (None:
        nothing), cut at `CALLBACK_TEXT_MAX` characters."""
        params: dict[str, object] = {"callback_query_id": callback_id}
        if text:
            params["text"] = text[:CALLBACK_TEXT_MAX]
        result = await self._call("answerCallbackQuery", params, self._options.timeout)
        if result is not True:
            raise TelegramError("invalid")

    async def get_file(self, file_id: str) -> File:
        """The path and size of a file a message names (`getFile`); an answer without a path of `FILE_PATH_RE` is
        `FileUnavailable` (kind `invalid`). The whole call is bounded by the options' `timeout` (not only each of its
        reads): one not done within it is `unreachable`, so `getFile`, `DOWNLOAD_MAX_S` and the guest link's voice
        timeout bound the time a voice message holds the poller."""
        if not file_id or len(file_id) > FILE_ID_MAX_CHARS:
            raise ValueError("not a Telegram file ID")
        result: object = None
        timed_out = False
        try:
            async with asyncio.timeout(self._options.timeout):
                result = await self._call("getFile", {"file_id": file_id}, self._options.timeout)
        except TimeoutError:
            timed_out = True
        if timed_out:  # raised outside the handler: no chained exception
            logger.info("telegram getFile: unreachable")
            raise TelegramError("unreachable")
        path = result.get("file_path") if isinstance(result, dict) else None
        if not isinstance(path, str) or FILE_PATH_RE.fullmatch(path) is None:
            raise FileUnavailable
        size = integer(cast(dict[str, Any], result).get("file_size"))
        return File(path=path, size=size if size is not None and size >= 0 else None)

    async def download(self, path: str, limit: int = FILE_MAX_BYTES) -> bytes:
        """The bytes of a file `get_file` named, at most `limit` of them: a larger file is `FileTooLarge` (refused by
        its `Content-Length` before any of its body is read, else its bytes are dropped as they arrive), an empty one
        `invalid`, one not complete within `DOWNLOAD_MAX_S` `unreachable`.
        It asks for the bytes as stored (`Accept-Encoding: identity`) and takes only them: an answer with any other
        `Content-Encoding` is `invalid` before its body is read (`_exchange`), so nothing is decoded and the cap counts
        what arrives.
        An error answer is read up to `MAX_BODY_BYTES` only. The bot's pause and the error kinds are those of a method
        call (module docstring); the URL, which holds the token, never leaves `_exchange`."""
        if FILE_PATH_RE.fullmatch(path) is None:
            raise ValueError("not a Telegram file path")
        if self._token is None:
            raise RuntimeError("the Telegram client is closed")
        token = self._token
        self._check_pause("download")
        url = f"{API_URL}/file/bot{token}/{path}"
        request = self._client.build_request(
            "GET", url, timeout=DOWNLOAD_TIMEOUT_S, headers={"Accept-Encoding": "identity"}
        )
        try:
            async with asyncio.timeout(DOWNLOAD_MAX_S):
                answer = await self._exchange(request, limit, identity_only=True)
        except TimeoutError:
            answer = None
        if answer is None:
            logger.info("telegram download: unreachable")
            raise TelegramError("unreachable")
        status, headers, raw = answer
        if 200 <= status <= 299:
            if not _identity(headers):
                logger.info("telegram download: encoded answer")
                raise TelegramError("invalid")
            if isinstance(raw, _TooLarge):
                logger.info("telegram download: file too large")
                raise FileTooLarge
            if not raw:
                raise TelegramError("invalid")
            logger.debug("telegram download: status %s", status)
            return raw
        error = self._refusal(status, headers, _object(None if isinstance(raw, _TooLarge) else raw), token)
        logger.info("telegram download: status %s, %s", status, error.kind)
        self._pause_for(error)
        try:
            raise error
        finally:  # no cycle with its traceback (`GitHubClient._ask`)
            del error

    def _check_pause(self, method: str) -> None:
        left = self.paused()
        if left > 0:  # the bot is paused after a `429` (module docstring): no request
            logger.info("telegram %s: paused", method)
            raise TelegramError("rate_limited", retry_after=left)

    def _pause_for(self, error: TelegramError) -> None:
        pause = self._options.pause
        if pause is not None and error.retry_after is not None:  # `rate_limited`, the only kind with a `retry_after`
            pause.hold(error.retry_after)

    async def _call(self, method: str, params: Mapping[str, object] | None, timeout: float) -> object:
        """One method call and its `result` (module docstring)."""
        if method not in METHODS:
            raise ValueError(f"not a method of this client: {method!r}")
        if self._token is None:
            raise RuntimeError("the Telegram client is closed")
        token = self._token
        self._check_pause(method)
        content = None if params is None else dict(params)
        request = self._client.build_request("POST", f"{API_URL}/bot{token}/{method}", json=content, timeout=timeout)
        answer = await self._exchange(request, MAX_BODY_BYTES)
        if answer is None:
            logger.info("telegram %s: unreachable", method)
            raise TelegramError("unreachable")
        status, headers, raw = answer
        if isinstance(raw, _TooLarge) and method == "getUpdates" and 200 <= status <= 299:
            logger.info("telegram %s: answer too large", method)
            found = _UPDATE_ID_RE.search(raw.prefix)
            raise AnswerTooLarge(int(found.group(1)) if found is not None else None)
        body = _object(None if isinstance(raw, _TooLarge) else raw)
        if 200 <= status <= 299 and body is not None and body.get("ok") is True and "result" in body:
            logger.debug("telegram %s: status %s", method, status)
            return body["result"]
        error = self._refusal(status, headers, body, token)
        logger.info("telegram %s: status %s, %s", method, status, error.kind)
        self._pause_for(error)
        try:
            raise error
        finally:
            del error

    async def _exchange(
        self, request: httpx.Request, cap: int, *, identity_only: bool = False
    ) -> tuple[int, httpx.Headers, bytes | _TooLarge] | None:
        """The status, headers and body of one request (`_TooLarge` with the body's start: larger than `cap`, or than
        `MAX_BODY_BYTES` for an answer that is no `2xx`, whatever `cap` says); None when the request failed in
        transport. `identity_only` (a download): a `2xx` with a `Content-Encoding` other than identity is answered with
        an empty body and nothing of it is read, so no decoder ever runs and the cap counts the bytes as they arrive; a
        `2xx` whose `Content-Length` names more than `cap` is `_TooLarge` before any of its body is read. An answer that
        is no `2xx` is read raw (`_raw`): never decoded, so no decoder runs on an error body and its bound counts the
        bytes that arrive (every request asks for the bytes as stored, so a description stays readable). The httpx
        exception, which holds the URL, ends inside this function. The chunks are kept as they arrive and joined once at
        the end: a download of up to `FILE_MAX_BYTES` is copied once, not grown in a buffer and copied again; of an
        answer over its bound only the chunks that hold its prefix are joined (`_prefix`)."""
        try:
            response = await self._client.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                success = 200 <= response.status_code <= 299
                if identity_only and success and not _identity(response.headers):
                    return response.status_code, response.headers, b""
                named = integer_text(response.headers.get("content-length"))
                if identity_only and success and named is not None and named > cap:
                    return response.status_code, response.headers, _TooLarge(b"")
                bound = cap if success else min(cap, MAX_BODY_BYTES)
                async for chunk in response.aiter_bytes() if success else _raw(response):
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > bound:
                        return response.status_code, response.headers, _TooLarge(_prefix(chunks))
                return response.status_code, response.headers, b"".join(chunks)
            finally:
                await response.aclose()
        except httpx.HTTPError:
            return None

    def _refusal(self, status: int, headers: httpx.Headers, body: dict[str, Any] | None, token: str) -> TelegramError:
        """The error of an answer that is no result: a `2xx` with `ok: false` takes the kind and the status of its
        `error_code` (`TelegramError.status`), every other answer those of its HTTP status."""
        if 200 <= status <= 299:
            code = integer(body.get("error_code")) if body is not None and body.get("ok") is False else None
            kind = _status_kind(code)
            status = code if code is not None else status
        else:
            kind = _status_kind(status)
        description = _redacted(body.get("description"), token) if body is not None else None
        wait = self._retry_after(headers, body) if kind == "rate_limited" else None
        return TelegramError(kind, retry_after=wait, description=description, status=status)

    def _retry_after(self, headers: httpx.Headers, body: dict[str, Any] | None) -> float:
        parameters = body.get("parameters") if body is not None else None
        named = integer(parameters.get("retry_after")) if isinstance(parameters, dict) else None
        if named is not None and named > 0:
            seconds = float(named)
        else:
            seconds = header_retry_after(headers.get("retry-after"), self._options.wall()) or DEFAULT_RETRY_AFTER_S
        return min(seconds, MAX_RETRY_AFTER_S)


def _prefix(chunks: list[bytes]) -> bytes:
    """The first `PREFIX_BYTES` of a body that arrived in `chunks` (`_TooLarge`), joined from only the chunks that hold
    them: an answer over a download's cap of up to `FILE_MAX_BYTES` is never copied whole for a prefix of 1 KiB."""
    taken: list[bytes] = []
    size = 0
    for chunk in chunks:
        if size >= PREFIX_BYTES:
            break
        taken.append(chunk)
        size += len(chunk)
    return b"".join(taken)[:PREFIX_BYTES]


async def _raw(response: httpx.Response) -> AsyncIterator[bytes]:
    """The body of `response` as it arrives, never decoded (`_exchange`). A response httpx read already when it was
    built - its own responses made with their content, as a transport double returns them - has only its content
    left to give."""
    if response.is_stream_consumed:
        yield response.content
        return
    async for chunk in response.aiter_raw():
        yield chunk


def _identity(headers: httpx.Headers) -> bool:
    """Whether an answer's body is the bytes as stored: no `Content-Encoding`, or identity (`download`)."""
    return headers.get("content-encoding", "").strip().lower() in ("", "identity")


def _object(raw: bytes | None) -> dict[str, Any] | None:
    """The answer's JSON object; None for a body that is too large, not JSON or no object."""
    if raw is None:
        return None
    try:
        found = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None
