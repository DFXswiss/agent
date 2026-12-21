"""U-HUB-automation-children-requests (ADR-906 section 8, "Built by WM-14"; work package WM-14): what one request of
`PUT /v1/tasks/{task}/fields` that completes a child is to the trigger `children_done`. One request writes one
`task.fields` row; with `parent_id` it is a move and fires for neither parent (cases (b) and (c) of the state machine),
with every other field the body takes it is a completion (case (a)), and a request the hub refuses writes no row and
fires nothing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from tests.platform.hub.automation.support import fields, new_id, ok, rule, run, spec
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move, resolution, status, topic
from tests.platform.hub.workitems.support import task_of

NOTICE = {"kind": "notify", "to": "reporter"}
Json = dict[str, Any]


def _runs(desk: Desk, task: str) -> int:
    return int(desk.rows("SELECT count(*) FROM hub.automation_run WHERE task_id = %s", task)[0][0])


def _rows(desk: Desk, task: str) -> int:
    return int(desk.rows("SELECT count(*) FROM hub.audit WHERE task_id = %s AND action = 'task.fields'", task)[0][0])


def test_the_review_s_reproduction_completed_and_moved_in_one_request_fires_nothing(desk: Desk) -> None:
    """A completed child of `other` (fired once); a child of `parent` beside an open one, completed and moved to
    `other` in one request: `other` keeps its one run, `parent` has none."""
    rule(desk, spec("children_done", NOTICE))
    other = task_of(desk, "story")
    done = task_of(desk, "subtask", other)
    ok(fields(desk, done, {"status": "completed"}))
    run(desk)
    parent = task_of(desk, "story")
    moved = task_of(desk, "subtask", parent)
    task_of(desk, "subtask", parent)
    ok(fields(desk, moved, {"status": "completed", "parent_id": other}))
    run(desk)
    assert (_runs(desk, other), _runs(desk, parent)) == (1, 0)


def test_the_last_open_child_completed_and_moved_away_in_one_request_fires_for_neither_parent(desk: Desk) -> None:
    """The mirror: `parent`'s other child is completed; its last open child is completed and moved to `elsewhere`, whose
    one child is open, in one request - nothing fires for either parent, and nothing later for `parent`."""
    rule(desk, spec("children_done", NOTICE))
    parent, elsewhere = task_of(desk, "story"), task_of(desk, "story")
    done, last = task_of(desk, "subtask", parent), task_of(desk, "subtask", parent)
    waiting = task_of(desk, "subtask", elsewhere)
    ok(fields(desk, done, {"status": "completed"}))
    run(desk)
    ok(fields(desk, last, {"status": "completed", "parent_id": elsewhere}))
    run(desk)
    assert (_runs(desk, parent), _runs(desk, elsewhere)) == (0, 0)
    # `elsewhere` fires once its own open child is completed
    ok(fields(desk, waiting, {"status": "completed"}))
    run(desk)
    assert (_runs(desk, parent), _runs(desk, elsewhere)) == (0, 1)


def _epic(desk: Desk) -> tuple[str, str]:
    """`(epic, story)`: an epic whose other story is completed, and its last open story."""
    epic = task_of(desk, "epic")
    ok(fields(desk, task_of(desk, "story", epic), {"status": "completed"}))
    return epic, task_of(desk, "story", epic)


def _sprint(desk: Desk) -> Json:
    from tests.platform.hub.sprints.support import scrum, sprint_of  # noqa: PLC0415

    board, topic_id = scrum(desk)
    return {"topic_id": topic_id, "sprint_id": sprint_of(desk, board)}


PLAIN: dict[str, Callable[[Desk], Json]] = {
    "urgency": lambda _desk: {"urgency": "high"},
    "assignee_id": lambda desk: {"assignee_id": desk.scene.writer.id},
    "points": lambda _desk: {"points": 3},
    "estimate_seconds": lambda _desk: {"estimate_seconds": 3600},
    "remaining_seconds": lambda _desk: {"remaining_seconds": 0},
    "start_date": lambda _desk: {"start_date": "2026-12-01"},
    "due_date": lambda _desk: {"due_date": "2026-12-24"},
    "topic_id": lambda desk: {"topic_id": topic(desk)},
    "issue_type": lambda _desk: {"issue_type": "bug"},
    "resolution_id": lambda desk: {"resolution_id": resolution(desk)},
    "sprint_id": _sprint,
}
"""Every field of the body besides the status and the parent that a story under an epic takes in its completing
request (`type_id` and `color` below; `rank` with its anchor in its own test)."""


@pytest.mark.parametrize("name", sorted(PLAIN))
def test_a_completion_with_another_field_is_one_completion(desk: Desk, name: str) -> None:
    rule(desk, spec("children_done", NOTICE))
    epic, story = _epic(desk)
    ok(fields(desk, story, {"status": "completed", **PLAIN[name](desk)}))
    run(desk)
    assert _runs(desk, epic) == 1


def test_a_completion_with_a_move_in_the_rank_is_one_completion(desk: Desk) -> None:
    rule(desk, spec("children_done", NOTICE))
    epic, story = _epic(desk)
    anchor = task_of(desk, "story", epic)
    ok(fields(desk, anchor, {"status": "completed"}))
    ok(fields(desk, story, {"status": "completed", "rank": {"before_task_id": anchor}}))
    run(desk)
    assert _runs(desk, epic) == 1


def test_a_completion_by_an_own_status_of_the_category_is_one_completion(desk: Desk) -> None:
    """`status_id` alone, an own status of the category `completed` in the workflow of the sub-tasks' topic: the row
    names the category with it, so it is a completion like `status` `completed`."""
    rule(desk, spec("children_done", NOTICE))
    own = new_id()
    flow = Flow(desk, statuses=[status(own, "completed")])
    flow.transitions = [move(new_id(), None, own)]
    subject = topic(desk)
    flow.saved()
    assert assign(desk, subject, flow.id).status_code == 200
    story = task_of(desk, "story")
    ok(fields(desk, story, {"topic_id": subject}))
    child = task_of(desk, "subtask", story)
    ok(fields(desk, child, {"status_id": own}))
    found = desk.rows(
        "SELECT detail ->> 'status', detail ->> 'status_id' FROM hub.audit WHERE task_id = %s"
        " AND action = 'task.fields' ORDER BY seq DESC LIMIT 1",
        child,
    )
    assert found == [("completed", own)]
    run(desk)
    assert _runs(desk, story) == 1


def test_a_completion_by_an_archived_status_is_refused_and_fires_nothing(desk: Desk) -> None:
    """Completed and archived in one body: an own status of the category `completed` that was archived takes no task
    any more - the request writes no row, and the parent does not fire."""
    rule(desk, spec("children_done", NOTICE))
    gone = new_id()
    flow = Flow(desk, statuses=[status(gone, "completed")])
    flow.transitions = [move(new_id(), None, gone), move(new_id(), None, flow.done)]
    subject = topic(desk)
    flow.saved()
    assert assign(desk, subject, flow.id).status_code == 200
    flow.statuses[3] = status(gone, "completed", archived=True, move_to=flow.done)
    flow.saved()
    story = task_of(desk, "story")
    ok(fields(desk, story, {"topic_id": subject}))
    child = task_of(desk, "subtask", story)
    before = _rows(desk, child)
    answer = fields(desk, child, {"status": "completed", "status_id": gone})
    assert answer.status_code in (400, 409), answer.text
    run(desk)
    assert (_rows(desk, child), _runs(desk, story)) == (before, 0)


REFUSED: dict[str, Callable[[Desk, str], Json]] = {
    "topic_id of a sub-task": lambda desk, _story: {"topic_id": topic(desk)},
    "color of a task that is no epic": lambda _desk, _story: {"color": "red"},
    "type_id that is no own type": lambda _desk, story: {"issue_type": "custom", "type_id": story},
    "status_id that is no status": lambda _desk, story: {"status_id": story},
}


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_a_refused_completing_request_writes_no_row_and_fires_nothing(desk: Desk, name: str) -> None:
    rule(desk, spec("children_done", NOTICE))
    story = task_of(desk, "story")
    child = task_of(desk, "subtask", story)
    before = _rows(desk, child)
    answer = fields(desk, child, {"status": "completed", **REFUSED[name](desk, story)})
    assert answer.status_code in (400, 409), answer.text
    run(desk)
    assert (_rows(desk, child), _runs(desk, story)) == (before, 0)
