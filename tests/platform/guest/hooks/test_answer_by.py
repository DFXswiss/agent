"""HOT-51 stage 2: the decision ops carry ``answer_by`` (``time.monotonic``, system-wide). A decision the control
process takes after it is the closed answer the API process has already given Claude Code: no prompt accepted, no
question asked, the deny journaled as Claude Code got it."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.control import ControlContext
from agent_guest.control_routes import hooks as control_hooks
from agent_guest.policy import BLOCK_REASON, deny_reason
from agent_guest.state import Session
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.hooks.conftest import bodies
from tests.platform.guest.hooks.test_ask_question import PASSED
from tests.platform.guest.hooks.test_prompts import PROMPT_ID


def past() -> float:
    return time.monotonic() - 1.0


def future() -> float:
    return time.monotonic() + 60.0


def register(control_client: ControlClient, session: Session, text: str = "x") -> None:
    reply = control_client.request("POST", f"/v1/sessions/{session.id}/prompts", {"prompt_id": PROMPT_ID, "text": text})
    assert reply.status == 200


def test_a_prompt_checked_after_answer_by_is_refused_and_stays_unused(
    api_client: ApiClient, session: Session, control_client: ControlClient, context: ControlContext
) -> None:
    register(control_client, session)
    late = api_client.call("prompt.check", {"session_id": session.id, "prompt": "x", "answer_by": past()})
    assert late == {"accepted": False, "speaker": None}
    assert bodies(context, "session.hook")[-1] == {
        "event": "UserPromptSubmit",
        "decision": "block",
        "reason": BLOCK_REASON,
    }  # journaled as what Claude Code got
    # the registration is still unused: the delivery's next submission is accepted
    again = api_client.call("prompt.check", {"session_id": session.id, "prompt": "x", "answer_by": future()})
    assert again == {"accepted": True, "speaker": None}


@pytest.mark.parametrize("value", ["1", -1, True, [1]])
def test_a_bad_answer_by_is_refused(api_client: ApiClient, session: Session, value: Any) -> None:
    with pytest.raises(ApiSockError) as error:
        api_client.call("prompt.check", {"session_id": session.id, "prompt": "x", "answer_by": value})
    assert error.value.code == "request_invalid"
    args = {"session_id": session.id, "tool_name": "Read", "tool_input": {}, "answer_by": value}
    with pytest.raises(ApiSockError) as error:
        api_client.call("hook.pre_tool_use", args)
    assert error.value.code == "request_invalid"


@pytest.fixture
def main_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_hooks, "session_depth", lambda context, session_id: 0)


def test_a_tool_decided_after_answer_by_is_the_closed_deny_without_a_question(
    api_client: ApiClient, session: Session, context: ControlContext, main_session: None
) -> None:
    args = {
        "session_id": session.id,
        "tool_name": "AskUserQuestion",
        "tool_input": {},
        "question": "Which one?",
        "answer_by": past(),
    }
    answer = api_client.call("hook.pre_tool_use", args)
    reason = deny_reason("input_invalid")
    assert answer == {"decision": "deny", "rule": 4, "reason": reason}
    assert bodies(context, "operation.request") == []  # nobody is asked a question Claude Code was told is denied
    assert bodies(context, "session.hook") == [
        {"event": "PreToolUse", "tool": "AskUserQuestion", "decision": "deny", "rule": 4, "reason": reason}
    ]


def test_a_tool_decided_in_time_is_decided_as_before(
    api_client: ApiClient, session: Session, context: ControlContext, main_session: None
) -> None:
    args = {
        "session_id": session.id,
        "tool_name": "AskUserQuestion",
        "tool_input": {},
        "question": "Which one?",
        "answer_by": future(),
    }
    answer = api_client.call("hook.pre_tool_use", args)
    assert answer == {"decision": "deny", "rule": 1, "reason": PASSED}
    assert len(bodies(context, "operation.request")) == 1
