"""Test support of the automation suites (U-HUB-automation; ADR-906 section 8, work package WM-14): saving rules
through the route, running the job, the events a test writes as the hub would, and the rows the hub stored."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.automation import engine
from agent_hub.features import WORK_MANAGEMENT, Switches
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import capture, fields

Json = dict[str, Any]
ON = Switches("local", frozenset({WORK_MANAGEMENT}))
OFF = Switches("stg", frozenset())
__all__ = ["OFF", "ON", "capture", "fields", "new_id"]


def ok(response: httpx.Response) -> Json:
    assert response.status_code == 200, response.text
    return dict(response.json())


def context(desk: Desk, switches: Switches = ON) -> Any:
    return SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock, config=SimpleNamespace(features=switches))


def spec(trigger: str, *actions: Json, field: str | None = None, topic: str | None = None, **condition: Any) -> Json:
    kind: Json = {"kind": trigger}
    if field is not None:
        kind["field"] = field
    return {"topic_id": topic, "trigger": kind, "condition": condition, "actions": list(actions), "enabled": True}


def save(desk: Desk, body: Json, actor: Actor | None = None, rule: str | None = None, **options: Any) -> httpx.Response:
    """`PUT /v1/orgs/{org}/rules/{rule}` as `actor` (default: the admin); `options` of the test client (the contract
    check)."""
    by = actor or desk.scene.admin
    return by.browser.put(f"/v1/orgs/{desk.org}/rules/{rule or new_id()}", json=body, **options)


def rule(desk: Desk, body: Json, actor: Actor | None = None) -> str:
    """A saved rule's ID, checked."""
    return str(ok(save(desk, body, actor))["rule"]["rule_id"])


def run(desk: Desk, switches: Switches = ON) -> int:
    """Passes of the job until it has nothing more to read; the audit rows it passed."""
    total = 0
    for _ in range(50):
        passed = engine.run(context(desk, switches))
        if not passed:
            return total
        total += passed
    raise AssertionError("the job did not come to an end")


def runs(desk: Desk, task: str) -> list[tuple[str, str, int]]:
    """`(rule, outcome, depth)` of the runs on a task, in the order of their depth, then of the audit rows of their
    events, then of their rules (the hub's test clock stands still, so the time of a run's ID orders nothing)."""
    found = desk.rows(
        "SELECT rule_id::text, outcome, depth FROM hub.automation_run WHERE task_id = %s ORDER BY depth, seq, rule_id",
        task,
    )
    return [(row[0], row[1], row[2]) for row in found]


def task_row(desk: Desk, task: str) -> Json:
    found = desk.rows("SELECT status, urgency, assignee_id::text, points, state FROM hub.task WHERE id = %s", task)[0]
    return dict(zip(("status", "urgency", "assignee_id", "points", "state"), found, strict=True))


def event(desk: Desk, task: str, action: str, detail: Json) -> None:
    """An audit row on the task as the hub writes it for a pull request (`session.pr_linked`, `pr.outcome`)."""
    found = desk.rows("SELECT org_id, wg_id FROM hub.task WHERE id = %s", task)[0]
    with desk.hub.pool.connection() as connection, connection.transaction():
        append_audit(
            connection,
            AuditRow(
                at=desk.hub.clock(),
                actor_kind="hub",
                action=action,
                result="ok",
                org_id=found[0],
                wg_id=found[1],
                task_id=UUID(task),
                target_kind="pull",
                target_id="t" * 43,
                detail=detail,
            ),
        )


def cursor(desk: Desk) -> int:
    return int(desk.rows("SELECT seq FROM hub.automation_cursor WHERE id = 1")[0][0])
