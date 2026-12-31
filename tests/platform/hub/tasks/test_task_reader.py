"""U-HUB-tasks (ADR-906 section 11; work package WM-01): the object `task_reader` and the answer
fields `reader` of `GET /v1/tasks/{task}` and `readers` of `GET /v1/workgroups/{wg}/tasks` - there without any
registered field (`{task_id}`), filled through the extension point `<area>/task_reader.py:FIELDS` for the caller,
absent while the feature is off, and never part of a frame. The registered fields have their own tests with their
areas (`watching`: tests/platform/hub/watchers)."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Mapping, Sequence
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import ConnectionPool

from agent_hub.app import create_app
from agent_hub.config import HubConfig
from agent_hub.dates.task_reader import overdue
from agent_hub.registry import RegistryError
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import fields, reader
from agent_hub.watchers.store import watched
from agent_hub.workitems.task_reader import children
from agent_hub.worklogs.store import children_sums, total_sums
from agent_hub.workplan.task_reader import children_points, total_points
from tests.platform.hub.conftest import FixedClock, start_hub, switched_off
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, frames

CALLS: list[tuple[str, list[str]]] = []
DISCOVERED = {
    "overdue": overdue,
    "watching": watched,
    "children": children,
    "time_children": children_sums,
    "time_total": total_sums,
    "points_children": children_points,
    "points_total": total_points,
}
"""The fields the areas register, areas sorted (`agent_hub.dates.task_reader`, ADR-906 section 5, in
tests/platform/hub/dates; `agent_hub.watchers.task_reader`, its own tests in tests/platform/hub/watchers;
`agent_hub.workitems.task_reader`, ADR-906 section 2, in tests/platform/hub/workitems; `agent_hub.worklogs.task_reader`,
ADR-906 section 9, in tests/platform/hub/worklogs; `agent_hub.workplan.task_reader`, ADR-906 section 4, in
tests/platform/hub/sprints)."""


def _watching(connection: Any, user: UUID, tasks: Sequence[UUID]) -> Mapping[UUID, Any]:
    """A test field: the caller's own ID per task, read with the answer's connection; the last task has none."""
    CALLS.append((str(user), [str(task) for task in tasks]))
    known = connection.execute("SELECT id FROM hub.task WHERE id = ANY(%s)", (list(tasks),)).fetchall()
    assert {row[0] for row in known} == set(tasks)
    return {task: str(user) for task in tasks[:-1]} if len(tasks) > 1 else {tasks[0]: str(user)}


@pytest.fixture(autouse=True)
def discovered_fields() -> Iterator[None]:
    """Every test starts and ends with the discovered fields (none in this package)."""
    reader.configure()
    CALLS.clear()
    yield
    reader.configure()


def _capture(desk: Desk) -> str:
    task = new_id()
    actor = desk.scene.writer
    events = [desk.scene.wg_event(actor, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
    response = actor.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events})
    assert response.status_code == 200, response.text
    return task


def _get(actor: Actor, task: str, **options: Any) -> dict[str, Any]:
    response = actor.browser.get(f"/v1/tasks/{task}", **options)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _list(actor: Actor, desk: Desk, **options: Any) -> dict[str, Any]:
    response = actor.browser.get(f"/v1/workgroups/{desk.wg}/tasks", **options)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_app_discovers_both_registries_when_it_is_built(
    hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock
) -> None:
    """No request discovers a registry (an import on the event loop): the build of the app does, before it serves."""
    fields._state.clear()
    reader._state.clear()
    with contextlib.contextmanager(start_hub)(hub_config, hub_pool, clock):
        assert list(fields._state["fields"])[:9] == [
            "rank",
            "start_date",
            "due_date",
            "status",
            "urgency",
            "assignee_id",
            "topic_id",
            "status_id",
            "resolution_id",
        ]
        assert reader._state["fields"] == DISCOVERED
    # a registration out of form stops the build of the app instead of failing a request
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reader, "merge_mappings", lambda _point: {"task_id": _watching})
        with pytest.raises(RegistryError, match=r"task_reader\.py FIELDS"):
            create_app(hub_config, pool=hub_pool, clock=clock, run_jobs=False)
        patch.setattr(fields, "merge_mappings", lambda _point: {"Bad Name": 1})
        with pytest.raises(RegistryError, match=r"task_fields\.py FIELDS"):
            create_app(hub_config, pool=hub_pool, clock=clock, run_jobs=False)
    assert list(fields.configure())[:9] == [
        "rank",
        "start_date",
        "due_date",
        "status",
        "urgency",
        "assignee_id",
        "topic_id",
        "status_id",
        "resolution_id",
    ]


def test_the_areas_register_their_fields() -> None:
    """The fields the areas register: `overdue` of the dates (ADR-906 section 5, work package WM-09), `watching` of the
    watchers (ADR-906 section 9, work package WM-16a), `children` of the hierarchy (ADR-906 section 2, work package
    WM-03) and the time sums `time_children` and `time_total` (ADR-906 section 9, work package WM-16b)."""
    assert reader.configure() == DISCOVERED
    reader._state.clear()
    assert reader.registered() == DISCOVERED
    assert reader.registered() is reader.registered()


@pytest.mark.parametrize("found", [{"task_id": _watching}, {"watching": True}, {7: _watching}])
def test_a_field_out_of_form_is_refused(found: Any) -> None:
    with pytest.raises(RegistryError, match="must map field names other than task_id to functions"):
        reader.configure(found)
    assert reader.registered() == DISCOVERED


def test_the_object_and_the_answer_fields_exist_without_a_registered_field(desk: Desk) -> None:
    """Switched on, both answers carry the object, also when no area registers a field: `{task_id}` alone."""
    reader.configure({})
    assert _list(desk.scene.writer, desk)["readers"] == []
    first, second = _capture(desk), _capture(desk)
    assert _get(desk.scene.writer, first)["reader"] == {"task_id": first}
    listed = _list(desk.scene.reader, desk)
    assert [row["task_id"] for row in listed["tasks"]] == [second, first]
    assert listed["readers"] == [{"task_id": second}, {"task_id": first}]
    page = _list(desk.scene.reader, desk, params={"limit": "1"})
    assert page["readers"] == [{"task_id": second}]


def test_a_registered_field_is_answered_for_the_caller(desk: Desk) -> None:
    """Two readers of the same tasks get their own values, computed once per answer for the whole page; a task the
    field leaves out has no such field."""
    reader.configure({"watching": _watching})
    first, second = _capture(desk), _capture(desk)
    writer, other = desk.scene.writer, desk.scene.reader
    free = {"extensions": {"contract": False}}  # the contract takes only `task_id` until a package adds its field
    assert _get(writer, first, **free)["reader"] == {"task_id": first, "watching": writer.id}
    assert _get(other, first, **free)["reader"] == {"task_id": first, "watching": other.id}
    assert _list(other, desk, **free)["readers"] == [{"task_id": second, "watching": other.id}, {"task_id": first}]
    assert _list(writer, desk, **free)["readers"][0] == {"task_id": second, "watching": writer.id}
    assert [
        (writer.id, [first]),
        (other.id, [first]),
        (other.id, [second, first]),
        (writer.id, [second, first]),
    ] == CALLS


def test_an_empty_page_asks_no_field(desk: Desk) -> None:
    reader.configure({"watching": _watching})
    assert _list(desk.scene.writer, desk) == {"tasks": [], "next_before": None, "readers": []}
    assert CALLS == []
    with desk.hub.pool.connection() as connection:
        options = reader.reading(None, desk.hub.clock())
        assert reader.readers(connection, UUID(desk.scene.writer.id), [], options) == []


def test_a_caller_who_does_not_read_the_task_gets_no_reader(desk: Desk) -> None:
    reader.configure({"watching": _watching})
    task = _capture(desk)
    stranger = desk.scene.stranger.browser
    assert stranger.get(f"/v1/tasks/{task}").status_code == 404
    assert stranger.get(f"/v1/workgroups/{desk.wg}/tasks").status_code == 404
    assert stranger.get(f"/v1/tasks/{new_id()}").status_code == 404
    assert CALLS == []


def test_a_frame_never_carries_the_reader(desk: Desk, published: MemoryPublisher) -> None:
    """The task row is one object for every reader and goes out as a frame; the reader object stands beside it in the
    caller's own answers only."""
    reader.configure({"watching": _watching})
    task = _capture(desk)
    published.clear()
    changed = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": "high"})
    assert changed.status_code == 200, changed.text
    sent = frames(published, "task")
    assert sent
    for frame in sent:
        assert "reader" not in frame
        assert "readers" not in frame
        assert "watching" not in frame
    answer = _get(desk.scene.writer, task, extensions={"contract": False})
    assert "watching" not in answer["task"]
    assert "reader" not in answer["task"]
    assert sent[-1]["urgency"] == answer["task"]["urgency"] == "high"
    assert [(desk.scene.writer.id, [task])] == CALLS


@switched_off
def test_switched_off_the_answers_carry_neither_field(desk: Desk) -> None:
    """Off: the two answers are the ones of before the feature, and no field is asked."""
    reader.configure({"watching": _watching})
    task = _capture(desk)
    answer = _get(desk.scene.writer, task)
    served = {"task", "sessions", "transitions", "attention", "model_switch", "retry_at", "main_stop", "usage"}
    assert set(answer) == served
    listed = _list(desk.scene.writer, desk)
    assert set(listed) == {"tasks", "next_before"}
    assert [row["task_id"] for row in listed["tasks"]] == [task]
    assert CALLS == []
