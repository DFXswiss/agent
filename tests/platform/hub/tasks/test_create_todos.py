"""U-HUB-tasks (to-dos of origin `order`): `POST /v1/tasks` takes the optional list `todos`, the sealed `task.todo`
events of the task's first to-dos, while the switch `task_todos` is on, and stores each to-do with the origin `order`
in the transaction that creates the task (docs/platform/pull-request-records.md, "How the to-do list is built"). While
the switch is off every statement and every answer is as before: the field is refused like any unknown field."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from typing import Any

import httpx

from agent_hub.features import TASK_TODOS, Switches
from agent_hub.records import lists
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows

ORDER_ROWS = (
    "SELECT id::text, position, origin, created_by::text, state, session_id FROM hub.task_todo_item WHERE task_id = %s"
    " ORDER BY position"
)
TEXT_ROWS = (
    "SELECT t.id::text, t.created_by::text, t.text_event_id::text, e.author_id::text FROM hub.task_todo_item t"
    " LEFT JOIN hub.event e ON e.id = t.text_event_id WHERE t.task_id = %s ORDER BY t.position"
)
"""Each to-do of origin `order` with its `created_by`, its text's event and the author of that event."""
EVENTS = "SELECT count(*) FROM hub.event WHERE task_id = %s"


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


def test_an_own_agent_signs_the_todos_and_its_person_owns_the_task(desk: Desk) -> None:
    """A creation and a capture by a person's agent with its own identity (ADR-082): each to-do of origin `order` has
    as `created_by` the agent that signed it and its text's event, and as `text_event_id` that event, so the reader
    finds the text by the event the row names, signed by `created_by`; the person owns the task."""
    writer = desk.scene.writer
    own = own_agent(desk.hub, writer, [desk.scene.draft])
    assert own.actor.id != writer.id
    created, captured = new_id(), new_id()
    cases: list[tuple[str, list[Json]]] = [
        (created, desk.task_events(own.actor, created)),
        (captured, desk.task_events(own.actor, captured)[:1]),
    ]
    for task, events in cases:
        todos = todo_events(desk, own.actor, task, 2)
        response = post(desk, own.actor, task, events, todos=todos)
        assert response.status_code == 200, response.text
        assert desk.rows(TEXT_ROWS, task) == [
            (event["header"]["ref"], own.actor.id, event["header"]["id"], own.actor.id) for event in todos
        ]
        # the agent that signed the first `task.meta` is kept as the opener (ADR-1010 section 3)
        assert desk.rows("SELECT owner_id::text, opener_id::text FROM hub.task WHERE id = %s", task) == [
            (writer.id, own.actor.id)
        ]


def test_a_repetition_names_the_events_the_creation_stored(desk: Desk) -> None:
    """A repetition binds to the events the creation stored: a `task.todo` of the same to-do under another event ID
    (stored meanwhile or not) and a later prompt of the task in place of the creation's are `409 id_conflict`, and
    nothing is written."""
    writer = desk.scene.writer
    task = new_id()
    meta = desk.task_events(writer, task)[:1]
    todos = todo_events(desk, writer, task, 2)
    assert post(desk, writer, task, meta, todos=todos).status_code == 200
    again = post(desk, writer, task, meta, todos=todos)
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    substitute = desk.scene.wg_event(writer, "task.todo", task=task, ref=todos[1]["header"]["ref"])
    assert post(desk, writer, task, meta, todos=[todos[0], substitute]).json() == {"error": "id_conflict"}
    assert desk.rows(EVENTS, task) == [(3,)]
    stored = writer.browser.post("/v1/events", json={"events": [{"event": substitute}]})
    assert stored.status_code == 200, stored.text
    assert post(desk, writer, task, meta, todos=[todos[0], substitute]).json() == {"error": "id_conflict"}
    later = desk.prompt_event(writer, task)
    assert desk.prompt(writer, task, later).status_code == 200
    assert post(desk, writer, task, [*meta, later], todos=todos).json() == {"error": "id_conflict"}
    assert desk.rows(EVENTS, task) == [(5,)]
    assert desk.rows(TEXT_ROWS, task) == [
        (event["header"]["ref"], writer.id, event["header"]["id"], writer.id) for event in todos
    ]


def test_an_event_without_a_valid_id_is_refused_before_any_lookup(desk: Desk) -> None:
    """While `task_todos` is on, the header ID of every event and every text is a UUIDv7, checked before any lookup:
    `400 request_invalid` with its pointer, for a new task and for a repetition alike, and nothing is written."""
    writer = desk.scene.writer
    task, fresh = new_id(), new_id()
    events, todos = desk.task_events(writer, task), todo_events(desk, writer, task, 2)
    assert post(desk, writer, task, events, todos=todos).status_code == 200
    lists_of = {task: (events, todos), fresh: (desk.task_events(writer, fresh), todo_events(desk, writer, fresh, 2))}
    for target, (target_events, target_todos) in lists_of.items():
        for name, position, value in (("events", 1, None), ("todos", 0, "not-a-uuid"), ("todos", 1, None)):
            given = {"events": deepcopy(target_events), "todos": deepcopy(target_todos)}
            header = given[name][position]["header"]
            if value is None:
                del header["id"]
            else:
                header["id"] = value
            response = refused(desk, writer, target, given["events"], todos=given["todos"])
            pointer = f"/{name}/{position}/header/id"
            assert (response.status_code, response.json()) == (
                400,
                {"error": "request_invalid", "detail": {"pointers": [pointer]}},
            ), (target, pointer)
    assert (desk.rows(EVENTS, task), len(desk.rows(ORDER_ROWS, task))) == ([(4,)], 2)
    assert desk.rows("SELECT 1 FROM hub.task WHERE id = %s", fresh) == []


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
        lists_given: list[list[Json]] = [[], [{"header": {}}], todo_events(desk, writer, task, 1)]
        for todos in lists_given:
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
