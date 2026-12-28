"""U-GST-policy rule 2 of ``AskUserQuestion`` (ADR-2911; 05-runner.md section 5.3): a session asks no question. A main
session's call is denied with the sentence that says what to do instead, a subagent's with the one of every other
forbidden tool, and no operation is requested in either case."""

from __future__ import annotations

from typing import Any

import pytest

from agent_guest import questions
from agent_guest.apisock import ApiClient, ApiSockError
from agent_guest.control import ControlContext
from agent_guest.control_routes import hooks as control_hooks
from agent_guest.policy import TOOL_FORBIDDEN, Policy
from agent_guest.state import Session
from tests.platform.guest.hooks.conftest import HookClient, bodies, tool_body

ASK_INPUT: dict[str, Any] = {
    "questions": [
        {
            "question": "Which database should the service use?",
            "header": "Database",
            "options": [
                {"label": "PostgreSQL", "description": "the platform default"},
                {"label": "SQLite"},
            ],
            "multiSelect": False,
        },
        {"question": "Deploy now?", "options": [{"label": "Yes"}, {"label": "No"}]},
    ]
}


# ---------------------------------------------------------------- policy


def test_policy_rule_2() -> None:
    policy = Policy("/w", "/h.md")
    decision = policy.evaluate("AskUserQuestion", {}, main=True)
    assert (decision.decision, decision.rule, decision.reason) == ("deny", 2, questions.ASK_REFUSED)
    decision = policy.evaluate("AskUserQuestion", {})
    forbidden = TOOL_FORBIDDEN.format(name="AskUserQuestion")
    assert (decision.decision, decision.rule, decision.reason) == ("deny", 2, forbidden)
    # `main` never changes the decision for another tool
    assert policy.evaluate("Bash", {}, main=True).reason == TOOL_FORBIDDEN.format(name="Bash")
    assert policy.evaluate("mcp__platform__get_context", {}, main=True).rule == 1


def test_the_sentence_says_what_to_do_instead() -> None:
    for text in (questions.ASK_REFUSED, questions.REFUSED):
        assert "a session asks no question, hands nothing to a person and waits for none" in text
        assert "consistent with what exists, and professional" in text
        assert "Do the work" in text
        assert "person.request" not in text
        assert text.isprintable()
        assert text.isascii()
        assert len(text) <= 1024


# ---------------------------------------------------------------- end to end


@pytest.fixture
def depth(monkeypatch: pytest.MonkeyPatch) -> dict[str, int | None]:
    found: dict[str, int | None] = {"depth": 0}
    monkeypatch.setattr(control_hooks, "session_depth", lambda context, session_id: found["depth"])
    return found


@pytest.mark.parametrize("tool_input", [ASK_INPUT, {"questions": []}])
def test_a_main_session_asks_nobody(
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    depth: dict[str, int | None],
    tool_input: dict[str, Any],
) -> None:
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "AskUserQuestion", tool_input)).json()
    assert answer == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": questions.ASK_REFUSED,
        }
    }
    assert bodies(context, "operation.request") == []
    # rule 2: the runner audits it as `hook.denied` and counts it with the session's hook denies
    assert bodies(context, "session.hook") == [
        {
            "event": "PreToolUse",
            "tool": "AskUserQuestion",
            "decision": "deny",
            "rule": 2,
            "reason": questions.ASK_REFUSED,
        }
    ]


@pytest.mark.parametrize("value", [1, 2, None])
def test_a_subagent_or_unknown_session_is_denied_like_every_tool(
    hook_client: HookClient, context: ControlContext, session: Session, depth: dict[str, int | None], value: int | None
) -> None:
    depth["depth"] = value
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "AskUserQuestion", ASK_INPUT)).json()
    reason = TOOL_FORBIDDEN.format(name="AskUserQuestion")
    assert answer["hookSpecificOutput"]["permissionDecisionReason"] == reason
    assert bodies(context, "operation.request") == []
    assert bodies(context, "session.hook") == [
        {"event": "PreToolUse", "tool": "AskUserQuestion", "decision": "deny", "rule": 2, "reason": reason}
    ]


def test_the_control_op_takes_no_question(api_client: ApiClient, session: Session) -> None:
    args = {"session_id": session.id, "tool_name": "AskUserQuestion", "tool_input": {}, "question": "Why?"}
    with pytest.raises(ApiSockError) as error:
        api_client.call("hook.pre_tool_use", args)
    assert error.value.code == "request_invalid"
