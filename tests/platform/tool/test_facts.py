"""The facts of tasks and sessions the hub serves (contracts/changes/TASK-SESSION-FACTS.md, KONZEPT E-58), printed by
the agent tool from the shared fixtures that the hub's test computes (`tests/platform/hub/tasks/test_facts.py`) and the
web client's test renders (`web/tests/ui/session-facts.test.tsx`): the same values in all three."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent_platform import sessions, tasks
from agent_runner.crypto.encoding import parse_time

from .conftest import Tool
from .hubfake import HubFake, User

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api"
TASK = json.loads((FIXTURES / "task-get.response" / "valid" / "facts.json").read_text(encoding="utf-8"))
SESSION = json.loads((FIXTURES / "session-get.response" / "valid" / "facts.json").read_text(encoding="utf-8"))
NOW = parse_time("2026-11-21T13:02:03.000Z").timestamp()
"""The moment both clients show the fixture at (the web test's clock)."""


def test_the_tool_prints_the_task_facts_of_the_shared_fixture() -> None:
    task, main, child = TASK["task"], TASK["sessions"][0]["session"], TASK["sessions"][1]["session"]
    # the open task and its working main session count from the hub's start; the ended child has its whole runtime
    assert sessions.runtime_seconds(task, NOW) == 3723
    assert sessions.runtime_seconds(main, NOW) == 3717
    assert sessions.runtime_seconds(child, NOW) == 1800
    assert tasks.main_session(TASK) == {
        "session_id": main["session_id"],
        "state": "working",
        "running": True,
        "device_id": main["device_id"],
        "vm_id": main["vm_id"],
        "model_id": main["model_id"],
        "binding": None,  # the shared fixture names no binding (ADR-791)
    }
    assert tasks.device_failure(main) is None


def test_the_tool_prints_the_session_facts_of_the_shared_fixture(tool: Tool, hub: HubFake, account: User) -> None:
    assert account.id
    session = SESSION["session"]["session_id"]
    answer: dict[str, Any] = SESSION
    hub.hooks[("GET", f"/v1/sessions/{session}")] = lambda body, request: (200, answer)
    shown = tool.run("session", "show", "--session", session)[1]
    assert (shown["runtime_s"], shown["device_reachable"]) == (1800, True)
    assert shown["session"]["effective_profile"]["name"] == "merge"
    assert shown["session"]["controls"] == []
