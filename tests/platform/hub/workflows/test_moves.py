"""U-HUB-workflows (ADR-906 section 1, work package WM-02): the bound of a status that goes - a request moves at
most `store.MOVE_MAX` tasks, the job `workflows.moves` moves the rest in steps of the same size from what the rows
store (`move_to` of an archived status, the `mapping` of a topic), with the admin of the change as the actor, also
while the feature is switched off (`agent_hub.workflows.store.continue_moves`, `agent_hub.workflows.jobs`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.stream.publish import MemoryPublisher
from agent_hub.workflows import jobs, store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, frames
from tests.platform.hub.workflows.support import (
    Flow,
    assign,
    audited,
    capture,
    fields,
    move,
    refusal,
    status,
    stored,
    topic,
)


def _context(desk: Desk) -> Any:
    return SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)


def _flow(desk: Desk) -> tuple[Flow, str, str]:
    """A workflow with two own statuses of `inProgress`, each reachable from every status."""
    review, waiting = new_id(), new_id()
    flow = Flow(desk, statuses=[status(review, "inProgress"), status(waiting, "inProgress")])
    flow.transitions = [move(new_id(), None, review), move(new_id(), None, waiting)]
    return flow.saved(), review, waiting


def _tasks(desk: Desk, subject: str, status_id: str, count: int) -> list[str]:
    found = [capture(desk) for _ in range(count)]
    for task in found:
        assert fields(desk, task, {"topic_id": subject, "status_id": status_id}).status_code == 200
    return found


def _holding(desk: Desk, tasks: list[str]) -> list[str | None]:
    return sorted((stored(desk, task)[1] for task in tasks), key=str)


def test_the_job_is_registered() -> None:
    (job,) = jobs.JOBS
    assert (job.name, job.interval_seconds, job.run) == ("workflows.moves", 5.0, jobs.moves)
    assert (store.MOVE_MAX, jobs.PASS_STEPS) == (2000, 5)


def test_a_request_moves_its_share_and_the_job_the_rest(
    desk: Desk, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MOVE_MAX", 2)
    monkeypatch.setattr(jobs, "PASS_STEPS", 1)
    flow, review, waiting = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, review, 5)
    before = len(audited(desk, "task.fields"))
    published.clear()
    assert jobs.moves(_context(desk)) == 0
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=waiting)
    answer = flow.put()
    assert answer.status_code == 200, answer.text
    # the answer names no task and no number; the request moved its share, the others still name the archived status
    assert set(answer.json()) == {"workflow"}
    assert _holding(desk, tasks) == sorted([waiting, waiting, review, review, review])
    assert {stored(desk, task)[0] for task in tasks} == {"inProgress"}
    kept = desk.rows("SELECT move_to, archived_by FROM hub.workflow_status WHERE id = %s", review)
    assert [(str(target), str(user)) for target, user in kept] == [(waiting, desk.scene.admin.id)]
    # the archived status takes no task meanwhile
    other = capture(desk)
    assert refusal(fields(desk, other, {"topic_id": subject, "status_id": review}))[:2] == (400, "request_invalid")
    # one step per pass: two tasks, then the last one, then nothing
    assert [jobs.moves(_context(desk)) for _ in range(3)] == [2, 1, 0]
    assert _holding(desk, tasks) == [waiting] * 5
    rows = audited(desk, "task.fields")[before:]
    assert sorted(row[2] for row in rows) == sorted(tasks)
    assert {(row[0], row[1], tuple(sorted(row[3].items()))) for row in rows} == {
        (
            "user",
            desk.scene.admin.id,
            (("cause", "status_archived"), ("from_status_id", review), ("status_id", waiting)),
        )
    }
    moved = [frame["task_id"] for frame in frames(published, "task") if frame["task_id"] in tasks]
    assert sorted(moved) == sorted(tasks)


def test_several_steps_in_one_pass_and_a_successor_that_went_too(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MOVE_MAX", 2)
    flow, review, waiting = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, review, 7)
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=waiting)
    flow.transitions[0]["archived"] = True
    flow.saved()
    # the status that takes over is archived as well before the job ran: the request moves the two tasks it holds
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.statuses[4] = status(waiting, "inProgress", archived=True)
    flow.transitions[1]["archived"] = True
    flow.saved()
    assert _holding(desk, tasks) == sorted([None, None, review, review, review, review, review], key=str)
    # the rest goes to the default status of the category: the stored successor is no live status any more
    assert jobs.moves(_context(desk)) == 5
    assert _holding(desk, tasks) == [None] * 7
    assert {stored(desk, task)[0] for task in tasks} == {"inProgress"}
    assert audited(desk, "task.fields")[-1][3] == {
        "status_id": None,
        "from_status_id": review,
        "cause": "status_archived",
    }
    # an archive taken back forgets its successor, and its tasks would stay
    flow.statuses[3] = status(review, "inProgress")
    flow.saved()
    assert desk.rows("SELECT move_to, archived_by FROM hub.workflow_status WHERE id = %s", review) == [(None, None)]


def test_a_topics_new_workflow_is_finished_by_the_job_with_its_mapping(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "MOVE_MAX", 2)
    old, review, waiting = _flow(desk)
    check, gone = new_id(), new_id()
    new = Flow(desk, statuses=[status(check, "inProgress"), status(gone, "inProgress")]).saved()
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    mapped, lost = _tasks(desk, subject, review, 3), _tasks(desk, subject, waiting, 3)
    before = len(audited(desk, "task.fields"))
    answer = assign(desk, subject, new.id, {review: check, waiting: gone})
    assert answer.json() == {"topic": {"topic_id": subject, "workflow_id": new.id}}
    assert desk.rows("SELECT mapping FROM hub.topic_workflow WHERE topic_id = %s", subject) == [
        ({review: check, waiting: gone},)
    ]
    # the request's share: two tasks; the others still name a status of the old workflow, their category unchanged
    assert sum(1 for held in _holding(desk, mapped + lost) if held in (check, gone)) == 2
    assert {stored(desk, task)[0] for task in mapped + lost} == {"inProgress"}
    # the status one mapping leads to is archived before the job ran: those tasks go to the default status
    new.statuses[4] = status(gone, "inProgress", archived=True)
    new.saved()
    assert jobs.moves(_context(desk)) == 4
    assert jobs.moves(_context(desk)) == 0
    assert _holding(desk, mapped) == [check] * 3
    assert _holding(desk, lost) == [None] * 3
    rows = audited(desk, "task.fields")[before:]
    assert {row[1] for row in rows} == {desk.scene.admin.id}
    # the tasks of the mapped status each have one row, whoever moved them: the request or the job
    assert (
        sorted((row[3]["from_status_id"], row[3]["status_id"], row[3]["cause"]) for row in rows if row[2] in mapped)
        == [(review, check, "workflow_change")] * 3
    )
    # the others reached the default status directly, or through the status that was archived meanwhile
    assert {(row[3]["status_id"], row[3]["cause"]) for row in rows if row[2] in lost} <= {
        (gone, "workflow_change"),
        (None, "workflow_change"),
        (None, "status_archived"),
    }
    # back to the built-in default workflow, whose mapping is empty: the job empties the topic
    assert assign(desk, subject, None).status_code == 200
    assert jobs.moves(_context(desk)) == 1
    assert _holding(desk, mapped) == [None] * 3


def test_a_step_for_a_topic_is_as_large_as_a_step_for_a_status(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "MOVE_MAX", 2)
    monkeypatch.setattr(jobs, "PASS_STEPS", 1)
    old, review, _waiting = _flow(desk)
    check = new_id()
    new = Flow(desk, statuses=[status(check, "inProgress")]).saved()
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, review, 5)
    assert assign(desk, subject, new.id, {review: check}).status_code == 200
    assert _holding(desk, tasks) == sorted([check, check, review, review, review])
    assert [jobs.moves(_context(desk)) for _ in range(3)] == [2, 1, 0]
    assert _holding(desk, tasks) == [check] * 5


@switched_off
def test_switched_off_the_job_still_finishes_what_was_stored(desk: Desk) -> None:
    """Integrity stays on while the feature is off (ADR-906 section 12, invariant 10)."""
    flow, review, subject, task = new_id(), new_id(), topic(desk), capture(desk)
    now, admin = desk.hub.clock(), desk.scene.admin.id
    desk.execute(
        "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)",
        flow,
        desk.org,
        admin,
        now,
    )
    desk.execute(
        "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position) VALUES (%s, %s, %s, 'todo', 0)",
        review,
        flow,
        desk.org,
    )
    desk.execute(
        "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        subject,
        desk.org,
        flow,
        admin,
        now,
    )
    desk.execute("UPDATE hub.task SET topic_id = %s, status_id = %s WHERE id = %s", subject, review, task)
    desk.execute("UPDATE hub.workflow_status SET archived_at = %s, archived_by = %s WHERE id = %s", now, admin, review)
    assert stored(desk, task) == ("todo", review, None)
    assert jobs.moves(_context(desk)) == 1
    assert stored(desk, task) == ("todo", None, None)
    assert audited(desk, "task.fields")[-1] == (
        "user",
        admin,
        task,
        {"status_id": None, "from_status_id": review, "cause": "status_archived"},
    )
