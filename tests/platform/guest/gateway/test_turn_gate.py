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

from agent_guest.api_routes import model as model_routes
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.config import GuestConfig
from agent_guest.control import ControlContext
from agent_guest.control_routes import turns
from agent_guest.gateway import Gateway, can_act, overflow_of
from agent_guest.server import ApiContext
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.gateway.conftest import DEEPSEEK, Api, Started, journal_bodies, messages, text_step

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
    assert errors(context) == []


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
    assert wait_for_errors(context, 1) == [{"code": "context_overflow"}]
    assert turns.close(context, SESSION_ID) is True  # kept for the end of the turn
    assert api.request("POST", MESSAGES, acting(tools=TOOLS)).status == 400
    time.sleep(0.2)
    assert errors(context) == [{"code": "context_overflow"}]  # another invalid request is no overflow


def test_only_an_error_answer_saying_the_prompt_is_too_long_is_an_overflow() -> None:
    assert overflow_of({"type": "error", "error": {"type": "invalid_request_error", "message": TOO_LONG}})
    assert overflow_of({"type": "error", "error": {"message": "Prompt is too long"}})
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


def test_a_failing_overflow_report_is_only_logged(capsys: pytest.CaptureFixture[str]) -> None:
    control = Control(ApiSockError("unavailable"))
    Gateway(cast(ApiClient, control))._overflowed(SESSION_ID)
    assert control.calls == ["turn.overflow"]
    assert "turn.overflow failed: unavailable" in capsys.readouterr().err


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
