"""Test support of the issue types suite (U-HUB-workitems; ADR-906 section 2, work package WM-03): short forms of
the requests an admin and a writer send, and a second workgroup."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import httpx

from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows
from tests.platform.hub.workflows.support import capture, fields, refusal, topic

Json = dict[str, Any]
__all__ = ["capture", "fields", "refusal", "topic"]


def own_type(desk: Desk, level: str = "standard", icon: str = "feature", **extra: Any) -> str:
    """A new own type of the scene's organization."""
    found = new_id()
    body = {"level": level, "icon": icon, **extra}
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/issue-types/{found}", json=body)
    assert response.status_code == 200, response.text
    return found


def typed(desk: Desk, task: str, issue_type: str, parent: str | None = None, **extra: Any) -> httpx.Response:
    """`PUT /v1/tasks/{task}/fields` with a type and, when given, a parent."""
    body: Json = {"issue_type": issue_type, **extra}
    if parent is not None:
        body["parent_id"] = parent
    return fields(desk, task, body)


def task_of(
    desk: Desk, issue_type: str = "task", parent: str | None = None, wg: str | None = None, **extra: Any
) -> str:
    """A captured task of the given type (and parent), checked."""
    task = capture(desk, wg=wg)
    if issue_type != "task" or parent is not None or extra:
        response = typed(desk, task, issue_type, parent, **extra)
        assert response.status_code == 200, response.text
    return task


def tree(desk: Desk) -> tuple[str, str, str]:
    """`(epic, story, sub-task)`: a tree of three levels in the scene's workgroup."""
    epic = task_of(desk, "epic")
    story = task_of(desk, "story", epic)
    return epic, story, task_of(desk, "subtask", story)


def row(desk: Desk, task: str, actor: Actor | None = None) -> Json:
    """The answer of `GET /v1/tasks/{task}`: `{task, reader, …}`."""
    response = (actor or desk.scene.reader).browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def stored(desk: Desk, task: str) -> tuple[str, str | None, str | None, str | None, str | None]:
    """`(issue_type, type_id, parent_id, color, topic_id)` of the task's row."""
    ((issue_type, type_id, parent, color, topic_id),) = desk.rows(
        "SELECT issue_type, type_id, parent_id, color, topic_id FROM hub.task WHERE id = %s", task
    )
    return (
        issue_type,
        *(None if value is None else str(value) for value in (type_id, parent)),
        color,
        None if topic_id is None else str(topic_id),
    )


def keys(desk: Desk, task: str) -> list[tuple[str, int, bool]]:
    """`(topic_id, number, open)` of every key the task was given, oldest first."""
    return [
        (str(topic_id), int(number), ended is None)
        for topic_id, number, ended in desk.rows(
            "SELECT topic_id, number, ended_at FROM hub.task_key WHERE task_id = %s ORDER BY assigned_at, number", task
        )
    ]


def start(desk: Desk, topic_id: str, items: list[Json] | None = None, actor: Actor | None = None) -> httpx.Response:
    by = actor or desk.scene.admin
    body = {} if items is None else {"items": items}
    return by.browser.post(f"/v1/orgs/{desk.org}/topics/{topic_id}/keys/start", json=body)


def resolve(desk: Desk, topic_id: str, number: int | str, actor: Actor | None = None) -> httpx.Response:
    return (actor or desk.scene.reader).browser.get(f"/v1/orgs/{desk.org}/topics/{topic_id}/keys/{number}")


def offer(
    desk: Desk, topic_id: str, entries: Sequence[Mapping[str, Any]], actor: Actor | None = None
) -> httpx.Response:
    by = actor or desk.scene.admin
    return by.browser.put(f"/v1/orgs/{desk.org}/topics/{topic_id}/types", json={"types": list(entries)})


def audited(desk: Desk, action: str) -> list[tuple[str, str, str, Json]]:
    """`(actor_kind, actor_id, target_id, detail)` of the audit rows of an action, oldest first, each detail checked
    against its contract."""
    return [(kind, str(actor), target, detail) for kind, actor, target, detail in audit_rows(desk, action)]


def followed(desk: Desk) -> int:
    """One pass of the job `workitems.follow`: the sub-tasks of a moved task follow it to its topic after the request
    (`agent_hub.workitems.follow`, inventory V39); the number it moved."""
    from agent_hub.workitems import follow  # noqa: PLC0415 - only where a test moves a parent

    return follow.run(desk.hub.app.state.hub)


def second_wg(desk: Desk, *writers: Actor) -> str:
    """A second workgroup of the organization that only the admin and `writers` (write access) read."""
    draft, admin = desk.scene.draft, desk.scene.admin
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    for writer in writers:
        draft.add("grant", admin, subject=writer.id, wg=wg, access="write")
    response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, *writers]))
    assert response.status_code == 200, response.text
    return wg
