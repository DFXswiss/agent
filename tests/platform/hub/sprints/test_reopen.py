"""U-HUB-sprints (ADR-906 section 4, invariants 1, 5 and 6; work package WM-07): a closed sprint holds only completed
tasks - a task reopened in one leaves it for the backlog, a sub-task too, whichever writer reopens it: the fields route
by status or workflow status, a prompt, the previous hub code or any other write (the trigger `task_reopen_sprint`). A
reopen takes no lock of the sprints and so fills none. A move of the workflow job keeps the category and so the
sprint."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.workplan import store
from tests.platform.hub.sprints.support import (
    act,
    active,
    audited,
    backlog,
    fields,
    ids,
    in_topic,
    new_id,
    ok,
    plan,
    planned,
    refusal,
    scrum,
    sprint_id,
    sprint_of,
    sprints,
    task_of,
)
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move, stored


def _closed(desk: Desk, count: int = 1) -> tuple[str, str, str, list[str]]:
    """`(board, topic, sprint, tasks)`: completed tasks that stay in their completed sprint."""
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    tasks = in_topic(desk, topic_id, count)
    for task in tasks:
        planned(desk, task, sprint)
        assert fields(desk, task, {"status": "completed"}).status_code == 200
    ok(act(desk, sprint, "complete"))
    assert sprints(desk, tasks) == [sprint] * count
    return board, topic_id, sprint, tasks


def _last(desk: Desk, task: str) -> dict[str, Any]:
    """The detail of the task's newest audit row `task.fields`."""
    return dict([row[3] for row in audited(desk, "task.fields") if row[2] == task][-1])


def _any(target: str) -> dict[str, Any]:
    """A transition from every status to `target`."""
    return move(new_id(), None, target)


def _in_backlog(desk: Desk, board: str, task: str) -> bool:
    return task in ids(backlog(desk, board)["backlog"]["tasks"])


def test_a_status_that_reopens_the_task_takes_it_to_the_backlog(desk: Desk) -> None:
    board, _topic, sprint, (task, kept) = _closed(desk, 2)
    assert not _in_backlog(desk, board, task)
    assert fields(desk, task, {"status": "todo"}).status_code == 200
    assert sprint_id(desk, task) is None
    assert _in_backlog(desk, board, task)
    assert _last(desk, task) == {"status": "todo", "sprint_id": None}
    # the earlier sprint is the task's history; the other task stays completed in the closed sprint
    kept_rows = desk.rows(
        "SELECT old_values ->> 'sprint_id' FROM hub.row_history WHERE table_name = 'task' AND row_key ->> 'id' = %s"
        " AND old_values ? 'sprint_id' ORDER BY changed_at DESC, id LIMIT 1",
        task,
    )
    assert kept_rows == [(sprint,)]
    assert sprint_id(desk, kept) == sprint
    # completed again, it stays where it is now: in no sprint and in no backlog
    assert fields(desk, task, {"status": "completed"}).status_code == 200
    assert (sprint_id(desk, task), _in_backlog(desk, board, task)) == (None, False)


def test_a_workflow_status_that_reopens_the_task_takes_it_to_the_backlog(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    flow = Flow(desk)
    flow.transitions = [_any(flow.todo), _any(flow.doing), _any(flow.done)]
    flow.saved()
    assert assign(desk, topic_id, flow.id).status_code == 200
    sprint = active(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    assert fields(desk, task, {"status_id": flow.done}).status_code == 200
    ok(act(desk, sprint, "complete"))
    assert sprint_id(desk, task) == sprint
    assert fields(desk, task, {"status_id": flow.doing}).status_code == 200
    assert stored(desk, task)[0] == "inProgress"
    assert sprint_id(desk, task) is None
    assert _in_backlog(desk, board, task)
    assert _last(desk, task)["sprint_id"] is None


def test_a_prompt_that_reopens_the_task_takes_it_to_the_backlog(desk: Desk) -> None:
    board, _topic, _sprint, (task,) = _closed(desk)
    response = desk.prompt(desk.scene.writer, task)
    assert response.status_code == 200, response.text
    assert sprint_id(desk, task) is None
    assert _in_backlog(desk, board, task)
    assert _last(desk, task) == {"status": "inProgress", "sprint_id": None}


def test_every_other_writer_reopens_it_out_of_the_sprint(desk: Desk) -> None:
    """The previous hub code and any other write, by the status or by the state (`task_status` makes a task that
    leaves `closed` `inProgress`)."""
    board, _topic, sprint, (by_status, by_state, untouched) = _closed(desk, 3)
    reopen = "UPDATE hub.task SET state = 'idle', closed_at = NULL, completed_by = NULL"
    # a status alone does not reopen a closed task (`task_status` keeps it completed), so it stays
    desk.execute("UPDATE hub.task SET status = 'todo' WHERE id = %s", by_status)
    assert sprint_id(desk, by_status) == sprint
    desk.execute(f"{reopen}, status = 'todo' WHERE id = %s", by_status)
    desk.execute(f"{reopen} WHERE id = %s", by_state)
    desk.execute("UPDATE hub.task SET points = 3 WHERE id = %s", untouched)
    assert sprints(desk, [by_status, by_state, untouched]) == [None, None, sprint]
    assert stored(desk, by_status)[0] == "todo"
    assert stored(desk, by_state)[0] == "inProgress"
    assert _in_backlog(desk, board, by_status)
    assert _in_backlog(desk, board, by_state)


def test_a_task_of_an_active_or_planned_sprint_stays_in_it_when_reopened(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    running, coming = active(desk, board), sprint_of(desk, board)
    first, second = in_topic(desk, topic_id, 2)
    planned(desk, first, running)
    planned(desk, second, coming)
    for task in (first, second):
        assert fields(desk, task, {"status": "completed"}).status_code == 200
        assert fields(desk, task, {"status": "todo"}).status_code == 200
    assert sprints(desk, [first, second]) == [running, coming]


def test_a_task_completed_after_its_sprint_or_in_an_archived_one_is_reopened_in_the_backlog(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint, archived = active(desk, board), sprint_of(desk, board)
    late, kept = in_topic(desk, topic_id, 2)
    planned(desk, late, sprint)
    planned(desk, kept, archived)
    ok(act(desk, sprint, "complete"))
    assert fields(desk, kept, {"status": "completed"}).status_code == 200
    ok(act(desk, archived, "archive"))
    # the completion and the archive took both to the backlog; completed there and reopened, they stay there
    for task in (late, kept):
        assert fields(desk, task, {"status": "completed"}).status_code == 200
        assert fields(desk, task, {"status": "todo"}).status_code == 200
        assert sprint_id(desk, task) is None
        assert _in_backlog(desk, board, task)


def test_a_sub_task_reopened_goes_to_the_backlog_and_rejoins_its_parent_by_a_planning_write(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    story = task_of(desk, "story")
    assert fields(desk, story, {"topic_id": topic_id}).status_code == 200
    first, second = task_of(desk, "subtask", story), task_of(desk, "subtask", story)
    planned(desk, story, sprint)
    for task in (first, second, story):
        assert fields(desk, task, {"status": "completed"}).status_code == 200
    ok(act(desk, sprint, "complete"))
    assert sprints(desk, [story, first, second]) == [sprint] * 3
    # under a parent in the closed sprint: to the backlog; the parent stays
    assert fields(desk, first, {"status": "todo"}).status_code == 200
    assert sprints(desk, [story, first]) == [sprint, None]
    assert _last(desk, first) == {"status": "todo", "sprint_id": None}
    assert _in_backlog(desk, board, first)
    # the parent reopened leaves the sprint; its completed sub-task stays there, and taking the parent into a planned
    # sprint leaves it there too
    assert fields(desk, story, {"status": "todo"}).status_code == 200
    coming = sprint_of(desk, board)
    rows = len([row for row in audited(desk, "task.fields") if row[2] == second])
    planned(desk, story, coming)
    assert sprints(desk, [story, first, second]) == [coming, coming, sprint]
    # the sub-task that stayed has no audit row of a move it did not make
    assert len([row for row in audited(desk, "task.fields") if row[2] == second]) == rows
    # a prompt reopens it: it goes to the backlog, not into its parent's sprint, and its audit row says so
    response = desk.prompt(desk.scene.writer, second)
    assert response.status_code == 200, response.text
    assert sprint_id(desk, second) is None
    assert _last(desk, second) == {"status": "inProgress", "sprint_id": None}
    # a planning write of its sprint takes it into its parent's sprint, under the lock and with the capacity checked
    assert planned(desk, second, coming)["sprint_id"] == coming


def test_a_reopened_sub_task_never_fills_its_parent_s_sprint(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reopen takes no lock of the sprints: the sub-task stays in the backlog even when its parent's sprint is full,
    and joining it is a planning write the capacity refuses."""
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    story = task_of(desk, "story")
    assert fields(desk, story, {"topic_id": topic_id}).status_code == 200
    child = task_of(desk, "subtask", story)
    planned(desk, story, sprint)
    for task in (child, story):
        assert fields(desk, task, {"status": "completed"}).status_code == 200
    ok(act(desk, sprint, "complete"))
    assert fields(desk, story, {"status": "todo"}).status_code == 200
    full = sprint_of(desk, board)
    planned(desk, story, full)
    monkeypatch.setattr(store, "CAPACITY", 1)
    assert fields(desk, child, {"status": "todo"}).status_code == 200
    assert sprints(desk, [story, child]) == [full, None]
    assert refusal(plan(desk, child, full)) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "sprint", "limit": 1, "used": 2}},
    )
    assert sprint_id(desk, child) is None


def test_a_move_of_the_workflow_job_keeps_a_completed_task_in_its_closed_sprint(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    first = Flow(desk)
    first.transitions = [_any(first.todo), _any(first.doing), _any(first.done)]
    first.saved()
    second = Flow(desk).saved()
    assert assign(desk, topic_id, first.id).status_code == 200
    sprint = active(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    assert fields(desk, task, {"status_id": first.done}).status_code == 200
    ok(act(desk, sprint, "complete"))
    # the topic takes another workflow; the move keeps the category (ADR-906 section 1), so the task stays
    assert assign(desk, topic_id, second.id, {first.done: second.done}).status_code == 200
    category, status_id, _resolution = stored(desk, task)
    assert (category, status_id != first.done) == ("completed", True)
    assert sprint_id(desk, task) == sprint
