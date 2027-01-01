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
from agent_runner.profiles import model as runner_profiles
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


BROWSER_INPUT = (
    "browser_click",
    "browser_dialog",
    "browser_download",
    "browser_evaluate",
    "browser_hover",
    "browser_press",
    "browser_select",
    "browser_type",
    "browser_upload",
)
"""The browser tools that act in a page: they need the right `browser.input` (ADR-912 section 2)."""
BROWSER_READS = frozenset(
    {"browser_navigate", "browser_screenshot", "browser_scroll", "browser_snapshot", "browser_tabs", "browser_wait"}
)
LOOKUPS = [
    "browser.close",
    "browser.open",
    "github.checkout",
    "github.comment",
    "github.create_issue",
    "github.get_checks",
    "github.get_issue",
    "github.get_job_logs",
    "github.get_pull_request",
    "github.list_commits",
    "github.list_issues",
    "github.list_pull_requests",
    "github.list_repositories",
    "github.list_reviews",
    "github.release_rules",
    "github.update_issue",
    "github.update_pull_request",
    "pull.note",
    "pull.note_list",
]
"""The built-in snapshot's types since ADR-4767 (`agent_hub.profiles.model.ORCHESTRATOR_OPERATIONS`)."""


def test_the_orchestrator_is_offered_the_reads_of_tasks_and_its_read_only_lookups() -> None:
    """ADR-320 section 3 (the owner's decision of 2026-12-01) and ADR-912 (2026-12-10): no file tool that writes, no
    question tool; of the platform tools the reads of tasks, the operation tools of its lookups and, by its types, the
    browser tools that open and read a page; the file reads and web search stay; every other profile keeps the file
    tools."""
    orchestrator = {"name": "orchestrator", "operations": LOOKUPS, "reads": "all"}
    hidden = set(profiles.disallowed_tools(orchestrator))
    assert {"Edit", "Write", "NotebookEdit", "AskUserQuestion"} <= hidden
    assert not {"Read", "Glob", "Grep", "WebSearch"} & hidden
    offered = {tool for tool in PLATFORM_TOOLS if f"mcp__platform__{tool}" not in hidden}
    assert offered == profiles.ORCHESTRATOR_READS | profiles.ORCHESTRATOR_LOOKUPS | BROWSER_READS
    assert profiles.ORCHESTRATOR_TOOLS == profiles.ORCHESTRATOR_READS | profiles.ORCHESTRATOR_LOOKUPS
    for withheld in ("workvm_exec", "workvm_browse", "dfx_debug", "get_whiteboard", *BROWSER_INPUT):
        assert f"mcp__platform__{withheld}" in hidden, withheld
    for withheld in ("list_members", "list_workgroups", "get_usage", "get_subagent_result", "list_audit"):
        assert f"mcp__platform__{withheld}" in hidden
    browser = {tool for tool in PLATFORM_TOOLS if tool.startswith("browser_")}
    assert browser == BROWSER_READS | set(BROWSER_INPUT)
    assert not {"Edit", "Write", "Read"} & set(profiles.disallowed_tools({**orchestrator, "name": "merge"}))
    # the profile decides, not the name: with the right the input tools are offered, to the orchestrator as well
    with_input = {**orchestrator, "operations": [*LOOKUPS, "browser.input"]}
    for profile in (with_input, {**with_input, "name": "read_only"}):
        assert not {f"mcp__platform__{tool}" for tool in BROWSER_INPUT} & set(profiles.disallowed_tools(profile))
    # every typed tool follows the hub's profile, not a list of the guest: a type the hub gives is offered (E-76)
    typed = set(profiles.disallowed_tools({**orchestrator, "operations": [*LOOKUPS, "workvm.request", "dfx.debug"]}))
    assert not {"mcp__platform__workvm_exec", "mcp__platform__workvm_browse", "mcp__platform__dfx_debug"} & typed
    # the right alone opens nothing: an input tool needs browser.open as well
    alone = set(profiles.disallowed_tools({"name": "x", "operations": ["browser.input"], "reads": "all"}))
    assert {f"mcp__platform__{tool}" for tool in BROWSER_INPUT} <= alone
    # its types are allowed; every other operation type is refused locally, one of every forbidden group
    assert all(profiles.refusal(orchestrator, op_type) is None for op_type in LOOKUPS)
    for op_type in (
        "github.merge",
        "github.commit",
        "github.rerun",
        "github.workflow_dispatch",
        "github.create_pull_request",
        "review.verdict",
        "test.run",
        "workvm.request",
        "mail.find",
        "dfx.debug",
        "subagent.request",
        "human.question",
    ):
        assert profiles.refusal(orchestrator, op_type) == {
            "code": "rights_denied",
            "message": "This session works with the rights profile orchestrator, which does not allow this operation "
            "type.",
        }
    assert profiles.writes_files(None)
    assert profiles.writes_files(READ_ONLY)
    assert not profiles.writes_files(orchestrator)


TASK_ORCHESTRATOR_OPERATIONS = [
    "browser.close",
    "browser.open",
    "dfx.debug",
    "github.checkout",
    "github.comment",
    "github.create_issue",
    "github.get_pull_request",
    "github.merge",
    "github.rerun",
    "github.update_issue",
    "github.update_pull_request",
    "human.approval",
    "human.question",
    "review.verdict",
    "subagent.instruct",
    "subagent.request",
    "subagent.stop",
    "task.mode",
    "task.set_title",
]
"""A part of the built-in `task_orchestrator` (`agent_hub.profiles.model.BUILTIN`, ADR-1012 section 2): the classes
read, delegate, ask, review and merge without the deploys, and the coordinating types of write and run
(`agent_hub.profiles.model.COORDINATION_WRITES`); no work VM, no commit."""
WITHHELD = ["Edit", "NotebookEdit", "Write"]
TASK_ORCHESTRATOR = {
    "name": "task_orchestrator",
    "operations": TASK_ORCHESTRATOR_OPERATIONS,
    "reads": "all",
    "withheld_tools": WITHHELD,
    "brief": "orchestrator_session",
}
"""The profile as the hub sends it for an orchestrator session (`agent_hub.profiles.device_state.device_json`, rule
E-76): the withheld tools and the brief decided by the hub, without `children_at_hub`, which only the runner reads."""
NAMED_ONLY = {key: value for key, value in TASK_ORCHESTRATOR.items() if key not in ("withheld_tools", "brief")}
"""The same profile without what the hub decided: an older runner's or hub's form."""


def test_the_task_orchestrator_writes_no_file_and_keeps_every_platform_tool() -> None:
    """ADR-1012 section 2: the file tools that write are withheld; unlike the hosted orchestrator it keeps the file
    reads, `AskUserQuestion`, web search and every platform tool its profile allows (the typed ones by its types)."""
    hidden = set(profiles.disallowed_tools(TASK_ORCHESTRATOR))
    assert not profiles.writes_files(TASK_ORCHESTRATOR)
    assert not profiles.hosted(TASK_ORCHESTRATOR)
    assert profiles.withheld(TASK_ORCHESTRATOR) == frozenset(WITHHELD)
    assert {"Edit", "NotebookEdit", "Write"} <= hidden
    assert not {"Read", "Glob", "Grep", "AskUserQuestion", "WebSearch"} & hidden
    offered = {tool for tool in PLATFORM_TOOLS if f"mcp__platform__{tool}" not in hidden}
    untyped = {tool for tool in PLATFORM_TOOLS if tool_type(tool) is None}
    assert offered == untyped | BROWSER_READS | {"dfx_debug"}
    assert {"get_subagent_result", "list_operations", "get_whiteboard", "list_members", "get_usage"} <= offered
    # exactly the file tools that write and the tools of types it lacks: work VM and browser input
    workvm = {f"mcp__platform__{tool}" for tool in PLATFORM_TOOLS if tool.startswith("workvm_")}
    browser_input = {f"mcp__platform__{tool}" for tool in BROWSER_INPUT}
    assert hidden == {"Edit", "NotebookEdit", "Write"} | workvm | browser_input
    # without a write tool everything else equals any profile with the same types (the list withholds only the files)
    assert hidden - {"Edit", "NotebookEdit", "Write"} == set(
        profiles.disallowed_tools({**NAMED_ONLY, "name": "development"})
    )
    for op_type in ("github.commit", "github.push", "test.run", "workvm.request", "github.create_pull_request"):
        refused = profiles.refusal(TASK_ORCHESTRATOR, op_type)
        assert refused is not None
        assert "rights profile task_orchestrator" in refused["message"]
    assert all(profiles.refusal(TASK_ORCHESTRATOR, op_type) is None for op_type in TASK_ORCHESTRATOR_OPERATIONS)


def test_the_hub_decides_the_withheld_tools_not_the_name() -> None:
    """Rule E-76 (second review of #1012): the guest withholds the file tools of whatever profile names them in
    `withheld_tools`, and of none by its name - `task_orchestrator` without the list (an older runner's or hub's form)
    keeps them, and one withheld writing tool takes every file write with it (`writes_files`)."""
    assert profiles.writes_files(NAMED_ONLY)
    assert profiles.withheld(NAMED_ONLY) == frozenset()
    assert not {"Edit", "NotebookEdit", "Write"} & set(profiles.disallowed_tools(NAMED_ONLY))
    assert profiles.withheld(None) == frozenset()
    renamed = {**TASK_ORCHESTRATOR, "name": "development"}
    assert not profiles.writes_files(renamed)
    assert {"Edit", "NotebookEdit", "Write"} <= set(profiles.disallowed_tools(renamed))
    for one in WITHHELD:
        alone = {**READ_ONLY, "withheld_tools": [one]}
        assert not profiles.writes_files(alone), one
        assert {"Edit", "NotebookEdit", "Write"} <= set(profiles.disallowed_tools(alone)), one
    # the contract allows exactly the tools the guest knows as writing files, the runner reads the same list
    common = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))
    listed = common["$defs"]["device_agent_profile"]["properties"]["withheld_tools"]["items"]["enum"]
    assert listed == list(profiles.FILE_WRITE_TOOLS) == sorted(runner_profiles.WITHHELD_TOOLS)


def test_only_the_hosted_orchestrator_is_hosted() -> None:
    assert profiles.hosted({"name": "orchestrator", "operations": []})
    assert not profiles.hosted(None)
    assert not profiles.hosted(READ_ONLY)
    assert not profiles.hosted(TASK_ORCHESTRATOR)
    assert not hasattr(profiles, "NO_FILE_WRITES")
    assert not hasattr(profiles, "TASK_ORCHESTRATOR")


def test_the_hosted_orchestrator_is_offered_what_it_was_before() -> None:
    """The withheld tools of the profile ``orchestrator`` are unchanged by ADR-1012: its own tools, every file tool
    that writes, the question tool and every untyped platform tool but its reads and lookups."""
    orchestrator = {"name": "orchestrator", "operations": LOOKUPS, "reads": "all"}
    untyped = {tool for tool in PLATFORM_TOOLS if tool_type(tool) is None}
    expected = {"AskUserQuestion", "Edit", "NotebookEdit", "Write"}
    expected |= {f"mcp__platform__{tool}" for tool in untyped - profiles.ORCHESTRATOR_TOOLS}
    expected |= {f"mcp__platform__{tool}" for tool in PLATFORM_TOOLS if tool.startswith("workvm_")}
    expected |= {f"mcp__platform__{tool}" for tool in (*BROWSER_INPUT, "dfx_debug")}
    assert profiles.disallowed_tools(orchestrator) == tuple(sorted(expected))


def test_the_guest_and_the_runner_map_the_same_tools_to_browser_input() -> None:
    """The guest withholds and the runner refuses the same tools without the right (ADR-912 section 2)."""
    exact = {tool: need for tool, need in profiles.TOOL_TYPES.items() if need == profiles.BROWSER_INPUT}
    assert exact == dict(runner_profiles.TOOL_NAMES)
    assert profiles.BROWSER_INPUT == runner_profiles.BROWSER_INPUT


def test_an_old_orchestrator_snapshot_is_not_offered_the_browser() -> None:
    """A session that still runs with the old snapshot (no operation type, ADR-912 section 4): the browser tools follow
    `browser.open` like for every profile, so none is offered; everything it requests is refused."""
    hidden = set(profiles.disallowed_tools({"name": "orchestrator", "operations": [], "reads": "all"}))
    assert {f"mcp__platform__{tool}" for tool in PLATFORM_TOOLS if tool.startswith("browser_")} <= hidden
    assert profiles.refusal({"name": "orchestrator", "operations": []}, "github.get_issue") is not None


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


def test_the_session_facts_carry_the_brief_the_hub_sent(context: ControlContext) -> None:
    """Rule E-76: the brief comes from the profile's `brief`, never from its name."""
    manager = sessions.manager(context)
    limits = {"memory_max": 1, "cpu_quota": 1, "tasks_max": 1, "runtime_max_sec": 1}
    data = {
        "session_id": SESSION_ID,
        "task_id": SESSION_ID,
        "parent_session_id": None,
        "depth": 0,
        "model": {"model_id": None},
        "limits": limits,
    }
    found = manager._facts({**data, "profile": TASK_ORCHESTRATOR}, restarted=False)
    assert (found.profile_name, found.brief) == ("task_orchestrator", "orchestrator_session")
    assert manager._facts({**data, "profile": NAMED_ONLY}, restarted=False).brief is None
    assert manager._facts(data, restarted=False).brief is None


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
