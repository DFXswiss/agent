"""Test support of the boards suite (U-HUB-boards; ADR-906 section 3, work package WM-05): short forms of the requests
an admin, a writer and a reader send, and the rows the hub stores."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows
from tests.platform.hub.workflows.support import Flow, assign, capture, fields, refusal, status, topic
from tests.platform.hub.workitems.support import second_wg, task_of

Json = dict[str, Any]
__all__ = ["Flow", "assign", "capture", "fields", "refusal", "second_wg", "status", "task_of", "topic"]


def rank_of(desk: Desk, task: str) -> str:
    ((found,),) = desk.rows("SELECT rank FROM hub.task WHERE id = %s", task)
    return str(found)


def order(desk: Desk, tasks: Sequence[str]) -> list[str]:
    """`tasks` in the order of their ranks."""
    return sorted(tasks, key=lambda task: rank_of(desk, task))


def move(
    desk: Desk,
    task: str,
    *,
    before: str | None = None,
    after: str | None = None,
    actor: Actor | None = None,
    **extra: Any,
) -> httpx.Response:
    """`PUT /v1/tasks/{task}/fields` with `rank` (and `extra` fields)."""
    place = {"before_task_id": before} if before is not None else {"after_task_id": after}
    return fields(desk, task, {"rank": place, **extra}, actor=actor)


def rank_many(
    desk: Desk,
    tasks: Sequence[str],
    *,
    before: str | None = None,
    after: str | None = None,
    actor: Actor | None = None,
    checked: bool = True,
) -> httpx.Response:
    body: Json = {"task_ids": list(tasks)}
    if before is not None:
        body["before_task_id"] = before
    if after is not None:
        body["after_task_id"] = after
    # `checked` False: a body out of form, whose refusal is the hub's to give (no check against the contract)
    return (actor or desk.scene.writer).browser.post("/v1/tasks/rank", json=body, extensions={"contract": checked})


def column(column_id: str, *statuses: str, wip_max: int | None = None, archived: bool = False) -> Json:
    found: Json = {"column_id": column_id, "statuses": list(statuses)}
    if wip_max is not None:
        found["wip_max"] = wip_max
    if archived:
        found["archived"] = True
    return found


def put_board(
    desk: Desk,
    board: str,
    columns: Sequence[Json],
    *,
    topic_id: str | None = None,
    version: int = 0,
    mode: str = "kanban",
    swimlane: str = "none",
    actor: Actor | None = None,
    checked: bool = True,
) -> httpx.Response:
    """`PUT /v1/orgs/{org}/boards/{board}`; `checked` False: a body out of form, whose refusal is the hub's to give."""
    body: Json = {"expected_version": version, "mode": mode, "swimlane": swimlane, "columns": list(columns)}
    if topic_id is not None:
        body["topic_id"] = topic_id
    path = f"/v1/orgs/{desk.org}/boards/{board}"
    return (actor or desk.scene.admin).browser.put(path, json=body, extensions={"contract": checked})


def board_of(desk: Desk, topic_id: str, *columns: Json, swimlane: str = "none") -> tuple[str, Json]:
    """A new stored board of the topic with `columns` (default: the three categories), checked; `(id, board)`."""
    board = new_id()
    shown = list(columns) or [column(new_id(), "todo"), column(new_id(), "inProgress"), column(new_id(), "completed")]
    response = put_board(desk, board, shown, topic_id=topic_id, swimlane=swimlane)
    assert response.status_code == 200, response.text
    return board, dict(response.json()["board"])


def get(desk: Desk, path: str, actor: Actor | None = None, **params: Any) -> httpx.Response:
    return (actor or desk.scene.reader).browser.get(f"/v1/orgs/{desk.org}{path}", params=params or None)


def ok(response: httpx.Response) -> Json:
    assert response.status_code == 200, response.text
    return dict(response.json())


def audited(desk: Desk, action: str) -> list[tuple[str, str, str, Json]]:
    """`(actor_kind, actor_id, target_id, detail)` of the audit rows of an action, oldest first, each detail checked
    against its contract."""
    return [(kind, str(actor), target, detail) for kind, actor, target, detail in audit_rows(desk, action)]


def in_topic(desk: Desk, topic_id: str, count: int, wg: str | None = None) -> list[str]:
    """`count` captured tasks of the topic, in the order of their creation."""
    found = []
    for _ in range(count):
        task = capture(desk, wg=wg)
        response = fields(desk, task, {"topic_id": topic_id})
        assert response.status_code == 200, response.text
        found.append(task)
    return found
