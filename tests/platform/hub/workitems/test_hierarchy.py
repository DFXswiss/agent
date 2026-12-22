"""U-HUB-workitems (ADR-906 section 2; work package WM-03): the hierarchy in three levels within one workgroup -
type, parent and colour of `PUT /v1/tasks/{task}/fields`, the guards of the row for every writer, the topic of a
sub-task, the epic of a row, the progress of the children and the condition over them."""

from __future__ import annotations

import json
from typing import Any

import psycopg
import pytest

from agent_hub.stream.publish import MemoryPublisher
from agent_hub.workitems import task_fields
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, frames
from tests.platform.hub.workflows.support import Flow, assign, move, status
from tests.platform.hub.workitems.support import (
    audited,
    capture,
    fields,
    followed,
    keys,
    own_type,
    refusal,
    row,
    second_wg,
    start,
    stored,
    task_of,
    topic,
    tree,
    typed,
)

HIERARCHY = (409, "conflict", {"reason": "hierarchy"})


def test_the_route_judges_the_levels_itself(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The route's own check of the levels, apart from the trigger `task_tree` that guards the same for every writer:
    with the trigger off (this test's own copy of the database), the route still refuses a parent that is not one
    level above and stores nothing."""
    epic, story, sub = tree(desk)
    owner.execute("ALTER TABLE hub.task DISABLE TRIGGER task_tree")
    for child, parent in (("epic", epic), ("subtask", epic), ("story", sub)):
        task = capture(desk)
        assert refusal(typed(desk, task, child, parent)) == HIERARCHY, (child, parent)
        assert stored(desk, task)[:3] == ("task", None, None)
    assert refusal(fields(desk, story, {"issue_type": "epic"})) == HIERARCHY


def test_every_existing_task_is_a_root_task(desk: Desk) -> None:
    task = capture(desk)
    assert stored(desk, task) == ("task", None, None, None, None)
    found = row(desk, task)
    assert {key: found["task"][key] for key in ("issue_type", "type_id", "parent_id", "color", "epic_id", "key")} == {
        "issue_type": "task",
        "type_id": None,
        "parent_id": None,
        "color": None,
        "epic_id": None,
        "key": None,
    }
    assert found["reader"]["children"] == {"total": 0, "todo": 0, "inProgress": 0, "completed": 0}


def test_three_levels_and_the_epic_of_a_row(desk: Desk) -> None:
    epic, story, sub = tree(desk)
    assert [row(desk, task)["task"]["epic_id"] for task in (epic, story, sub)] == [None, epic, epic]
    assert [row(desk, task)["task"]["parent_id"] for task in (epic, story, sub)] == [None, epic, story]
    # a parent exactly one level above: an epic under an epic, a sub-task under an epic, a story under a sub-task
    for child, parent in (("epic", epic), ("subtask", epic), ("story", sub), ("bug", story)):
        assert refusal(typed(desk, capture(desk), child, parent)) == HIERARCHY, (child, parent)
    # a sub-task always has a parent, an epic none
    assert refusal(typed(desk, capture(desk), "subtask")) == HIERARCHY
    assert refusal(fields(desk, sub, {"parent_id": None})) == HIERARCHY
    assert refusal(fields(desk, story, {"issue_type": "epic"})) == HIERARCHY
    # a task with children keeps its level; a type of the same level is taken
    assert refusal(fields(desk, epic, {"issue_type": "story"})) == HIERARCHY
    assert refusal(fields(desk, story, {"issue_type": "subtask", "parent_id": story})) == (
        400,
        "request_invalid",
        {"pointers": ["/parent_id"]},
    )
    assert fields(desk, story, {"issue_type": "bug"}).status_code == 200
    # an unknown parent, a parent of another workgroup and the task itself are no parent
    other_wg = second_wg(desk, desk.scene.writer)
    foreign = task_of(desk, "epic", wg=other_wg)
    for parent in (new_id(), foreign, story):
        assert refusal(fields(desk, story, {"parent_id": parent})) == (
            400,
            "request_invalid",
            {"pointers": ["/parent_id"]},
        ), parent
    # moving a story under another epic changes the epic of its sub-tasks
    other = task_of(desk, "epic")
    assert fields(desk, story, {"parent_id": other}).status_code == 200
    assert row(desk, sub)["task"]["epic_id"] == other
    # the row names the parent the story left (WM-14, `from_parent_id`)
    assert [row[3] for row in audited(desk, "task.fields") if row[2] == story][-1] == {
        "parent_id": other,
        "from_parent_id": epic,
    }


def test_an_own_type_takes_the_level_it_was_created_with(desk: Desk) -> None:
    theme, chore = own_type(desk, "epic", "design"), own_type(desk, "subtask", "chore")
    epic = task_of(desk, "custom", type_id=theme)
    story = task_of(desk, "story", epic)
    part = task_of(desk, "custom", story, type_id=chore)
    assert stored(desk, part)[:3] == ("custom", chore, story)
    assert row(desk, part)["task"]["epic_id"] == epic
    # naming a built-in code clears the own type; custom needs one, a built-in code takes none
    assert fields(desk, part, {"issue_type": "subtask"}).status_code == 200
    assert stored(desk, part)[:2] == ("subtask", None)
    assert refusal(fields(desk, part, {"issue_type": "custom"})) == (400, "request_invalid", {"pointers": ["/type_id"]})
    bad = fields(desk, part, {"issue_type": "subtask", "type_id": chore})
    assert refusal(bad) == (400, "request_invalid", {"pointers": ["/type_id"]})
    foreign = fields(desk, part, {"issue_type": "custom", "type_id": new_id()})
    assert refusal(foreign) == (400, "request_invalid", {"pointers": ["/type_id"]})


def test_the_colour_of_an_epic(desk: Desk) -> None:
    epic = task_of(desk, "epic", color="green")
    assert stored(desk, epic)[3] == "green"
    assert row(desk, epic)["task"]["color"] == "green"
    plain = capture(desk)
    assert refusal(fields(desk, plain, {"color": "red"})) == (400, "request_invalid", {"pointers": ["/color"]})
    assert refusal(fields(desk, plain, {"color": "teal"}, extensions={"contract": False}))[:2] == (
        400,
        "request_invalid",
    )
    # leaving the level epic clears it in the same request, audited
    assert fields(desk, epic, {"issue_type": "story"}).status_code == 200
    assert stored(desk, epic)[3] is None
    assert audited(desk, "task.fields")[-1][3] == {"issue_type": "story", "color": None}


def test_a_sub_task_has_the_topic_of_its_parent(desk: Desk, published: MemoryPublisher) -> None:
    first, second = topic(desk), topic(desk)
    epic = task_of(desk, "epic")
    story = task_of(desk, "story", epic, topic_id=first)
    sub = task_of(desk, "subtask", story)
    assert stored(desk, sub)[4] == first
    assert refusal(fields(desk, sub, {"topic_id": second})) == HIERARCHY
    assert fields(desk, sub, {"topic_id": first}).status_code == 200
    # the story moves: its sub-tasks follow after the request (the job), each audited with the cause and framed
    assert fields(desk, story, {"topic_id": second}).status_code == 200
    assert stored(desk, sub)[4] == first
    assert followed(desk) == 1
    assert stored(desk, sub)[4] == second
    moved = [entry for entry in audited(desk, "task.fields") if entry[2] == sub][-1]
    assert moved[3] == {"topic_id": second, "cause": "parent_moved"}
    assert moved[1] == desk.scene.writer.id
    assert any(frame.get("task_id") == sub and frame.get("topic_id") == second for frame in frames(published, "task"))
    # an epic may hold children of other topics: each keeps its own
    other = task_of(desk, "story", epic, topic_id=first)
    assert (stored(desk, story)[4], stored(desk, other)[4]) == (second, first)
    # a sub-task that gets a parent of another topic moves to that topic
    loose = task_of(desk, "subtask", other)
    assert fields(desk, loose, {"parent_id": story}).status_code == 200
    assert stored(desk, loose)[4] == second


def test_the_progress_of_the_children(desk: Desk) -> None:
    epic = task_of(desk, "epic")
    stories = [task_of(desk, "story", epic) for _ in range(3)]
    assert fields(desk, stories[0], {"status": "completed"}).status_code == 200
    assert fields(desk, stories[1], {"status": "inProgress"}).status_code == 200
    assert row(desk, epic)["reader"]["children"] == {"total": 3, "todo": 1, "inProgress": 1, "completed": 1}
    # the task list answers it per task, and its query `parent` lists the children
    query = json.dumps({"where": {"field": "parent", "op": "=", "value": epic}})
    listed = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"query": query}).json()
    assert sorted(item["task_id"] for item in listed["tasks"]) == sorted(stories)
    readers = {item["task_id"]: item["children"]["total"] for item in listed["readers"]}
    assert readers == dict.fromkeys(stories, 0)


def test_a_parent_holds_at_most_its_bound_of_children(desk: Desk, monkeypatch: Any) -> None:
    monkeypatch.setattr(task_fields, "CHILDREN_MAX", 2)
    epic = task_of(desk, "epic")
    first, _second = task_of(desk, "story", epic), task_of(desk, "story", epic)
    full = typed(desk, capture(desk), "story", epic)
    assert refusal(full) == (413, "quota_exceeded", {"quota": {"scope": "task", "limit": 2, "used": 2}})
    # a child already there keeps its parent
    assert fields(desk, first, {"issue_type": "bug", "parent_id": epic}).status_code == 200


def test_children_done_is_a_condition_of_the_catalog(desk: Desk) -> None:
    flow = Flow(desk)
    flow.transitions = [move(new_id(), None, flow.done, "children_done"), move(new_id(), None, flow.todo)]
    flow.saved()
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    epic = task_of(desk, "epic", topic_id=subject)
    story = task_of(desk, "story", epic)
    blocked = fields(desk, epic, {"status": "completed"})
    assert refusal(blocked)[:2] == (409, "conflict")
    assert blocked.json()["detail"]["reason"] == "condition"
    assert fields(desk, story, {"status": "completed"}).status_code == 200
    assert fields(desk, epic, {"status": "completed"}).status_code == 200
    moves = desk.scene.reader.browser.get(f"/v1/tasks/{epic}/transitions").json()
    assert moves["task_id"] == epic


def test_a_sub_task_that_follows_its_parent_has_every_changed_value_audited(desk: Desk) -> None:
    """The reviewer's reproduction (invariant 5): topic A uses a workflow with an extra inProgress status X, topic B
    another workflow; a story of A and its sub-task both in X; the story moves to B. The workflow of B takes X from
    both, and B's keys number both: the sub-task's audit row names its topic, status and key, the story's row its key -
    each value the database changed with the request, and nothing it did not change."""
    review = new_id()
    first = Flow(desk, statuses=[status(review, "inProgress")])
    first.transitions = [move(new_id(), None, review)]
    first.saved()
    second = Flow(desk).saved()
    a, b = topic(desk), topic(desk)
    assert assign(desk, a, first.id).status_code == 200
    assert assign(desk, b, second.id).status_code == 200
    assert start(desk, b).status_code == 200
    story = task_of(desk, "story", task_of(desk, "epic"), topic_id=a)
    sub = task_of(desk, "subtask", story)
    for task in (story, sub):
        assert fields(desk, task, {"status": "inProgress", "status_id": review}).status_code == 200
    moved = fields(desk, story, {"topic_id": b})
    assert moved.status_code == 200, moved.text
    assert followed(desk) == 1
    rows_after = {
        task: desk.rows("SELECT status, status_id, resolution_id FROM hub.task WHERE id = %s", task)[0]
        for task in (story, sub)
    }
    # the workflow of B has no status X: both are in the default status of inProgress now, without a key before
    assert rows_after == {story: ("inProgress", None, None), sub: ("inProgress", None, None)}
    assert (keys(desk, story), keys(desk, sub)) == ([(b, 1, True)], [(b, 2, True)])
    story_row, sub_row = (
        [entry[3] for entry in audited(desk, "task.fields") if entry[2] == task][-1] for task in (story, sub)
    )
    assert story_row == {"topic_id": b, "status_id": None, "key_number": 1}
    assert sub_row == {"topic_id": b, "cause": "parent_moved", "status_id": None, "key_number": 2}
    # back to A, which has no keys: both keys end, and the rows say so (null: no key now)
    assert fields(desk, story, {"topic_id": a}).status_code == 200
    assert followed(desk) == 1
    story_row, sub_row = (
        [entry[3] for entry in audited(desk, "task.fields") if entry[2] == task][-1] for task in (story, sub)
    )
    assert (story_row["key_number"], sub_row["key_number"]) == (None, None)
    # a request that moves nothing else names no key
    assert fields(desk, story, {"urgency": "high"}).status_code == 200
    assert "key_number" not in [entry[3] for entry in audited(desk, "task.fields") if entry[2] == story][-1]


def test_the_guards_of_the_row_hold_for_every_writer(desk: Desk) -> None:
    """The previous hub code and any statement: the trigger refuses a parent of another workgroup or of a wrong level
    and a sub-task without a parent, and repairs a sub-task's topic and an epic's colour on another level."""
    epic, story, sub = tree(desk)
    other_wg = second_wg(desk, desk.scene.writer)
    foreign = task_of(desk, "epic", wg=other_wg)
    first = topic(desk)
    for statement, params in (
        ("UPDATE hub.task SET parent_id = %s WHERE id = %s", (foreign, story)),
        ("UPDATE hub.task SET parent_id = %s WHERE id = %s", (sub, story)),
        ("UPDATE hub.task SET parent_id = NULL WHERE id = %s", (sub,)),
        ("UPDATE hub.task SET issue_type = 'story' WHERE id = %s", (epic,)),
    ):
        with pytest.raises(psycopg.errors.CheckViolation):
            desk.execute(statement, *params)
    # the previous code moves a sub-task: it stays with its parent's topic
    desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", first, sub)
    assert stored(desk, sub)[4] is None
    desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", first, story)
    assert stored(desk, sub)[4] == first
    desk.execute("UPDATE hub.task SET color = 'red' WHERE id = %s", story)
    assert stored(desk, story)[3] is None
    # every overwrite is kept
    kept = desk.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'task' AND row_key ->> 'id' = %s", str(sub)
    )[0][0]
    assert kept >= 1


@pytest.mark.parametrize("field", ["issue_type", "type_id", "parent_id", "color"])
def test_a_reader_cannot_write_the_fields(desk: Desk, field: str) -> None:
    task = capture(desk)
    value = {"issue_type": "bug", "type_id": None, "parent_id": None, "color": None}[field]
    assert refusal(fields(desk, task, {field: value}, desk.scene.reader))[:2] == (403, "forbidden")
