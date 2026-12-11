"""U-GST-policy rule 1b (13-work-vm.md section 13.7, decision KOR-44 point 11): Claude Code's own ``WebSearch`` is
allowed for a session whose model access is ``api_key`` or ``subscription`` and denied by rule 2 for the platform
access (and for an unknown access); ``WebFetch`` stays denied for every access. A session with the rights profile
``analysis`` (ADR-097 section 2) is denied it by rule 2 whatever its access; the hosted orchestrator keeps it
(ADR-912)."""

from __future__ import annotations

import pytest

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.control_routes import hooks as control_hooks
from agent_guest.policy import REASONS, TOOL_FORBIDDEN, WEB_SEARCH_ACCESS, Decision, Policy
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.hooks.conftest import HookClient, bodies, tool_body
from tests.platform.guest.test_profiles import LOOKUPS

SEARCH = {"query": "agent platform browser"}


def test_the_accesses_with_web_search() -> None:
    assert frozenset({"api_key", "subscription"}) == WEB_SEARCH_ACCESS


def test_policy_rule_1b() -> None:
    policy = Policy("/w", "/h.md")
    assert policy.evaluate("WebSearch", SEARCH, web_search=True) == Decision("allow", 1)
    denied = policy.evaluate("WebSearch", SEARCH)
    assert (denied.decision, denied.rule, denied.reason) == ("deny", 2, TOOL_FORBIDDEN.format(name="WebSearch"))
    # `web_search` never allows another tool
    assert policy.evaluate("WebFetch", {"url": "https://example.com/"}, web_search=True).rule == 2
    assert policy.evaluate("Bash", {}, web_search=True).rule == 2


@pytest.mark.parametrize(
    ("access", "expected"),
    [("subscription", ("allow", 1)), ("api_key", ("allow", 1)), ("platform", ("deny", 2)), (None, ("deny", 2))],
)
def test_the_session_access_decides(
    *,
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    access: str | None,
    expected: tuple[str, int],
) -> None:
    decision, rule = expected
    asked: list[str] = []

    def session_access(ctx: ControlContext, session_id: str) -> str | None:
        asked.append(session_id)
        return access

    monkeypatch.setattr(control_hooks, "session_access", session_access)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "WebSearch", SEARCH)).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == decision
    assert asked == [session.id]
    (record,) = bodies(context, "session.hook")
    assert (record["tool"], record["decision"], record["rule"]) == ("WebSearch", decision, rule)


def test_other_tools_do_not_look_up_the_access(
    hook_client: HookClient, context: ControlContext, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def session_access(ctx: ControlContext, session_id: str) -> str | None:
        raise AssertionError("not needed")

    monkeypatch.setattr(control_hooks, "session_access", session_access)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "WebFetch", {"url": "https://example.com/"}))
    assert answer.json()["hookSpecificOutput"]["permissionDecision"] == "deny"


ANALYSIS = {"name": "analysis", "operations": ["human.question"], "reads": "all"}


@pytest.mark.parametrize(
    ("profile", "expected"),
    [(None, ("allow", 1)), ({**ANALYSIS, "name": "read_only"}, ("allow", 1)), (ANALYSIS, ("deny", 2))],
)
def test_the_analysis_profile_withholds_web_search(
    *,
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    profile: dict[str, object] | None,
    expected: tuple[str, int],
) -> None:
    decision, rule = expected
    monkeypatch.setattr(control_hooks, "session_access", lambda ctx, session_id: "subscription")
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: profile)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", "WebSearch", SEARCH)).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == decision
    (record,) = bodies(context, "session.hook")
    assert (record["tool"], record["decision"], record["rule"]) == ("WebSearch", decision, rule)
    if decision == "deny":
        assert record["reason"] == TOOL_FORBIDDEN.format(name="WebSearch")
        assert answer["hookSpecificOutput"]["permissionDecisionReason"] == record["reason"]


ORCHESTRATOR = {"name": "orchestrator", "operations": LOOKUPS, "reads": "all"}
"""The built-in snapshot since ADR-912: its read-only lookups, the browser without the right `browser.input`."""


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        # one tool of every forbidden group of the owner's decisions of 2026-12-01 and 2026-12-10 (ADR-320, ADR-912)
        ("mcp__platform__workvm_exec", {"command": "ls"}, ("deny", 2)),
        ("mcp__platform__browser_click", {"target": "e1"}, ("deny", 2)),
        ("mcp__platform__browser_type", {"target": "e1", "text": "x"}, ("deny", 2)),
        ("mcp__platform__browser_press", {"key": "Enter"}, ("deny", 2)),
        ("mcp__platform__browser_evaluate", {"expression": "1"}, ("deny", 2)),
        ("mcp__platform__browser_upload", {"target": "e1", "paths": ["a"]}, ("deny", 2)),
        ("mcp__platform__browser_download", {"url": "https://example.com/"}, ("deny", 2)),
        ("mcp__platform__dfx_debug", {}, ("deny", 2)),
        ("mcp__platform__get_whiteboard", {}, ("deny", 2)),
        ("mcp__platform__list_members", {}, ("deny", 2)),
        ("mcp__platform__list_workgroups", {}, ("deny", 2)),
        ("mcp__platform__get_usage", {}, ("deny", 2)),
        ("mcp__platform__get_subagent_result", {}, ("deny", 2)),
        ("NotebookEdit", {}, ("deny", 2)),
        # what it keeps: the reads of tasks, its own MCP server and its read-only lookups (ADR-912)
        ("mcp__platform__get_task", {}, ("allow", 1)),
        ("mcp__platform__get_task_messages", {}, ("allow", 1)),
        ("mcp__platform__list_tasks", {}, ("allow", 1)),
        ("mcp__orchestrator__run", {"args": ["task", "create"]}, ("allow", 1)),
        ("WebSearch", SEARCH, ("allow", 1)),
        ("mcp__platform__request_operation", {}, ("allow", 1)),
        ("mcp__platform__get_operation", {}, ("allow", 1)),
        ("mcp__platform__browser_navigate", {"url": "https://example.com/"}, ("allow", 1)),
        ("mcp__platform__browser_snapshot", {}, ("allow", 1)),
        ("Read", {"file_path": "notes.txt"}, ("allow", 7)),
        ("Grep", {"pattern": "x"}, ("allow", 7)),
        ("Glob", {"pattern": "*"}, ("allow", 7)),
        # reading stays inside the workspace like for every session
        ("Read", {"file_path": "/etc/passwd"}, ("deny", 6)),
    ],
)
def test_the_hook_denies_every_tool_the_orchestrator_profile_withholds(
    *,
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, object],
    expected: tuple[str, int],
) -> None:
    """ADR-320 section 3, ADR-912: a withheld tool is denied by the PreToolUse hook (rule 2, before every other rule),
    not only left out of the offer - also every browser input tool although the profile allows `browser.open`; the
    reads of tasks, the MCP server `orchestrator`, `WebSearch` of a subscription session, the operation tools, the
    browser tools that read a page and the file reads inside the workspace stay."""
    decision, rule = expected
    monkeypatch.setattr(control_hooks, "session_access", lambda ctx, session_id: "subscription")
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: ORCHESTRATOR)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", tool, arguments)).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == decision
    (record,) = bodies(context, "session.hook")
    assert (record["tool"], record["decision"], record["rule"]) == (tool, decision, rule)
    if decision == "deny" and rule == 2:
        assert record["reason"] == TOOL_FORBIDDEN.format(name=tool)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("mcp__platform__browser_navigate", {"url": "https://example.com/"}),
        ("mcp__platform__workvm_exec", {"command": "ls"}),
    ],
)
def test_an_orchestrator_snapshot_without_browser_open_keeps_the_browser_withheld(
    *,
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, object],
) -> None:
    """A session that still runs with the old snapshot (no operation type) is not offered the browser: the browser
    tools follow `browser.open` like for every profile (ADR-912 section 4)."""
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: {**ORCHESTRATOR, "operations": []})
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", tool, arguments)).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    (record,) = bodies(context, "session.hook")
    assert (record["decision"], record["rule"]) == ("deny", 2)


def test_the_orchestrator_keeps_its_own_sentence_for_writing(
    hook_client: HookClient, context: ControlContext, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`Write`/`Edit` of the orchestrator are left to rule 5 and its sentence `write_orchestrator` (ADR-320)."""
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: ORCHESTRATOR)
    body = tool_body("PreToolUse", "Write", {"file_path": f"{session.workspace}/x.txt"})
    answer = hook_client.post("PreToolUse", body).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    (record,) = bodies(context, "session.hook")
    assert (record["rule"], record["reason"]) == (5, REASONS["write_orchestrator"])


def test_the_profile_is_read_from_the_session_meta(context: ControlContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sessions.SessionManager, "profile", lambda _self, session_id: ANALYSIS)
    assert control_hooks.session_profile(context, SESSION_ID) == ANALYSIS
