"""U-GST-policy (ADR-1012 section 2, rule E-76): the PreToolUse hook denies the file tools that write to a session whose
profile names them in ``withheld_tools`` (the hub sends them for the orchestrator session) by rule 2 like every withheld
tool, and keeps the file reads and every platform tool its profile allows; the hosted orchestrator keeps its own
sentence for ``Write`` and ``Edit`` (ADR-320), and every other profile - also ``task_orchestrator`` without the list -
still writes inside its workspace."""

from __future__ import annotations

import pytest

from agent_guest.control import ControlContext
from agent_guest.control_routes import hooks as control_hooks
from agent_guest.policy import REASONS, TOOL_FORBIDDEN
from agent_guest.state import Session
from tests.platform.guest.hooks.conftest import HookClient, bodies, tool_body
from tests.platform.guest.test_profiles import LOOKUPS, NAMED_ONLY, TASK_ORCHESTRATOR


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        # the file tools that write, also into repos/ of the workspace
        ("Write", {"file_path": "notes.txt"}, ("deny", 2)),
        ("Write", {"file_path": "repos/example-org/example-repo/a.py"}, ("deny", 2)),
        ("Edit", {"file_path": "notes.txt"}, ("deny", 2)),
        ("NotebookEdit", {}, ("deny", 2)),
        # the tools of types it lacks
        ("mcp__platform__workvm_exec", {"command": "ls"}, ("deny", 2)),
        ("mcp__platform__browser_click", {"target": "e1"}, ("deny", 2)),
        # what it keeps: the file reads and every platform tool of its profile, unlike the hosted orchestrator
        ("Read", {"file_path": "notes.txt"}, ("allow", 7)),
        ("Grep", {"pattern": "x"}, ("allow", 7)),
        ("Glob", {"pattern": "*"}, ("allow", 7)),
        ("mcp__platform__get_subagent_result", {}, ("allow", 1)),
        ("mcp__platform__list_operations", {}, ("allow", 1)),
        ("mcp__platform__request_operation", {}, ("allow", 1)),
        ("mcp__platform__get_whiteboard", {}, ("allow", 1)),
        ("mcp__platform__list_members", {}, ("allow", 1)),
        ("mcp__platform__dfx_debug", {}, ("allow", 1)),
        ("mcp__platform__browser_navigate", {"url": "https://example.com/"}, ("allow", 1)),
        # reading stays inside the workspace like for every session
        ("Read", {"file_path": "/etc/passwd"}, ("deny", 6)),
    ],
)
def test_the_hook_denies_the_task_orchestrator_every_file_write(
    *,
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, object],
    expected: tuple[str, int],
) -> None:
    decision, rule = expected
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: TASK_ORCHESTRATOR)
    answer = hook_client.post("PreToolUse", tool_body("PreToolUse", tool, arguments)).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == decision
    (record,) = bodies(context, "session.hook")
    assert (record["tool"], record["decision"], record["rule"]) == (tool, decision, rule)
    if rule == 2:
        assert record["reason"] == TOOL_FORBIDDEN.format(name=tool)
        assert answer["hookSpecificOutput"]["permissionDecisionReason"] == record["reason"]


@pytest.mark.parametrize("tool", ["Write", "Edit"])
def test_the_hosted_orchestrator_keeps_its_own_sentence(
    *,
    hook_client: HookClient,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
) -> None:
    """ADR-320: `Write` and `Edit` of the profile ``orchestrator`` still reach rule 5 with `write_orchestrator`."""
    orchestrator = {"name": "orchestrator", "operations": LOOKUPS, "reads": "all"}
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: orchestrator)
    body = tool_body("PreToolUse", tool, {"file_path": f"{session.workspace}/x.txt"})
    answer = hook_client.post("PreToolUse", body).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    (record,) = bodies(context, "session.hook")
    assert (record["rule"], record["reason"]) == (5, REASONS["write_orchestrator"])


@pytest.mark.parametrize(
    "profile",
    [
        None,
        {**NAMED_ONLY, "name": "development"},
        NAMED_ONLY,
        {key: value for key, value in TASK_ORCHESTRATOR.items() if key != "withheld_tools"},
    ],
)
def test_every_other_profile_still_writes_in_its_workspace(
    *,
    hook_client: HookClient,
    context: ControlContext,
    ws_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    profile: dict[str, object] | None,
) -> None:
    """The hub's list decides, not the types and not the name (rule E-76): a profile with the same types, also named
    ``task_orchestrator`` or with the brief, writes when it names no withheld tool (rule 7)."""
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: profile)
    body = tool_body("PreToolUse", "Write", {"file_path": f"{ws_session.workspace}/new.txt"})
    answer = hook_client.post("PreToolUse", body).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == "allow"
    (record,) = bodies(context, "session.hook")
    assert (record["decision"], record["rule"]) == ("allow", 7)


def test_a_profile_of_another_name_with_the_list_is_denied_the_file_writes(
    *,
    hook_client: HookClient,
    context: ControlContext,
    ws_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule E-76: the list withholds whatever the profile is named."""
    renamed = {**TASK_ORCHESTRATOR, "name": "development"}
    monkeypatch.setattr(control_hooks, "session_profile", lambda ctx, session_id: renamed)
    body = tool_body("PreToolUse", "Write", {"file_path": f"{ws_session.workspace}/new.txt"})
    answer = hook_client.post("PreToolUse", body).json()
    assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    (record,) = bodies(context, "session.hook")
    assert (record["decision"], record["rule"]) == ("deny", 2)
