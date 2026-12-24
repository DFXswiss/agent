"""U-HUB-workflows (ADR-906 section 1, work package WM-02; inventory V-PR2190): a status that goes - the request records
the move of the topics concerned and moves no task, the job `workflows.moves` moves them in steps of `moves.BATCH` from
what the rows store (`hub.topic_move`, `move_to` of an archived status, the `mapping` of a topic), with the admin of
the change as the actor, also while the feature is switched off (`agent_hub.workflows.moves`,
`agent_hub.workflows.jobs`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.stream.publish import MemoryPublisher
from agent_hub.workflows import jobs, moves, topic_repair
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


def _move(desk: Desk, subject: str) -> tuple[Any, ...]:
    (row,) = desk.rows("SELECT state, statuses, moved, generation FROM hub.topic_move WHERE topic_id = %s", subject)
    return (row[0], sorted(str(found) for found in row[1]), row[2], row[3])


def test_the_job_is_registered() -> None:
    # beside the repair after the handover of migration `20261223193552_topic_per_org` (pull request 2332)
    assert [(job.name, job.interval_seconds, job.run) for job in jobs.JOBS] == [
        ("workflows.moves", 1.0, moves.run),
        ("workflows.topic_repair", topic_repair.INTERVAL_SECONDS, topic_repair.run),
    ]
    assert (moves.BATCH, moves.PASS_STEPS, moves.PROBES_MAX, moves.ATTEMPTS_MAX) == (5, 50, 50, 5)
    assert moves.PENDING_MAX == 100


def test_a_request_moves_no_task_and_the_job_moves_them_all(
    desk: Desk, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    flow, review, waiting = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, review, 5)
    before = len(audited(desk, "task.fields"))
    published.clear()
    assert moves.run(_context(desk)) == 0
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=waiting)
    answer = flow.put()
    assert answer.status_code == 200, answer.text
    # the answer names no task and no number; the request moved none, all still name the archived status
    assert set(answer.json()) == {"workflow"}
    assert _holding(desk, tasks) == [review] * 5
    assert {stored(desk, task)[0] for task in tasks} == {"inProgress"}
    assert _move(desk, subject) == ("running", [review], 0, 1)
    kept = desk.rows("SELECT move_to, archived_by FROM hub.workflow_status WHERE id = %s", review)
    assert [(str(target), str(user)) for target, user in kept] == [(waiting, desk.scene.admin.id)]
    # the archived status takes no task meanwhile
    other = capture(desk)
    assert refusal(fields(desk, other, {"topic_id": subject, "status_id": review}))[:2] == (400, "request_invalid")
    # one step per pass: two tasks, two, the last one, then the end
    assert [moves.run(_context(desk)) for _ in range(4)] == [2, 2, 1, 0]
    assert _holding(desk, tasks) == [waiting] * 5
    assert _move(desk, subject) == ("done", [], 5, 1)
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
    # a done move is answered as done until the next change
    assert moves.run(_context(desk)) == 0
    assert _move(desk, subject)[0] == "done"


def test_an_archive_records_a_move_only_for_the_topics_whose_tasks_hold_the_status(desk: Desk) -> None:
    flow, review, waiting = _flow(desk)
    holding, empty = topic(desk), topic(desk)
    for found in (holding, empty):
        assert assign(desk, found, flow.id).status_code == 200
    _tasks(desk, holding, review, 1)
    _tasks(desk, empty, waiting, 1)
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.transitions[0]["archived"] = True
    assert flow.put().status_code == 200
    assert desk.rows("SELECT topic_id FROM hub.topic_move") == [(UUID(holding),)]


def test_several_steps_in_one_pass_and_a_successor_that_went_too(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(moves, "BATCH", 2)
    flow, review, waiting = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, review, 7)
    flow.statuses[3] = status(review, "inProgress", archived=True, move_to=waiting)
    flow.transitions[0]["archived"] = True
    flow.saved()
    # the status that takes over is archived as well before the job ran
    flow.statuses[3] = status(review, "inProgress", archived=True)
    flow.statuses[4] = status(waiting, "inProgress", archived=True)
    flow.transitions[1]["archived"] = True
    flow.saved()
    assert _holding(desk, tasks) == [review] * 7
    # the rest goes to the default status of the category: the stored successor is no live status any more
    assert moves.run(_context(desk)) == 7
    assert _holding(desk, tasks) == [None] * 7
    assert {stored(desk, task)[0] for task in tasks} == {"inProgress"}
    assert audited(desk, "task.fields")[-1][3] == {
        "status_id": None,
        "from_status_id": review,
        "cause": "status_archived",
    }
    # the second archive found no task of the topic in the status it archived: it left the running move alone
    state, statuses, moved, generation = _move(desk, subject)
    assert (state, statuses, moved, generation) == ("done", [], 7, 1)
    # an archive taken back forgets its successor, and its tasks would stay
    flow.statuses[3] = status(review, "inProgress")
    flow.saved()
    assert desk.rows("SELECT move_to, archived_by FROM hub.workflow_status WHERE id = %s", review) == [(None, None)]


def test_a_topics_new_workflow_is_moved_by_the_job_with_its_mapping(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(moves, "BATCH", 2)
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
    # the request moved none; the topic's read says the move runs
    assert _holding(desk, mapped + lost) == sorted([review] * 3 + [waiting] * 3, key=str)
    assert _move(desk, subject) == ("running", sorted([review, waiting]), 0, 1)
    read = desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work").json()
    assert read["topic"]["move_state"] == "running"
    # the status one mapping leads to is archived before the job ran: those tasks go to the default status
    new.statuses[4] = status(gone, "inProgress", archived=True)
    new.saved()
    assert moves.run(_context(desk)) == 6
    assert moves.run(_context(desk)) == 0
    assert _holding(desk, mapped) == [check] * 3
    assert _holding(desk, lost) == [None] * 3
    rows = audited(desk, "task.fields")[before:]
    assert {row[1] for row in rows} == {desk.scene.admin.id}
    assert (
        sorted((row[3]["from_status_id"], row[3]["status_id"], row[3]["cause"]) for row in rows if row[2] in mapped)
        == [(review, check, "workflow_change")] * 3
    )
    assert {(row[3]["status_id"], row[3]["cause"]) for row in rows if row[2] in lost} == {(None, "workflow_change")}
    read = desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work").json()
    assert read["topic"]["move_state"] == "done"
    # back to the built-in default workflow, whose mapping is empty: the job empties the topic
    assert assign(desk, subject, None).status_code == 200
    assert moves.run(_context(desk)) == 3
    assert _holding(desk, mapped) == [None] * 3


def test_a_change_that_leaves_nothing_to_move_records_no_move(desk: Desk) -> None:
    old, _review, _waiting = _flow(desk)
    new, _check, _other = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    # no task of the topic holds an own status of the old workflow: nothing to move
    assert assign(desk, subject, new.id).status_code == 200
    assert desk.rows("SELECT 1 FROM hub.topic_move WHERE topic_id = %s", subject) == []
    read = desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work").json()
    assert read["topic"]["move_state"] is None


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
    # an archive written as the previous hub code writes it: no move is recorded with it, the job's reconciliation
    # records it
    desk.execute("UPDATE hub.workflow_status SET archived_at = %s, archived_by = %s WHERE id = %s", now, admin, review)
    assert desk.rows("SELECT 1 FROM hub.topic_move WHERE topic_id = %s", subject) == []
    assert moves.reconcile(_context(desk)) == 1
    assert desk.rows("SELECT state, statuses FROM hub.topic_move WHERE topic_id = %s", subject) == [
        ("running", [UUID(review)])
    ]
    assert stored(desk, task) == ("todo", review, None)
    assert moves.run(_context(desk)) == 1
    assert stored(desk, task) == ("todo", None, None)
    assert audited(desk, "task.fields")[-1] == (
        "user",
        admin,
        task,
        {"status_id": None, "from_status_id": review, "cause": "status_archived"},
    )
