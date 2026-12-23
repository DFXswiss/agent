"""A move to another topic that keeps the task's own status is no status change for the rules (U-HUB-automation;
ADR-906 section 8, WM-14, and section 7, WM-12): the move's `task.fields` row names the kept `status_id` - the reports'
projection reads the status after the move from it - together with `status_kept`, and the engine gives such a row no
event of the status, neither `status_changed` nor `field_changed` of `status_id`. A move whose new workflow sets
another status, a plain status write and the follow job's rows (`cause`) keep their documented events."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.tasks import fields as task_fields
from agent_hub.workitems import follow
from tests.platform.hub.automation.support import fields, new_id, ok, rule, run, runs, spec
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, audited, capture, move, status, topic
from tests.platform.hub.workitems.support import followed, task_of

NOTE = {"kind": "notify", "to": "reporter"}


def _workflows(desk: Desk) -> tuple[str, str, str, str]:
    """Two topics of one workflow with an own status `review`, and a third topic of another workflow."""
    review = new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress")])
    flow.transitions = [move(new_id(), None, review)]
    flow.saved()
    other = Flow(desk, statuses=[status(new_id(), "inProgress")])
    other.saved()
    first, second, third = topic(desk), topic(desk), topic(desk)
    for subject, workflow in ((first, flow.id), (second, flow.id), (third, other.id)):
        assert assign(desk, subject, workflow).status_code == 200
    return review, first, second, third


def _rules(desk: Desk) -> tuple[str, str, str]:
    """A rule on every status change, one on a change of `status_id` and one on a change of `topic_id`."""
    on_status = rule(desk, spec("status_changed", NOTE))
    on_status_id = rule(desk, spec("field_changed", NOTE, field="status_id"))
    on_topic = rule(desk, spec("field_changed", NOTE, field="topic_id"))
    return on_status, on_status_id, on_topic


def _last_row(desk: Desk, task: str) -> dict[str, object]:
    return [detail for _kind, _actor, target, detail in audited(desk, "task.fields") if target == task][-1]


def _in_review(desk: Desk) -> tuple[str, str, str, str, str]:
    review, first, second, third = _workflows(desk)
    task = capture(desk)
    ok(fields(desk, task, {"topic_id": first}))
    ok(fields(desk, task, {"status_id": review}))
    return task, review, first, second, third


def test_a_move_that_keeps_the_own_status_fires_no_status_rule(desk: Desk) -> None:
    """The reproduction: before `status_kept`, the move's row naming the unchanged `status_id` ran both status rules."""
    task, review, _first, second, _third = _in_review(desk)
    on_status, on_status_id, on_topic = _rules(desk)
    ok(fields(desk, task, {"topic_id": second}))
    assert _last_row(desk, task) == {"topic_id": second, "status_id": review, "status_kept": True}
    run(desk)
    assert runs(desk, task) == [(on_topic, "done", 0)]
    assert {on_status, on_status_id}.isdisjoint(saved for saved, _outcome, _depth in runs(desk, task))


def test_a_move_whose_workflow_sets_another_status_fires_the_status_rules_once(desk: Desk) -> None:
    """The third topic's workflow does not have `review`: the task takes the default status of its category there, a
    status change the row names without `status_kept`."""
    task, _review, _first, _second, third = _in_review(desk)
    on_status, on_status_id, on_topic = _rules(desk)
    ok(fields(desk, task, {"topic_id": third}))
    assert _last_row(desk, task) == {"topic_id": third, "status_id": None}
    run(desk)
    expected = [(on_status, "done", 0), (on_status_id, "done", 0), (on_topic, "done", 0)]
    assert sorted(runs(desk, task)) == sorted(expected)


def test_the_row_names_status_kept_only_for_the_status_the_task_had_before(desk: Desk) -> None:
    """The marker compares the status after the move with the stored one before it: an own status the move set (no route
    of this release does: a move keeps the status or the trigger clears it) is named as a change, without the marker."""
    before, after, target = UUID(new_id()), UUID(new_id()), new_id()
    moved = {task_fields.TOPIC: target}
    assert task_fields._kept_status(moved, {"status_id": before}, {"status_id": before}) == {
        "status_id": str(before),
        "status_kept": True,
    }
    assert task_fields._kept_status(moved, {"status_id": before}, {"status_id": after}) == {"status_id": str(after)}
    assert task_fields._kept_status(moved, {"status_id": before}, {"status_id": None}) == {}
    assert task_fields._kept_status({}, {"status_id": before}, {"status_id": before}) == {}


def test_a_plain_status_write_fires_the_status_rules_once(desk: Desk) -> None:
    review, first, _second, _third = _workflows(desk)
    task = capture(desk)
    ok(fields(desk, task, {"topic_id": first}))
    on_status, on_status_id, _on_topic = _rules(desk)
    ok(fields(desk, task, {"status_id": review}))
    assert _last_row(desk, task) == {"status_id": review, "status": "inProgress"}
    run(desk)
    assert sorted(runs(desk, task)) == sorted([(on_status, "done", 0), (on_status_id, "done", 0)])


def test_the_follow_job_s_rows_of_a_kept_status_fire_nothing(desk: Desk) -> None:
    """The sub-task that follows its parent into a topic of the same workflow keeps its own status; the job's row names
    it with `status_kept` and the `cause` `parent_moved`, a consequence of the hub that fires no rule."""
    review, first, second, _third = _workflows(desk)
    story = task_of(desk, "story")
    child = task_of(desk, "subtask", story)
    ok(fields(desk, story, {"topic_id": first}))
    assert followed(desk) == 1
    ok(fields(desk, child, {"status_id": review}))
    _rules(desk)
    ok(fields(desk, story, {"topic_id": second}))
    assert followed(desk) == 1
    assert _last_row(desk, child) == {
        "topic_id": second,
        "cause": "parent_moved",
        "status_id": review,
        "status_kept": True,
    }
    run(desk)
    assert runs(desk, child) == []


def _deadlock(*args: Any, **kwargs: Any) -> Any:
    raise psycopg.errors.DeadlockDetected("deadlock detected")


def test_a_retried_follow_of_a_kept_status_marks_it_as_a_first_run_does(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The follow of a move that keeps the sub-task's own status fails (five transient failures in a row,
    `attempts_exhausted`) and is taken up again by `POST /v1/tasks/{task}/follow/retry`: the job's later step writes the
    sub-task's row as a first run writes it, with the kept `status_id` and `status_kept`, and no status rule fires."""
    review, first, second, _third = _workflows(desk)
    story = task_of(desk, "story")
    child = task_of(desk, "subtask", story)
    ok(fields(desk, story, {"topic_id": first}))
    assert followed(desk) == 1
    ok(fields(desk, child, {"status_id": review}))
    _rules(desk)
    ok(fields(desk, story, {"topic_id": second}))
    with monkeypatch.context() as patched:
        patched.setattr(follow, "append_audits", _deadlock)
        for pause in (1, 2, 4, 8, 0):
            assert followed(desk) == 0
            desk.hub.clock.advance(pause)
    assert desk.rows("SELECT state, reason FROM hub.task_follow WHERE task_id = %s", story) == [
        ("failed", "attempts_exhausted")
    ]
    assert desk.rows("SELECT topic_id::text FROM hub.task WHERE id = %s", child) == [(first,)]
    response = desk.scene.writer.browser.post(f"/v1/tasks/{story}/follow/retry", json={})
    assert response.status_code == 200, response.text
    assert response.json()["follow"]["state"] == "running"
    assert followed(desk) == 1
    assert _last_row(desk, child) == {
        "topic_id": second,
        "cause": "parent_moved",
        "status_id": review,
        "status_kept": True,
    }
    run(desk)
    assert runs(desk, child) == []
