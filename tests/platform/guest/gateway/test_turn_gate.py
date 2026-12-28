"""The gateway's turn gate (ADR-064 section 1): a ``/v1/messages`` request that can make the agent act is forwarded
only while the session's turn is confirmed by the ``UserPromptSubmit`` hook - or, in the compaction window of the
``PreCompact`` hook, with ``tool_choice`` ``none`` (section 1a); everything else passes as before. A provider answer
that the prompt is too long is reported as ``context_overflow``."""

from __future__ import annotations

import contextlib
import gzip
import json
import re
import socket
import threading
import time
import zlib
from collections.abc import Callable, Iterator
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
from agent_guest.gateway import Gateway, UsageMeter, can_act, overflow_of, window_body, window_json, window_stream
from agent_guest.server import ApiContext
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.gateway.conftest import (
    DEEPSEEK,
    OPUS,
    PROGRAM_ROUTE,
    Api,
    Started,
    journal_bodies,
    messages,
    responses_body,
    text_step,
)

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
    # the gateway's own refusal, before a credential was chosen: no answer of the provider about any access
    assert [record.get("gateway_refusal") for record in usage] == [True]
    assert started.client.journal() == []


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
    # a compaction reports its end itself (`PostCompact`): its summary is no `context_answered`
    [usage] = usages(context, 1)
    assert "context_answered" not in usage


def test_a_window_request_with_a_lone_surrogate_escape_goes_out(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext, session: Session
) -> None:
    """Review finding: a conversation may carry a lone surrogate the client escaped (`\\ud800`, a cut emoji); the
    window body is dumped again and must keep it as an escape instead of failing the encoding (`UnicodeEncodeError`)."""
    started = start_double("platform", text_step("<summary>the work so far</summary>"))
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    idle(context, session)
    compaction(context, True)
    raw = json.dumps(acting(tools=TOOLS)).replace('"content": "', '"content": "\\ud800', 1).encode("ascii")
    assert b"\\ud800" in raw
    answer = api.request("POST", MESSAGES, raw=raw)
    assert answer.status == 200, answer.body
    [request] = started.client.journal()
    sent = json.loads(request["body"]) if isinstance(request["body"], str) else request["body"]
    assert sent["tool_choice"] == {"type": "none"}
    assert sent["messages"] == json.loads(raw)["messages"]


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


@pytest.mark.parametrize("way", ["window", "ordinary", "second-program"])
def test_a_stream_without_any_event_reaches_the_program_empty(
    *,
    raw_upstream: Callable[..., Any],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    request: pytest.FixtureRequest,
    way: str,
) -> None:
    """The same for both programs, and in the window: nothing in it can make the agent act, and the first program asks
    again without streaming at once when it gets it, but only repeats the streaming request after a refusal."""
    if way == "second-program":
        request.getfixturevalue("second_program")
        provision("openai_api_key", raw_upstream(empty=True).url)
        answer = api.request("POST", PROGRAM_ROUTE, responses_body())
    else:
        provision("api_key", raw_upstream(empty=True).url, models={OPUS: 200_000})
        if way == "window":
            idle(context, session)
            compaction(context, True)
        answer = api.request("POST", MESSAGES, {**messages(OPUS), "tools": TOOLS})
    assert (answer.status, answer.body) == (200, b"")
    assert answer.headers["Content-Type"].startswith("text/event-stream")
    assert [(body["status"], body["input_tokens"]) for body in usages(context, 1)] == [(200, 0)]
    assert errors(context) == []


def test_an_empty_window_answer_to_a_request_for_json_is_refused(
    raw_upstream: Callable[..., Any], provision: Provision, api: Api, context: ControlContext, session: Session
) -> None:
    provision("api_key", raw_upstream(empty=True).url, models={OPUS: 200_000})
    idle(context, session)
    compaction(context, True)
    assert api.request("POST", MESSAGES, {**messages(OPUS, stream=False), "tools": TOOLS}).status == 502
    assert errors(context) == [{"code": "turn_unconfirmed"}]


def window_meter(*events: bytes) -> UsageMeter:
    meter = UsageMeter(window=True)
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
    meter = UsageMeter(window=True)
    meter.feed(b'{"content": [{"type": "tool_use"')
    meter.finish()
    assert meter.unread
    other = UsageMeter()  # outside the window nothing depends on it
    other.feed(b"{not json")
    other.finish()
    assert not other.unread


def test_outside_the_window_only_the_usage_events_are_read() -> None:
    meter = UsageMeter()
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
    meter = UsageMeter(window=True)
    meter.feed(b"data: " + b"x" * (gateway_module.MAX_SSE_EVENT + 1))
    meter.feed(b"\n\n" + framed(b"\n", b"\n\n", TOOL_START))  # nothing after it is read: it is refused already
    meter.finish()
    assert (meter.unread, meter.tool_use) == (True, False)


@pytest.mark.parametrize(("line_end", "event_end"), [(b"\n", b"\n\n"), (b"\r\n", b"\r\n\r\n")], ids=["lf", "crlf"])
def test_the_usage_of_an_ordinary_answer_is_metered_as_before(line_end: bytes, event_end: bytes) -> None:
    """Outside the window the meter keeps its own reading of the usage events (the window parser is not used)."""
    meter = UsageMeter()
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


def usages(context: ControlContext, count: int) -> list[dict[str, Any]]:
    """The session's `usage` bodies once `count` are journaled (the gateway journals after the answer went out)."""
    deadline = time.monotonic() + 10
    found: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        found = [body for session_id, body in journal_bodies(context, "usage") if session_id == SESSION_ID]
        if len(found) >= count:
            break
        time.sleep(0.02)
    return found


def test_the_first_answer_after_an_overflow_is_reported(
    start_double: StartDouble, provision: Provision, api: Api, context: ControlContext
) -> None:
    """Review finding: the hub must know when the provider accepted the agent's request again after an overflow, so a
    later unrelated failure of the turn ends no healthy session. The `usage` of the session's first accepted request of
    the agent's own loop - after the process started, and after each overflow - carries `context_answered`; later ones,
    refused ones and side requests without tools do not."""
    started = start_double(
        "platform",
        text_step("first"),
        text_step("second"),
        {"id": "long", "error": {"status": 400, "type": "invalid_request_error", "message": TOO_LONG}},
        text_step("a title"),
        text_step("fits again"),
        text_step("and on"),
    )
    provision("platform", started.url, models={DEEPSEEK: 200_000})
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 200
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 200
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 400
    assert wait_for_errors(context, 1) == [{"code": "context_overflow"}]
    assert api.request("POST", MESSAGES, acting()).status == 200  # a side request without tools
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 200
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 200
    found = usages(context, 6)
    assert [(body["status"], body.get("context_answered")) for body in found] == [
        (200, True),  # the first since the process started
        (200, None),
        (400, None),
        (200, None),  # a side request is no sign that the conversation fits
        (200, True),  # the first of the agent's loop after the overflow
        (200, None),
    ]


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


class SlowJournal:
    """A control process whose `journal.append` of one kind of record (`slow`; for `usage` only one that carries
    `context_answered`) waits until the test lets it go (`release`), as an append over api.sock may take its time;
    every append is recorded in the order it reached the journal, and `journaled[kind]` is set by each."""

    def __init__(self, slow: str) -> None:
        self.slow = slow
        self.records: list[tuple[str, dict[str, Any]]] = []
        self.entered, self.release = threading.Event(), threading.Event()
        self.journaled = {"usage": threading.Event(), "guest.error": threading.Event()}

    def append(self, kind: str, body: dict[str, Any], session_id: str | None = None) -> int:
        if kind == self.slow and (kind != "usage" or body.get("context_answered")) and not self.release.is_set():
            self.entered.set()
            assert self.release.wait(10)
        self.records.append((kind, body))
        self.journaled[kind].set()
        return len(self.records)

    def order(self) -> list[tuple[str, object]]:
        return [(kind, body.get("context_answered", body.get("code"))) for kind, body in self.records]


def test_an_answer_finishing_while_the_overflow_is_journaled_is_reported_after_it() -> None:
    """Review finding (reproduced): the gateway cleared the session's answered mark, then journaled the overflow over
    api.sock. An accepted request of the same session (a parallel subagent) finishing in that gap journaled its
    `context_answered` before the overflow and set the mark again, so the first accepted request after the overflow
    carried none and the hub could end a healthy session. Now the mark and its journal entry are one step: the request
    waits until the overflow is journaled and then reports the answer after it."""
    journal = SlowJournal("guest.error")
    gateway = Gateway(cast(ApiClient, journal))
    call = gateway_module._Call(SESSION_ID, DEEPSEEK, b"{}", record_usage=True, acts=True)
    meter = UsageMeter()
    gateway._usage(call, 200, 0, meter, outside=False)  # the session's first answer since the process started
    overflow = threading.Thread(target=gateway._overflowed, args=(SESSION_ID,))
    overflow.start()
    assert journal.entered.wait(10)  # the overflow is being journaled right now
    answer = threading.Thread(target=gateway._usage, args=(call, 200, 0, meter), kwargs={"outside": False})
    journal.journaled["usage"].clear()
    answer.start()
    try:
        assert not journal.journaled["usage"].wait(0.5)  # the answer waits for the overflow's journal entry
    finally:
        journal.release.set()
    overflow.join(10)
    answer.join(10)
    gateway._usage(call, 200, 0, meter, outside=False)
    assert journal.order() == [
        ("usage", True),
        ("guest.error", "context_overflow"),
        ("usage", True),  # the first accepted request journaled after the overflow
        ("usage", None),
    ]


def test_two_answers_at_once_report_the_answer_once() -> None:
    """Two accepted requests of one session finish together while it is unmarked: both pass the check without the lock,
    the one that takes the lock first reports the answer, and the other one finds the mark set under the lock and
    journals its `usage` without it."""
    journal = SlowJournal("none")
    gateway = Gateway(cast(ApiClient, journal))
    call = gateway_module._Call(SESSION_ID, DEEPSEEK, b"{}", record_usage=True, acts=True)
    meter = UsageMeter()
    with gateway._answered_lock:  # the other request holds the lock: this one has passed the check and waits
        second = threading.Thread(target=gateway._usage, args=(call, 200, 0, meter), kwargs={"outside": False})
        second.start()
        time.sleep(0.2)
        gateway._answered.add(SESSION_ID)  # what the first one did under the lock
        journal.records.append(("usage", {"context_answered": True}))  # and journaled
    second.join(10)
    assert journal.order() == [("usage", True), ("usage", None)]


def test_an_overflow_while_an_answer_is_journaled_is_reported_after_it() -> None:
    """The other order: the session's first answer is being journaled (its mark already set) when the provider refuses
    another request as too long. The overflow waits until that answer is journaled, so the journal does not show the
    answer after the overflow it preceded, and the next accepted request reports the answer again."""
    journal = SlowJournal("usage")
    gateway = Gateway(cast(ApiClient, journal))
    call = gateway_module._Call(SESSION_ID, DEEPSEEK, b"{}", record_usage=True, acts=True)
    meter = UsageMeter()
    answer = threading.Thread(target=gateway._usage, args=(call, 200, 0, meter), kwargs={"outside": False})
    answer.start()
    assert journal.entered.wait(10)  # the first answer is being journaled right now
    overflow = threading.Thread(target=gateway._overflowed, args=(SESSION_ID,))
    overflow.start()
    try:
        assert not journal.journaled["guest.error"].wait(0.5)  # the overflow waits for the answer's journal entry
    finally:
        journal.release.set()
    answer.join(10)
    overflow.join(10)
    gateway._usage(call, 200, 0, meter, outside=False)
    assert journal.order() == [("usage", True), ("guest.error", "context_overflow"), ("usage", True)]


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
    lone = {**data, "system": "cut \ud800 emoji"}
    sent = window_body(lone, openrouter=False)
    assert b"\\ud800" in sent
    assert json.loads(sent)["system"] == "cut \ud800 emoji"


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


# ------------------------------------------------- the canonical re-serialization of a window answer (ADR-064 1a)

BOM = b"\xef\xbb\xbf"


def test_a_bom_in_front_of_a_line_is_dropped_as_the_sdk_drops_it() -> None:
    """Review finding: `\\xef\\xbb\\xbfdata:` is a data line for the client, so it is one for the check."""
    found = window_meter(BOM + b"data: " + TOOL_START + b"\n\n")
    assert (found.tool_use, found.unread) == (True, False)


def test_a_line_of_only_a_bom_ends_an_event() -> None:
    found = window_meter(b"data: " + START + b"\n" + BOM + b"\n", b"data: " + TOOL_START + b"\n" + BOM + b"\r\n")
    assert (found.tool_use, found.unread) == (True, False)
    assert [event["type"] for event in found.events] == ["message_start", "content_block_start"]


def test_an_event_without_a_type_cannot_be_re_serialized() -> None:
    for data in (b'{"index":0}', b'{"type":7}', b'{"type":"Bad Type"}'):
        assert window_meter(b"data: " + data + b"\n\n").unread


def test_the_re_serialization_is_exactly_the_parsed_events() -> None:
    events = [json.loads(START), {"type": "content_block_delta", "delta": {"text": "a\r\nb \u2028\ufeffc"}}]
    body = window_stream(events)
    assert body == (
        b"event: message_start\n"
        b'data: {"type":"message_start","message":{"usage":{"input_tokens":7,"output_tokens":1}}}\n\n'
        b"event: content_block_delta\n"
        b'data: {"type":"content_block_delta","delta":{"text":"a\\r\\nb \\u2028\\ufeffc"}}\n\n'
    )
    assert body.isascii()
    assert b"\r" not in body
    assert sdk_events(body) == events
    assert window_json({"type": "message", "content": []}) == b'{"type":"message","content":[]}'
    with pytest.raises(ValueError, match="Out of range float"):
        window_json({"type": "message", "x": float("nan")})


def sdk_events(raw: bytes) -> list[dict[str, Any]]:
    """The events the client's SDK reads from `raw`: lines end at `\\r\\n`, `\\r` or `\\n`, one leading U+FEFF of a line
    is dropped, a `data` value loses one leading space, an empty line ends an event, the data lines are joined by
    `\\n` and parsed as JSON; comments and other fields are ignored."""
    found: list[dict[str, Any]] = []
    data: list[str] = []
    for read in re.split(r"\r\n|\r|\n", raw.decode("utf-8")):
        line = read.removeprefix("\ufeff")
        if not line:
            if data:
                found.append(json.loads("\n".join(data)))
            data = []
            continue
        name, _colon, value = line.partition(":")
        if name == "data":
            data.append(value[1:] if value.startswith(" ") else value)
    return found


class Scripted:
    """An upstream that answers one request with the given head and body, then closes. `cut`: the body breaks off -
    `length` (it names a `Content-Length` longer than what it sends) or `chunked` (one chunk, then no end); `hold`:
    seconds it waits after the body before it closes (a stalled upstream)."""

    def __init__(self, head: bytes, body: bytes, *, cut: str = "", hold: float = 0.0) -> None:
        self.head, self.body, self.cut, self.hold = head, body, cut, hold
        self.release = threading.Event()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.listener.getsockname()[1]}"

    def _serve(self) -> None:
        try:
            connection, _ = self.listener.accept()
        except OSError:
            return
        with connection:
            data = b""
            while b"\r\n\r\n" not in data:
                data += connection.recv(65536)
            head, _, body = data.partition(b"\r\n\r\n")
            length = next(
                int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length")
            )
            while len(body) < length:
                body += connection.recv(65536)
            if self.cut == "chunked":
                framing = b"Transfer-Encoding: chunked\r\n"
                sent = b"%x\r\n" % len(self.body) + self.body + b"\r\n"  # no last chunk
            else:
                framing = b"Content-Length: %d\r\n" % (len(self.body) + (100 if self.cut == "length" else 0))
                sent = self.body
            connection.sendall(b"HTTP/1.1 200 OK\r\n" + self.head + framing + b"Connection: close\r\n\r\n" + sent)
            self.release.wait(self.hold)
            # a graceful close: the gateway reads a clean end of the body (FIN), never a reset - so a cut body is
            # refused by its length alone (`Relay.incomplete`), not by a read error
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_WR)
                connection.settimeout(5)
                while connection.recv(65536):  # until the gateway closed its side: nothing unread is left to reset
                    pass

    def close(self) -> None:
        self.release.set()
        self.listener.close()
        self.thread.join(5)


@pytest.fixture
def scripted() -> Iterator[Callable[..., Scripted]]:
    started: list[Scripted] = []

    def start(head: bytes, body: bytes, **how: Any) -> Scripted:
        started.append(Scripted(head, body, **how))
        return started[-1]

    yield start
    for upstream in started:
        upstream.close()


SSE_HEAD = b"Content-Type: text/event-stream\r\n"
OBFUSCATED = (
    BOM + b": a comment\r" + b"event: message_start\r" + BOM + b"data:" + START + b"\r\r"
    b"id: 4\nevent: content_block_delta\ndata: "
    + b'{"type":"content_block_delta",\n'
    + BOM
    + b'data:  "delta":{"text":"hi"}}\n\r\n'
    + b"data: "
    + DELTA
    + b"\n"
    + BOM
    + b"\n"
)


def window_request(
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    *,
    head: bytes,
    body: bytes,
    stream: bool = True,
    **how: Any,
) -> Any:
    upstream = scripted(head, body, **how)
    provision("api_key", upstream.url, models={OPUS: 200_000})
    idle(context, session)
    compaction(context, True)
    return api.request("POST", MESSAGES, {**messages(OPUS, stream=stream), "tools": TOOLS})


@pytest.mark.parametrize(
    "encoding",
    ["deflate", "gzip", "br", "GZIP", "identity, gzip"],
)
def test_a_compressed_window_answer_is_refused(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    encoding: str,
) -> None:
    """Review finding: the gateway checked compressed bytes while the client decompressed and read a tool call. Any
    encoding but `identity` is refused before anything is read."""
    plain = framed(b"\n", b"\n\n", START, TOOL_START, DELTA)
    packed = {"deflate": zlib.compress(plain), "gzip": gzip.compress(plain)}.get(encoding.lower(), plain)
    head = SSE_HEAD + b"Content-Encoding: " + encoding.encode() + b"\r\n"
    answer = window_request(scripted, provision, api, context, session, head=head, body=packed)
    assert answer.status == 502
    assert b"toolu" not in answer.body
    assert b"tool_use" not in answer.body
    assert errors(context) == [{"code": "turn_unconfirmed"}]


@pytest.mark.parametrize("cut", ["length", "chunked"])
def test_a_window_answer_that_breaks_off_is_refused(
    *,
    scripted: Callable[..., Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    cut: str,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Review finding: the upstream closes in the middle of the answer - after whole events, so nothing is left over to
    read. A body shorter than its `Content-Length` ends without an error in `http.client` (the upstream closes
    gracefully, so the gateway reads a clean end, never a reset) and is refused by its length; a cut chunked body
    raises `IncompleteRead`, a read error. Either way the answer did not arrive whole and is refused in the API's error
    shape (no traceback, no `503 unavailable` of the router); the log names which of the two refused it."""
    whole_events = framed(b"\n", b"\n\n", START, DELTA)
    answer = window_request(scripted, provision, api, context, session, head=SSE_HEAD, body=whole_events, cut=cut)
    assert answer.status == 502, answer.body
    assert json.loads(answer.body)["error"]["type"] == "api_error"
    assert errors(context) == [{"code": "turn_unconfirmed"}]
    reason = {"length": "incomplete", "chunked": "read_error"}[cut]
    logged = [line for line in capfd.readouterr().err.splitlines() if line.startswith(gateway_module.WINDOW_REFUSED)]
    assert logged == [f"{gateway_module.WINDOW_REFUSED} session_id={SESSION_ID} reason={reason}"]


def test_a_window_answer_that_stalls_is_refused(
    *,
    scripted: Callable[..., Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """The upstream sends part of the answer and then nothing until the gateway's read timeout ends the read: refused
    like an answer that broke off, for the read error (the timeout)."""
    made = Gateway.__init__

    def short(self: Gateway, *args: Any, **kwargs: Any) -> None:
        made(self, *args, **{**kwargs, "read_timeout": 0.5})

    monkeypatch.setattr(Gateway, "__init__", short)
    for found in list(gateway_module._GATEWAYS.values()):
        monkeypatch.setattr(found, "read_timeout", 0.5)
    part = framed(b"\n", b"\n\n", START)
    answer = window_request(scripted, provision, api, context, session, head=SSE_HEAD, body=part, cut="length", hold=5)
    assert answer.status == 502, answer.body
    assert json.loads(answer.body)["error"]["type"] == "api_error"
    assert errors(context) == [{"code": "turn_unconfirmed"}]
    logged = [line for line in capfd.readouterr().err.splitlines() if line.startswith(gateway_module.WINDOW_REFUSED)]
    assert logged == [f"{gateway_module.WINDOW_REFUSED} session_id={SESSION_ID} reason=read_error"]


def test_an_encoding_label_alone_is_refused(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
) -> None:
    """The refusal rests on the label, not on what the bytes look like: an upstream that names an encoding whose
    decoded form the gateway does not read is refused even when its raw bytes read as a clean stream."""
    clean = framed(b"\n", b"\n\n", START, DELTA)
    answer = window_request(
        scripted, provision, api, context, session, head=SSE_HEAD + b"Content-Encoding: x-custom\r\n", body=clean
    )
    assert answer.status == 502
    assert errors(context) == [{"code": "turn_unconfirmed"}]


def test_an_obfuscated_stream_reaches_the_client_only_as_the_checked_events(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
) -> None:
    """BOMs, lone `\\r`, `\\r\\r` and `\\n\\r\\n` ends, comments, other fields and multi-line data: the client gets the
    canonical stream of exactly the parsed events, and its own parse of it is those events."""
    answer = window_request(
        scripted, provision, api, context, session, head=SSE_HEAD + b"Content-Encoding: identity\r\n", body=OBFUSCATED
    )
    assert answer.status == 200, answer.body
    parsed = sdk_events(answer.body)
    assert [event["type"] for event in parsed] == ["message_start", "content_block_delta", "message_delta"]
    assert answer.body == window_stream(parsed)
    assert parsed == sdk_events(OBFUSCATED)  # the client reads what it would have read, nothing else
    assert answer.headers.get("Content-Encoding") is None
    assert answer.headers["Content-Type"].startswith("text/event-stream")
    assert int(answer.headers["Content-Length"]) == len(answer.body)
    usage = [body for session_id, body in journal_bodies(context, "usage") if session_id == SESSION_ID]
    assert [(record["input_tokens"], record["output_tokens"]) for record in usage] == [(7, 9)]


@pytest.mark.parametrize(
    "hidden",
    [
        BOM + b"data: " + TOOL_START + b"\r\r",
        b"data: " + TOOL_START + b"\n\r\n",
        b"data: " + TOOL_START + b"\r" + BOM + b"\r",
    ],
    ids=["bom-data", "lf-crlf", "bom-only-line"],
)
def test_a_tool_call_hidden_by_framing_is_refused(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    hidden: bytes,
) -> None:
    body = framed(b"\n", b"\n\n", START) + hidden + framed(b"\n", b"\n\n", DELTA)
    assert any(event.get("type") == "content_block_start" for event in sdk_events(body))  # the client would see it
    answer = window_request(scripted, provision, api, context, session, head=SSE_HEAD, body=body)
    assert answer.status == 502
    assert errors(context) == [{"code": "turn_unconfirmed"}]


def test_a_json_window_answer_is_dumped_again(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
) -> None:
    upstream_body = (
        b'\xef\xbb\xbf  {"type": "message",\r\n "content": [{"type": "text", "text": "<summary>x</summary>"}]}  '
    )
    answer = window_request(
        scripted,
        provision,
        api,
        context,
        session,
        head=b"Content-Type: application/json\r\n",
        body=upstream_body,
        stream=False,
    )
    # a BOM in front of a JSON answer does not parse: refused (fail closed)
    assert answer.status == 502
    clean = b'{"type": "message",\r\n "content": [{"type": "text", "text": "<summary>x</summary>"}]}  '
    errors_before = len(errors(context))
    second = window_request(
        scripted, provision, api, context, session, head=b"Content-Type: application/json\r\n", body=clean, stream=False
    )
    assert second.status == 200, second.body
    assert second.body == b'{"type":"message","content":[{"type":"text","text":"<summary>x</summary>"}]}'
    assert int(second.headers["Content-Length"]) == len(second.body)
    assert len(errors(context)) == errors_before


@pytest.mark.parametrize("stream", [False, True], ids=["json", "events"])
def test_a_page_in_place_of_a_window_answer_never_reaches_the_client(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    stream: bool,
) -> None:
    """A text that is neither JSON nor a stream is refused for a request for JSON. For a stream it is one without any
    event: the client gets it empty and asks again without streaming, and then such a text is refused."""
    head, body = b"Content-Type: text/html\r\n", b"<html>\nupstream error\n</html>\n"
    answer = window_request(scripted, provision, api, context, session, head=head, body=body, stream=stream)
    assert b"upstream" not in answer.body
    if stream:
        assert (answer.status, answer.body, errors(context)) == (200, b"", [])
        assert answer.headers["Content-Type"].startswith("text/event-stream")
    else:
        assert (answer.status, errors(context)) == (502, [{"code": "turn_unconfirmed"}])


@pytest.mark.parametrize(("step", "what"), [("_charge", "charging"), ("_settle", "journaling")])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "events"])
def test_a_failure_after_a_window_answer_was_checked_costs_no_answer(
    *,
    scripted: Callable[[bytes, bytes], Scripted],
    provision: Provision,
    api: Api,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    stream: bool,
    step: str,
    what: str,
) -> None:
    """The answer was read and checked whole when it is charged and journaled: it is passed on, and a line says what
    failed."""

    def fails(_self: Gateway, _stream: Any) -> None:
        raise RuntimeError("some of the content")

    monkeypatch.setattr(Gateway, step, fails)
    whole = b'{"type":"message","content":[{"type":"text","text":"short"}]}'
    head, body = (SSE_HEAD, framed(b"\n", b"\n\n", START, DELTA)) if stream else (b"", whole)
    answer = window_request(scripted, provision, api, context, session, head=head, body=body, stream=stream)
    assert answer.status == 200, answer.body
    assert answer.body == (window_stream([json.loads(START), json.loads(DELTA)]) if stream else whole)
    assert errors(context) == []
    said = [line for line in capfd.readouterr().err.splitlines() if "of an answer failed" in line]
    assert said == [f"agent-guest-api: {what} the usage of an answer failed: RuntimeError"]


def test_an_ordinary_answer_is_forwarded_byte_for_byte(
    *, scripted: Callable[[bytes, bytes], Scripted], provision: Provision, api: Api, context: ControlContext
) -> None:
    """Only a window answer is re-serialized: a confirmed turn's answer reaches the client as the upstream sent it,
    framing and encoding header included, and its usage is metered as before."""
    body = framed(b"\r\n", b"\r\n\r\n", START, DELTA)
    upstream = scripted(SSE_HEAD + b"Content-Encoding: identity\r\n", body)
    provision("api_key", upstream.url, models={OPUS: 200_000})
    answer = api.request("POST", MESSAGES, {**messages(OPUS, stream=True), "tools": TOOLS})
    assert answer.status == 200
    assert answer.body == body
    assert answer.headers["Content-Encoding"] == "identity"
    usage = [record for session_id, record in journal_bodies(context, "usage") if session_id == SESSION_ID]
    assert [(record["input_tokens"], record["output_tokens"]) for record in usage] == [(7, 9)]
