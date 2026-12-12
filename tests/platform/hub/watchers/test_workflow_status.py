"""U-HUB-watchers (ADR-906 sections 1 and 9; work packages WM-02 and WM-16a): what a change of a task's own status
in the workflow of its topic tells its watchers. A `status_id` that really changes the status tells `task.status`
(`TaskField.notify_kind` of `agent_hub.workflows.task_fields`), also within one category; a `resolution_id` alone
tells `task.changed`; a refused move and a request that changes nothing tell nobody; the moves the hub makes because a
status goes or a topic gets another workflow (`workflows.moves`) tell no watcher; switched off nothing is written."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.notifications import signals
from agent_hub.workflows import jobs
from agent_hub.workflows import store as workflow_store
from agent_hub.workflows.task_fields import FIELDS
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import KINDS, capture, put, read_all, tick, told, watch
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.workflows.support import Flow, assign, move, refusal, resolution, status, stored, topic

pytestmark = pytest.mark.usefixtures("bound")


def _status(by: Actor, *names: str) -> tuple[str, Any]:
    return ("task.status", {"by": by.id, "fields": list(names)})


def _changed(by: Actor, *names: str) -> tuple[str, Any]:
    return ("task.changed", {"by": by.id, "fields": list(names)})


class _Place:
    """A topic with an own workflow: `review` and `waiting` (both `inProgress`) are reachable from every status,
    `gated` (`inProgress`) only for a task with a person (`assignee_required`), and `parked` (`inProgress`) by no
    transition at all."""

    def __init__(self, board: Board) -> None:
        self.desk = Desk(board.scene)
        self.review, self.waiting, self.gated, self.parked = new_id(), new_id(), new_id(), new_id()
        flow = Flow(
            self.desk,
            statuses=[status(found, "inProgress") for found in (self.review, self.waiting, self.gated, self.parked)],
        )
        flow.transitions = [
            move(new_id(), None, self.review),
            move(new_id(), None, self.waiting),
            move(new_id(), None, self.gated, "assignee_required"),
            move(new_id(), None, flow.done),
            move(new_id(), None, flow.doing),
        ]
        self.flow = flow.saved()
        self.topic = topic(self.desk)
        assert assign(self.desk, self.topic, self.flow.id).status_code == 200

    def task(self, board: Board, owner: Actor, *watchers: Actor) -> str:
        """A task of the topic, captured by `owner` (who watches it as its creator), watched by `watchers`; every
        notification of the set-up is read."""
        task = capture(board, owner)
        put(board, owner, task, topic_id=self.topic)
        for person in watchers:
            watch(person, task)
        for person in (owner, *watchers):
            read_all(person)
        return task


def _try(board: Board, actor: Actor, task: str, **changes: Any) -> Any:
    tick(board)
    response = actor.browser.put(f"/v1/tasks/{task}/fields", json=changes)
    signals.wait()
    return response


def test_the_own_status_names_the_kind_of_a_status_change() -> None:
    assert {name: (entry.notifies, entry.notify_kind) for name, entry in FIELDS.items()} == {
        "status_id": (True, "task.status"),
        "resolution_id": (True, None),
    }


def test_a_status_id_change_tells_every_watcher_but_the_acting_person(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    place = _Place(board)
    task = place.task(board, writer, admin, reader)
    # into another category: the category and the own status changed, one row per watcher
    put(board, admin, task, status_id=place.review)
    assert stored(place.desk, task)[:2] == ("inProgress", place.review)
    assert told(board, writer) == [_status(admin, "status", "status_id")]
    assert told(board, reader) == [_status(admin, "status", "status_id")]
    assert told(board, admin) == []
    # within the category: only the own status changed, and it is a status change all the same
    for person in (writer, reader):
        read_all(person)
    put(board, admin, task, status_id=place.waiting)
    assert stored(place.desk, task)[:2] == ("inProgress", place.waiting)
    for person in (writer, reader):
        assert told(board, person)[1:] == [_status(admin, "status_id")]
    assert told(board, admin) == []
    # the same status again changes nothing and tells nobody
    for person in (writer, reader):
        read_all(person)
    put(board, admin, task, status_id=place.waiting)
    put(board, admin, task, status="inProgress")
    for person in (writer, reader):
        assert len(told(board, person)) == 2


def test_one_request_tells_once_with_every_changed_field(board: Board) -> None:
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    place = _Place(board)
    task = place.task(board, writer, admin)
    put(board, writer, task, status_id=place.review)
    read_all(admin)
    put(board, writer, task, urgency="high", status_id=place.waiting)
    assert told(board, admin)[1:] == [_status(writer, "urgency", "status_id")]


def test_a_watcher_who_switched_status_changes_off_is_not_told(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    place = _Place(board)
    task = place.task(board, writer, admin, reader)
    settings = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": {"status": False}}
    assert admin.browser.put("/v1/me/settings", json=settings).status_code == 200
    put(board, writer, task, status_id=place.review)
    put(board, writer, task, status_id=place.waiting)
    assert told(board, admin) == []
    assert told(board, reader) == [_status(writer, "status", "status_id")]
    # the preference of the other kind does not hold a status change back
    settings["work_notifications"] = {"status": True, "changed": False}
    assert admin.browser.put("/v1/me/settings", json=settings).status_code == 200
    put(board, writer, task, status_id=place.review)
    assert told(board, admin) == [_status(writer, "status_id")]


def test_a_resolution_alone_is_another_change(board: Board) -> None:
    """A task enters a completed status (the close tells its watchers, `agent_hub.watchers.changes.closed`); a later
    change of its resolution alone tells `task.changed`."""
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    place = _Place(board)
    fixed, wontfix = resolution(place.desk, 0), resolution(place.desk, 1)
    task = place.task(board, writer, admin)
    put(board, writer, task, status_id=place.flow.done, resolution_id=fixed)
    assert stored(place.desk, task) == ("completed", None, fixed)
    assert told(board, admin) == [("task.status", {"by": writer.id, "fields": ["status"]})]
    put(board, writer, task, resolution_id=wontfix)
    assert stored(place.desk, task) == ("completed", None, wontfix)
    assert told(board, admin) == [
        ("task.status", {"by": writer.id, "fields": ["status"]}),
        _changed(writer, "resolution_id"),
    ]


def test_a_refused_move_tells_nobody(board: Board) -> None:
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    place = _Place(board)
    task = place.task(board, writer, admin)
    no_transition = _try(board, writer, task, status_id=place.parked)
    assert refusal(no_transition) == (409, "conflict", {"reason": "transition"})
    failed = _try(board, writer, task, status_id=place.gated)
    assert refusal(failed) == (409, "conflict", {"reason": "condition", "conditions": ["assignee_required"]})
    unknown = _try(board, writer, task, status_id=new_id())
    assert refusal(unknown)[:2] == (400, "request_invalid")
    assert stored(place.desk, task) == ("todo", None, None)
    assert told(board, admin) == []
    # the same move with its condition met in the same request is taken and told once
    put(board, writer, task, status_id=place.gated, assignee_id=writer.id)
    assert told(board, admin) == [_status(writer, "status", "assignee_id", "status_id")]


def test_the_moves_of_a_status_that_goes_tell_no_watcher(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    """A move the hub makes because a status goes (and likewise because a topic gets another workflow) is an
    administrative repoint of up to `MOVE_MAX` tasks per step, audited per task: neither the request's share nor the
    job's tells a watcher (ADR-906 section 1)."""
    monkeypatch.setattr(workflow_store, "MOVE_MAX", 1)
    monkeypatch.setattr(jobs, "PASS_STEPS", 1)
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    place = _Place(board)
    tasks = [place.task(board, writer, reader) for _ in range(3)]
    for task in tasks:
        put(board, writer, task, status_id=place.review)
    count = "SELECT count(*) FROM hub.notification WHERE kind = ANY(%s)"
    before = (board.rows(count, list(KINDS)), told(board, writer), told(board, reader))
    flow = place.flow
    flow.statuses[3] = status(place.review, "inProgress", archived=True, move_to=place.waiting)
    assert flow.put().status_code == 200
    # taking the archive back while tasks still wait is refused and tells nobody either
    flow.statuses[3] = status(place.review, "inProgress")
    assert refusal(flow.put())[:2] == (409, "conflict")
    context = SimpleNamespace(pool=scene.world.hub.pool, clock=scene.world.hub.clock)
    assert [jobs.moves(context) for _ in range(3)] == [1, 1, 0]
    signals.wait()
    assert [stored(place.desk, task)[1] for task in tasks] == [place.waiting] * 3
    assert (board.rows(count, list(KINDS)), told(board, writer), told(board, reader)) == before
    # the reader was told of the writer's status changes, one per task, and of nothing since
    assert told(board, reader) == [_status(writer, "status", "status_id")] * 3


@switched_off
def test_switched_off_a_status_id_is_not_taken_and_nothing_is_written(board: Board) -> None:
    scene = board.scene
    writer = scene.writer
    task = capture(board, writer)
    refused = _try(board, writer, task, status_id=new_id())
    assert refusal(refused) == (400, "request_invalid", {"pointers": ["/status_id"]})
    refused = _try(board, writer, task, resolution_id=None)
    assert refusal(refused) == (400, "request_invalid", {"pointers": ["/resolution_id"]})
    assert board.rows("SELECT count(*) FROM hub.task_watcher") == [(0,)]
    assert board.rows("SELECT count(*) FROM hub.notification WHERE kind = ANY(%s)", list(KINDS)) == [(0,)]
