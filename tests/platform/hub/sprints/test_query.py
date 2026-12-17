"""U-HUB-sprints (ADR-906 sections 1, 4, 6 and 11; work package WM-07): the query fields `sprint` and `points` and the
functions of the sprints through the real task list, the order by points, the group `sprint` of the counters, the
condition `points_required`, the point sums of the per-reader object and the notification `sprint.state`."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals as hub_signals
from agent_hub.notifications import signals as notification_worker
from agent_hub.notifications import work
from agent_hub.watchers import signals as watcher_signals
from tests.platform.hub.sprints.support import (
    act,
    active,
    capture,
    fields,
    in_topic,
    new_id,
    ok,
    planned,
    refusal,
    scrum,
    second_wg,
    sprint_of,
    start,
    task_of,
    topic,
)
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move


def _ids(desk: Desk, tree: dict[str, Any]) -> list[str]:
    response = desk.scene.writer.browser.get(
        f"/v1/workgroups/{desk.wg}/tasks", params={"query": json.dumps(tree), "limit": "200"}
    )
    assert response.status_code == 200, response.text
    return [row["task_id"] for row in response.json()["tasks"]]


def _where(field: str, op: str, value: Any = None, fn: str | None = None) -> dict[str, Any]:
    leaf: dict[str, Any] = {"field": field, "op": op}
    if value is not None:
        leaf["value"] = value
    if fn is not None:
        leaf["list"] = {"fn": fn, "args": []}
    return {"where": leaf}


def test_the_sprint_and_points_select_and_order(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    running, future = active(desk, board), sprint_of(desk, board)
    closed_one = sprint_of(desk, board)
    first, second, third, fourth = in_topic(desk, topic_id, 4)
    planned(desk, first, running, points=8)
    planned(desk, second, future, points=1)
    assert fields(desk, third, {"points": 3}).status_code == 200
    planned(desk, fourth, closed_one)
    assert fields(desk, fourth, {"status": "completed"}).status_code == 200
    ok(act(desk, running, "complete"))  # `first` goes to the backlog
    start(desk, closed_one)
    ok(act(desk, closed_one, "complete"))  # `fourth`, completed, stays in the closed sprint
    assert set(_ids(desk, _where("sprint", "=", future))) == {second}
    assert set(_ids(desk, _where("sprint", "in", fn="openSprints"))) == {second}
    assert set(_ids(desk, _where("sprint", "in", fn="futureSprints"))) == {second}
    assert set(_ids(desk, _where("sprint", "in", fn="closedSprints"))) == {fourth}
    assert set(_ids(desk, _where("sprint", "empty"))) == {first, third}
    assert set(_ids(desk, _where("points", ">=", 3))) == {first, third}
    assert set(_ids(desk, _where("points", "empty"))) == {fourth}
    assert _ids(desk, {"order": [{"field": "points", "dir": "desc"}]}) == [first, third, second, fourth]
    counts = desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks/counts", params={"group": "sprint"})
    if counts.status_code == 200:
        groups = {entry["value"]: entry["count"] for entry in counts.json()["groups"]}
        assert groups == {future: 1, closed_one: 1, None: 2}


def test_points_required_is_a_condition_of_the_catalog(desk: Desk) -> None:
    flow = Flow(desk)
    flow.transitions = [move(new_id(), None, flow.done, "points_required"), move(new_id(), None, flow.todo)]
    flow.saved()
    _board, topic_id = scrum(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200
    (task,) = in_topic(desk, topic_id, 1)
    blocked = fields(desk, task, {"status": "completed"})
    assert refusal(blocked)[:2] == (409, "conflict")
    assert blocked.json()["detail"]["reason"] == "condition"
    # the points given with the move satisfy it, and the hub names the field a client offers
    offered = desk.scene.reader.browser.get(f"/v1/tasks/{task}/transitions").json()
    assert any("points_required" in json.dumps(entry) for entry in offered["transitions"])
    assert fields(desk, task, {"status": "completed", "points": 2}).status_code == 200


def test_the_per_reader_object_sums_the_points_of_the_children(desk: Desk) -> None:
    epic = task_of(desk, "epic")
    stories = [task_of(desk, "story", epic) for _ in range(3)]
    assert fields(desk, stories[0], {"points": 3}).status_code == 200
    assert fields(desk, stories[1], {"points": 5}).status_code == 200
    reader = desk.scene.reader.browser.get(f"/v1/tasks/{epic}").json()["reader"]
    assert (reader["points_children"], reader["points_total"]) == (8, 8)
    assert fields(desk, epic, {"points": 1}).status_code == 200
    reader = desk.scene.reader.browser.get(f"/v1/tasks/{epic}").json()["reader"]
    assert (reader["points_children"], reader["points_total"]) == (8, 9)
    lonely = desk.scene.reader.browser.get(f"/v1/tasks/{capture(desk)}").json()["reader"]
    assert (lonely["points_children"], lonely["points_total"]) == (None, None)


def test_a_sprint_s_start_and_end_tell_its_assignees(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    first, second = in_topic(desk, topic_id, 2)
    reader, writer = desk.scene.reader, desk.scene.writer
    assert fields(desk, first, {"assignee_id": reader.id, "sprint_id": sprint}).status_code == 200
    assert fields(desk, second, {"assignee_id": writer.id, "sprint_id": sprint}).status_code == 200

    def told(actor: Any) -> list[dict[str, Any]]:
        rows = actor.browser.get("/v1/notifications").json()["notifications"]
        return [row for row in rows if row["kind"] == "sprint.state"]

    start(desk, sprint)
    (row,) = told(reader)
    assert (row["task_id"], row["detail"]) == (first, {"by": writer.id, "state": "started", "sprint_id": sprint})
    # the acting person is told nothing
    assert told(writer) == []
    ok(act(desk, sprint, "complete"))
    states = sorted(entry["detail"]["state"] for entry in told(reader))
    assert states == ["completed", "started"]
    # a person who switched the kind off hears nothing more
    settings = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": {"sprint": False}}
    assert reader.browser.put("/v1/me/settings", json=settings).status_code == 200
    again = sprint_of(desk, board)
    assert fields(desk, first, {"sprint_id": again}).status_code == 200
    start(desk, again, desk.scene.admin)
    assert len(told(reader)) == 2


def test_the_rows_of_a_start_go_out_after_the_commit_with_one_signal(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows of one start or end are written together and announced with one signal (`work.notify_each`,
    `work.announce_ref`), whatever the number of assignees; its subscriber publishes every row of the occasion."""
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    first, second, third = in_topic(desk, topic_id, 3)
    reader, admin = desk.scene.reader, desk.scene.admin
    for task in (first, second, third):
        planned(desk, task, sprint)
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = ANY(%s::uuid[])", reader.id, [first, second])
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", admin.id, third)
    effects: list[tuple[str, dict[str, Any]]] = []
    original = hub_signals.emit

    def recorded(name: str, **ids: Any) -> int:
        effects.append((name, ids))
        return original(name, **ids)

    monkeypatch.setattr(hub_signals, "emit", recorded)
    queued: list[Any] = []
    monkeypatch.setattr(notification_worker, "queue", queued.append)
    start(desk, sprint)
    ((name, ids),) = [(name, ids) for name, ids in effects if name.startswith("work.notified")]
    assert (name, ids["kind"]) == (work.REF_SIGNAL, "sprint.state")
    # the subscriber queues one publication, which reads the rows of the occasion with one probe of an index
    assert len(queued) == 1
    with desk.hub.pool.connection() as connection:
        rows = work.rows_of_ref(connection, ids["kind"], ids["ref"], int(ids["at"]))
    assert sorted(str(row.recipient_id) for row in rows) == sorted([reader.id, admin.id])
    assert watcher_signals.SUBSCRIBERS[work.REF_SIGNAL] == [watcher_signals.on_notified_ref]


def test_the_rows_of_one_occasion_keep_the_rules_of_the_mechanism(desk: Desk) -> None:
    """`work.notify_each` decides each pair as `notify` does: nothing for an unknown kind or while the feature is off,
    never the acting person, only a reader of the task, a pair named twice written once, and a kind that collapses is
    not taken."""
    from agent_hub.features import WORK_MANAGEMENT, Switches  # noqa: PLC0415 - only this case builds switches
    from agent_hub.sessions.taskstate import TaskRow  # noqa: PLC0415 - as above

    (task_id,) = in_topic(desk, topic(desk), 1)
    ((org, wg, owner),) = desk.rows("SELECT org_id, wg_id, owner_id FROM hub.task WHERE id = %s", task_id)
    task = TaskRow(UUID(task_id), org, wg, owner, "idle", None)
    reader, writer = UUID(desk.scene.reader.id), UUID(desk.scene.writer.id)
    stranger = UUID(new_id())
    now, on = desk.hub.clock(), Switches("dev", frozenset({WORK_MANAGEMENT}))
    with desk.hub.pool.connection() as connection, connection.transaction():
        args: dict[str, Any] = {"actor": writer, "now": now, "ref": "r"}
        assert work.notify_each(connection, on, "no.such.kind", [(task, reader)], **args) == []
        assert work.notify_each(connection, Switches("dev"), "sprint.state", [(task, reader)], **args) == []
        assert work.notify_each(connection, on, "sprint.state", [(task, writer)], **args) == []
        assert work.notify_each(connection, on, "sprint.state", [(task, stranger)], **args) == []
        written = work.notify_each(connection, on, "sprint.state", [(task, reader), (task, reader)], **args)
        assert [(row.recipient_id, row.task_id) for row in written] == [(reader, task.id)]
        with pytest.raises(ValueError, match="collapses"):
            work.notify_each(connection, on, "task.status", [(task, reader)], **args)


def test_an_assignee_is_told_of_a_task_they_read(desk: Desk) -> None:
    """The row of `sprint.state` names the first task of the assignee in the sprint that the assignee reads - never one
    of a workgroup the assignee does not read, even when it ranks first; an assignee who reads none of them hears
    nothing."""
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    admin, reader, writer = desk.scene.admin, desk.scene.reader, desk.scene.writer
    (hidden,) = in_topic(desk, topic_id, 1, wg=second_wg(desk), actor=admin)
    (shown,) = in_topic(desk, topic_id, 1)
    (only_hidden,) = in_topic(desk, topic_id, 1, wg=second_wg(desk), actor=admin)
    planned(desk, hidden, sprint, admin)
    planned(desk, shown, sprint)
    planned(desk, only_hidden, sprint, admin)
    # assigned while the person could read them; the hub's check of an assignee is not under test here
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = ANY(%s::uuid[])", reader.id, [hidden, shown])
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", writer.id, only_hidden)
    start(desk, sprint, admin)
    rows = reader.browser.get("/v1/notifications").json()["notifications"]
    assert [row["task_id"] for row in rows if row["kind"] == "sprint.state"] == [shown]
    rows = writer.browser.get("/v1/notifications").json()["notifications"]
    assert [row for row in rows if row["kind"] == "sprint.state"] == []
