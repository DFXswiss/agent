"""The situation view of the agent tool (KOR-39, ADR-076 sections 7 and 8): `status --attention`, `task list --org
--state ...` and `task prompt --approve|--decline`, against the hub double. Questions are device-signed
`operation.params` events opened and verified on this computer."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import attention, connector, tasks
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from tests.platform.contracts.harness import CONTRACTS

from .conftest import Tool
from .hubfake import HubFake, Request, User, now_ms_text
from .test_tasks import default_wg

QUESTION = "Which database should the service use?\n- PostgreSQL\n- SQLite"
WAITS = {"pending": 0, "unknown": 0}
"""The two overviews of ADR-4759 where no task waits by itself or is unknown."""


def org_of(hub: HubFake, wg: str) -> str:
    found = hub.org_of_wg(wg)
    assert found is not None
    return found


def record(task: str, category: str, reason: str, since: str, **extra: Any) -> dict[str, Any]:
    return {
        "task_id": task,
        "category": category,
        "reason": reason,
        "ref_kind": extra.pop("ref_kind", None),
        "ref_id": extra.pop("ref_id", None),
        "since": since,
        "seq": 1,
        "subagents_total": 0,
        "subagents_active": 0,
        "updated_at": since,
        **extra,
    }


class World:
    """An org with a device assigned to its default workgroup and tasks created through the tool."""

    def __init__(self, tool: Tool, hub: HubFake, account: User) -> None:
        self.tool, self.hub, self.account = tool, hub, account
        self.wg = default_wg(hub, account)
        self.org = org_of(hub, self.wg)
        self.device, seq = hub.certify_device()
        hub.candidates[self.wg] = [{"device_id": self.device, "platform_seq": seq}]
        assert tool.run("device", "assign", "--wg", self.wg)[0] == 0

    def task(self, text: str) -> str:
        code, created = self.tool.run("task", "create", "--wg", self.wg, "--text", text)
        assert code == 0, created
        return str(created["task_id"])

    def params_event(self, task: str, operation: str, body: dict[str, Any], *, wg: str | None = None) -> None:
        """A device-signed `operation.params` event of the workgroup (as the runner writes it)."""
        log = self.hub.orgs[self.org].log
        header = new_header(
            id=uuid7(),
            org=self.org,
            scope=WG,
            scope_id=self.wg,
            epoch=log.state.epoch(WG, self.wg),
            author=self.device,
            kind="operation.params",
            ts=now_ms_text(),
            lh=log.head.seq,
            wg=self.wg,
            task=task,
            ref=operation,
        )
        key = self.hub.org_key(self.org, self.account, WG, self.wg)
        event = seal_event(key, header, body_json(body), self.hub.platform_devices[self.device].sig)
        self.hub.store_event(wg or self.wg, event)

    def ask(self, task: str, op_type: str = "human.question", question: str = QUESTION) -> str:
        operation = uuid7()
        self.params_event(
            task, operation, {"operation_id": operation, "type": op_type, "params": {"question": question}}
        )
        return operation


@pytest.fixture
def world(tool: Tool, hub: HubFake, account: User) -> World:
    return World(tool, hub, account)


def test_status_shows_counters_decisions_with_questions_and_stuck_tasks(world: World, hub: HubFake) -> None:
    asked = world.task("Set up the service")
    approval = world.task("Clean up branches")
    stuck = world.task("Deploy")
    running = world.task("Write docs")
    question_op = world.ask(asked)
    approval_op = world.ask(approval, "human.approval", "May I delete the branch old-release?")
    hub.attention[asked] = record(asked, "needs_decision", "question", "2026-11-24T10:00:00.000Z", ref_id=question_op)
    hub.attention[approval] = record(
        approval, "needs_decision", "approval", "2026-11-24T11:00:00.000Z", ref_kind="operation", ref_id=approval_op
    )
    hub.attention[stuck] = record(stuck, "blocked", "session_failed", "2026-11-24T09:00:00.000Z", ref_kind="session")
    hub.attention[running] = record(running, "working", "working", "2026-11-24T08:00:00.000Z", subagents_active=2)
    code, document = world.tool.run("status", "--attention")
    assert code == 0, document
    (org,) = document["attention"]
    assert org["org_id"] == world.org
    assert org["summary"] == {
        "needs_decision": 2,
        "needs_decision_mine": 2,
        "blocked": 1,
        "working": 1,
        "done_since": 0,
    }
    assert org["overview"] == {**WAITS, "working": 1, "waiting": 2, "no_agent": 1}
    first, second = org["needs_decision"]
    assert (first["task_id"], first["title"], first["question"]) == (asked, "Set up the service", QUESTION)
    assert (first["workgroup"], first["owner_id"], first["owner"]) == ("Default", world.account.id, "Ada")
    assert (first["reason"], first["ref_id"], first["since"]) == ("question", question_op, "2026-11-24T10:00:00.000Z")
    assert (second["task_id"], second["question"]) == (approval, "May I delete the branch old-release?")
    (blocked,) = org["blocked"]
    assert (blocked["task_id"], blocked["reason"], blocked["title"]) == (stuck, "session_failed", "Deploy")
    assert "question" not in blocked
    assert org["unverified"] == 0
    # one org by name, the same content
    assert world.tool.run("status", "--attention", "--org", world.org)[1]["attention"] == document["attention"]
    # the questions reached the hub sealed only
    assert b"PostgreSQL" not in b"".join(hub.bodies)


def test_questions_that_do_not_verify_or_do_not_match_are_not_shown(world: World, hub: HubFake) -> None:
    task = world.task("Ask")
    other = world.task("Other")
    operation = uuid7()
    # wrong operation ID, wrong type, no params, another task's event, a broken event, then nothing that matches
    world.params_event(
        task, operation, {"operation_id": uuid7(), "type": "human.question", "params": {"question": "x"}}
    )
    world.params_event(
        task, operation, {"operation_id": operation, "type": "human.approval", "params": {"question": "y"}}
    )
    world.params_event(task, operation, {"operation_id": operation, "type": "human.question", "params": "z"})
    world.params_event(task, operation, {"operation_id": operation, "type": "human.question"})
    world.params_event(
        other, operation, {"operation_id": operation, "type": "human.question", "params": {"question": "o"}}
    )
    stored = hub.events[world.wg]
    broken: Any = json.loads(json.dumps(stored[-1]))
    broken["event"]["header"]["task"] = task
    stored.append({**broken, "scope_seq": len(stored) + 1})
    hub.attention[task] = record(task, "needs_decision", "question", "2026-11-24T10:00:00.000Z", ref_id=operation)
    hub.attention[other] = record(other, "needs_decision", "question", "2026-11-24T10:00:01.000Z", ref_id="not-an-id")
    rows = world.tool.run("task", "list", "--org", world.org, "--state", "needs-decision")[1]["tasks"]
    assert [(row["task_id"], row["question"]) for row in rows] == [(task, None), (other, None)]
    # an unknown asking reason without a question is listed without one
    hub.attention[task]["reason"] = "credit_empty"
    rows = world.tool.run("task", "list", "--org", world.org, "--state", "needs-decision")[1]["tasks"]
    assert "question" not in rows[0]


def test_without_the_workgroup_key_the_question_stays_locked(world: World, hub: HubFake) -> None:
    task = world.task("Ask")
    operation = world.ask(task)
    hub.attention[task] = record(task, "needs_decision", "question", "2026-11-24T10:00:00.000Z", ref_id=operation)
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "wg"]
    (row,) = world.tool.run("task", "list", "--org", world.org, "--state", "needs-decision")[1]["tasks"]
    assert (row["title"], row["question"]) == (None, None)


def test_task_list_by_category_pages_mine_and_limit(world: World, hub: HubFake, tool: Tool) -> None:
    made = [world.task(f"Task {n}") for n in range(5)]
    for n, task in enumerate(made):
        hub.attention[task] = record(task, "done", "idle", f"2026-11-24T10:00:0{n}.000Z")
    foreign = made[0]
    hub.tasks[foreign]["task"]["owner_id"] = uuid7()
    code, listed = tool.run("task", "list", "--org", world.org, "--state", "done")
    assert code == 0, listed
    assert listed["category"] == "done"
    assert [row["task_id"] for row in listed["tasks"]] == list(reversed(made))
    assert listed["tasks"][0]["title"] == "Task 4"
    mine = tool.run("task", "list", "--org", world.org, "--state", "done", "--mine")[1]["tasks"]
    assert foreign not in [row["task_id"] for row in mine]
    limited = tool.run("task", "list", "--org", world.org, "--state", "done", "--limit", "2")[1]["tasks"]
    assert [row["task_id"] for row in limited] == list(reversed(made))[:2]
    # paging: pages of two (the hub's page size here) are followed with next_before
    original = hub.r_attention

    def small_pages(request: Any, body: Any, org: str) -> tuple[int, Any]:
        request.query["limit"] = "2"
        return original(request, body, org)

    hub.override("r_attention", small_pages)
    paged = tool.run("task", "list", "--org", world.org, "--state", "done")[1]["tasks"]
    assert [row["task_id"] for row in paged] == list(reversed(made))
    hub.restore("r_attention")
    assert tool.run("task", "list", "--org", world.org, "--state", "working")[1]["tasks"] == []


def test_malformed_attention_answers(world: World, hub: HubFake, tool: Tool) -> None:
    task = world.task("Task")
    good = {"task": hub.tasks[task]["task"], "attention": record(task, "blocked", "guest_error", "2026-11-24T10:00Z")}
    bad_items: list[Any] = [
        "x",
        {"task": "x", "attention": {}},
        {"task": {"task_id": "nope"}, "attention": {"task_id": "nope", "category": "blocked"}},
        {"task": {**good["task"]}, "attention": {**good["attention"], "task_id": uuid7()}},
        {"task": {**good["task"]}, "attention": {**good["attention"], "category": "done"}},
        {"task": {**good["task"], "wg_id": "x"}, "attention": good["attention"]},
        {"task": {**good["task"], "org_id": uuid7()}, "attention": good["attention"]},
    ]
    pages = iter(
        [
            (200, {"items": [*bad_items, good], "next_before": "c1"}),
            (200, {"items": [good], "next_before": "c1"}),  # the same cursor again ends the paging
        ]
    )
    route = ("GET", f"/v1/orgs/{world.org}/attention")
    hub.hooks[route] = lambda body, request: next(pages)
    listed = tool.run("task", "list", "--org", world.org, "--state", "blocked")[1]
    assert ([row["task_id"] for row in listed["tasks"]], listed["unverified"]) == ([task, task], len(bad_items))
    hub.hooks[route] = lambda body, request: (200, {"items": [], "next_before": "c2"})
    assert tool.run("task", "list", "--org", world.org, "--state", "blocked")[1]["tasks"] == []
    hub.hooks[route] = lambda body, request: (200, {"items": None})
    assert tool.run("task", "list", "--org", world.org, "--state", "blocked")[1]["reason"] == "response_invalid"
    del hub.hooks[route]
    summary = ("GET", f"/v1/orgs/{world.org}/attention/summary")
    hub.hooks[summary] = lambda body, request: (200, {"needs_decision": 1})
    assert tool.run("status", "--attention")[1]["reason"] == "response_invalid"
    hub.hooks[summary] = lambda body, request: (
        200,
        {"needs_decision": True, "needs_decision_mine": 0, "blocked": 0, "working": 0, "done_since": 0},
    )
    assert tool.run("status", "--attention")[1]["reason"] == "response_invalid"


def _overview_world(world: World, hub: HubFake) -> dict[str, list[str]]:
    """Tasks in every state the start page counts: each overview with its tasks, and a closed task."""
    made = {
        "working": [world.task("Run"), world.task("Test")],
        "waiting": [world.task("Ask"), world.task("Approve")],
        "no_agent": [world.task("Failed"), world.task("Idle"), world.task("Captured")],
    }
    hub.attention[made["working"][0]] = record(made["working"][0], "working", "working", "2026-11-24T10:00:00.000Z")
    hub.attention[made["working"][1]] = record(made["working"][1], "working", "operation", "2026-11-24T11:00:00.000Z")
    asked = world.ask(made["waiting"][0])
    hub.attention[made["waiting"][0]] = record(
        made["waiting"][0], "needs_decision", "question", "2026-11-24T09:00:00.000Z", ref_id=asked
    )
    hub.attention[made["waiting"][1]] = record(
        made["waiting"][1], "needs_decision", "approval", "2026-11-24T12:00:00.000Z", ref_id=None
    )
    no_agent = made["no_agent"]
    hub.attention[no_agent[0]] = record(no_agent[0], "blocked", "session_failed", "2026-11-24T13:00:00.000Z")
    hub.attention[no_agent[1]] = record(no_agent[1], "done", "idle", "2026-11-24T12:00:00.000Z")
    hub.attention[no_agent[2]] = record(no_agent[2], "done", "idle", "2026-11-24T08:00:00.000Z")
    closed = world.task("Closed")
    hub.attention[closed] = record(closed, "done", "closed", "2026-11-24T14:00:00.000Z")
    return made


def test_status_overview_counts_every_open_task_once_and_lists_exactly_them(
    world: World, hub: HubFake, tool: Tool
) -> None:
    made = _overview_world(world, hub)
    code, document = tool.run("status", "--overview")
    assert code == 0, document
    assert document["overview"] == {**WAITS, "working": 2, "waiting": 2, "no_agent": 3}
    # the tiles and every open task as the hub counted them (HOME-TOTALS)
    situations = {**dict.fromkeys(attention.SITUATIONS, 0), "answer": 2, "stuck": 1, "result": 2, "working": 2}
    assert (document["situations"], document["open_total"]) == (situations, 7)
    (org,) = document["orgs"]
    assert (org["org_id"], org["working"], org["waiting"], org["no_agent"]) == (world.org, 2, 2, 3)
    assert (org["situations"], org["open_total"]) == (situations, 7)
    assert tool.run("status", "--overview", "--org", world.org)[1] == document
    # the same numbers and name as the situation view of the same org
    (situation,) = tool.run("status", "--attention")[1]["attention"]
    assert (situation["overview"], situation["name"]) == (document["overview"], org["name"])
    # a click on a number: exactly its tasks, in the hub's order (waiting: longest first, else newest first)
    listed = {
        state: tool.run("task", "list", "--org", world.org, "--state", state)[1]
        for state in ("working", "waiting", "no-agent")
    }
    assert [row["task_id"] for row in listed["working"]["tasks"]] == list(reversed(made["working"]))
    assert [row["task_id"] for row in listed["waiting"]["tasks"]] == made["waiting"]
    assert [row["task_id"] for row in listed["no-agent"]["tasks"]] == made["no_agent"]
    assert (listed["waiting"]["overview"], listed["no-agent"]["overview"]) == ("waiting", "no_agent")
    assert listed["waiting"]["tasks"][0]["question"] == QUESTION
    assert listed["no-agent"]["tasks"][1]["title"] == "Idle"
    for name, state in (("working", "working"), ("waiting", "waiting"), ("no_agent", "no-agent")):
        assert len(listed[state]["tasks"]) == document["overview"][name]


def test_status_overview_is_the_same_through_mcp(world: World, hub: HubFake, tool: Tool) -> None:
    _overview_world(world, hub)
    direct = tool.run("status", "--overview")[1]
    through = connector.tool_run({"args": ["status", "--overview"]}, tool.env)
    assert through == {"ok": True, **direct}
    listed = connector.tool_run({"args": ["task", "list", "--org", world.org, "--state", "no-agent"]}, tool.env)
    assert listed == {"ok": True, **tool.run("task", "list", "--org", world.org, "--state", "no-agent")[1]}
    found = connector.tool_search({"query": "offene tasks kein agent"}, tool.env)
    assert "status" in [hit["command"] for hit in found["results"]]


def _answer(answer: dict[str, Any], body: Any, request: Request) -> tuple[int, Any]:
    return 200, answer


def test_status_overview_prints_the_shared_fixture(world: World, hub: HubFake, tool: Tool) -> None:
    """The committed answer behind the web client's Vitest test and the hub's test (HOME-TOTALS): the tool prints the
    hub's sums and each org's numbers as they are, one value for the same data everywhere."""
    second = str(tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[1]["org_id"])
    shared = json.loads((CONTRACTS / "fixtures/api/me-attention-summary.response/valid/two-orgs.json").read_text())
    ids = [second, world.org]
    for entry, found in zip(shared["orgs"], ids, strict=True):
        entry["org_id"] = found
    hub.hooks[("GET", "/v1/me/attention/summary")] = lambda body, request: (200, shared)
    document = tool.run("status", "--overview")[1]
    total = shared["total"]
    assert document["overview"] == {**WAITS, "working": 1, "waiting": 2, "no_agent": 2}
    assert document["situations"] == {name: total[f"open_{name}"] for name in attention.SITUATIONS}
    assert document["open_total"] == total["open_total"] == 5
    assert [(org["org_id"], org["open_total"], org["situations"]["stuck"]) for org in document["orgs"]] == [
        (second, 3, 0),
        (world.org, 2, 1),
    ]


def test_status_overview_of_an_older_hub_and_bad_arguments(world: World, hub: HubFake, tool: Tool) -> None:
    _overview_world(world, hub)
    summary = ("GET", f"/v1/orgs/{world.org}/attention/summary")
    older = {"needs_decision": 2, "needs_decision_mine": 2, "blocked": 1, "working": 2, "done_since": 3}
    hub.hooks[summary] = lambda body, request: (200, older)
    (org,) = tool.run("status", "--attention")[1]["attention"]
    assert org["overview"] is None
    assert tool.run("status", "--overview", "--org", world.org)[1]["reason"] == "response_invalid"
    current = hub.r_attention_summary(Request("GET", "", {}, world.account.id, None, b""), None, world.org)[1]
    no_total = {key: value for key, value in current.items() if key != "open_total"}
    hub.hooks[summary] = lambda body, request: (200, no_total)
    assert tool.run("status", "--overview", "--org", world.org)[1]["reason"] == "response_invalid"
    del hub.hooks[summary]
    across = ("GET", "/v1/me/attention/summary")
    entry = {"org_id": world.org, "summary": current}
    for answer in (
        {"total": older, "orgs": [entry]},  # a hub of before HOME-TOTALS has no open_total
        {"total": current, "orgs": None},
        {"total": current, "orgs": ["x"]},
        {"total": current, "orgs": [{**entry, "org_id": "x"}]},
        {"total": current, "orgs": [{**entry, "summary": older}]},
    ):
        hub.hooks[across] = functools.partial(_answer, answer)
        assert tool.run("status", "--overview")[1]["reason"] == "response_invalid", answer
    del hub.hooks[across]
    assert tool.run("status", "--overview", "--org", uuid7())[1]["error"] == "no_org"
    assert tool.run("status", "--overview", "--org", "x")[1]["error"] == "invalid_argument"
    assert tool.run("status", "--overview", "--attention")[1]["error"] == "invalid_argument"


def test_an_overview_list_leaves_out_records_of_another_overview(world: World, hub: HubFake, tool: Tool) -> None:
    """The hub names the overview of every record; the tool keeps the items of the asked one and counts the others."""
    task = world.task("Task")
    row = hub.tasks[task]["task"]
    idle = record(task, "done", "idle", "2026-11-24T10:00:00.000Z")
    good = {"task": row, "attention": hub.served(row, idle)}
    closed = {**good, "attention": hub.served(row, {**idle, "reason": "closed"})}
    working = {**good, "attention": hub.served(row, {**idle, "category": "working", "reason": "working"})}
    route = ("GET", f"/v1/orgs/{world.org}/attention")
    hub.hooks[route] = lambda body, request: (
        (200, {"items": [good, closed, working], "next_before": None})
        if request.query.get("overview") == "no_agent" and "category" not in request.query
        else (400, {"error": "request_invalid"})
    )
    listed = tool.run("task", "list", "--org", world.org, "--state", "no-agent")[1]
    assert ([row["task_id"] for row in listed["tasks"]], listed["unverified"]) == ([task], 2)


def test_an_overview_list_of_an_older_hub_keeps_what_the_hub_listed(world: World, hub: HubFake, tool: Tool) -> None:
    """A hub that answers `?overview=` but sends no `overview` on its records (contracts/changes/ATTENTION-STATE.md,
    rollout): the tool keeps every item the hub listed for the asked overview and prints the missing fields as null."""
    task = world.task("Task")
    row = hub.tasks[task]["task"]
    older = record(task, "needs_decision", "credit_empty", "2026-11-24T10:00:00.000Z")
    route = ("GET", f"/v1/orgs/{world.org}/attention")
    hub.hooks[route] = lambda body, request: (
        (200, {"items": [{"task": row, "attention": older}], "next_before": None})
        if request.query.get("overview") == "waiting"
        else (400, {"error": "request_invalid"})
    )
    listed = tool.run("task", "list", "--org", world.org, "--state", "waiting")[1]
    assert ([row["task_id"] for row in listed["tasks"]], listed["unverified"]) == ([task], 0)
    assert (listed["tasks"][0]["agent_state"], listed["tasks"][0]["overview"]) == (None, None)


SHARED = Path(__file__).resolve().parents[3] / "contracts/fixtures/api/orgs-attention.response/valid/agent-states.json"
SERVED = ("agent_state", "since_kind", "overview", "situation", "next_action", "hub_next", "stands_since", "waits_for")


def test_the_tool_prints_the_hubs_values_of_the_shared_fixture(world: World, hub: HubFake, tool: Tool) -> None:
    """The shared fixture (every state word, written out; `tests/platform/hub/attention/test_served.py` proves the hub
    produces it, the web client's `agent-states.test.tsx` renders it): the tool prints each record's state word, its
    "since" kind, overview, situation, next step and the person it waits for exactly as the hub sent them."""
    items = json.loads(SHARED.read_text())["items"]
    for item in items:
        item["task"] |= {"org_id": world.org, "wg_id": world.wg}
    route = ("GET", f"/v1/orgs/{world.org}/attention")
    printed: dict[str, dict[str, Any]] = {}
    for state, category in attention.CATEGORIES.items():
        listed = [item for item in items if item["attention"]["category"] == category]

        def page(body: Any, request: Any, listed: list[Any] = listed) -> tuple[int, Any]:
            return 200, {"items": listed, "next_before": None}

        hub.hooks[route] = page
        for row in tool.run("task", "list", "--org", world.org, "--state", state)[1]["tasks"]:
            printed[row["task_id"]] = row
    del hub.hooks[route]
    assert len(printed) == len(items)
    for item in items:
        expected = item["attention"]
        assert {key: printed[expected["task_id"]][key] for key in SERVED} == {key: expected[key] for key in SERVED}
        # beside a failure: the wakes for an open pull request are used up (ADR-1517 section 10), absent otherwise
        assert printed[expected["task_id"]].get("pulls_unfinished") == expected.get("pulls_unfinished")
    assert any("pulls_unfinished" in row for row in printed.values())


def _step(world: World, hub: HubFake, title: str, urgency: str, since: str, *, person: str = "") -> str:
    """A task that waits for a person (`needs_decision/assigned`, ADR-2911)."""
    task = world.task(title)
    hub.tasks[task]["task"]["urgency"] = urgency
    person = person or world.account.id
    hub.attention[task] = record(task, "needs_decision", "assigned", since, ref_kind="user", ref_id=person)
    return task


def test_status_steps_lists_what_waits_for_the_user_most_urgent_first(world: World, hub: HubFake, tool: Tool) -> None:
    late = _step(world, hub, "Merge the release", "normal", "2026-11-24T11:00:00.000Z")
    early = _step(world, hub, "Grant the write access", "normal", "2026-11-24T10:00:00.000Z")
    urgent = _step(world, hub, "Revoke the leaked key", "urgent", "2026-11-24T12:00:00.000Z")
    _step(world, hub, "A step of a colleague", "urgent", "2026-11-24T09:00:00.000Z", person=uuid7())
    code, document = tool.run("status", "--steps")
    assert code == 0, document
    assert [step["task_id"] for step in document["steps"]] == [urgent, early, late]
    first = document["steps"][0]
    assert (first["org_id"], first["urgency"], first["title"]) == (world.org, "urgent", "Revoke the leaked key")
    assert (first["waits_for"], first["since"]) == (world.account.id, "2026-11-24T12:00:00.000Z")
    assert first["url"].endswith(urgent)
    assert (document["complete"], document["unverified"]) == (True, 0)
    # the same through the MCP server, and page by page
    assert connector.tool_run({"args": ["status", "--steps"]}, tool.env) == {"ok": True, **document}
    original = hub.r_me_open_steps

    def small_pages(request: Any, body: Any) -> tuple[int, Any]:
        request.query["limit"] = "1"
        return original(request, body)

    hub.override("r_me_open_steps", small_pages)
    assert tool.run("status", "--steps")[1] == document
    hub.restore("r_me_open_steps")


def test_status_steps_counts_what_it_cannot_read_and_says_when_more_wait(
    world: World, hub: HubFake, tool: Tool, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _step(world, hub, "Sign in", "high", "2026-11-24T10:00:00.000Z")
    row = hub.tasks[task]["task"]
    good = {"task": row, "attention": hub.served(row, hub.attention[task])}
    bad = ["x", {"task": "x"}, {**good, "task": {**row, "org_id": uuid7()}}, {**good, "attention": {}}]
    route = ("GET", "/v1/me/open-steps")
    hub.hooks[route] = lambda body, request: (200, {"items": [*bad, good], "next_before": "c1"})
    document = tool.run("status", "--steps")[1]  # the same cursor again ends the paging
    assert [step["task_id"] for step in document["steps"]] == [task, task]
    assert (document["complete"], document["unverified"]) == (True, 2 * len(bad))
    monkeypatch.setattr(attention, "STATUS_MAX", 1)
    assert tool.run("status", "--steps")[1]["complete"] is False
    hub.hooks[route] = lambda body, request: (200, {"items": None})
    assert tool.run("status", "--steps")[1]["reason"] == "response_invalid"
    for argv in (("--steps", "--overview"), ("--steps", "--attention"), ("--steps", "--org", world.org)):
        assert tool.run("status", *argv)[1]["error"] == "invalid_argument", argv


def test_bad_attention_arguments(world: World, tool: Tool) -> None:
    # without an attention category, `--org` lists the task dashboard of that organization (ADR-108)
    assert tool.run("task", "list", "--org", world.org)[0] == 0
    assert tool.run("task", "list", "--org", world.org, "--state", "open")[0] == 0
    for argv in (
        ("task", "list", "--org", world.org, "--state", "done", "--limit", "0"),
        ("task", "list", "--org", world.org, "--state", "done", "--limit", "1001"),
        ("task", "list", "--org", "not-a-uuid", "--state", "done"),
        ("task", "list", "--wg", world.wg, "--state", "blocked"),
        ("task", "list", "--wg", world.wg, "--state", "no-agent"),
        ("task", "list", "--org", world.org, "--state", "waiting", "--limit", "0"),
        ("task", "list", "--wg", world.wg, "--mine"),
        ("task", "list", "--wg", world.wg, "--org", world.org),
        ("task", "list"),
        ("status", "--org", world.org),
        ("status", "--attention", "--org", "x"),
    ):
        assert tool.run(*argv)[1]["error"] == "invalid_argument", argv
    assert tool.run("task", "list", "--org", uuid7(), "--state", "done")[1]["error"] == "no_org"
    assert tool.run("status", "--attention", "--org", uuid7())[1]["error"] == "no_org"
    # the workgroup listing keeps working
    assert tool.run("task", "list", "--wg", world.wg, "--state", "open")[0] == 0
    with pytest.raises(PlatformError):
        attention.task_list(None, world.org, "bogus", mine=False, limit=1)  # type: ignore[arg-type]


def test_approve_decline_and_answer_send_the_web_client_text(world: World, hub: HubFake, tool: Tool) -> None:
    task = world.task("Clean up")
    for argv, expected in (
        (("--approve",), "Approved."),
        (("--decline", "--text", "Keep it for now."), "Declined.\n\nKeep it for now."),
        (("--approve", "--text", "  "), "Approved."),
        (("--text", "Use PostgreSQL."), "Use PostgreSQL."),
    ):
        code, document = tool.run("task", "prompt", "--task", task, *argv)
        assert code == 0, document
        shown = tool.run("task", "show", "--task", task)[1]
        assert shown["events"][-1]["body"]["text"] == expected
    code, document = tool.run("task", "prompt", "--task", task, "--approve", "--text", "-", stdin="From stdin.")
    assert code == 0, document
    assert tool.run("task", "show", "--task", task)[1]["events"][-1]["body"]["text"] == "Approved.\n\nFrom stdin."
    refused: list[tuple[str, ...]] = [("--approve", "--decline"), ()]
    for bad in refused:
        assert tool.run("task", "prompt", "--task", task, *bad)[1]["error"] == "invalid_argument", bad
    assert tasks.answer_text("decline", None) == "Declined."
