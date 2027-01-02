"""U-RUN-profiles (KOR-51, ADR-094 section 3): work VM and browser tools need the type they stand for, reads stay
within the profile's reach, and every session start carries the profile (guest 0.4.0 and later) and a harness line."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from agent_runner.profiles import check, model, session_request
from agent_runner.queries.rights import ReadRefused, ReadScope
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm.browser_rules import BROWSER_RULES
from agent_runner.workvm.journal import Calls
from tests.platform.contracts.harness import CONTRACTS

from .test_state import MAIN, NARROW, READ_ONLY, WG, _session, section

RUNNER = {"name": "runner", "operations": ["workvm.request", "browser.open"], "reads": "workgroup"}


def local(sid: str = MAIN, vm_id: str | None = None, depth: int = 0) -> LocalSession:
    return LocalSession(
        id=sid,
        task_id="0193000b-0000-7000-8000-000000000002",
        org_id="0193000b-0000-7000-8000-000000000003",
        wg_id=WG,
        vm_id=vm_id,
        parent_id=None,
        depth=depth,
        state="working",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id="0193000b-0000-7000-8000-000000000004",
        created_at=datetime(2026, 11, 25, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


def with_pool(dsn: str, body: Any) -> None:
    async def main() -> None:
        async with AsyncConnectionPool(dsn, open=False) as pool:
            await pool.open()
            await body(pool)

    asyncio.run(main())


async def _store(pool: Any, profile: dict[str, Any] | None) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.profile_state (id, section, received_at) VALUES (1, %s, now())"
            " ON CONFLICT (id) DO UPDATE SET section = EXCLUDED.section",
            (Jsonb(section({MAIN: profile})),),
        )


def test_work_vm_and_browser_tools(store_dsn: str) -> None:
    async def body(pool: Any) -> None:
        async with pool.connection() as conn:
            assert await check.tool(conn, local(), "workvm_exec") is None  # no section: no profiles
        await _store(pool, READ_ONLY)
        async with pool.connection() as conn:
            refused = await check.tool(conn, local(), "workvm_exec")
            assert refused is not None
            assert "workvm_exec (it needs workvm.request)" in refused
            assert await check.tool(conn, local(depth=1), "browser_click") is not None
            assert await check.tool(conn, local(), "get_task") is None
        await _store(pool, RUNNER)
        async with pool.connection() as conn:
            assert await check.tool(conn, local(), "workvm_exec") is None
            assert await check.tool(conn, local(), "workvm_exec", "vm") is None
            # a work VM tool with target mac stands for mac.request (ADR-325 section 3)
            refused = await check.tool(conn, local(), "workvm_exec", "mac")
            assert refused is not None
            assert "workvm_exec (it needs mac.request)" in refused
        assert await check.reach(pool, MAIN, None) == "workgroup"

    with_pool(store_dsn, body)


ORCHESTRATOR = {
    "name": "orchestrator",
    "operations": [
        "browser.close",
        "browser.open",
        "github.checkout",
        "github.get_checks",
        "github.get_issue",
        "github.get_job_logs",
        "github.get_pull_request",
        "github.list_commits",
        "github.list_issues",
        "github.list_pull_requests",
        "github.list_repositories",
        "github.list_reviews",
    ],
    "reads": "all",
}
"""The built-in snapshot since ADR-912: the browser without the right `browser.input`."""
BROWSER_READS = (
    "browser_navigate",
    "browser_screenshot",
    "browser_scroll",
    "browser_snapshot",
    "browser_tabs",
    "browser_wait",
)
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


def test_the_browser_tools_that_act_in_a_page_need_the_right_browser_input(store_dsn: str) -> None:
    """ADR-912 section 2: the runner applies the hub's profile with the contract's `tools` map and holds no rule of its
    own (E-76). The built-in `orchestrator` allows `browser.open` but not `browser.input`: the tools that open and read
    a page pass, those that act in a page are refused; a profile with the right passes them, whatever its name; the
    work VM tools stay refused; the old snapshot without `browser.open` gets no browser tool."""

    async def body(pool: Any) -> None:
        await _store(pool, ORCHESTRATOR)
        async with pool.connection() as conn:
            for tool in BROWSER_READS:
                assert await check.tool(conn, local(), tool) is None, tool
            for tool in BROWSER_INPUT:
                refused = await check.tool(conn, local(), tool)
                assert refused == (
                    f"This session works with the profile orchestrator, which does not allow {tool} (it needs"
                    " browser.input). A person can change the task's profile. Do the work that needs none of it,"
                    " then say in your answer in one sentence what you did not do and why; ask nobody and look for no"
                    " way around it."
                ), tool
            refused = await check.tool(conn, local(), "workvm_exec")
            assert refused is not None
            assert "workvm_exec (it needs workvm.request)" in refused
            assert await check.tool(conn, local(), "get_task") is None
        await _store(pool, {**ORCHESTRATOR, "operations": [*ORCHESTRATOR["operations"], "browser.input"]})
        async with pool.connection() as conn:
            for tool in BROWSER_INPUT:
                assert await check.tool(conn, local(), tool) is None, tool
        await _store(pool, {**ORCHESTRATOR, "operations": []})
        async with pool.connection() as conn:
            refused = await check.tool(conn, local(), "browser_navigate")
            assert refused is not None
            assert "browser_navigate (it needs browser.open)" in refused

    with_pool(store_dsn, body)


def test_the_tool_map_is_the_contracts() -> None:
    """`model.tool_type` is the contract's `tools` map (`contracts/ops/classes.json`), and every browser tool the runner
    knows either opens and reads a page or acts in it."""
    tools = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))["tools"]
    for tool, needs in tools.items():
        assert model.tool_type(tool) == (needs if needs not in ("read", "operation") else None), tool
    assert {tool for tool, needs in tools.items() if needs == model.BROWSER_INPUT} == set(model.TOOL_NAMES)
    rights = json.loads((CONTRACTS / "ops" / "classes.json").read_text(encoding="utf-8"))["rights"]
    assert set(rights) == model.RIGHTS == {model.BROWSER_INPUT}
    assert set(BROWSER_RULES) == set(BROWSER_READS) | set(BROWSER_INPUT)


def test_a_refused_tool_is_answered_forbidden() -> None:
    answers: list[Any] = []

    class Client:
        async def __aenter__(self) -> Client:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def answer_pending(self, pending_id: str, answer: Any) -> None:
            answers.append((pending_id, answer))

    async def client(_vm: Any) -> Client:
        return Client()

    async def main() -> None:
        env = SimpleNamespace(client=client, log=print, context=None, wall=lambda: 0.0)
        task = Calls(None).spawn(env, None, local(), pending_id="p1", tool="workvm_exec", arguments={}, refused="No.")  # type: ignore[arg-type]
        assert task is not None
        await task

    asyncio.run(main())
    assert answers == [("p1", {"status": "error", "error": {"error": "forbidden", "message": "No."}})]


def test_reads_beyond_the_reach() -> None:
    assert check.read_refusal("all", "list_tasks", {}) is None
    assert check.read_refusal("all", "list_members", {"scope": "org"}) is None
    assert check.read_refusal("workgroup", "list_members", {"scope": "org"}) is not None
    assert check.read_refusal("workgroup", "list_members", {"scope": "workgroup"}) is None
    assert check.read_refusal("workgroup", "list_tasks", {}) is None
    refused = check.read_refusal("task", "list_tasks", {})
    assert refused is not None
    assert refused.error == "forbidden"
    assert check.read_refusal("task", "get_whiteboard", {"level": "workgroup"}) is not None
    assert check.read_refusal("task", "get_whiteboard", {"level": "task", "task_id": MAIN}) is None
    assert check.read_refusal("task", "get_task", {"task_id": MAIN}) is None
    # the workgroup-wide reads of ADR-097: within reach workgroup, beyond reach task as a whole
    for tool in ("get_usage", "list_audit", "list_workgroup_operations", "get_metrics"):
        assert check.read_refusal("workgroup", tool, {}) is None
        assert check.read_refusal("task", tool, {}) is not None

    def scope(reach: str) -> ReadScope:
        return ReadScope(
            org_id="o",
            wg_id="w",
            owner_id="u",
            state=None,  # type: ignore[arg-type]
            excluded=frozenset(),
            access="write",
            device_id="d",
            actor_id=None,
            task_id="t",
            reach=reach,
        )

    scope("all").outside_reach("other", "other")
    scope("workgroup").outside_reach("w", "other")
    scope("task").outside_reach("w", "t")
    scope("task").outside_reach("w")
    for reach, wg, task in (("workgroup", "other", None), ("task", "other", "t"), ("task", "w", "other")):
        with pytest.raises(ReadRefused) as refused_read:
            scope(reach).outside_reach(wg, task)
        assert refused_read.value.error == "forbidden"
    with pytest.raises(ReadRefused):
        scope("workgroup").readable("other")


def test_the_session_start_carries_the_profile(store_dsn: str) -> None:
    async def body(pool: Any) -> None:
        context = SimpleNamespace(pool=pool)
        request: dict[str, Any] = {"harness": {"context_markdown": "Context.\n"}}
        await session_request.amend(context, local(), request)
        assert request == {"harness": {"context_markdown": "Context.\n"}}  # no profile: nothing
        await _store(pool, NARROW)
        await session_request.amend(context, local(), request)
        assert request["profile"] == NARROW
        assert request["harness"]["context_markdown"].splitlines()[-1] == (
            f"- Rights profile: narrow; reads: {NARROW['reads']}."  # a new VM has the change HARNESS-CORE
        )
        async with pool.connection() as conn:
            await _session(conn, MAIN, None, 0)
            await conn.execute(
                "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
                " VALUES ('g1', 'golden-g1', '1', '0.3.0', 'sha256:x', 'ready')"
            )
            await conn.execute(
                "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                " VALUES ('vm-00000001', 'vm-00000001', 'g1', 'running', 'x', 1, 1024)"
            )
        former: dict[str, Any] = {"harness": {"context_markdown": "x"}}
        await session_request.amend(context, local(vm_id="vm-00000001"), former)
        line = former["harness"]["context_markdown"].splitlines()[-1]
        assert line.startswith("Rights profile: narrow. Operation types this session may request: github.get_issue.")
        assert "then say in your answer in one sentence what you did not do and why" in line
        assert "person.request" not in line
        assert "report this refusal" not in line
        older: dict[str, Any] = {"harness": {"context_markdown": "x"}}
        await session_request.amend(context, local(vm_id="vm-00000001", depth=1), older)
        assert "profile" not in older
        child_line = older["harness"]["context_markdown"].splitlines()[-1]
        assert "report this refusal and the work you completed to the session that started you" in child_line
        assert "never ask a person" in child_line
        assert "person.request" not in child_line

    with_pool(store_dsn, body)


APPLIED = {
    "name": "task_orchestrator",
    "operations": ["github.get_issue"],
    "reads": "all",
    "withheld_tools": ["Edit", "NotebookEdit", "Write"],
    "brief": "orchestrator_session",
    "children_at_hub": True,
}
"""A profile as the hub sends it to a runner with `profile.tools` (rule E-76, ADR-1012 section 2)."""


def test_the_guest_gets_the_hubs_withheld_tools_only_when_it_knows_them(store_dsn: str) -> None:
    """Rule E-76: the withheld tools and the brief go to a new VM and to a guest with the change `ADR-1012-tools`; an
    older guest gets the profile without them (its contract is closed), and no guest gets `children_at_hub`."""
    plain = {key: value for key, value in APPLIED.items() if key in ("name", "operations", "reads")}
    knowing = {key: value for key, value in APPLIED.items() if key != "children_at_hub"}

    async def body(pool: Any) -> None:
        context = SimpleNamespace(pool=pool)
        await _store(pool, APPLIED)
        fresh: dict[str, Any] = {"harness": {"context_markdown": "x"}}
        await session_request.amend(context, local(), fresh)
        assert fresh["profile"] == knowing
        async with pool.connection() as conn:
            await _session(conn, MAIN, None, 0)
            for golden, changes in (("g1", []), ("g2", ["ADR-1012-tools"])):
                await conn.execute(
                    "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, guest_changes,"
                    " image_digest, state) VALUES (%s, %s, '1', '0.40.0', %s, 'sha256:x', 'ready')",
                    (golden, f"golden-{golden}", changes),
                )
                await conn.execute(
                    "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
                    " VALUES (%s, %s, %s, 'running', 'x', 1, 1024)",
                    (f"vm-0000000{golden[1]}", f"vm-0000000{golden[1]}", golden),
                )
        older: dict[str, Any] = {"harness": {"context_markdown": "x"}}
        await session_request.amend(context, local(vm_id="vm-00000001"), older)
        assert older["profile"] == plain
        newer: dict[str, Any] = {"harness": {"context_markdown": "x"}}
        await session_request.amend(context, local(vm_id="vm-00000002"), newer)
        assert newer["profile"] == knowing

    with_pool(store_dsn, body)


def test_guest_versions() -> None:
    assert session_request.knows_profiles("0.4.0")
    assert session_request.knows_profiles("1.0.0-rc1")
    assert not session_request.knows_profiles("0.3.9")
    assert not session_request.knows_profiles("0.4")
    assert not session_request.knows_profiles(None)
    line = session_request.harness_line(model.Profile("none", frozenset(), "task"), 0)
    assert line.startswith("Rights profile: none. Operation types this session may request: none. Reads: task. ")


def test_the_harness_line_names_a_right_apart_from_the_types() -> None:
    """ADR-912: `browser.input` is never requested, so the line does not offer it as a type."""
    profile = model.Profile("development", frozenset({"browser.open", "browser.input", "github.commit"}), "all")
    line = session_request.harness_line(profile, 0)
    assert "Operation types this session may request: browser.open, github.commit." in line
    assert "Rights (used by tools, never requested): browser.input." in line
    only = session_request.harness_line(model.Profile("x", frozenset({"browser.input"}), "all"), 1)
    assert "may request: none. Rights (used by tools, never requested): browser.input. Reads: all." in only
    plain = session_request.harness_line(model.Profile("y", frozenset({"github.get_issue"}), "all"), 0)
    assert "Rights (used by tools" not in plain
