"""Test support of the sprints suite (U-HUB-sprints; ADR-906 section 4, work package WM-07): short forms of the
requests a member and an admin send, each answer checked against its contract by the test client, and the rows the
hub stores."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import httpx

from tests.platform.hub.boards.support import board_of, column, get, ok, put_board
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import capture, fields, refusal, topic
from tests.platform.hub.workitems.support import audited, second_wg, task_of

Json = dict[str, Any]
START, END = "2026-11-16", "2026-11-29"
"""The days of a started sprint in the tests; the hub's clock of the tests is 2026-11-21 (`FIXED_NOW`)."""
__all__ = [
    "END",
    "START",
    "audited",
    "board_of",
    "capture",
    "column",
    "fields",
    "get",
    "new_id",
    "ok",
    "put_board",
    "refusal",
    "second_wg",
    "task_of",
    "topic",
]


def read_wg(desk: Desk, *readers: Actor) -> str:
    """A further workgroup of the organization that `readers` read without writing (and the admin writes)."""
    draft, admin = desk.scene.draft, desk.scene.admin
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    for reader in readers:
        draft.add("grant", admin, subject=reader.id, wg=wg, access="read")
    response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, *readers]))
    assert response.status_code == 200, response.text
    return wg


def scrum(desk: Desk, topic_id: str | None = None, unit: str = "tasks") -> tuple[str, str]:
    """`(board, topic)`: a stored Scrum board of a topic (a new one unless named) with the three categories as columns,
    counting in `unit`."""
    topic_id = topic_id or topic(desk)
    board = new_id()
    shown = [column(new_id(), "todo"), column(new_id(), "inProgress"), column(new_id(), "completed")]
    body: Json = {"expected_version": 0, "topic_id": topic_id, "mode": "scrum", "swimlane": "none", "columns": shown}
    body["estimate_unit"] = unit
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/boards/{board}", json=body)
    assert response.status_code == 200, response.text
    return board, topic_id


def put_sprint(
    desk: Desk, sprint: str, actor: Actor | None = None, checked: bool = True, **body: Any
) -> httpx.Response:
    """`PUT /v1/orgs/{org}/sprints/{sprint}`; `checked` False: a body out of form, whose refusal is the hub's."""
    by = actor or desk.scene.writer
    return by.browser.put(f"/v1/orgs/{desk.org}/sprints/{sprint}", json=body, extensions={"contract": checked})


def sprint_of(desk: Desk, board: str, actor: Actor | None = None, **body: Any) -> str:
    """A new planned sprint of the board, checked."""
    sprint = new_id()
    ok(put_sprint(desk, sprint, actor, board_id=board, **body))
    return sprint


def act(
    desk: Desk, sprint: str, verb: str, actor: Actor | None = None, checked: bool = True, **body: Any
) -> httpx.Response:
    """`POST /v1/orgs/{org}/sprints/{sprint}/<verb>`."""
    by = actor or desk.scene.writer
    path = f"/v1/orgs/{desk.org}/sprints/{sprint}/{verb}"
    return by.browser.post(path, json=body, extensions={"contract": checked})


def start(desk: Desk, sprint: str, actor: Actor | None = None, start: str = START, end: str = END) -> Json:
    return ok(act(desk, sprint, "start", actor, start_date=start, end_date=end))


def active(desk: Desk, board: str) -> str:
    """A new sprint of the board, started."""
    sprint = sprint_of(desk, board)
    start(desk, sprint)
    return sprint


def plan(desk: Desk, task: str, sprint: str | None, actor: Actor | None = None, **extra: Any) -> httpx.Response:
    """`PUT /v1/tasks/{task}/fields` with `sprint_id` (and `extra` fields)."""
    return fields(desk, task, {"sprint_id": sprint, **extra}, actor=actor)


def planned(desk: Desk, task: str, sprint: str | None, actor: Actor | None = None, **extra: Any) -> Json:
    response = plan(desk, task, sprint, actor, **extra)
    assert response.status_code == 200, response.text
    return dict(response.json()["task"])


def in_topic(desk: Desk, topic_id: str, count: int, wg: str | None = None, actor: Actor | None = None) -> list[str]:
    """`count` captured tasks of the topic, in the order of their creation."""
    found = []
    for _ in range(count):
        task = capture(desk, wg=wg, actor=actor)
        response = fields(desk, task, {"topic_id": topic_id}, actor=actor)
        assert response.status_code == 200, response.text
        found.append(task)
    return found


def sprint_id(desk: Desk, task: str) -> str | None:
    ((found,),) = desk.rows("SELECT sprint_id FROM hub.task WHERE id = %s", task)
    return None if found is None else str(found)


def sprints(desk: Desk, tasks: Sequence[str]) -> list[str | None]:
    return [sprint_id(desk, task) for task in tasks]


def state(desk: Desk, sprint: str) -> tuple[str, bool]:
    """`(state, archived)` of the stored sprint."""
    ((found, archived),) = desk.rows("SELECT state, archived_at IS NOT NULL FROM hub.sprint WHERE id = %s", sprint)
    return str(found), bool(archived)


def backlog(desk: Desk, board: str, actor: Actor | None = None, **params: Any) -> Json:
    return ok(get(desk, f"/boards/{board}/backlog", actor, **params))


def health(desk: Desk, sprint: str, actor: Actor | None = None, **params: Any) -> Json:
    return dict(ok(get(desk, f"/sprints/{sprint}/health", actor, **params))["health"])


def ids(rows: Sequence[Json]) -> list[str]:
    return [str(row["task_id"]) for row in rows]
