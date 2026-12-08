"""The user's one hosted orchestrator through the agent tool against the real hub (ADR-763): the tool has no command
that creates one; its generic `api POST /v1/tasks` with `orchestrator: true` creates the user's hosted orchestrator once
and gets the hub's refusal for a second one (`orchestrator_unavailable`), and `api GET /v1/me/orchestrator` names the
same one every time. The events are sealed and signed by the paired agent as `task create` seals them."""

from __future__ import annotations

import json
from typing import Any

from agent_platform.account import Account
from agent_platform.state import Home
from agent_platform.tasks import _seal
from agent_runner.crypto.ids import uuid7

from .support import Person, RealHub, pair, person, run_ok


def private_place(real: RealHub, who: Person) -> tuple[str, str]:
    """The user's private organization and its default workgroup."""
    ((org, wg),) = real.fleet.rows(
        "SELECT o.id::text, w.id::text FROM hub.org o JOIN hub.wg w ON w.org_id = o.id"
        " WHERE o.private AND o.created_by = %s",
        who.id,
    )
    return org, wg


def orchestrator_body(who: Person, org: str, wg: str) -> dict[str, Any]:
    """A `POST /v1/tasks` body of a hosted orchestrator, sealed by the person's agent."""
    account = Account.open(Home.from_env(who.tool.env))
    task = uuid7()
    events = [
        _seal(account, (org, wg, task), "task.meta", {"title": "Orchestrator"}),
        _seal(account, (org, wg, task), "prompt", {"attachments": [], "text": "You are my orchestrator."}),
    ]
    return {"task_id": task, "wg_id": wg, "events": events, "orchestrator": True}


def test_the_tool_creates_no_second_hosted_orchestrator(real: RealHub) -> None:
    ada = person(real, "Ada")
    pair(real, ada)
    org, wg = private_place(real, ada)
    assert run_ok(ada.tool, "api", "GET", "/v1/me/orchestrator")["answer"]["orchestrator"] is None
    first = orchestrator_body(ada, org, wg)
    run_ok(ada.tool, "api", "POST", "/v1/tasks", "--body", json.dumps(first))
    code, refused = ada.tool.run("api", "POST", "/v1/tasks", "--body", json.dumps(orchestrator_body(ada, org, wg)))
    assert (code, refused["error"], refused["hub_error"]) == (1, "hub_refused", "orchestrator_unavailable")
    for _ in range(2):  # always the same one
        named = run_ok(ada.tool, "api", "GET", "/v1/me/orchestrator")["answer"]["orchestrator"]
        assert named["task_id"] == first["task_id"]
    assert real.fleet.rows("SELECT count(*) FROM hub.hosted_orchestrator_task WHERE user_id = %s", ada.id) == [(1,)]
