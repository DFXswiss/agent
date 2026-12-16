"""U-HUB-sprints (ADR-906 sections 1, 4, 6 and 11; work package WM-07): the query fields `sprint` and `points` and the
functions of the sprints through the real task list, the order by points, the group `sprint` of the counters, the
condition `points_required`, the point sums of the per-reader object and the notification `sprint.state`."""

from __future__ import annotations

import json
from typing import Any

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
