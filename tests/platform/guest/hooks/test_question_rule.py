"""The hub's question rule on the guest (ADR-2911, ADR-2194, the switch `work_through`): the form of the rule a start
hands, and that ``AskUserQuestion`` of a main session is denied whatever its start held (``test_ask_question.py``)."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_guest import questions, sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import hooks as control_hooks
from agent_guest.policy import REASONS, TOOL_FORBIDDEN, deny_reason
from agent_guest.schema import SchemaSet
from agent_guest.state import Session
from tests.platform.guest.hooks.conftest import HookClient, bodies, tool_body
from tests.platform.guest.hooks.test_ask_question import ASK_INPUT
from tests.platform.guest.test_profiles import LOOKUPS

RULE = {"reasons": ["sign_in", "missing_access", "reserved_approval", "order_conflict", "security"]}


@pytest.fixture(autouse=True)
def meta_dir(context: ControlContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The metas of the control process's session manager in the test's own directory: a start written by `start`
    never reaches the golden image's directory, where it would hold the rule for every later test of the session."""
    manager = sessions.manager(context)
    monkeypatch.setattr(manager, "paths", replace(manager.paths, meta_dir=str(tmp_path / "meta")))


@pytest.fixture
def depth(monkeypatch: pytest.MonkeyPatch) -> dict[str, int | None]:
    found: dict[str, int | None] = {"depth": 0}
    monkeypatch.setattr(control_hooks, "session_depth", lambda context, session_id: found["depth"])
    return found


def start(context: ControlContext, session: Session, rule: Any) -> None:
    """The meta of the session's current start, as `SessionManager.create` writes it, with `rule` as its question
    rule."""
    manager = sessions.manager(context)
    path = manager._meta_file(session.id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"identity": {"depth": 0}, questions.FIELD: rule}, handle)


# ---------------------------------------------------------------- the rule of a start


def test_the_rule_of_a_start() -> None:
    assert questions.reasons_of(RULE) == frozenset(RULE["reasons"])
    rules: list[Any] = [
        None,
        ["sign_in"],
        {"reasons": []},
        {"reasons": "sign_in"},
        {"reasons": ["Not a name"]},
        {"reasons": ["sign_in", "sign_in"]},
        {"reasons": ["sign_in"], "other": 1},
        {"reasons": [f"r{'a' * n}" for n in range(questions.REASONS_MAX + 1)]},
    ]
    for rule in rules:
        assert questions.reasons_of(rule) is None, rule


def test_the_sentence_is_a_deny_reason_of_the_contract(schemas: SchemaSet) -> None:
    assert REASONS[questions.CODE] == questions.ASK_REFUSED == deny_reason(questions.CODE)
    assert schemas.errors("mcp/objects.json#/$defs/deny_reason", questions.ASK_REFUSED) == []
    # the start request of the guest takes the rule; a reason has the form of the contract
    assert schemas.errors("guest/objects.json#/$defs/question_rule", RULE) == []
    # the two types stay in the contract, so an older runner reads their refusal
    assert schemas.errors("ops/human.question.params.json", {"question": "q", "reason": "sign_in"}) == []
    assert schemas.errors("ops/human.approval.params.json", {"question": "q", "reason": "reserved_approval"}) == []
    assert schemas.errors("ops/human.question.params.json", {"question": "q", "reason": "Not a name"}) != []


# ---------------------------------------------------------------- end to end


@pytest.mark.parametrize("rule", [RULE, None, {"reasons": []}])
def test_a_main_session_asks_nobody_whatever_its_start_held(
    hook_client: HookClient, context: ControlContext, session: Session, depth: dict[str, int | None], rule: Any
) -> None:
    start(context, session, rule)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "AskUserQuestion", ASK_INPUT)).json()
    assert answer["hookSpecificOutput"]["permissionDecisionReason"] == questions.ASK_REFUSED
    assert bodies(context, "operation.request") == []


def test_another_tool_is_not_touched_by_the_rule(
    hook_client: HookClient, context: ControlContext, session: Session, depth: dict[str, int | None]
) -> None:
    start(context, session, RULE)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "Bash", {"command": "ls"})).json()
    assert answer["hookSpecificOutput"]["permissionDecisionReason"] == TOOL_FORBIDDEN.format(name="Bash")
    assert bodies(context, "operation.request") == []


def test_the_hosted_orchestrator_keeps_its_own_way_of_asking(
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    depth: dict[str, int | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hosted orchestrator talks with its user in its own chat, never as an operation (ADR-2911 decision 10); its
    profile withholds `AskUserQuestion` (ADR-320), and that denial comes first."""
    orchestrator = {"name": "orchestrator", "operations": LOOKUPS, "reads": "all"}
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: orchestrator)
    start(context, session, RULE)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "AskUserQuestion", ASK_INPUT)).json()
    reason = answer["hookSpecificOutput"]["permissionDecisionReason"]
    assert reason == TOOL_FORBIDDEN.format(name="AskUserQuestion")
    assert bodies(context, "operation.request") == []
