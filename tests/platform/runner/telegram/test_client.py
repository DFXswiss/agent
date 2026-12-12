"""U-RUN-telegram: the runner's Telegram Bot API client (05-runner.md section 17.8) against `httpx.MockTransport` -
every answer form of the three methods, the closed error kinds, `Retry-After`, the token canary in exceptions and logs,
the method set and `split_text`."""

from __future__ import annotations

import ast
import asyncio
import email.utils
import json
import logging
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_runner import httpshare
from agent_runner.telegram import client as client_module
from agent_runner.telegram.client import (
    ALLOWED_UPDATES,
    DEFAULT_RETRY_AFTER_S,
    MAX_BODY_BYTES,
    MAX_DESCRIPTION_CHARS,
    MAX_RETRY_AFTER_S,
    METHODS,
    POLL_MARGIN_S,
    REDACTED,
    TEXT_MAX_UNITS,
    UPDATE_LIMIT,
    AnswerTooLarge,
    Bot,
    Pause,
    TelegramClient,
    TelegramError,
    TelegramOptions,
    split_text,
    units,
)

TOKEN = "123456789:FAKE-test-token-not-real-000000000000"
SECRET = TOKEN.split(":", 1)[1]
NOW = 1_800_000_000.0
BOT = {"id": 123456789, "is_bot": True, "first_name": "Orchestrator", "username": "example_orchestrator_bot"}
Answer = httpx.Response | type[httpx.RequestError]
TRANSPORT_ERRORS: list[type[httpx.RequestError]] = [
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.RemoteProtocolError,
]


class Telegram:
    """A fake Bot API: answers each request with the next answer (a response, or a transport error raised with the
    request URL in its message, as httpx does) and keeps the requests."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, httpx.Response):
            return answer
        raise answer(f"failed: {request.url}", request=request)

    def body(self, index: int = 0) -> Any:
        content = self.requests[index].content
        return json.loads(content) if content else None


def ok(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def refused(
    status: int,
    *,
    code: object = None,
    description: object = "Bad Request: something",
    parameters: object = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    body: dict[str, object] = {"ok": False, "error_code": status if code is None else code, "description": description}
    if parameters is not None:
        body["parameters"] = parameters
    return httpx.Response(status, json=body, headers=headers)


def call[T](telegram: Telegram, action: Callable[[TelegramClient], Awaitable[T]]) -> T:
    async def body() -> T:
        options = TelegramOptions(transport=httpx.MockTransport(telegram), wall=lambda: NOW)
        async with TelegramClient(TOKEN, options) as client:
            return await action(client)

    return asyncio.run(body())


def assert_clean(error: BaseException) -> None:
    """The canary: neither the token's secret nor the API host in the exception, its arguments, attributes or chain."""
    assert error.__cause__ is None
    assert error.__context__ is None
    for text in (str(error), repr(error), repr(error.args), repr(vars(error))):
        assert SECRET not in text
        assert "api.telegram.org" not in text


def failure(telegram: Telegram, action: Callable[[TelegramClient], Awaitable[object]]) -> TelegramError:
    with pytest.raises(TelegramError) as caught:
        call(telegram, action)
    assert_clean(caught.value)
    return caught.value


def get_me(client: TelegramClient) -> Awaitable[Bot]:
    return client.get_me()


def poll(client: TelegramClient) -> Awaitable[list[dict[str, Any]]]:
    return client.get_updates(None, 0)


def send(client: TelegramClient) -> Awaitable[int]:
    return client.send_message(42, "hello")


@pytest.fixture(autouse=True)
def logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Every test runs with root logging at DEBUG; no captured line holds the token or the URL."""
    caplog.set_level(logging.DEBUG)
    yield caplog
    for record in caplog.records:
        assert SECRET not in record.getMessage()
        assert "api.telegram.org" not in record.getMessage()
    assert SECRET not in caplog.text


# --- the three methods -------------------------------------------------------------------------------------------


def test_get_me_posts_to_the_bot_url_and_returns_the_bot() -> None:
    telegram = Telegram(ok(BOT))
    assert call(telegram, get_me) == Bot(id=123456789, username="example_orchestrator_bot", is_bot=True)
    (request,) = telegram.requests
    assert (request.method, request.url.scheme, request.url.host) == ("POST", "https", "api.telegram.org")
    assert request.url.path == f"/bot{TOKEN}/getMe"
    assert request.content == b""
    assert request.headers["user-agent"] == "agent-runner"
    assert request.extensions["timeout"]["read"] == 30.0


def test_get_me_of_a_non_bot_is_returned_as_telegram_says_it() -> None:
    bot = call(Telegram(ok({**BOT, "is_bot": False})), get_me)
    assert bot.is_bot is False


@pytest.mark.parametrize(
    "result",
    [
        "a bot",
        {**BOT, "id": True},
        {**BOT, "id": "123456789"},
        {**BOT, "username": ""},
        {key: value for key, value in BOT.items() if key != "username"},
        {**BOT, "is_bot": "yes"},
    ],
)
def test_get_me_with_a_result_of_the_wrong_form_is_invalid(result: object) -> None:
    assert failure(Telegram(ok(result)), get_me).kind == "invalid"


def test_get_updates_long_polls_after_the_offset_for_the_allowed_kinds_only() -> None:
    updates = [{"update_id": 8, "message": {"message_id": 1, "chat": {"id": 42}, "text": "hi"}}]
    telegram = Telegram(ok(updates))
    assert call(telegram, lambda client: client.get_updates(7, 25)) == updates
    expected = {
        "timeout": 25,
        "limit": UPDATE_LIMIT,
        "allowed_updates": ["message", "edited_message", "poll_answer", "callback_query"],
        "offset": 7,
    }
    assert telegram.body() == expected
    assert UPDATE_LIMIT == 20
    # no `channel_post`: it would only be refused (`inbound.classify` still refuses one a server sends anyway); a vote
    # and a press answer a question of the orchestrator (ADR-993)
    assert list(ALLOWED_UPDATES) == ["message", "edited_message", "poll_answer", "callback_query"]
    timeouts = telegram.requests[0].extensions["timeout"]
    assert timeouts == dict.fromkeys(("connect", "read", "write", "pool"), 25 + POLL_MARGIN_S)
    assert telegram.requests[0].url.path == f"/bot{TOKEN}/getUpdates"


def test_get_updates_without_offset_and_an_empty_list() -> None:
    telegram = Telegram(ok([]))
    assert call(telegram, poll) == []
    assert telegram.body() == {"timeout": 0, "limit": UPDATE_LIMIT, "allowed_updates": list(ALLOWED_UPDATES)}


@pytest.mark.parametrize("limit", [0, UPDATE_LIMIT + 1])
def test_get_updates_refuses_a_limit_out_of_range_before_any_request(limit: int) -> None:
    telegram = Telegram()
    with pytest.raises(ValueError, match="limit"):
        call(telegram, lambda client: client.get_updates(None, 0, limit=limit))
    assert telegram.requests == []


def test_an_answer_of_get_updates_over_the_cap_names_its_first_update() -> None:
    """A `2xx` of `getUpdates` above `MAX_BODY_BYTES` is `AnswerTooLarge` (kind `invalid`) with the `update_id` its
    start names, or None; an answer that large of another method stays plain `invalid`."""
    big = "x" * (MAX_BODY_BYTES + 1)
    named = httpx.Response(200, json={"ok": True, "result": [{"update_id": 77, "message": {"text": big}}]})
    error = failure(Telegram(named), lambda client: client.get_updates(None, 0, limit=1))
    assert isinstance(error, AnswerTooLarge)
    assert (error.kind, error.first_update_id) == ("invalid", 77)
    nameless = httpx.Response(200, content=b'{"ok":true,"result":[' + b" " * (MAX_BODY_BYTES + 1) + b"]}")
    error = failure(Telegram(nameless), poll)
    assert isinstance(error, AnswerTooLarge)
    assert error.first_update_id is None
    other = failure(Telegram(httpx.Response(200, json={"ok": True, "result": BOT, "pad": big})), get_me)
    assert not isinstance(other, AnswerTooLarge)
    assert other.kind == "invalid"


@pytest.mark.parametrize("timeout", [-1, 51])
def test_get_updates_refuses_a_poll_timeout_out_of_range_before_any_request(timeout: int) -> None:
    telegram = Telegram()
    with pytest.raises(ValueError, match="poll timeout"):
        call(telegram, lambda client: client.get_updates(None, timeout))
    assert telegram.requests == []


@pytest.mark.parametrize(
    "result",
    [{"update_id": 1}, [1], [{"update_id": "1"}], [{}], [{"update_id": True}], [{"update_id": 1}, None]],
)
def test_get_updates_with_a_result_of_the_wrong_form_is_invalid(result: object) -> None:
    assert failure(Telegram(ok(result)), poll).kind == "invalid"


def test_send_message_sends_plain_text_without_a_link_preview() -> None:
    telegram = Telegram(ok({"message_id": 99, "chat": {"id": 42}, "text": "hello"}))
    assert call(telegram, send) == 99
    assert telegram.body() == {"chat_id": 42, "text": "hello", "link_preview_options": {"is_disabled": True}}
    assert telegram.requests[0].url.path == f"/bot{TOKEN}/sendMessage"
    assert telegram.requests[0].headers["content-type"] == "application/json"


def test_send_message_with_html_names_the_html_parse_mode_without_a_link_preview() -> None:
    telegram = Telegram(ok({"message_id": 7}))
    assert call(telegram, lambda client: client.send_message(42, "<b>fett</b> &amp; mehr", html=True)) == 7
    assert telegram.body() == {
        "chat_id": 42,
        "text": "<b>fett</b> &amp; mehr",
        "link_preview_options": {"is_disabled": True},
        "parse_mode": "HTML",
    }


def test_send_message_replies_to_a_message_only_when_it_names_one() -> None:
    """`reply_to` adds `reply_parameters` (sent all the same when that message is gone); 0, the default, adds none."""
    telegram = Telegram(ok({"message_id": 8}), ok({"message_id": 9}))
    assert call(telegram, lambda client: client.send_message(42, "late", reply_to=5)) == 8
    assert telegram.body() == {
        "chat_id": 42,
        "text": "late",
        "link_preview_options": {"is_disabled": True},
        "reply_parameters": {"message_id": 5, "allow_sending_without_reply": True},
    }
    assert call(telegram, lambda client: client.send_message(42, "late", reply_to=0)) == 9
    assert "reply_parameters" not in telegram.body(1)


def test_set_message_reaction_puts_and_takes_off_a_reaction() -> None:
    telegram = Telegram(ok(True), ok(True))
    assert call(telegram, lambda client: client.set_message_reaction(42, 7, "👀")) is None
    assert telegram.body() == {"chat_id": 42, "message_id": 7, "reaction": [{"type": "emoji", "emoji": "👀"}]}
    assert call(telegram, lambda client: client.set_message_reaction(42, 7, None)) is None
    assert telegram.body(1) == {"chat_id": 42, "message_id": 7, "reaction": []}
    assert telegram.requests[0].url.path == f"/bot{TOKEN}/setMessageReaction"


def test_set_my_commands_for_every_language_and_for_one() -> None:
    telegram = Telegram(ok(True), ok(True))
    assert call(telegram, lambda client: client.set_my_commands([("help", "Hilfe")], None)) is None
    assert telegram.body() == {"commands": [{"command": "help", "description": "Hilfe"}]}
    assert call(telegram, lambda client: client.set_my_commands([("status", "Stand")], "de")) is None
    assert telegram.body(1) == {"commands": [{"command": "status", "description": "Stand"}], "language_code": "de"}
    assert telegram.requests[1].url.path == f"/bot{TOKEN}/setMyCommands"


@pytest.mark.parametrize("result", [False, None, {"ok": True}])
def test_a_reaction_or_a_menu_answered_other_than_true_is_invalid(result: object) -> None:
    assert failure(Telegram(ok(result)), lambda client: client.set_message_reaction(42, 7, None)).kind == "invalid"
    assert failure(Telegram(ok(result)), lambda client: client.set_my_commands([], None)).kind == "invalid"


def test_send_chat_action_shows_typing() -> None:
    telegram = Telegram(ok(True))
    assert call(telegram, lambda client: client.send_chat_action(42)) is None
    assert telegram.body() == {"chat_id": 42, "action": "typing"}
    assert telegram.requests[0].url.path == f"/bot{TOKEN}/sendChatAction"


@pytest.mark.parametrize("result", [False, None, {"ok": True}, 1])
def test_send_chat_action_with_a_result_other_than_true_is_invalid(result: object) -> None:
    assert failure(Telegram(ok(result)), lambda client: client.send_chat_action(42)).kind == "invalid"


@pytest.mark.parametrize(
    ("status", "kind"), [(400, "bad_request"), (401, "unauthorized"), (403, "forbidden"), (429, "rate_limited")]
)
def test_send_chat_action_refusals_have_their_kind(status: int, kind: str) -> None:
    answer = refused(status, parameters={"retry_after": 3} if status == 429 else None)
    assert failure(Telegram(answer), lambda client: client.send_chat_action(42)).kind == kind


@pytest.mark.parametrize(
    ("kind", "description", "expected"),
    [
        ("bad_request", 'Bad Request: can\'t parse entities: Unsupported start tag "x" at byte offset 3', True),
        ("bad_request", "Bad Request: Can't find end of the entity starting at byte offset 0", True),
        ("bad_request", "Bad Request: CAN'T PARSE ENTITIES", True),
        ("bad_request", "Bad Request: message is too long", False),
        ("bad_request", None, False),
        ("forbidden", "Forbidden: can't parse entities", False),
        ("server", "can't parse entities", False),
    ],
)
def test_unparsable_is_only_a_400_that_refused_the_formatting(
    kind: str, description: str | None, expected: bool
) -> None:
    assert client_module.unparsable(TelegramError(kind, description=description)) is expected


def test_send_message_takes_exactly_4096_utf16_units() -> None:
    text = "\N{GRINNING FACE}" * 2048
    assert (len(text), units(text)) == (2048, TEXT_MAX_UNITS)
    telegram = Telegram(ok({"message_id": 1}))
    assert call(telegram, lambda client: client.send_message(42, text)) == 1
    assert telegram.body()["text"] == text


@pytest.mark.parametrize("text", ["a" * 4097, "\N{GRINNING FACE}" * 2048 + "a", ""])
def test_send_message_refuses_an_empty_or_too_long_text_before_any_request(text: str) -> None:
    telegram = Telegram()
    with pytest.raises(ValueError, match="UTF-16 code units"):
        call(telegram, lambda client: client.send_message(42, text))
    assert telegram.requests == []


@pytest.mark.parametrize("result", [True, {"message_id": "1"}, {"message_id": False}, {}])
def test_send_message_with_a_result_of_the_wrong_form_is_invalid(result: object) -> None:
    assert failure(Telegram(ok(result)), send).kind == "invalid"


# --- refusals and failures ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "bad_request"),
        (401, "unauthorized"),
        (403, "forbidden"),
        (409, "conflict"),
        (500, "server"),
        (502, "server"),
        (404, "invalid"),
    ],
)
@pytest.mark.parametrize("action", [get_me, poll, send])
def test_refusals_are_classified_by_status(
    status: int, kind: str, action: Callable[[TelegramClient], Awaitable[object]]
) -> None:
    error = failure(Telegram(refused(status, description=f"Error {status}")), action)
    assert (error.kind, error.retry_after, error.description) == (kind, None, f"Error {status}")


def test_a_server_error_page_that_is_no_json_is_server() -> None:
    error = failure(Telegram(httpx.Response(502, text="<html>Bad Gateway</html>")), get_me)
    assert (error.kind, error.description) == ("server", None)


def test_a_redirect_is_never_followed() -> None:
    redirect = httpx.Response(302, headers={"location": "https://example.com/elsewhere"})
    telegram = Telegram(redirect, ok(BOT))
    assert failure(telegram, get_me).kind == "invalid"
    assert len(telegram.requests) == 1


def test_rate_limited_takes_parameters_retry_after_before_the_header() -> None:
    answer = refused(429, parameters={"retry_after": 17}, headers={"Retry-After": "99"})
    error = failure(Telegram(answer), send)
    assert (error.kind, error.retry_after) == ("rate_limited", 17.0)


@pytest.mark.parametrize(
    ("header", "expected"),
    [("12", 12.0), (email.utils.formatdate(NOW + 40, usegmt=True), 40.0), ("soon", DEFAULT_RETRY_AFTER_S)],
)
def test_rate_limited_with_the_header_only(header: str, expected: float) -> None:
    error = failure(Telegram(refused(429, headers={"Retry-After": header})), send)
    assert (error.kind, error.retry_after) == ("rate_limited", expected)


@pytest.mark.parametrize("parameters", [None, {}, {"retry_after": 0}, {"retry_after": True}, {"retry_after": "5"}, [5]])
def test_rate_limited_with_neither_takes_the_default(parameters: object) -> None:
    error = failure(Telegram(refused(429, parameters=parameters)), send)
    assert (error.kind, error.retry_after) == ("rate_limited", DEFAULT_RETRY_AFTER_S)


def test_rate_limited_without_a_json_body_reads_the_header() -> None:
    answer = httpx.Response(429, text="Too Many Requests", headers={"Retry-After": "3"})
    error = failure(Telegram(answer), poll)
    assert (error.kind, error.retry_after, error.description) == ("rate_limited", 3.0, None)


def test_a_429_pauses_every_client_of_the_bot_until_retry_after(caplog: pytest.LogCaptureFixture) -> None:
    """ADR-706 section 6: the clients of one bot share its `Pause`. A `429` to one of them holds it for `retry_after`;
    meanwhile every client raises `rate_limited` with the remaining wait before any request; then they call again. A
    shorter wait never cuts a longer pause, and a client without a pause is held by nothing."""
    now = [100.0]
    pause = Pause(clock=lambda: now[0])
    telegram = Telegram(refused(429, parameters={"retry_after": 5}), ok(BOT), ok(BOT))

    async def body() -> None:
        options = TelegramOptions(transport=httpx.MockTransport(telegram), pause=pause)
        async with TelegramClient(TOKEN, options) as first, TelegramClient(TOKEN, options) as second:
            with pytest.raises(TelegramError) as limited:
                await first.send_message(42, "hello")
            assert (limited.value.kind, limited.value.retry_after) == ("rate_limited", 5.0)
            assert pause.remaining() == 5.0
            pause.hold(1.0)  # a shorter wait keeps the longer pause
            now[0] += 2
            with pytest.raises(TelegramError) as paused:
                await second.get_me()
            assert (paused.value.kind, paused.value.retry_after) == ("rate_limited", 3.0)
            assert_clean(paused.value)
            assert (first.paused(), second.paused()) == (3.0, 3.0)  # what a caller checks before it starts its work
            assert len(telegram.requests) == 1
            async with TelegramClient(TOKEN, TelegramOptions(transport=httpx.MockTransport(telegram))) as free:
                assert free.paused() == 0.0
                assert (await free.get_me()).id == BOT["id"]  # no pause shared: not held
            now[0] += 3
            assert (await second.get_me()).id == BOT["id"]
            assert pause.remaining() == 0.0
            assert second.paused() == 0.0

    asyncio.run(body())
    messages = [record.getMessage() for record in caplog.records if record.name == client_module.__name__]
    assert "telegram getMe: paused" in messages
    assert SECRET not in caplog.text


def test_retry_after_is_bounded() -> None:
    error = failure(Telegram(refused(429, parameters={"retry_after": 10**9})), send)
    assert error.retry_after == MAX_RETRY_AFTER_S


@pytest.mark.parametrize(
    ("code", "kind", "retry_after"),
    [(429, "rate_limited", 5.0), (401, "unauthorized", None), (503, "server", None), (418, "invalid", None)],
)
def test_ok_false_in_a_200_takes_the_kind_of_its_error_code(code: int, kind: str, retry_after: float | None) -> None:
    body = {"ok": False, "error_code": code, "description": "refused", "parameters": {"retry_after": 5}}
    error = failure(Telegram(httpx.Response(200, json=body)), send)
    assert (error.kind, error.retry_after, error.description) == (kind, retry_after, "refused")


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b'{"ok": true, "result": [',
        b'{"result": []}',
        b'{"ok": "true", "result": []}',
        b'{"ok": true}',
        b'{"ok": false, "description": "no code"}',
        b'{"ok": false, "error_code": "429"}',
        b"[1, 2]",
        b"",
        b"[" * 100_000,
    ],
)
def test_a_200_with_an_unusable_body_is_invalid(content: bytes) -> None:
    error = failure(Telegram(httpx.Response(200, content=content)), poll)
    assert (error.kind, error.retry_after) == ("invalid", None)


def test_a_body_above_the_bound_is_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    content = json.dumps({"ok": True, "result": []}).encode()
    monkeypatch.setattr(client_module, "MAX_BODY_BYTES", len(content))
    assert call(Telegram(httpx.Response(200, content=content)), poll) == []
    larger = json.dumps({"ok": True, "result": [], "x": 1}).encode()
    assert failure(Telegram(httpx.Response(200, content=larger)), poll).kind == "invalid"


@pytest.mark.parametrize("error", TRANSPORT_ERRORS)
@pytest.mark.parametrize("action", [get_me, poll, send])
def test_transport_failures_are_unreachable_without_the_httpx_exception(
    error: type[httpx.RequestError], action: Callable[[TelegramClient], Awaitable[object]]
) -> None:
    caught = failure(Telegram(error), action)
    assert (caught.kind, caught.retry_after, caught.description) == ("unreachable", None, None)


def test_a_description_loses_every_token_control_characters_and_its_tail() -> None:
    other = "987654321:" + "A" * 35
    text = f"Unauthorized for {TOKEN} and {other}\x1b[31m\nred" + "x" * 1000
    error = failure(Telegram(refused(401, description=text)), get_me)
    assert error.description is not None
    assert SECRET not in error.description
    assert "A" * 35 not in error.description
    assert error.description.startswith(f"Unauthorized for {REDACTED} and {REDACTED}[31mred")
    assert len(error.description) == MAX_DESCRIPTION_CHARS
    assert error.description.isprintable()


def test_a_description_that_is_no_text_is_none() -> None:
    assert failure(Telegram(refused(400, description=123)), send).description is None


# --- the client itself -------------------------------------------------------------------------------------------


def test_the_error_holds_its_kind_only_and_refuses_unknown_kinds() -> None:
    error = TelegramError("rate_limited", retry_after=3.0, description="Too Many Requests")
    assert (str(error), repr(error), error.args) == ("rate_limited", "TelegramError('rate_limited')", ("rate_limited",))
    with pytest.raises(ValueError, match="unknown Telegram error kind"):
        TelegramError("teapot")


@pytest.mark.parametrize(
    "token",
    [
        "",
        "no token",
        "123456789:short",
        f"{TOKEN}/x",
        f"{TOKEN}?x=1",
        f"abc:{SECRET}",
        f" {TOKEN}",
        f"{TOKEN}\n",
        f"{'1' * 16}:{SECRET}",  # a bot ID has at most 15 digits (`forms.TOKEN_PATTERN`)
    ],
)
def test_a_malformed_token_is_refused_without_naming_it(token: str) -> None:
    with pytest.raises(ValueError, match="not a Telegram bot token") as caught:
        TelegramClient(token)
    assert SECRET not in str(caught.value)


def test_the_repr_names_the_bot_id_only() -> None:
    async def body() -> None:
        async with TelegramClient(TOKEN, TelegramOptions(transport=httpx.MockTransport(Telegram()))) as client:
            assert client.bot_id == 123456789
            assert repr(client) == "TelegramClient(bot_id=123456789)"
            assert SECRET not in str(client)

    asyncio.run(body())


def test_a_closed_client_sends_nothing() -> None:
    telegram = Telegram(ok(BOT))

    async def body() -> None:
        client = TelegramClient(TOKEN, TelegramOptions(transport=httpx.MockTransport(telegram)))
        await client.aclose()
        with pytest.raises(RuntimeError, match="closed"):
            await client.get_me()

    asyncio.run(body())
    assert telegram.requests == []


def test_no_other_method_can_be_called() -> None:
    telegram = Telegram(ok(True))
    with pytest.raises(ValueError, match="not a method of this client"):
        call(telegram, lambda client: client._call("setWebhook", {"url": "https://example.com"}, 1.0))
    assert telegram.requests == []


def test_the_module_can_call_exactly_its_methods() -> None:
    """Structural: every camelCase string of the module's code is one of the twelve methods (`getMe`, `getUpdates`,
    `sendMessage`, `sendChatAction`, `setMessageReaction`, `setMyCommands`, `deleteWebhook`, `getFile`, and since
    ADR-993 `sendPoll`, `stopPoll`, `editMessageReplyMarkup`, `answerCallbackQuery`), the client's public callables are
    those methods (`send_buttons` is `sendMessage` with answer buttons),
    the download of a file `getFile` named (ADR-835), `aclose` and `paused` (the bot's shared pause, no call to
    Telegram), and nothing calls `raise_for_status`, sets a parse mode other than HTML or sets a webhook."""
    tree = ast.parse(Path(client_module.__file__).read_text(encoding="utf-8"))
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    camel = {text for text in strings if text.isidentifier() and text[:1].islower() and text != text.lower()}
    assert camel == set(METHODS)
    assert set(METHODS) == {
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
    names = [name for name in dir(TelegramClient) if not name.startswith("_")]
    public = {name for name in names if callable(getattr(TelegramClient, name))}
    assert public == {
        "get_me",
        "get_updates",
        "send_message",
        "send_chat_action",
        "set_message_reaction",
        "set_my_commands",
        "delete_webhook",
        "get_file",
        "download",
        "aclose",
        "paused",
        "send_poll",
        "send_buttons",
        "stop_poll",
        "remove_buttons",
        "answer_callback",
    }
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "raise_for_status" not in attributes
    assert "HTML" in strings
    assert not strings & {"Markdown", "MarkdownV2"}
    assert "setWebhook" not in strings


def test_the_http_client_uses_the_shared_tls_context_and_follows_no_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    real = httpx.AsyncClient.__init__

    def init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        seen.append(kwargs)
        real(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    client = TelegramClient(TOKEN)
    asyncio.run(client.aclose())
    (kwargs,) = seen
    assert kwargs["verify"] is httpshare.tls_context(trust_env=False)
    assert (kwargs["follow_redirects"], kwargs["trust_env"], kwargs["transport"]) == (False, False, None)
    assert kwargs["timeout"] == 30.0


# --- logging -----------------------------------------------------------------------------------------------------


def test_only_the_bot_api_records_of_httpx_are_dropped(caplog: pytest.LogCaptureFixture) -> None:
    """The filter is scoped to the Telegram client's requests: no logger's level is forced, a record of another host
    still passes, a record that names the Bot API host or a token is dropped."""
    caplog.set_level(logging.INFO)
    assert logging.getLogger("httpx").level == logging.NOTSET
    # the client adds no filter to `httpcore` (another module of the worker may have, `vaultuse.web` at its import)
    before = list(logging.getLogger("httpcore").filters)
    call(Telegram(ok(BOT)), get_me)
    assert logging.getLogger("httpcore").filters == before
    assert all(getattr(found, "__module__", None) != client_module.__name__ for found in before)
    logging.getLogger("httpx").info("HTTP Request: GET https://example.org/other")
    logging.getLogger("httpx").info("a record that names %s", TOKEN)
    assert "https://example.org/other" in caplog.text
    assert SECRET not in caplog.text
    assert "api.telegram.org" not in caplog.text


def test_an_info_log_setup_shows_method_status_and_kind_but_never_the_url(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    call(Telegram(ok(BOT)), get_me)
    failure(Telegram(refused(401)), get_me)
    failure(Telegram(httpx.ConnectError), send)
    messages = [record.getMessage() for record in caplog.records if record.name == client_module.__name__]
    assert messages == ["telegram getMe: status 401, unauthorized", "telegram sendMessage: unreachable"]
    assert "api.telegram.org" not in caplog.text


def test_the_debug_line_of_a_success_names_method_and_status(caplog: pytest.LogCaptureFixture) -> None:
    call(Telegram(ok([])), poll)
    messages = [record.getMessage() for record in caplog.records if record.name == client_module.__name__]
    assert messages == ["telegram getUpdates: status 200"]


def test_without_the_filter_httpx_would_log_the_token(caplog: pytest.LogCaptureFixture) -> None:
    """The canary sees what it guards against: httpx itself logs the request URL with the token at INFO."""
    caplog.set_level(logging.INFO)
    httpx_logger = logging.getLogger("httpx")
    filters = list(httpx_logger.filters)
    try:
        for found in filters:
            httpx_logger.removeFilter(found)
        call(Telegram(ok(BOT)), get_me)
        assert SECRET in caplog.text
    finally:
        for found in filters:
            httpx_logger.addFilter(found)
        caplog.clear()


# --- split_text --------------------------------------------------------------------------------------------------


def joined(text: str, limit: int = TEXT_MAX_UNITS) -> list[str]:
    """`split_text` with its invariants: the parts give the text again, none is empty or above the limit, and each is
    valid UTF-16 (no surrogate pair split)."""
    parts = split_text(text, limit)
    assert "".join(parts) == text
    for part in parts:
        assert part
        assert units(part) <= limit
        part.encode("utf-16-le")
    return parts


def test_units_count_characters_outside_the_bmp_twice() -> None:
    assert (units(""), units("abc"), units("a\N{GRINNING FACE}"), units("\N{EURO SIGN}")) == (0, 3, 3, 1)


def test_an_empty_text_has_no_part_and_a_short_one_is_one() -> None:
    assert joined("") == []
    assert joined("hello") == ["hello"]


def test_exactly_the_limit_is_one_part_and_one_more_is_two() -> None:
    assert joined("a" * 4096) == ["a" * 4096]
    assert joined("a" * 4097) == ["a" * 4096, "a"]


def test_an_emoji_at_the_boundary_moves_to_the_next_part() -> None:
    face = "\N{GRINNING FACE}"
    assert joined("a" * 4095 + face) == ["a" * 4095, face]
    parts = joined(face * 3000)
    assert [len(part) for part in parts] == [2048, 952]


def test_a_part_ends_after_a_blank_line_first() -> None:
    assert joined("aaaa\n\nbb\ncc dd eeee ffff", 20) == ["aaaa\n\n", "bb\ncc dd eeee ffff"]


def test_then_after_a_line_break() -> None:
    assert joined("aaaa\nbbbb cc\ndd ee ffff gg", 20) == ["aaaa\nbbbb cc\n", "dd ee ffff gg"]


def test_then_after_a_space() -> None:
    assert joined("aaaa bbbb cccc dddd eeee", 20) == ["aaaa bbbb cccc dddd ", "eeee"]
    assert joined("aaaa bbbb cccc dddddd eeee", 20) == ["aaaa bbbb cccc ", "dddddd eeee"]


def test_a_word_longer_than_the_limit_is_cut_hard() -> None:
    assert joined("x" * 25, 10) == ["x" * 10, "x" * 10, "x" * 5]


def test_a_separator_with_only_whitespace_before_it_is_no_cut() -> None:
    assert joined(" " + "x" * 15, 10) == [" " + "x" * 9, "x" * 6]
    assert joined("  \n\n" + "y" * 10, 10) == ["  \n\n" + "y" * 6, "y" * 4]


def test_no_part_is_whitespace_only() -> None:
    """Telegram refuses a text of whitespace only (`400`): a stretch of whitespace longer than the limit, or whitespace
    left over after the last cut, gives no part of its own - at the end, at the start or between two texts."""
    assert split_text("x" * 10 + "\n", 10) == ["x" * 10]
    assert split_text("abc" + " " * 30, 10) == ["abc" + " " * 7]
    assert split_text("abc\n\n" + "\n" * 30, 10) == ["abc\n\n" + "\n" * 5]
    assert split_text(" " * 25 + "x", 10) == [" " * 5 + "x"]
    parts = split_text("a" * 8 + " " * 30 + "b" * 8, 10)
    assert parts
    assert all(part.strip() and units(part) <= 10 for part in parts)
    assert "".join(parts).replace(" ", "") == "a" * 8 + "b" * 8


def test_the_limit_must_hold_any_character() -> None:
    with pytest.raises(ValueError, match="BMP"):
        split_text("a", 1)
    assert joined("\N{GRINNING FACE}" * 3, 2) == ["\N{GRINNING FACE}"] * 3
