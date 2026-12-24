"""Test support of the workflows suite (U-HUB-workflows; ADR-906 section 1, work package WM-02): builders of the
bodies of `PUT /v1/orgs/{org}/workflows/{workflow}` and short forms of the requests an admin and a writer send."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx

from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows

Json = dict[str, Any]
UNANNOUNCED = (
    "SELECT t.id FROM hub.task t JOIN hub.workflow_status s ON s.id = t.status_id"
    " LEFT JOIN hub.topic_workflow w ON w.topic_id = t.topic_id"
    " WHERE t.org_id = %s AND (s.workflow_id IS DISTINCT FROM w.workflow_id OR s.archived_at IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.topic_move m WHERE m.topic_id = t.topic_id AND m.state <> 'done'"
    " AND t.status_id = ANY(m.statuses))"
)
"""The tasks of the organization that hold a status their topic's workflow does not have as a live one without a move
of their topic that runs or failed and names it (inventory V-PR2190-b): none, at every moment."""


def status(status_id: str, category: str, **extra: Any) -> Json:
    return {"status_id": status_id, "category": category, **extra}


def move(transition_id: str, source: str | None, target: str, *conditions: str, **extra: Any) -> Json:
    return {
        "transition_id": transition_id,
        "from_status_id": source,
        "to_status_id": target,
        "conditions": list(conditions),
        **extra,
    }


@dataclass
class Flow:
    """A workflow of the scene's organization as a test builds it: its three default statuses and the body of its
    next `PUT`."""

    desk: Desk
    id: str = field(default_factory=new_id)
    todo: str = field(default_factory=new_id)
    doing: str = field(default_factory=new_id)
    done: str = field(default_factory=new_id)
    statuses: list[Json] = field(default_factory=list)
    transitions: list[Json] = field(default_factory=list)
    version: int = 0

    def __post_init__(self) -> None:
        self.statuses = [
            status(self.todo, "todo", category_default=True),
            status(self.doing, "inProgress", category_default=True),
            status(self.done, "completed", category_default=True),
            *self.statuses,
        ]

    def body(self) -> Json:
        return {"expected_version": self.version, "statuses": self.statuses, "transitions": self.transitions}

    def put(self, actor: Actor | None = None, **options: Any) -> httpx.Response:
        """The workflow as it stands; a taken request raises the version the next one expects."""
        by = actor or self.desk.scene.admin
        response = by.browser.put(f"/v1/orgs/{self.desk.org}/workflows/{self.id}", json=self.body(), **options)
        if response.status_code == 200:
            self.version = response.json()["workflow"]["version"]
        return response

    def saved(self) -> Flow:
        response = self.put()
        assert response.status_code == 200, response.text
        return self

    def read(self) -> Json:
        response = self.desk.scene.reader.browser.get(f"/v1/orgs/{self.desk.org}/workflows/{self.id}")
        assert response.status_code == 200, response.text
        return dict(response.json()["workflow"])


def capture(desk: Desk, actor: Actor | None = None, wg: str | None = None) -> str:
    """A captured task (`todo`, no agent) of the scene's workgroup."""
    task, by, scope = new_id(), actor or desk.scene.writer, wg or desk.wg
    events = [desk.scene.wg_event(by, "task.meta", task=task, scope_id=scope, wg=scope)]
    response = by.browser.post("/v1/tasks", json={"task_id": task, "wg_id": scope, "events": events})
    assert response.status_code == 200, response.text
    return task


def topic(desk: Desk) -> str:
    found = new_id()
    response = desk.scene.post(desk.scene.writer, desk.scene.org_event(desk.scene.writer, "topic.profile", ref=found))
    assert response.status_code == 200, response.text
    return found


def assign(
    desk: Desk, topic_id: str, workflow: str | None, mapping: Json | None = None, **options: Any
) -> httpx.Response:
    body: Json = {"workflow_id": workflow}
    if mapping is not None:
        body["mapping"] = mapping
    return desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/topics/{topic_id}/workflow", json=body, **options)


def fields(desk: Desk, task: str, body: Json, actor: Actor | None = None, **options: Any) -> httpx.Response:
    by = actor or desk.scene.writer
    return by.browser.put(f"/v1/tasks/{task}/fields", json=body, **options)


def stored(desk: Desk, task: str) -> tuple[str, str | None, str | None]:
    """`(status, status_id, resolution_id)` of the task's row."""
    ((category, status_id, resolution),) = desk.rows(
        "SELECT status, status_id, resolution_id FROM hub.task WHERE id = %s", task
    )
    return category, None if status_id is None else str(status_id), None if resolution is None else str(resolution)


def audited(desk: Desk, action: str) -> list[tuple[str, str, str, Json]]:
    """`(actor_kind, actor_id, target_id, detail)` of the audit rows of an action, oldest first, each detail checked
    against its contract."""
    return [(kind, str(actor), target, detail) for kind, actor, target, detail in audit_rows(desk, action)]


def refusal(response: httpx.Response) -> tuple[int, str, Json | None]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def resolution(desk: Desk, position: int = 0, resolution_id: str | None = None) -> str:
    found = resolution_id or new_id()
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/resolutions/{found}", json={"position": position})
    assert response.status_code == 200, response.text
    return found
