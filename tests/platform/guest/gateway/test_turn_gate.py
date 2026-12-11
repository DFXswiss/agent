"""The gateway's turn gate (ADR-064 section 1): a ``/v1/messages`` request that can make the agent act is forwarded
only while the session's turn is confirmed by the ``UserPromptSubmit`` hook - or, in the compaction window of the
``PreCompact`` hook, with ``tool_choice`` ``none`` (section 1a); everything else passes as before. A provider answer
that the prompt is too long is reported as ``context_overflow``."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from agent_guest import gateway as gateway_module
from agent_guest.api_routes import model as model_routes
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.config import GuestConfig
from agent_guest.control import ControlContext
from agent_guest.control_routes import turns
from agent_guest.gateway import Gateway, UsageMeter, can_act, overflow_of, window_body
from agent_guest.server import ApiContext
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.gateway.conftest import DEEPSEEK, OPUS, Api, Started, journal_bodies, messages, text_step

MESSAGES = "/model/v1/messages?beta=true"
COUNT = "/model/v1/messages/count_tokens?beta=true"
TOOLS = [{"name": "Read", "description": "read a file", "input_schema": {"type": "object"}}]
Provision = Callable[..., Any]
StartDouble = Callable[..., Started]


def acting(**extra: Any) -> dict[str, Any]:
    return {**messages(DEEPSEEK, stream=False), **extra}


def idle(context: ControlContext, session: Session) -> None:
    context.state.save_session(replace(session, state="idle"))


def errors(context: ControlContext) -> list[dict[str, Any]]:
    return [body for session_id, body in journal_bodies(context, "guest.error") if session_id == SESSION_ID]


@pytest.mark.parametrize(
    "extra",
    [{"tools": TOOLS}, {"tool_choice": {"type": "auto"}}, {"mcp_servers": [{"type": "url", "url": "https://x"}]}],
    ids=["tools", "tool_choice", "mcp_servers"],
)
def test_an_agent_loop_request_outside_a_confirmed_turn_is_refused(
    *,
    start_double: StartDouble,
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    extra: dict[str, Any],
) -> None:
    started = start_double("platform", text_step("never"))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    idle(context, session)
    answer = api.request("POST", MESSAGES, acting(**extra))
    assert answer.status == 403
    assert answer.json()["error"]["type"] == "permission_error"
    assert errors(context) == [{"code": "turn_unconfirmed"}]
    usage = [body for session_id, body in journal_bodies(context, "usage") if session_id == SESSION_ID]
    assert [record["status"] for record in usage] == [403]


def test_the_same_request_in_a_confirmed_turn_is_forwarded(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext, session: Session
) -> None:
    started = start_double("platform", text_step("Hello."))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    answer = api.request("POST", MESSAGES, acting(tools=TOOLS))
    assert answer.status == 200
    assert errors(context) == []


@pytest.mark.parametrize(("path", "body"), [(MESSAGES, messages(DEEPSEEK, stream=False)), (COUNT, acting(tools=TOOLS))])
def test_side_requests_and_token_counts_pass_outside_a_turn(
    *,
    start_double: StartDouble,
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    path: str,
    body: dict[str, Any],
) -> None:
    started = start_double("platform", text_step("T"))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    idle(context, session)
    assert api.request("POST", path, body).status == 200
    assert errors(context) == []


# ------------------------------------------------------------------------------- the compaction window (ADR-064 1a)


def compaction(context: ControlContext, opened: bool) -> None:
    turns.compaction(context, {"session_id": SESSION_ID, "open": opened})


def test_a_compaction_outside_a_turn_goes_out_without_a_tool_choice(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext, session: Session
) -> None:
    """Claude Code compacts a too-long conversation outside a confirmed turn (2026-12-10: refused `403`, so the
    session never recovered). In the window of `PreCompact` its summary request goes out with the tools it carries,
    but with `tool_choice` `none`: the model can call no tool, so the answer cannot make the agent act."""
    started = start_double("platform", text_step("<summary>the work so far</summary>"))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    idle(context, session)
    compaction(context, True)
    answer = api.request("POST", MESSAGES, acting(tools=TOOLS, tool_choice={"type": "auto"}))
    assert answer.status == 200, answer.body
    [request] = started.client.journal()
    sent = json.loads(request["body"]) if isinstance(request["body"], str) else request["body"]
    assert sent["tool_choice"] == {"type": "none"}
    assert sent["tools"] == TOOLS
    assert sent["messages"] == acting()["messages"]
    # OpenRouter routes it only to a provider that keeps `tool_choice` (it would drop an unknown parameter silently)
    assert sent["provider"] == {"require_parameters": True}
    assert "<summary>the work so far</summary>" in answer.body.decode()
    assert errors(context) == []


@pytest.mark.parametrize("stream", [False, True], ids=["json", "events"])
def test_a_window_request_to_another_upstream_sets_no_provider(
    *,
    start_double: StartDouble,
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    stream: bool,
) -> None:
    started = start_double("api_key", text_step("<summary>short</summary>"))
    provision("api_key", started.url, models={OPUS: 200_000})
    idle(context, session)
    compaction(context, True)
    answer = api.request("POST", MESSAGES, {**messages(OPUS, stream=stream), "tools": TOOLS})
    assert answer.status == 200, answer.body
    assert "<summary>short</summary>" in answer.body.decode()
    [request] = started.client.journal()
    sent = json.loads(request["body"]) if isinstance(request["body"], str) else request["body"]
    assert (sent["tool_choice"], "provider" in sent) == ({"type": "none"}, False)


TOOL_CALL = {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "x"}}


@pytest.mark.parametrize("stream", [False, True], ids=["json", "events"])
def test_an_answer_that_calls_a_tool_in_the_window_never_reaches_the_agent(
    *,
    start_double: StartDouble,
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    stream: bool,
) -> None:
    """Fail closed (ADR-064 section 1a): an upstream that ignored `tool_choice` `none` (the double does) answers with a
    tool call; the gateway read the whole answer first and passes none of it on."""
    started = start_double("api_key", {"id": "tool", "reply": {"content": [TOOL_CALL], "stop_reason": "tool_use"}})
    provision("api_key", started.url, models={OPUS: 200_000})
    idle(context, session)
    compaction(context, True)
    answer = api.request("POST", MESSAGES, {**messages(OPUS, stream=stream), "tools": TOOLS})
    assert answer.status == 502
    assert answer.json()["error"]["type"] == "api_error"
    assert b"toolu_1" not in answer.body
    assert errors(context) == [{"code": "turn_unconfirmed"}]
    usage = [body for session_id, body in journal_bodies(context, "usage") if session_id == SESSION_ID]
    assert [record["status"] for record in usage] == [200]  # the forwarded request is accounted as every other


def test_a_window_answer_too_large_to_read_is_refused(
    *,
    start_double: StartDouble,
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gateway_module, "WINDOW_ANSWER_BYTES", 64)
    started = start_double("api_key", text_step("<summary>" + "x" * 4000 + "</summary>"))
    provision("api_key", started.url, models={OPUS: 200_000})
    idle(context, session)
    compaction(context, True)
    assert api.request("POST", MESSAGES, {**messages(OPUS, stream=True), "tools": TOOLS}).status == 502
    assert errors(context) == [{"code": "turn_unconfirmed"}]


def window_meter(*events: bytes) -> UsageMeter:
    meter = UsageMeter(streaming=True, window=True)
    for event in events:
        meter.feed(event)
    meter.finish()
    return meter


def test_a_tool_start_with_an_escaped_type_is_a_tool_call() -> None:
    """No byte filter: `"tool\\u005fuse"` is `tool_use` once parsed."""
    found = window_meter(
        b'event: content_block_start\ndata: {"type":"content_block_start","content_block":'
        b'{"type":"tool\\u005fuse","id":"t","name":"Read","input":{}}}\n\n'
    )
    assert (found.tool_use, found.unread) == (True, False)


def test_a_tool_block_in_message_start_is_a_tool_call() -> None:
    found = window_meter(
        b'event: message_start\ndata: {"type":"message_start","message":{"content":'
        b'[{"type":"tool_use","id":"t","name":"Read","input":{}}],"usage":{"input_tokens":3}}}\n\n'
    )
    assert found.tool_use
    assert found.tokens == {"input_tokens": 3}  # the usage is read as for every answer


@pytest.mark.parametrize("data", [b"{not json", b"[1, 2]"], ids=["not-json", "not-an-object"])
def test_an_event_of_a_window_answer_that_cannot_be_read_is_unread(data: bytes) -> None:
    found = window_meter(b"event: content_block_start\ndata: " + data + b"\n\n")
    assert (found.tool_use, found.unread) == (False, True)


def test_text_and_keep_alive_events_of_a_window_answer_pass() -> None:
    found = window_meter(
        b": OPENROUTER PROCESSING\n\n",
        b'event: content_block_start\ndata: {"type":"content_block_start","content_block":{"type":"text"}}\n\n',
        b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"tool_use"}}\n\n',
    )
    assert (found.tool_use, found.unread) == (False, False)


def test_a_json_window_answer_that_cannot_be_read_is_unread() -> None:
    meter = UsageMeter(streaming=False, window=True)
    meter.feed(b'{"content": [{"type": "tool_use"')
    meter.finish()
    assert meter.unread
    other = UsageMeter(streaming=False)  # outside the window nothing depends on it
    other.feed(b"{not json")
    other.finish()
    assert not other.unread


def test_outside_the_window_only_the_usage_events_are_read() -> None:
    meter = UsageMeter(streaming=True)
    meter.feed(
        b'event: content_block_start\ndata: {"type":"content_block_start","content_block":{"type":"tool_use"}}\n\n'
    )
    meter.feed(b"event: message_start\ndata: {not json\n\n")
    assert (meter.tool_use, meter.unread) == (False, False)


TOOL_START = (
    b'{"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"t","name":"Read","input":{}}}'
)
START = b'{"type":"message_start","message":{"usage":{"input_tokens":7,"output_tokens":1}}}'
DELTA = b'{"type":"message_delta","usage":{"output_tokens":9}}'


def framed(line_end: bytes, event_end: bytes, *datas: bytes) -> bytes:
    """Events of `datas` with the given line and event ends, as an upstream may frame them."""
    return b"".join(b"event: x" + line_end + b"data: " + data + event_end for data in datas)


@pytest.mark.parametrize(
    ("line_end", "event_end"),
    [(b"\r", b"\n\n"), (b"\r", b"\r\r"), (b"\n", b"\n\r\n"), (b"\r\n", b"\r\n\r\n"), (b"\n", b"\n\n")],
    ids=["cr-lines", "cr-cr", "lf-crlf", "crlf", "lf"],
)
def test_every_framing_the_client_reads_is_checked(line_end: bytes, event_end: bytes) -> None:
    """Review finding: the client's SDK ends a line at `\\r\\n`, `\\r` or `\\n` and an event at an empty line; the
    window check reads the same events, so a tool call framed with lone `\\r` or `\\n\\r\\n` is seen as well."""
    found = window_meter(framed(line_end, event_end, START, TOOL_START, DELTA))
    assert (found.tool_use, found.unread) == (True, False)
    assert found.tokens == {"input_tokens": 7, "output_tokens": 9}


def test_a_crlf_split_between_two_chunks_is_one_line_end() -> None:
    stream = framed(b"\r\n", b"\r\n\r\n", START, TOOL_START)
    cut = stream.index(b"\r\n") + 1  # the chunk ends after the `\r` of a `\r\n`
    found = window_meter(stream[:cut], stream[cut:])
    assert (found.tool_use, found.unread) == (True, False)
    harmless = window_meter(b"data: " + START + b"\r", b"\r")  # a lone `\r` at the end of a chunk, then another
    assert (harmless.tool_use, harmless.unread, harmless.tokens) == (
        False,
        False,
        {"input_tokens": 7, "output_tokens": 1},
    )


def test_an_event_of_several_crlf_data_lines_is_one_event() -> None:
    """A `\\r\\n` is one line end: the data lines of one event stay together and are joined with `\\n`."""
    first, second = b'{"type":"content_block_start",', TOOL_START[len(b'{"type":"content_block_start",') :]
    found = window_meter(b"data: " + first + b"\r\ndata: " + second + b"\r\n\r\n")
    assert (found.tool_use, found.unread) == (True, False)


def test_a_cr_at_the_end_of_a_chunk_waits_for_its_lf() -> None:
    """One event whose JSON spans two data lines (the SDK joins them with `\\n`), cut between the `\\r` and the `\\n`
    of the first line's end: read as one event, not as an event ended early by an empty line."""
    first, second = b'{"type":"content_block_start",', TOOL_START[len(b'{"type":"content_block_start",') :]
    found = window_meter(b"data: " + first + b"\r", b"\ndata: " + second + b"\r\n\r\n")
    assert (found.tool_use, found.unread) == (True, False)


@pytest.mark.parametrize(
    "tail",
    [b"data: " + TOOL_START, b"data: " + TOOL_START + b"\n", b"event: x", b"data: " + TOOL_START + b"\r"],
    ids=["no-line-end", "no-empty-line", "field-only", "cr-only"],
)
def test_an_unterminated_last_event_is_unread(tail: bytes) -> None:
    """Whatever is left at the end of the stream is no event the client would act on; it is not passed on either."""
    found = window_meter(framed(b"\n", b"\n\n", START), tail)
    assert found.unread


def test_white_space_after_the_last_event_and_other_fields_pass() -> None:
    found = window_meter(
        b": keep-alive\r\n\r\n",
        b"id: 1\nretry: 5\nevent: message_start\ndata:" + START + b"\n\n",
        b"data\n\n",  # a data field without a colon: empty data, which does not parse
    )
    assert (found.tool_use, found.unread) == (False, True)
    clean = window_meter(framed(b"\n", b"\n\n", START, DELTA), b"\n \t\n")
    assert (clean.tool_use, clean.unread, clean.tokens) == (False, False, {"input_tokens": 7, "output_tokens": 9})


def test_a_line_too_long_to_read_is_unread() -> None:
    meter = UsageMeter(streaming=True, window=True)
    meter.feed(b"data: " + b"x" * (gateway_module.MAX_SSE_EVENT + 1))
    meter.feed(b"\n\n" + framed(b"\n", b"\n\n", TOOL_START))  # nothing after it is read: it is refused already
    meter.finish()
    assert (meter.unread, meter.tool_use) == (True, False)


@pytest.mark.parametrize(("line_end", "event_end"), [(b"\n", b"\n\n"), (b"\r\n", b"\r\n\r\n")], ids=["lf", "crlf"])
def test_the_usage_of_an_ordinary_answer_is_metered_as_before(line_end: bytes, event_end: bytes) -> None:
    """Outside the window the meter keeps its own reading of the usage events (the window parser is not used)."""
    meter = UsageMeter(streaming=True)
    stream = framed(line_end, event_end, START, TOOL_START, DELTA)
    for at in range(0, len(stream), 7):  # in small chunks
        meter.feed(stream[at : at + 7])
    meter.finish()
    assert meter.tokens == {"input_tokens": 7, "output_tokens": 9}
    assert (meter.tool_use, meter.unread) == (False, False)


def test_an_unconfirmed_request_is_refused_again_once_the_compaction_ended(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext, session: Session
) -> None:
    started = start_double("platform", text_step("never"))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    idle(context, session)
    compaction(context, True)
    compaction(context, False)  # PostCompact
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 403
    assert errors(context) == [{"code": "turn_unconfirmed"}]
    assert started.client.journal() == []


def test_provider_side_mcp_servers_are_refused_also_in_the_window(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext, session: Session
) -> None:
    started = start_double("platform", text_step("never"))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    idle(context, session)
    compaction(context, True)
    answer = api.request("POST", MESSAGES, acting(mcp_servers=[{"type": "url", "url": "https://x"}]))
    assert answer.status == 403
    assert started.client.journal() == []


def test_a_confirmed_turn_is_forwarded_unchanged_in_the_window(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext
) -> None:
    started = start_double("platform", text_step("Hello."))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    compaction(context, True)
    assert api.request("POST", MESSAGES, acting(tools=TOOLS, tool_choice={"type": "auto"})).status == 200
    [request] = started.client.journal()
    sent = json.loads(request["body"]) if isinstance(request["body"], str) else request["body"]
    assert sent["tool_choice"] == {"type": "auto"}


TOO_LONG = "prompt is too long: 215000 tokens > 200000 maximum"


def wait_for_errors(context: ControlContext, count: int) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and len(errors(context)) < count:
        time.sleep(0.02)
    return errors(context)


def test_a_too_long_prompt_is_reported_as_an_overflow(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext
) -> None:
    started = start_double(
        "platform",
        {"id": "long", "error": {"status": 400, "type": "invalid_request_error", "message": TOO_LONG}},
        {"id": "other", "error": {"status": 400, "type": "invalid_request_error", "message": "max_tokens: too large"}},
    )
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    answer = api.request("POST", MESSAGES, acting(tools=TOOLS))
    assert (answer.status, answer.json()["error"]["message"]) == (400, TOO_LONG)  # passed through unchanged
    assert wait_for_errors(context, 1) == [{"code": "context_overflow"}]  # a fact only: nothing else happens
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 400
    time.sleep(0.2)
    assert errors(context) == [{"code": "context_overflow"}]  # another invalid request is no overflow


def test_only_an_error_answer_saying_the_prompt_is_too_long_is_an_overflow() -> None:
    assert overflow_of({"type": "error", "error": {"type": "invalid_request_error", "message": TOO_LONG}})
    assert overflow_of({"type": "error", "error": {"message": "Prompt is too long"}})
    # OpenRouter, and the Anthropic API when input and max_tokens together are too long
    openrouter = (
        "This endpoint's maximum context length is 163840 tokens. However, you requested about 201356 tokens"
        " (169356 of text input, 32000 in the output). Please reduce the length of either one."
    )
    assert overflow_of({"type": "error", "error": {"type": "invalid_request_error", "message": openrouter}})
    limit = "input length and `max_tokens` exceed context limit: 188240 + 32000 > 200000, decrease input length"
    assert overflow_of({"type": "error", "error": {"type": "invalid_request_error", "message": limit}})
    code = "Error code: context_length_exceeded"
    assert overflow_of({"type": "error", "error": {"type": "invalid_request_error", "message": code}})
    answers: list[object] = [
        {"type": "error", "error": {"message": "The prompt is fine, prompt is too long elsewhere"}},
        {"type": "message", "error": {"message": TOO_LONG}},
        {"type": "error", "error": TOO_LONG},
        {"type": "error", "error": {"message": 7}},
        [],
        None,
    ]
    for answer in answers:
        assert not overflow_of(answer)


class Control:
    def __init__(self, answer: dict[str, Any] | Exception) -> None:
        self.answer = answer
        self.calls: list[str] = []

    def call(self, op: str, args: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        self.calls.append(op)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    ("answer", "found"),
    [
        ({"confirmed": True, "compaction": False}, (True, False)),
        ({"confirmed": False, "compaction": True}, (False, True)),
        ({"confirmed": False}, (False, False)),
        ({"compaction": "yes"}, (False, False)),
        ({}, (False, False)),
        (ApiSockError("unavailable"), (False, False)),
    ],
)
def test_the_turn_check_fails_closed(answer: dict[str, Any] | Exception, found: tuple[bool, bool]) -> None:
    gateway = Gateway(cast(ApiClient, Control(answer)))
    assert gateway._turn(SESSION_ID) == found


def test_the_switch_open_skips_the_check() -> None:
    control = Control(ApiSockError("unavailable"))
    assert Gateway(cast(ApiClient, control), fail_open=True)._turn(SESSION_ID) == (True, False)
    assert control.calls == []


def test_the_window_body_of_each_upstream() -> None:
    data = {"model": "m", "tools": TOOLS, "tool_choice": {"type": "auto"}}
    assert json.loads(window_body(data, openrouter=False)) == {**data, "tool_choice": {"type": "none"}}
    assert json.loads(window_body(data, openrouter=True)) == {
        **data,
        "tool_choice": {"type": "none"},
        "provider": {"require_parameters": True},
    }


def test_what_can_make_the_agent_act() -> None:
    assert not can_act({"model": "m"})
    assert not can_act({"tools": [], "mcp_servers": [], "tool_choice": None})
    assert can_act({"tools": TOOLS})
    assert can_act({"tool_choice": {"type": "none"}})
    assert can_act({"mcp_servers": [{}]})


class Link:
    """A stand-in control link (weakly referenced by `gateway_for`)."""


def test_the_route_builds_its_gateway_with_the_switch(guest_config: GuestConfig, tmp_path: Path) -> None:
    install = tmp_path / "install.json"
    install.write_text('{"test_mode": true}', encoding="utf-8")
    config = replace(guest_config, fault_hooks="open", golden_install_file=str(install))
    context = ApiContext(config=config, schemas=cast(Any, None), control=cast(ApiClient, Link()))
    assert model_routes._gateway(context).fail_open is True
    other = ApiContext(config=guest_config, schemas=cast(Any, None), control=cast(ApiClient, Link()))
    assert model_routes._gateway(other).fail_open is False
