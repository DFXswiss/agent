"""U-GST-profiles (KOR-51, ADR-094 section 3): the guest is the third check of a rights profile - the platform tools a
profile excludes are not offered (``--disallowedTools``), and an operation the profile does not allow is recorded as
locally rejected (``rights_denied``) when the API process hands it to the control process, so the runner never
executes it. Without a profile nothing changes."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from agent_guest import profiles, sessions
from agent_guest.control import ControlContext
from agent_guest.policy import PLATFORM_TOOLS
from agent_guest.state import Session
from agent_runner.profiles.model import tool_type
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.test_control import OPERATION

READ_ONLY = {"name": "read_only", "operations": ["github.get_issue", "workvm.request"], "reads": "all"}


def test_without_a_profile_nothing_is_refused_or_hidden() -> None:
    assert profiles.operations(None) is None
    assert profiles.disallowed_tools(None) == ()
    assert profiles.refusal(None, "github.push") is None


def test_the_tools_a_profile_does_not_offer() -> None:
    hidden = profiles.disallowed_tools(READ_ONLY)
    assert hidden
    assert all(name.startswith("mcp__platform__browser_") or name == "mcp__platform__dfx_debug" for name in hidden)
    assert "mcp__platform__dfx_debug" in hidden  # the tool stands for dfx.debug (ADR-110 section 5)
    assert "mcp__platform__dfx_debug" not in profiles.disallowed_tools({**READ_ONLY, "operations": ["dfx.debug"]})
    everything = profiles.disallowed_tools({"name": "none", "operations": [], "reads": "task"})
    assert "mcp__platform__workvm_exec" in everything
    assert "mcp__platform__request_operation" not in everything
    assert "mcp__platform__get_task" not in everything


def test_the_analysis_is_not_offered_web_search() -> None:
    """ADR-097 section 2: the profile ``analysis`` hides the model's own web search besides the tools of its types;
    a profile without the name keeps it."""
    analysis = {"name": "analysis", "operations": ["human.question", "subagent.request"], "reads": "workgroup"}
    hidden = profiles.disallowed_tools(analysis)
    assert hidden[0] == "WebSearch"
    assert hidden[1:] == profiles.disallowed_tools({**analysis, "name": "read_only"})
    assert "WebSearch" not in profiles.disallowed_tools(READ_ONLY)
    assert profiles.disallowed_tools({"operations": []}) == profiles.disallowed_tools({**analysis, "name": "x"})


def test_the_orchestrator_is_offered_no_file_writing_and_no_development_tools() -> None:
    """ADR-111 section 3: the hosted orchestrator's profile withholds Claude Code's file-writing tools and every work VM
    and browser tool; any other profile keeps the file tools."""
    orchestrator = {"name": "orchestrator", "operations": ["subagent.request", "github.merge"], "reads": "all"}
    hidden = profiles.disallowed_tools(orchestrator)
    assert {"Edit", "Write", "NotebookEdit", "mcp__platform__workvm_exec", "mcp__platform__browser_navigate"} <= set(
        hidden
    )
    assert "Read" not in hidden
    assert "WebSearch" in hidden  # E-48: the orchestrator only monitors and instructs
    assert "mcp__platform__get_task" not in hidden
    assert "mcp__platform__request_operation" not in hidden
    assert not {"Edit", "Write"} & set(profiles.disallowed_tools({**orchestrator, "name": "merge"}))
    withholdable = ("WebSearch", "Write", "Edit", "NotebookEdit", "mcp__platform__workvm_exec", "mcp__platform__dfx_debug")
    for tool in withholdable:
        assert profiles.withholdable(tool), tool
    for tool in ("Bash", "Read", "AskUserQuestion", "mcp__platform__get_task", "mcp__platform__request_operation"):
        assert not profiles.withholdable(tool), tool
    assert profiles.writes_files(None)
    assert profiles.writes_files(READ_ONLY)
    assert not profiles.writes_files(orchestrator)


def test_refusal() -> None:
    assert profiles.refusal(READ_ONLY, "github.get_issue") is None
    refused = profiles.refusal(READ_ONLY, "github.push")
    assert refused is not None
    assert refused["code"] == "rights_denied"
    assert "read_only" in refused["message"]


def test_an_operation_outside_the_profile_is_recorded_rejected(
    api_client: object,
    control_client: object,
    context: ControlContext,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passed = {**OPERATION, "local_check": "passed"}
    api_client.pending_create(SESSION_ID, "operation", passed)  # type: ignore[attr-defined]
    monkeypatch.setattr(sessions.SessionManager, "profile", lambda _self, _session_id: READ_ONLY)
    pending = api_client.pending_create(SESSION_ID, "operation", passed)  # type: ignore[attr-defined]
    allowed = {**passed, "operation_id": "01a1ee56-5e00-7004-8f1b-340691d99f05", "type": "github.get_issue"}
    api_client.pending_create(SESSION_ID, "operation", allowed)  # type: ignore[attr-defined]
    records = control_client.request("GET", "/v1/journal").json()["records"]  # type: ignore[attr-defined]
    bodies = [record["body"] for record in records if record["kind"] == "operation.request"]
    assert bodies[0]["local_check"] == "passed"
    assert bodies[1]["pending_id"] == pending
    assert (bodies[1]["local_check"], bodies[1]["local_error"]["code"]) == ("rejected", "rights_denied")
    answer = api_client.pending_wait(pending, SESSION_ID, 0)  # type: ignore[attr-defined]
    assert (answer["result"]["status"], answer["result"]["error"]["code"]) == ("rejected", "rights_denied")
    assert bodies[2]["local_check"] == "passed"
    assert context is not None


def test_the_stored_profile(tmp_path: Path, context: ControlContext, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = sessions.manager(context)
    monkeypatch.setattr(manager, "paths", dataclasses.replace(manager.paths, meta_dir=str(tmp_path)))
    assert manager.profile(SESSION_ID) is None
    manager._write_meta(SESSION_ID, {"profile": READ_ONLY})
    assert manager.profile(SESSION_ID) == READ_ONLY
    manager._write_meta(SESSION_ID, {"profile": "broken"})
    assert manager.profile(SESSION_ID) is None


def test_every_platform_tool_has_a_class_in_the_contract() -> None:
    """E-19: a new platform tool without a class fails here (ADR-094 section 2); the guest and the runner map the work
    VM and browser tools to the type the contract names, every other tool needs no type of its own."""
    tools = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))["tools"]
    assert set(tools) == set(PLATFORM_TOOLS)
    for tool, needs in tools.items():
        expected = needs if needs not in ("read", "operation") else None
        assert tool_type(tool) == expected, tool
        hidden = profiles.disallowed_tools({"name": "x", "operations": [], "reads": "all"})
        assert (f"mcp__platform__{tool}" in hidden) == (expected is not None), tool
