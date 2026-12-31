"""`task show` carries the task at a glance (`glance`, TASK-GLANCE; `agent_platform.tasks.glance_of`) as the hub
answers `GET /v1/tasks/{task}/glance`, against the hub double with the contract's fixtures as the hub's answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_platform import tasks

from .conftest import Tool
from .hubfake import HubFake, User
from .test_tasks import default_wg

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api" / "task-glance.response" / "valid"


def _fixture(name: str) -> dict[str, Any]:
    return dict(json.loads((FIXTURES / name).read_text(encoding="utf-8"))["glance"])


def _task(tool: Tool, hub: HubFake, account: User) -> str:
    code, created = tool.run("task", "create", "--wg", default_wg(hub, account), "--text", "Ship the change")
    assert code == 0, created
    return str(created["task_id"])


def test_show_passes_the_glance_on_with_pulls_and_stages(tool: Tool, hub: HubFake, account: User) -> None:
    task = _task(tool, hub, account)
    glance = _fixture("pulls.json")
    hub.hooks[("GET", f"/v1/tasks/{task}/glance")] = lambda body, request: (200, {"glance": glance})
    code, shown = tool.run("task", "show", "--task", task)
    assert code == 0, shown
    assert shown["glance"] == {key: glance[key] for key in tasks.GLANCE_KEYS}
    merged = shown["glance"]["pulls"][1]
    assert [(s["branch"], s["state"]) for s in merged["stages"]] == [
        ("develop", "reached"),
        ("staging", "reached"),
        ("main", "outstanding"),
    ]
    assert shown["glance"]["pulls"][2]["reverted_by"]["number"] == 5


def test_show_passes_a_waiting_question_on(tool: Tool, hub: HubFake, account: User) -> None:
    task = _task(tool, hub, account)
    glance = _fixture("no-pull.json")
    hub.hooks[("GET", f"/v1/tasks/{task}/glance")] = lambda body, request: (200, {"glance": glance})
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["glance"]["state"] == "waiting"
    assert shown["glance"]["waiting"]["operation_type"] == "human.question"
    assert shown["glance"]["pulls"] == []


def test_show_names_a_wait_for_no_person_with_its_cause(tool: Tool, hub: HubFake, account: User) -> None:
    task = _task(tool, hub, account)
    glance = _fixture("pending.json")
    hub.hooks[("GET", f"/v1/tasks/{task}/glance")] = lambda body, request: (200, {"glance": glance})
    shown = tool.run("task", "show", "--task", task)[1]["glance"]
    assert (shown["state"], shown["state_word"]) == ("waiting", "pending")
    assert shown["wait"] == {"cause": "test_vm", "since": "2026-11-21T12:05:00.000Z"}


def test_show_without_the_feature_has_no_glance(tool: Tool, hub: HubFake, account: User) -> None:
    task = _task(tool, hub, account)
    hub.hooks[("GET", f"/v1/tasks/{task}/glance")] = lambda body, request: (404, {"error": "not_found"})
    code, shown = tool.run("task", "show", "--task", task)
    assert code == 0, shown
    assert shown["glance"] is None


def test_a_glance_off_the_contract_is_refused(tool: Tool, hub: HubFake, account: User) -> None:
    task = _task(tool, hub, account)
    path = ("GET", f"/v1/tasks/{task}/glance")
    answers: list[dict[str, Any]] = [
        {},
        {"glance": {"state": "working"}},
        {"glance": {**_fixture("no-pull.json"), "pulls": None}},
    ]
    for answer in answers:

        def hook(body: Any, request: Any, answer: dict[str, Any] = answer) -> tuple[int, dict[str, Any]]:
            return 200, answer

        hub.hooks[path] = hook
        code, shown = tool.run("task", "show", "--task", task)
        assert code != 0
        assert shown["error"] == "hub_refused"
        assert shown["reason"] == "response_invalid"


def test_another_refusal_of_the_glance_is_passed_on(tool: Tool, hub: HubFake, account: User) -> None:
    task = _task(tool, hub, account)
    hub.hooks[("GET", f"/v1/tasks/{task}/glance")] = lambda body, request: (403, {"error": "forbidden"})
    code, shown = tool.run("task", "show", "--task", task)
    assert code != 0
    assert shown["error"] == "hub_refused"
    assert shown["hub_error"] == "forbidden"
