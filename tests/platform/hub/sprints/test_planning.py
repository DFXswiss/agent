"""U-HUB-sprints (ADR-906 section 4, invariants 1, 5 and 6; work package WM-07): a task's sprint and story points
through `PUT /v1/tasks/{task}/fields` - planning, the unit of a parent and its sub-tasks, an epic in no sprint, a
topic move, the capacity of a sprint and the trigger `task_tree_sprint`, which holds for every writer."""

from __future__ import annotations

import pytest

from agent_hub.errors import HubError
from agent_hub.workitems import store as workitems
from agent_hub.workplan import store
from tests.platform.hub.sprints.support import (
    act,
    active,
    audited,
    capture,
    fields,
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
    topic,
)
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import followed


def _story(desk: Desk, topic_id: str, subtasks: int = 2) -> tuple[str, list[str]]:
    """A story of the topic with its sub-tasks."""
    story = task_of(desk, "story")
    assert fields(desk, story, {"topic_id": topic_id}).status_code == 200
    return story, [task_of(desk, "subtask", story) for _ in range(subtasks)]


def test_a_task_is_planned_into_a_sprint_with_its_points(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    row = planned(desk, task, sprint, points=5)
    assert (row["sprint_id"], row["points"]) == (sprint, 5)
    ((detail,),) = [[row[3] for row in audited(desk, "task.fields") if row[2] == task and "sprint_id" in row[3]]]
    assert detail == {"sprint_id": sprint, "points": 5}
    # back to the backlog; points cleared
    row = planned(desk, task, None, points=None)
    assert (row["sprint_id"], row["points"]) == (None, None)
    # a repetition changes nothing and writes no audit row
    before = len(audited(desk, "task.fields"))
    planned(desk, task, None)
    assert len(audited(desk, "task.fields")) == before


@pytest.mark.parametrize("points", [-1, 1000, 2.5, "3", True, 10**30])
def test_points_out_of_form_are_refused(desk: Desk, points: object) -> None:
    task = capture(desk)
    response = fields(desk, task, {"points": points}, extensions={"contract": False})
    assert refusal(response) == (400, "request_invalid", {"pointers": ["/points"]})


def test_a_sprint_the_task_cannot_enter_is_refused(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    other_board, _other_topic = scrum(desk)
    (task,) = in_topic(desk, topic_id, 1)
    closed = active(desk, board)
    ok(act(desk, closed, "complete"))
    archived = sprint_of(desk, board)
    ok(act(desk, archived, "archive"))
    for sprint in (new_id(), sprint_of(desk, other_board), closed, archived, "x"):
        response = fields(desk, task, {"sprint_id": sprint}, extensions={"contract": sprint != "x"})
        assert refusal(response) == (400, "request_invalid", {"pointers": ["/sprint_id"]}), sprint
    # a task without a topic is in no board's sprint
    assert refusal(plan(desk, capture(desk), sprint_of(desk, board))) == (
        400,
        "request_invalid",
        {"pointers": ["/sprint_id"]},
    )


def test_an_epic_is_in_no_sprint(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    epic = task_of(desk, "epic")
    assert fields(desk, epic, {"topic_id": topic_id}).status_code == 200
    assert refusal(plan(desk, epic, sprint)) == (400, "request_invalid", {"pointers": ["/sprint_id"]})
    # a task that becomes an epic leaves its sprint, and the audit row names it
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    assert fields(desk, task, {"issue_type": "epic"}).status_code == 200
    assert sprint_id(desk, task) is None
    assert [row[3] for row in audited(desk, "task.fields") if row[2] == task][-1] == {
        "issue_type": "epic",
        "sprint_id": None,
    }


def test_sub_tasks_follow_their_parent(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    first, second = sprint_of(desk, board), active(desk, board)
    story, subtasks = _story(desk, topic_id)
    planned(desk, story, first)
    assert sprints(desk, subtasks) == [first, first]
    # each sub-task that followed has its own audit row with the cause and the request's actor
    rows = [(row[1], row[3]) for row in audited(desk, "task.fields") if row[2] in subtasks and "sprint_id" in row[3]]
    assert rows == [(desk.scene.writer.id, {"sprint_id": first, "cause": "parent_sprint"})] * 2
    planned(desk, story, second)
    assert sprints(desk, subtasks) == [second, second]
    # a sub-task is never planned on its own: only its followed sprint or its own value are taken
    assert refusal(plan(desk, subtasks[0], first)) == (400, "request_invalid", {"pointers": ["/sprint_id"]})
    assert refusal(plan(desk, subtasks[0], None)) == (400, "request_invalid", {"pointers": ["/sprint_id"]})
    assert planned(desk, subtasks[0], second)["sprint_id"] == second
    planned(desk, story, None)
    assert sprints(desk, subtasks) == [None, None]


def test_a_sub_task_takes_its_new_parent_s_sprint(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    story, _subtasks = _story(desk, topic_id, 0)
    other, _none = _story(desk, topic_id, 0)
    planned(desk, story, sprint)
    child = task_of(desk, "subtask", other)
    assert sprint_id(desk, child) is None
    assert fields(desk, child, {"parent_id": story}).status_code == 200
    assert sprint_id(desk, child) == sprint
    assert [row[3] for row in audited(desk, "task.fields") if row[2] == child][-1] == {
        "parent_id": story,
        "from_parent_id": other,
        "sprint_id": sprint,
    }
    # a sub-task created under a parent in a sprint follows it at once
    assert sprint_id(desk, task_of(desk, "subtask", story)) == sprint


def test_a_completed_sub_task_keeps_its_closed_sprint(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    story, (done, open_) = _story(desk, topic_id)
    planned(desk, story, sprint)
    assert fields(desk, done, {"status": "completed"}).status_code == 200
    assert fields(desk, story, {"status": "completed"}).status_code == 200
    completed = ok(act(desk, sprint, "complete"))
    # the unit is open (one sub-task is open): the done parent and both sub-tasks leave the closed sprint whole
    assert (completed["moved"], completed["to_backlog"]) == (0, 3)
    assert sprints(desk, [story, done, open_]) == [None, None, None]
    # a unit that was all completed stays in the closed sprint; planning the reopened parent leaves the done sub-task
    second = active(desk, board)
    planned(desk, story, second)
    assert fields(desk, open_, {"status": "completed"}).status_code == 200
    ok(act(desk, second, "complete"))
    assert sprints(desk, [story, done, open_]) == [second, second, second]
    third = sprint_of(desk, board)
    assert fields(desk, story, {"status": "todo"}).status_code == 200
    planned(desk, story, third)
    assert sprints(desk, [story, done, open_]) == [third, second, second]


def test_a_topic_move_leaves_the_sprint_of_the_old_topic(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    story, subtasks = _story(desk, topic_id)
    planned(desk, story, sprint)
    elsewhere = topic(desk)
    assert fields(desk, story, {"topic_id": elsewhere}).status_code == 200
    assert sprints(desk, [story, *subtasks]) == [None, None, None]
    story_rows = [row[3] for row in audited(desk, "task.fields") if row[2] == story]
    assert story_rows[-1] == {"topic_id": elsewhere, "sprint_id": None}
    # the sub-tasks left the sprint with the story in the request; their topic follows after it (the job, V39)
    child_rows = [row[3] for row in audited(desk, "task.fields") if row[2] == subtasks[0]]
    assert child_rows[-1] == {"cause": "parent_sprint", "sprint_id": None}
    assert followed(desk) == 2
    child_rows = [row[3] for row in audited(desk, "task.fields") if row[2] == subtasks[0]]
    assert child_rows[-1] == {"topic_id": elsewhere, "cause": "parent_moved"}
    # a move with a sprint of the new topic's board in the same request plans it there
    other_board, _same = scrum(desk, elsewhere)
    there = sprint_of(desk, other_board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    assert fields(desk, task, {"topic_id": elsewhere, "sprint_id": there}).status_code == 200
    assert sprint_id(desk, task) == there


def test_the_capacity_of_a_sprint_counts_the_whole_unit(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    monkeypatch.setattr(store, "CAPACITY", 3)
    first, second = in_topic(desk, topic_id, 2)
    planned(desk, first, sprint)
    planned(desk, second, sprint)
    story, subtasks = _story(desk, topic_id)
    # the story and its two sub-tasks would make five: refused, and nothing changed
    assert refusal(plan(desk, story, sprint)) == (
        413,
        "quota_exceeded",
        {"quota": {"scope": "sprint", "limit": 3, "used": 5}},
    )
    assert sprints(desk, [story, *subtasks]) == [None, None, None]
    planned(desk, second, None)
    assert refusal(plan(desk, story, sprint))[0] == 413
    planned(desk, first, None)
    planned(desk, story, sprint)
    assert sprints(desk, [story, *subtasks]) == [sprint] * 3


def test_the_trigger_keeps_a_previous_release_s_writes_valid(desk: Desk) -> None:
    """Invariant 6: the previous hub code knows no sprint; its writes of a topic, a parent or a type leave no task in a
    sprint that no longer takes it, and no writer puts a task into a closed sprint."""
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    story, subtasks = _story(desk, topic_id)
    planned(desk, story, sprint)
    elsewhere = topic(desk)
    desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", elsewhere, story)
    assert sprints(desk, [story, *subtasks]) == [None, None, None]
    closed = active(desk, board)
    ok(act(desk, closed, "complete"))
    (task,) = in_topic(desk, topic_id, 1)
    with pytest.raises(Exception, match=r"task_sprint_closed|closed or archived"):
        desk.execute("UPDATE hub.task SET sprint_id = %s WHERE id = %s", closed, task)


def test_the_trigger_s_refusal_of_a_closed_sprint_is_a_conflict(desk: Desk) -> None:
    """The guard of last resort: a write the trigger `task_tree_sprint` refuses because its sprint takes no tasks is
    `409 conflict` with the reason `state` in the error mapping of every writer of a task
    (`workitems.store.concurrent`), never a failure, and the transaction leaves the task where it was."""
    board, topic_id = scrum(desk)
    closed = active(desk, board)
    ok(act(desk, closed, "complete"))
    (task,) = in_topic(desk, topic_id, 1)
    with pytest.raises(HubError) as refused, workitems.concurrent():
        desk.execute("UPDATE hub.task SET sprint_id = %s WHERE id = %s", closed, task)
    assert (refused.value.code, refused.value.detail) == ("conflict", {"reason": "state"})
    assert sprint_id(desk, task) is None
