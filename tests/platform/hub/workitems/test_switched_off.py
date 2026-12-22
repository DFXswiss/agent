"""U-HUB-workitems (ADR-906 sections 2 and 11, invariants 5, 10 and 11; work package WM-03): while the switch is off
the integrity of a tree stays on, and the fields route never answers or audits a change the database did not store.

A sub-task made while the feature was on keeps its parent's topic: the route refuses to move it (`409 conflict`,
`hierarchy`, the refusal it gives while on) instead of answering 200 and auditing a topic the trigger puts back. A
parent that moves takes its sub-tasks with it after the request (the job `workitems.follow`, in both switch states),
and each of them is audited with the topic it now has. The rows of
the scene are written as the hub stored them while the feature was on (the switch is a property of the whole test)."""

from __future__ import annotations

from tests.platform.hub.conftest import switched_off
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import audited, capture, fields, followed, refusal, stored, topic

HIERARCHY = (409, "conflict", {"reason": "hierarchy"})


def _tree(desk: Desk, first: str) -> tuple[str, str]:
    """`(story, sub-task)` on topic `first`, written as the hub stores them while the feature is on."""
    story, sub = capture(desk), capture(desk)
    desk.execute("UPDATE hub.task SET issue_type = 'story', topic_id = %s WHERE id = %s", first, story)
    desk.execute("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", story, sub)
    return story, sub


def _audited_topics(desk: Desk, task: str) -> list[object]:
    return [row[3].get("topic_id") for row in audited(desk, "task.fields") if row[2] == task]


@switched_off
def test_switched_off_a_sub_task_is_not_moved_and_nothing_is_audited(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    _story, sub = _tree(desk, first)
    before = _audited_topics(desk, sub)
    assert refusal(fields(desk, sub, {"topic_id": second})) == HIERARCHY
    assert stored(desk, sub)[4] == first
    assert _audited_topics(desk, sub) == before
    # naming the topic it has, or another field, is taken as before the feature
    assert fields(desk, sub, {"topic_id": first, "urgency": "high"}).status_code == 200
    assert _audited_topics(desk, sub)[-1:] in ([], [None])


@switched_off
def test_switched_off_a_parent_takes_its_sub_tasks_and_each_is_audited_as_stored(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    story, sub = _tree(desk, first)
    assert fields(desk, story, {"topic_id": second}).status_code == 200
    # the sub-task follows after the request, in both switch states (the repair of V39, ADR-1191 section 6)
    assert (stored(desk, story)[4], stored(desk, sub)[4]) == (second, first)
    assert followed(desk) == 1
    assert (stored(desk, story)[4], stored(desk, sub)[4]) == (second, second)
    assert _audited_topics(desk, sub)[-1] == second
    assert [row[3] for row in audited(desk, "task.fields") if row[2] == sub][-1] == {
        "topic_id": second,
        "cause": "parent_moved",
    }


def test_switched_on_the_same_refusal(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    _story, sub = _tree(desk, first)
    assert refusal(fields(desk, sub, {"topic_id": second})) == HIERARCHY
    assert stored(desk, sub)[4] == first
