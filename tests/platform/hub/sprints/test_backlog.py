"""U-HUB-sprints (ADR-906 section 4, invariants 2, 7 and 15; work package WM-07): the backlog the hub computes, the
board of a Scrum board with its sprint, every figure in the board's unit, and sprint health."""

from __future__ import annotations

import pytest

from agent_hub.workplan import view
from agent_hub.workplan.view import SPRINT_ROWS
from tests.platform.hub.boards.support import column
from tests.platform.hub.sprints.support import (
    END,
    START,
    act,
    active,
    backlog,
    board_of,
    fields,
    get,
    health,
    ids,
    in_topic,
    new_id,
    ok,
    planned,
    put_sprint,
    scrum,
    second_wg,
    sprint_of,
    task_of,
    topic,
)
from tests.platform.hub.tasks.support import Desk


def test_the_backlog_lists_the_open_sprints_and_then_the_tasks_in_no_sprint(desk: Desk) -> None:
    board, topic_id = scrum(desk, unit="points")
    tasks = in_topic(desk, topic_id, 4)
    running, next_ = active(desk, board), sprint_of(desk, board)
    later = sprint_of(desk, board)
    planned(desk, tasks[0], running, points=3)
    planned(desk, tasks[1], next_, points=5)
    assert fields(desk, tasks[2], {"points": 8}).status_code == 200
    assert fields(desk, tasks[3], {"status": "completed", "points": 13}).status_code == 200
    epic = task_of(desk, "epic")
    assert fields(desk, epic, {"topic_id": topic_id}).status_code == 200
    found = backlog(desk, board)
    assert [section["sprint"]["sprint_id"] for section in found["sprints"]] == [running, next_, later]
    assert [(section["count"], section["estimate"], ids(section["tasks"])) for section in found["sprints"]] == [
        (1, 3, [tasks[0]]),
        (1, 5, [tasks[1]]),
        (0, 0, []),
    ]
    # the backlog proper: open, in no sprint, no epic
    assert (found["backlog"]["count"], found["backlog"]["estimate"], ids(found["backlog"]["tasks"])) == (
        1,
        8,
        [tasks[2]],
    )
    assert found["sprints_planned"] == 2
    assert {reader["task_id"] for reader in found["readers"]} == {tasks[0], tasks[1], tasks[2]}
    # a closed or archived sprint is no section
    ok(act(desk, later, "archive"))
    ok(act(desk, running, "complete"))
    assert [section["sprint"]["sprint_id"] for section in backlog(desk, board)["sprints"]] == [next_]


def test_each_sprint_of_the_backlog_shows_its_own_first_tasks(desk: Desk) -> None:
    """The figures and the first `SPRINT_ROWS` tasks by rank are each sprint's own, though one statement reads them for
    every sprint of the board."""
    board, topic_id = scrum(desk)
    tasks = in_topic(desk, topic_id, 9)
    full, small = sprint_of(desk, board), sprint_of(desk, board)
    for task in tasks[:7]:
        planned(desk, task, full)
    for task in tasks[7:]:
        planned(desk, task, small)
    found = backlog(desk, board)
    assert [(section["count"], ids(section["tasks"])) for section in found["sprints"]] == [
        (7, tasks[:SPRINT_ROWS]),
        (2, tasks[7:]),
    ]


def test_a_part_of_the_backlog_is_paged_by_rank(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    tasks = in_topic(desk, topic_id, 7)
    for task in tasks[:4]:
        planned(desk, task, sprint)
    page = ok(get(desk, f"/boards/{board}/backlog/tasks", sprint=sprint, limit="3"))
    assert (ids(page["tasks"]), page["total"], page["estimate"]) == (tasks[:3], 4, 4)
    rest = ok(get(desk, f"/boards/{board}/backlog/tasks", sprint=sprint, cursor=page["next_cursor"]))
    assert (ids(rest["tasks"]), rest["next_cursor"]) == ([tasks[3]], None)
    proper = ok(get(desk, f"/boards/{board}/backlog/tasks"))
    assert (ids(proper["tasks"]), proper["total"]) == (tasks[4:], 3)
    other_board, _other = scrum(desk)
    path = f"/v1/orgs/{desk.org}/boards/{board}/backlog/tasks"
    for params in ({"sprint": sprint_of(desk, other_board)}, {"sprint": "x" * 300}, {"sprint": sprint.upper()}):
        response = desk.scene.reader.browser.get(path, params=params, extensions={"contract": False})
        assert response.status_code == 400, params


def test_the_backlog_counts_its_first_tasks_and_says_that_there_are_more(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The count and the estimate of the backlog proper are over its first `COUNT_MAX` tasks by rank (a figure over
    every task of a topic grows with the topic, rule E-87), and `more` says that it holds more; a sprint's figures, of
    at most `CAPACITY` tasks, stay whole."""
    monkeypatch.setattr(view, "COUNT_MAX", 3)
    board, topic_id = scrum(desk, unit="points")
    tasks = in_topic(desk, topic_id, 6)
    sprint = sprint_of(desk, board)
    for task in tasks[:4]:
        planned(desk, task, sprint, points=1)
    for task, value in zip(tasks[4:], (2, 5), strict=True):
        assert fields(desk, task, {"points": value}).status_code == 200
    found = backlog(desk, board)
    assert [(section["count"], section["estimate"]) for section in found["sprints"]] == [(4, 4)]
    assert {key: found["backlog"][key] for key in ("count", "estimate", "more")} == {
        "count": 2,
        "estimate": 7,
        "more": False,
    }
    page = ok(get(desk, f"/boards/{board}/backlog/tasks"))
    assert (page["total"], page["estimate"], page["more"]) == (2, 7, False)
    # one task more than the bound: the figures of the first three by rank, and `more`
    for task in tasks[:2]:
        assert fields(desk, task, {"sprint_id": None}).status_code == 200
    found = backlog(desk, board)["backlog"]
    assert (found["count"], found["estimate"], found["more"]) == (3, 4, True)
    page = ok(get(desk, f"/boards/{board}/backlog/tasks", limit="200"))
    assert (len(page["tasks"]), page["total"], page["estimate"], page["more"]) == (4, 3, 4, True)
    # the Kanban backlog likewise
    kanban = board_of(desk, topic_id)[0]
    found = backlog(desk, kanban)["backlog"]
    assert (found["count"], found["more"]) == (3, True)


def test_a_kanban_backlog_is_the_tasks_not_yet_begun(desk: Desk) -> None:
    topic_id = topic(desk)
    tasks = in_topic(desk, topic_id, 3)
    assert fields(desk, tasks[1], {"status": "inProgress"}).status_code == 200
    for index in range(2):
        # the computed default board first, then a stored Kanban board of the topic
        board = f"default-{topic_id}" if index == 0 else board_of(desk, topic_id)[0]
        found = backlog(desk, board)
        assert found["sprints"] == []
        assert (ids(found["backlog"]["tasks"]), found["backlog"]["count"], found["sprints_planned"]) == (
            [tasks[0], tasks[2]],
            2,
            0,
        )


def test_the_board_of_a_scrum_board_shows_its_sprint(desk: Desk) -> None:
    board, topic_id = scrum(desk, unit="points")
    tasks = in_topic(desk, topic_id, 3)
    running = active(desk, board)
    next_ = sprint_of(desk, board)
    planned(desk, tasks[0], running, points=2)
    planned(desk, tasks[1], running, points=3)
    planned(desk, tasks[2], next_, points=5)
    assert fields(desk, tasks[1], {"status": "completed"}).status_code == 200
    found = ok(get(desk, f"/boards/{board}/view", tz="UTC"))
    assert found["sprint"]["sprint_id"] == running
    columns = {column["statuses"][0]: column for column in found["columns"]}
    assert (columns["todo"]["count"], columns["todo"]["estimate"]) == (1, 2)
    assert (columns["completed"]["count"], columns["completed"]["estimate"]) == (1, 3)
    assert (found["summary"]["total"], found["summary"]["estimate"]) == (2, 5)
    # sprint health on the reader's day: 2026-11-21 is the sixth of 14 days (`FIXED_NOW`)
    assert found["summary"]["sprint"] == {
        "sprint_id": running,
        "state": "active",
        "unit": "points",
        "estimate": {"total": 5, "todo": 2, "inProgress": 0, "completed": 3},
        "tasks": {"total": 2, "todo": 1, "inProgress": 0, "completed": 1},
        "days": {"total": 14, "elapsed": 6, "remaining": 8},
    }
    # another sprint of the board on request; its cards, lanes and pages follow
    other = ok(get(desk, f"/boards/{board}/view", sprint=next_))
    assert (other["sprint"]["sprint_id"], other["summary"]["total"]) == (next_, 1)
    todo = other["columns"][0]["column_id"]
    page = ok(get(desk, f"/boards/{board}/columns/{todo}/cards", sprint=next_))
    assert ids(page["tasks"]) == [tasks[2]]
    # without an active sprint a Scrum board shows no card
    ok(act(desk, running, "complete"))
    empty = ok(get(desk, f"/boards/{board}/view"))
    assert (empty["sprint"], empty["summary"]["total"], empty["summary"]["sprint"]) == (None, 0, None)


def test_the_wip_of_a_scrum_board_counts_the_sprint_it_shows(desk: Desk) -> None:
    topic_id = topic(desk)
    board = new_id()
    shown = [column(new_id(), "todo", wip_max=1), column(new_id(), "inProgress"), column(new_id(), "completed")]
    body = {"expected_version": 0, "topic_id": topic_id, "mode": "scrum", "swimlane": "none", "columns": shown}
    ok(desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/boards/{board}", json=body))
    running, later = active(desk, board), sprint_of(desk, board)
    tasks = in_topic(desk, topic_id, 4)
    planned(desk, tasks[0], running)
    planned(desk, tasks[1], later)
    planned(desk, tasks[2], later)
    # tasks[3] is in the backlog: no sprint's WIP counts it
    todo = ok(get(desk, f"/boards/{board}/view"))["columns"][0]
    assert (todo["count"], todo["wip_count"], todo["over_limit"]) == (1, 1, False)
    other = ok(get(desk, f"/boards/{board}/view", sprint=later))["columns"][0]
    assert (other["count"], other["wip_count"], other["over_limit"]) == (2, 2, True)


def test_a_board_of_another_mode_takes_no_sprint(desk: Desk) -> None:
    topic_id = topic(desk)
    kanban, _found = board_of(desk, topic_id)
    path = f"/v1/orgs/{desk.org}/boards/{kanban}/view"
    response = desk.scene.reader.browser.get(path, params={"sprint": new_id()}, extensions={"contract": False})
    assert response.status_code == 400


def test_every_figure_counts_in_the_board_s_unit(desk: Desk) -> None:
    for unit, expected in (("points", 8), ("time", 7200 + 1800), ("tasks", 2)):
        board, topic_id = scrum(desk, unit=unit)
        first, second = in_topic(desk, topic_id, 2)
        sprint = active(desk, board)
        planned(desk, first, sprint, points=3, estimate_seconds=7200)
        planned(desk, second, sprint, points=5, estimate_seconds=3600, remaining_seconds=1800)
        found = backlog(desk, board)
        assert found["sprints"][0]["estimate"] == expected, unit
        assert ok(get(desk, f"/boards/{board}/view"))["summary"]["estimate"] == expected, unit
        assert health(desk, sprint)["estimate"]["total"] == expected, unit


def test_sprint_health_counts_only_what_the_reader_reads(desk: Desk) -> None:
    board, topic_id = scrum(desk, unit="points")
    sprint = sprint_of(desk, board, start_date=START, end_date=END)
    (own,) = in_topic(desk, topic_id, 1)
    (hidden,) = in_topic(desk, topic_id, 1, wg=second_wg(desk), actor=desk.scene.admin)
    planned(desk, own, sprint, points=2)
    planned(desk, hidden, sprint, desk.scene.admin, points=40)
    seen = health(desk, sprint)
    assert (seen["tasks"]["total"], seen["estimate"]["total"]) == (1, 2)
    assert health(desk, sprint, desk.scene.admin)["estimate"]["total"] == 42
    # a planned sprint with days counts its days on the reader's day; without days none
    assert seen["days"] == {"total": 14, "elapsed": 6, "remaining": 8}
    assert health(desk, sprint, tz="Pacific/Kiritimati")["days"] == {"total": 14, "elapsed": 7, "remaining": 7}
    ok(put_sprint(desk, sprint, start_date=None, end_date=None))
    assert health(desk, sprint)["days"] is None
    assert get(desk, f"/sprints/{new_id()}/health").status_code == 404
