"""U-HUB-watchers (ADR-906 section 9; work package WM-16a): what a change of a task tells - `task.assigned` to a new
assignee, `task.status` and `task.changed` to the watchers -, read from the registry of task fields; never to the
acting person, never to a person who cannot read the task, never twice (also not beside the existing kinds
`task.attention` and `task.reply`), not against a person's preference, and nothing while the feature is off. The rows
are read through `GET /v1/notifications`, whose answers the test client checks against the contract."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.notifications import signals, work
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, close_task, lock_task
from agent_hub.sessions.taskstate import Actor as TaskActor
from agent_hub.stream import publish
from agent_hub.tasks import fields
from agent_hub.tasks.task_fields import FIELDS
from agent_hub.watchers import changes
from agent_hub.watchers import signals as watcher_signals
from tests.platform.hub.conftest import SWITCHED_OFF, switched_off
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.watchers.support import (
    KINDS,
    access,
    capture,
    member,
    open_watches,
    other_kinds,
    prompt,
    put,
    read_all,
    tick,
    told,
    watch,
)
from tests.platform.hub.whiteboards.support import Board

pytestmark = pytest.mark.usefixtures("bound")


def _status(by: Actor | None, *names: str) -> tuple[str, Any]:
    return ("task.status", {"by": None if by is None else by.id, "fields": list(names or ("status",))})


def _changed(by: Actor, *names: str) -> tuple[str, Any]:
    return ("task.changed", {"by": by.id, "fields": list(names)})


def _close(board: Board, actor: Actor, task: str) -> None:
    tick(board)
    response = actor.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    signals.wait()


def test_a_change_tells_the_watchers_and_never_the_acting_person(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    watch(admin, task)
    put(board, writer, task, status="inProgress")
    assert told(board, admin) == [_status(writer)]
    assert told(board, writer) == []
    # a new assignee is told that, and not also what the watchers are told; the others hear of the change
    put(board, writer, task, assignee_id=reader.id)
    assert told(board, reader) == [("task.assigned", {"by": writer.id})]
    assert told(board, admin) == [_status(writer), _changed(writer, "assignee_id")]
    # one write, one row: the status names the kind, the row names every changed field in the order of the registry
    put(board, admin, task, urgency="high", status="todo")
    assert told(board, writer) == [_status(admin, "status", "urgency")]
    assert len(told(board, admin)) == 2
    # that write makes the task wait for its assignee, who hears of it by `task.attention` alone
    assert told(board, reader) == [("task.assigned", {"by": writer.id})]
    assert [kind for kind, _ref in other_kinds(board, reader)] == ["task.attention"]
    # a write that changes nothing tells nobody
    read_all(writer)
    put(board, admin, task, urgency="high")
    assert len(told(board, writer)) == 1


def test_a_task_that_changes_often_rings_once_until_it_is_read(board: Board) -> None:
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    task = capture(board, writer)
    watch(admin, task)
    put(board, writer, task, urgency="high")
    put(board, writer, task, urgency="low")
    assert told(board, admin) == [_changed(writer, "urgency")]
    # the kinds collapse each for itself: a status change is told beside an unread other change
    put(board, writer, task, status="inProgress")
    put(board, writer, task, status="todo")
    assert told(board, admin) == [_changed(writer, "urgency"), _status(writer)]
    read_all(admin)
    put(board, writer, task, urgency="urgent")
    assert told(board, admin)[2:] == [_changed(writer, "urgency")]
    # another task of the same watcher rings on its own
    other = capture(board, writer)
    watch(admin, other)
    put(board, writer, other, urgency="high")
    assert told(board, admin, other) == [_changed(writer, "urgency")]


def test_the_person_a_task_waits_for_is_told_by_the_existing_kind_alone(board: Board) -> None:
    """A `todo` task without an agent that is assigned to another person than its owner waits for that person, who
    is told `task.attention` (ADR-351): no `task.assigned` and no watcher row beside it."""
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer, reader)
    assert told(board, reader) == []
    assert other_kinds(board, reader) == [("task.attention", "needs_decision:assigned:1")]
    # reassigned while it still waits: the new person is told by `task.attention`, the watchers by `task.changed`
    watch(scene.admin, task)
    put(board, writer, task, assignee_id=admin.id)
    assert told(board, admin) == []
    assert [kind for kind, _ref in other_kinds(board, admin)] == ["task.attention"]
    assert told(board, reader) == [_changed(writer, "assignee_id")]
    # taken out of waiting and put back: the write that makes the task wait for the person again tells them by
    # `task.attention` alone, although they watch the task
    put(board, writer, task, status="inProgress")
    assert told(board, admin) == [_status(writer)]
    read_all(admin)
    read_all(reader)
    put(board, writer, task, status="todo")
    assert told(board, admin) == [_status(writer)]
    assert [kind for kind, _ref in other_kinds(board, admin)] == ["task.attention", "task.attention"]
    assert told(board, reader)[1:] == [_status(writer), _status(writer)]


def test_a_task_started_for_another_person_tells_them_at_its_creation(
    board: Board, published: publish.MemoryPublisher
) -> None:
    """A task created with its first prompt has an agent and waits for nobody: the person it is assigned to is told
    `task.assigned` by the creation itself, and watches it like the creator."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = new_id()
    events = [
        scene.wg_event(writer, "task.meta", task=task, scope_id=scene.wg, wg=scene.wg),
        scene.wg_event(writer, "prompt", task=task, scope_id=scene.wg, wg=scene.wg),
    ]
    body = {"task_id": task, "wg_id": scene.wg, "events": events, "assignee_id": reader.id}
    created = writer.browser.post("/v1/tasks", json=body)
    assert created.status_code == 200, created.text
    assert told(board, reader) == [("task.assigned", {"by": writer.id})]
    assert other_kinds(board, reader) == []
    assert told(board, writer) == []
    assert sorted(open_watches(board, task)) == sorted([(writer.id, "creator"), (reader.id, "assignee")])
    frames = [item for item in published.items() if item.frame == "notification" and item.data["kind"] in KINDS]
    assert [(str(item.audience.id), item.data["kind"]) for item in frames] == [(reader.id, "task.assigned")]
    # a repetition of the request creates nothing and tells nobody again
    assert writer.browser.post("/v1/tasks", json=body).status_code == 200
    assert len(told(board, reader)) == 1


def test_a_close_tells_the_watchers_whoever_closed_it(board: Board) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    watch(admin, task)
    watch(reader, task)
    _close(board, writer, task)
    assert told(board, admin) == [_status(writer)]
    assert told(board, reader) == [_status(writer)]
    assert told(board, writer) == []
    # completed through the fields, with other fields in the same write: the close tells, once
    for person in (admin, reader):
        read_all(person)
    put(board, writer, task, status="todo")
    for person in (admin, reader):
        read_all(person)
    put(board, admin, task, status="completed", urgency="high")
    assert told(board, reader)[2:] == [_status(admin)]
    assert told(board, writer) == [_status(admin)]
    assert len(told(board, admin)) == 2
    # the hub itself closes a task (a task booked as done by the system): no person acted, nobody is left out
    for person in (admin, reader, writer):
        read_all(person)
    put(board, writer, task, status="todo")
    for person in (admin, reader, writer):
        read_all(person)
    tick(board)
    hub = scene.world.hub
    effects = Effects()
    with hub.pool.connection() as connection, connection.transaction():
        locked = lock_task(connection, task)
        assert isinstance(locked, TaskRow)
        close_task(connection, locked, hub.clock(), HUB, effects)
    effects.flush()
    for person in (admin, reader, writer):
        assert told(board, person)[-1] == _status(None), person
    # an agent's session closes its task (booked as done by its agent): a session is no person either
    for person in (admin, reader, writer):
        read_all(person)
    put(board, writer, task, status="todo")
    for person in (admin, reader, writer):
        read_all(person)
    tick(board)
    effects = Effects()
    with hub.pool.connection() as connection, connection.transaction():
        locked = lock_task(connection, task)
        assert isinstance(locked, TaskRow)
        close_task(connection, locked, hub.clock(), TaskActor("session", UUID(new_id())), effects)
    effects.flush()
    for person in (admin, reader, writer):
        assert told(board, person)[-1] == _status(None), person
    # a repeated signal of the same close tells nobody twice, also after the row was read
    counts = [len(told(board, person)) for person in (admin, reader, writer)]
    for person in (admin, reader, writer):
        read_all(person)
    watcher_signals.on_task_state("task.state", {"task_id": UUID(task), "state": "closed"})
    watcher_signals.on_task_state("task.state", {"task_id": UUID(task), "state": "idle"})
    assert [len(told(board, person)) for person in (admin, reader, writer)] == counts


def test_the_parties_of_an_assigned_task_hear_of_its_close_by_the_existing_kind(board: Board) -> None:
    """On a task assigned to another person than its owner the close reaches the two by `task.reply` (ADR-351): no
    `task.status` beside it; a third watcher is told `task.status`."""
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer, admin)
    watch(reader, task)
    put(board, admin, task, status="completed")
    assert told(board, writer) == []
    assert ("task.reply", "completed") in other_kinds(board, writer)
    assert told(board, admin) == []
    assert told(board, reader) == [_status(admin)]
    # a write that completes a task and assigns it tells of the close, not of an assignment of finished work
    done = capture(board, writer)
    watch(reader, done)
    put(board, writer, done, status="completed", assignee_id=admin.id)
    assert told(board, admin, done) == []
    assert other_kinds(board, admin)[-1] == ("task.reply", "completed")
    assert told(board, reader, done) == [_status(writer)]


def test_a_prompt_that_moves_the_status_tells_the_watchers(board: Board) -> None:
    """The hub moves `todo` to `inProgress` when an agent starts on the first prompt, and reopens a closed task on a
    later one: both are status changes by the person who prompted."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    watch(reader, task)
    prompt(board, writer, task)
    assert told(board, reader) == [_status(writer)]
    assert told(board, writer) == []
    read_all(reader)
    prompt(board, writer, task)
    assert len(told(board, reader)) == 1
    _close(board, writer, task)
    read_all(reader)
    prompt(board, writer, task)
    assert told(board, reader) == [_status(writer)] * 3


def test_only_a_person_who_reads_the_task_is_told(board: Board) -> None:
    """Invariant 2: a watcher or assignee who does not read the task at that moment gets nothing."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    watch(reader, task)
    access(board, reader, revoked=True)
    put(board, writer, task, status="inProgress")
    assert told(board, reader) == []
    access(board, reader, revoked=False)
    put(board, writer, task, urgency="high")
    assert told(board, reader) == [_changed(writer, "urgency")]
    outside = member(board)
    put(board, writer, task, assignee_id=outside.id)
    assert told(board, outside) == []
    assert other_kinds(board, outside) == []


def test_a_person_switches_a_kind_off(board: Board) -> None:
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    task = capture(board, writer)
    watch(admin, task)
    settings = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": {"changed": False}}
    assert admin.browser.put("/v1/me/settings", json=settings).status_code == 200
    put(board, writer, task, urgency="high")
    put(board, writer, task, status="inProgress")
    assert told(board, admin) == [_status(writer)]
    settings["work_notifications"] = {"changed": True, "assigned": False}
    assert admin.browser.put("/v1/me/settings", json=settings).status_code == 200
    put(board, writer, task, urgency="low", assignee_id=admin.id)
    assert told(board, admin) == [_status(writer)]
    put(board, writer, task, assignee_id=None)
    assert told(board, admin)[1:] == [_changed(writer, "assignee_id")]


def test_the_rows_reach_the_recipients_browsers_after_the_commit(
    board: Board, published: publish.MemoryPublisher
) -> None:
    scene = board.scene
    writer, reader, admin = scene.writer, scene.reader, scene.admin
    task = capture(board, writer)
    watch(admin, task)
    published.clear()
    put(board, writer, task, status="inProgress", assignee_id=reader.id)
    frames = [item for item in published.items() if item.frame == "notification"]
    assert sorted((str(item.audience.id), item.data["kind"], item.data["unread"]) for item in frames) == sorted(
        [(admin.id, "task.status", 1), (reader.id, "task.assigned", 1)]
    )
    assert {item.data["target"]["kind"] for item in frames} == {"task"}
    read_all(admin)
    published.clear()
    _close(board, writer, task)
    frames = [item for item in published.items() if item.frame == "notification"]
    assert sorted((str(item.audience.id), item.data["kind"]) for item in frames) == sorted(
        [(reader.id, "task.reply"), (admin.id, "task.status")]
    )
    # an announcement of a time at which nothing was written publishes nothing
    published.clear()
    watcher_signals.on_notified(work.SIGNAL, {"task_id": UUID(task), "at": 1})
    signals.wait()
    assert published.items() == []


def test_the_registry_of_task_fields_decides_what_tells_and_with_which_kind(board: Board) -> None:
    """`changed` reads `TaskField.notifies` and `notify_kind` and knows no field but the assignee: a field a later
    package registers tells its watchers without a change here."""
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    task = capture(board, writer)
    watch(admin, task)
    assert {name: (entry.notifies, entry.notify_kind) for name, entry in FIELDS.items()} == {
        "status": (True, "task.status"),
        "urgency": (True, None),
        "assignee_id": (True, None),
        "topic_id": (True, None),
    }
    quiet = {**FIELDS, "urgency": fields.TaskField(parse=FIELDS["urgency"].parse)}
    fields.configure(quiet)
    put(board, writer, task, urgency="high")
    assert told(board, admin) == []
    loud = {
        **FIELDS,
        "urgency": fields.TaskField(parse=FIELDS["urgency"].parse, notifies=True, notify_kind="task.status"),
    }
    fields.configure(loud)
    put(board, writer, task, urgency="low")
    assert told(board, admin) == [_status(writer, "urgency")]


def test_a_move_in_the_rank_tells_no_watcher(board: Board) -> None:
    """ADR-906 section 3 (WM-05): the rank's `notifies` is false - the order of a list is no change of the task a
    person is told of, by the fields route or by the route of many; a drop on a board tells through its status alone."""
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    task, anchor = capture(board, writer), capture(board, writer)
    watch(admin, task)
    put(board, writer, task, rank={"after_task_id": anchor})
    tick(board)
    response = writer.browser.post("/v1/tasks/rank", json={"task_ids": [task], "before_task_id": anchor})
    assert response.status_code == 200, response.text
    assert told(board, admin) == []
    put(board, writer, task, rank={"after_task_id": anchor}, status="inProgress")
    assert told(board, admin) == [_status(writer)]


def _write(board: Board, task: str, *, closes: bool) -> None:
    """A write of the field `urgency` by the writer between `snapshot` and `changed`, which closes the task when
    `closes` - as a field of a later package would whose value is of the category completed (WM-02's `status_id`)."""
    scene = board.scene
    hub, user = scene.world.hub, UUID(scene.writer.id)
    tick(board)
    effects = Effects()
    with hub.pool.connection() as connection, connection.transaction():
        locked = lock_task(connection, task)
        assert isinstance(locked, TaskRow)
        before = changes.snapshot(connection, hub.config.features, locked.id)
        connection.execute("UPDATE hub.task SET urgency = 'high' WHERE id = %s", (locked.id,))
        if closes:
            close_task(connection, locked, hub.clock(), TaskActor("user", user), effects)
        changes.changed(connection, hub.config.features, locked, before, user=user, now=hub.clock(), effects=effects)


def test_a_write_that_closes_the_task_tells_through_the_close_alone(board: Board) -> None:
    """The close is read from the task's state after the write, not from the value of the status: with a registry in
    which no field is the status, a write that closes the task writes no row beside the close, while the same write
    on an open task - and on a task that was closed already - tells the watchers."""
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    closing, open_task = capture(board, writer), capture(board, writer)
    for task in (closing, open_task):
        watch(admin, task)
    urgency = fields.TaskField(parse=FIELDS["urgency"].parse, notifies=True, notify_kind="task.status")
    fields.configure({"urgency": urgency})
    _write(board, closing, closes=True)
    assert told(board, admin, closing) == []
    _write(board, open_task, closes=False)
    assert told(board, admin, open_task) == [_status(writer, "urgency")]
    # a change of a task that was closed before the write is no close: it tells
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET urgency = 'low' WHERE id = %s", (closing,))
    read_all(admin)
    _write(board, closing, closes=False)
    assert told(board, admin, closing) == [_status(writer, "urgency")]


@switched_off
def test_switched_off_a_change_tells_nobody_and_the_existing_kinds_stay(board: Board) -> None:
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer, reader)
    prompt(board, writer, task)  # the hub moves the status to inProgress
    put(board, writer, task, urgency="high")
    put(board, writer, task, assignee_id=scene.admin.id)
    put(board, writer, task, status="completed")
    for person in (writer, reader, scene.admin):
        assert told(board, person) == []
    assert other_kinds(board, reader) == [("task.attention", "needs_decision:assigned:1")]
    assert ("task.reply", "completed") in other_kinds(board, scene.admin)
    assert board.rows("SELECT count(*) FROM hub.task_watcher") == [(0,)]
    # whoever calls them, the kind's own gate holds
    hub = scene.world.hub
    with hub.pool.connection() as connection:
        assert changes.closed(connection, SWITCHED_OFF, UUID(task)) == []


def _spied(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replaces the two pieces of after-commit work by recorders; the list of what ran."""
    called: list[str] = []

    def record(name: str) -> Any:
        def run(*_args: Any) -> list[Any]:
            called.append(name)
            return []

        return run

    monkeypatch.setattr(changes, "closed", record("closed"))
    monkeypatch.setattr(work, "rows_at", record("rows_at"))
    return called


class _Untouched:
    """A connection that fails the test when it is used."""

    def execute(self, *_args: Any, **_options: Any) -> Any:
        raise AssertionError("a switched-off hub read or wrote for work management")


@switched_off
def test_switched_off_no_function_reads_or_writes(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    """Off, the request paths do no extra read (invariant 11: the environment is unchanged), and the after-commit
    work opens no transaction."""
    scene = board.scene
    task = TaskRow(
        UUID(capture(board, scene.writer)), UUID(scene.org), UUID(scene.wg), UUID(scene.writer.id), "idle", None
    )
    untouched: Any = _Untouched()
    effects, now, user = Effects(), scene.world.hub.clock(), UUID(scene.writer.id)
    changes.created(untouched, SWITCHED_OFF, task, user, now=now, effects=effects)
    changes.requested(untouched, SWITCHED_OFF, task, user, actor=TaskActor("main_agent", user), now=now)
    assert changes.snapshot(untouched, SWITCHED_OFF, task.id) is None
    changes.changed(untouched, SWITCHED_OFF, task, None, user=user, now=now, effects=effects)
    changes.status_moved(untouched, SWITCHED_OFF, task, user=user, now=now, effects=effects)
    assert (effects.signals, effects.frames) == ([], [])
    called = _spied(monkeypatch)
    watcher_signals.on_task_state("task.state", {"task_id": task.id, "state": "closed"})
    watcher_signals.on_notified(work.SIGNAL, {"task_id": task.id, "at": 1})
    signals.wait()
    assert called == []


def test_the_after_commit_work_runs_while_the_feature_is_on(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    task = UUID(capture(board, board.scene.writer))
    called = _spied(monkeypatch)
    watcher_signals.on_task_state("task.state", {"task_id": task, "state": "closed"})
    watcher_signals.on_notified(work.SIGNAL, {"task_id": task, "at": 1})
    signals.wait()
    assert called == ["closed", "rows_at"]


def test_a_row_names_at_most_the_bound_of_changed_fields(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reference of a row is bounded (invariant 8): a write of more fields than the bound names the first ones,
    in the order of the registry."""
    scene = board.scene
    task = capture(board, scene.writer)
    watch(scene.admin, task)
    monkeypatch.setattr(changes, "FIELDS_MAX", 2)
    put(board, scene.writer, task, topic_id=None, urgency="high", status="inProgress", assignee_id=scene.reader.id)
    assert told(board, scene.admin) == [_status(scene.writer, "status", "urgency")]


def test_a_close_of_an_unknown_task_tells_nobody(board: Board) -> None:
    hub = board.scene.world.hub
    with hub.pool.connection() as connection:
        assert changes.closed(connection, hub.config.features, UUID(capture(board, board.scene.writer))) == []
        assert changes.closed(connection, hub.config.features, UUID("01930000-0000-7000-8000-00000000dead")) == []
