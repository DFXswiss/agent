"""U-HUB-tasks (to-dos of origin `order`): `POST /v1/tasks` takes the optional list `todos`, the sealed `task.todo`
events of the task's first to-dos, while the switch `task_todos` is on, and stores each to-do with the origin `order`
in the transaction that creates the task (docs/platform/pull-request-records.md, "How the to-do list is built"). While
the switch is off every statement and every answer is as before: the field is refused like any unknown field."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import httpx

from agent_hub.features import TASK_TODOS, Switches
from agent_hub.records import lists
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows

ORDER_ROWS = (
    "SELECT id::text, position, origin, created_by::text, state, session_id FROM hub.task_todo_item WHERE task_id = %s"
    " ORDER BY position"
)


def todo_events(desk: Desk, actor: Actor, task: str, count: int) -> list[Json]:
    """`count` sealed `task.todo` events of `task`, each under a new to-do ID (`ref`)."""
    return [desk.scene.wg_event(actor, "task.todo", task=task, ref=new_id()) for _ in range(count)]


def post(desk: Desk, actor: Actor, task: str, events: list[Json], **extra: Any) -> httpx.Response:
    """`POST /v1/tasks` with `events` and the further fields `extra` (`todos`), checked against the contracts."""
    body = {"task_id": task, "wg_id": desk.wg, "events": events, **extra}
    return actor.browser.post("/v1/tasks", json=body)


def refused(desk: Desk, actor: Actor, task: str, events: list[Json], **extra: Any) -> httpx.Response:
    """`POST /v1/tasks` outside the contract (the client does not check the request against it)."""
    body = {"task_id": task, "wg_id": desk.wg, "events": events, **extra}
    return actor.browser.post("/v1/tasks", json=body, extensions={"contract": False})


@contextmanager
def switched_off(desk: Desk) -> Iterator[None]:
    """The hub with the switch `task_todos` off and every other switch as it runs."""
    state = desk.hub.app.state
    original = state.hub
    switches = original.config.features
    off = Switches(switches.environment, switches.on - {TASK_TODOS})
    state.hub = replace(original, config=replace(original.config, features=off))
    try:
        yield
    finally:
        state.hub = original


def test_a_creation_stores_its_todos_of_origin_order(desk: Desk) -> None:
    writer = desk.scene.writer
    task = new_id()
    todos = todo_events(desk, writer, task, 3)
    response = post(desk, writer, task, desk.task_events(writer, task), todos=todos)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["events"]) == 2
    assert [item["id"] for item in body["todos"]] == [event["header"]["id"] for event in todos]
    assert desk.rows(ORDER_ROWS, task) == [
        (event["header"]["ref"], position, "order", writer.id, "open", None)
        for position, event in enumerate(todos, start=1)
    ]
    assert desk.rows("SELECT open_todos FROM hub.task WHERE id = %s", task) == [(3,)]
    ((_kind, _actor, _target, detail),) = [row for row in audit_rows(desk, "task.create") if str(row[2]) == task]
    assert detail["todos"] == 3
    # the reader of the task's list answers them through the Agent API
    listed = desk.scene.reader.browser.get(f"/v1/tasks/{task}/todos")
    assert listed.status_code == 200, listed.text
    assert [(todo["id"], todo["origin"]) for todo in listed.json()["todos"]] == [
        (event["header"]["ref"], "order") for event in todos
    ]


def test_a_captured_task_takes_its_todos_and_a_creation_without_them_none(desk: Desk) -> None:
    writer = desk.scene.writer
    captured = new_id()
    meta = desk.task_events(writer, captured)[:1]
    todos = todo_events(desk, writer, captured, lists.MAX_ORDER_TODOS)
    response = post(desk, writer, captured, meta, todos=todos)
    assert response.status_code == 200, response.text
    assert [row[1] for row in desk.rows(ORDER_ROWS, captured)] == list(range(1, lists.MAX_ORDER_TODOS + 1))
    plain = new_id()
    answer = desk.create(writer, plain)
    assert answer.status_code == 200, answer.text
    assert "todos" not in answer.json()
    assert desk.rows(ORDER_ROWS, plain) == []
    ((_kind, _actor, _target, detail),) = [row for row in audit_rows(desk, "task.create") if str(row[2]) == plain]
    assert "todos" not in detail


def test_a_repetition_names_the_same_list(desk: Desk) -> None:
    """The same creation again answers what it stored (`replayed`); another list, or none, is `409 id_conflict` and
    writes nothing."""
    writer = desk.scene.writer
    task = new_id()
    events, todos = desk.task_events(writer, task), todo_events(desk, writer, task, 2)
    first = post(desk, writer, task, events, todos=todos).json()
    again = post(desk, writer, task, events, todos=todos)
    assert again.status_code == 200, again.text
    body = again.json()
    assert body["replayed"] is True
    assert [item["scope_seq"] for item in body["todos"]] == [item["scope_seq"] for item in first["todos"]]
    assert all(item["replayed"] for item in body["todos"])
    for other in ([*todos, *todo_events(desk, writer, task, 1)], todos[:1], todo_events(desk, writer, task, 2)):
        assert post(desk, writer, task, events, todos=other).json() == {"error": "id_conflict"}
    assert post(desk, writer, task, events).json() == {"error": "id_conflict"}
    assert len(desk.rows(ORDER_ROWS, task)) == 2
    assert desk.rows("SELECT open_todos FROM hub.task WHERE id = %s", task) == [(2,)]


def test_a_list_out_of_form_is_refused_with_its_pointer(desk: Desk) -> None:
    writer = desk.scene.writer
    cases: list[tuple[Any, str]] = []
    task = new_id()
    wrong_kind = [desk.scene.wg_event(writer, "prompt", task=task, ref=new_id())]
    cases.append((wrong_kind, "/todos/0/header/kind"))
    other_task = todo_events(desk, writer, new_id(), 1)
    cases.append((other_task, "/todos/0/header/task"))
    twice = todo_events(desk, writer, task, 1)
    twice.append(desk.scene.wg_event(writer, "task.todo", task=task, ref=twice[0]["header"]["ref"]))
    cases.append((twice, "/todos/1/header/ref"))
    cases.append(([desk.scene.wg_event(writer, "task.todo", task=task, ref="not-a-uuid")], "/todos/0/header/ref"))
    cases.append(([], "/todos"))
    cases.append((todo_events(desk, writer, task, lists.MAX_ORDER_TODOS + 1), "/todos"))
    for todos, pointer in cases:
        response = refused(desk, writer, task, desk.task_events(writer, task), todos=todos)
        assert response.status_code == 400, (pointer, response.text)
        assert response.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}
    assert desk.rows("SELECT 1 FROM hub.task WHERE id = %s", task) == []


def test_a_todo_id_that_exists_already_creates_nothing(desk: Desk) -> None:
    """A to-do ID of another task is `409 conflict` (`todo_exists`): neither the task, nor its events, nor a to-do
    stays written."""
    writer = desk.scene.writer
    first = new_id()
    taken = todo_events(desk, writer, first, 1)
    assert post(desk, writer, first, desk.task_events(writer, first), todos=taken).status_code == 200
    task = new_id()
    reused = [desk.scene.wg_event(writer, "task.todo", task=task, ref=taken[0]["header"]["ref"])]
    response = post(desk, writer, task, desk.task_events(writer, task), todos=reused)
    assert (response.status_code, response.json()) == (409, {"error": "conflict", "detail": {"reason": "todo_exists"}})
    assert desk.rows("SELECT 1 FROM hub.task WHERE id = %s", task) == []
    assert desk.rows("SELECT 1 FROM hub.event WHERE task_id = %s", task) == []
    assert desk.rows(ORDER_ROWS, task) == []


def test_with_the_switch_off_the_list_is_an_unknown_field(desk: Desk) -> None:
    """While `task_todos` is off, `todos` is refused exactly like any unknown field of the body (`400
    request_invalid` at the body), an empty list as well, and nothing is written; a creation without it answers as
    before, without `todos`."""
    writer = desk.scene.writer
    task = new_id()
    with switched_off(desk):
        unknown = refused(desk, writer, task, desk.task_events(writer, task), unknown=[])
        for todos in ([], [{"header": {}}], todo_events(desk, writer, task, 1)):
            response = refused(desk, writer, task, desk.task_events(writer, task), todos=todos)
            assert (response.status_code, response.json()) == (unknown.status_code, unknown.json())
        assert unknown.json() == {"error": "request_invalid", "detail": {"pointers": [""]}}
        both = refused(desk, writer, task, [], todos=[])
        assert both.json() == refused(desk, writer, task, [], unknown=[]).json()
        assert desk.rows("SELECT 1 FROM hub.task WHERE id = %s", task) == []
        created = desk.create(writer, task)
    assert created.status_code == 200, created.text
    assert "todos" not in created.json()
    assert desk.rows(ORDER_ROWS, task) == []
