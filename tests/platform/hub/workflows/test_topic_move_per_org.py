"""U-HUB-workflows (ADR-906 section 1, "A topic's identity"; inventory V-PR2190-b): a topic ref is unique only within
its organization, and the move of a topic's tasks belongs to the organization whose change recorded it. Two
organizations that name the same topic ref keep their own configuration through every read and write of it, through
the job that moves the tasks and through the job's reconciliation: neither organization's change, read, move or retry
reads, changes or moves anything of the other's topic. Each organization's topic has its own row of
`hub.topic_workflow` (`(org_id, topic_id)`, migration `20261223193552_topic_per_org`), so the second organization's
change of the ref's workflow is answered as for a ref no other organization uses."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from agent_hub.workflows import moves
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, capture, fields, move, status, stored, topic

Json = dict[str, Any]


def _context(desk: Desk) -> Any:
    return SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)


def _other(desk: Desk) -> Desk:
    """A second organization of the same world that writes a topic with the ref `subject` of the first."""
    return Desk.build(desk.scene.world)


def _same_topic(other: Desk, ref: str) -> None:
    writer = other.scene.writer
    response = other.scene.post(writer, other.scene.org_event(writer, "topic.profile", ref=ref))
    assert response.status_code == 200, response.text


def _flow(desk: Desk) -> tuple[Flow, list[str]]:
    own = [new_id(), new_id()]
    flow = Flow(desk, statuses=[status(found, "inProgress") for found in own])
    flow.transitions = [move(new_id(), None, found) for found in own]
    return flow.saved(), own


def _tasks(desk: Desk, subject: str, status_id: str, count: int) -> list[str]:
    found = [capture(desk) for _ in range(count)]
    for task in found:
        assert fields(desk, task, {"topic_id": subject, "status_id": status_id}).status_code == 200
    return found


def _work(desk: Desk, subject: str) -> Json:
    response = desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work")
    assert response.status_code == 200, response.text
    return dict(response.json()["topic"])


def _drain(desk: Desk) -> None:
    for _ in range(100):
        if not desk.rows("SELECT 1 FROM hub.topic_move WHERE state = 'running'"):
            return
        moves.run(_context(desk))
    raise AssertionError("the moves did not end")


def test_two_organizations_with_one_topic_ref_keep_their_configuration_and_their_moves(desk: Desk) -> None:
    """Organization A gives its topic workflow A1, its tasks take a status of it, and A gives the topic A2 with a
    mapping: A's move runs. Organization B names the same ref, gives its topic workflow B1, its tasks take a status of
    it, and B gives the topic B2 with a mapping of its own, answered as for a ref no other organization uses: B's move
    runs beside A's. Each organization reads only its own workflow and move, and the job moves A's tasks by A's
    mapping and B's tasks by B's."""
    old, (a1, _a2) = _flow(desk)
    new, (n1, _n2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    ours = _tasks(desk, subject, a1, 2)
    assert assign(desk, subject, new.id, {a1: n1}).status_code == 200
    other = _other(desk)
    _same_topic(other, subject)
    # B reads its own topic: no workflow and no move of its own
    seen = _work(other, subject)
    assert (seen["workflow_id"], seen["move_state"]) == (None, None)
    their_old, (b1, _b2) = _flow(other)
    their_new, (m1, _m2) = _flow(other)
    assert assign(other, subject, their_old.id).status_code == 200
    theirs = _tasks(other, subject, b1, 2)
    assert assign(other, subject, their_new.id, {b1: m1}).status_code == 200
    # each organization holds its own row and its own move of the ref
    rows = desk.rows("SELECT org_id::text, workflow_id::text FROM hub.topic_workflow WHERE topic_id = %s", subject)
    assert sorted(rows) == sorted([(desk.org, new.id), (other.org, their_new.id)])
    moved = desk.rows("SELECT org_id::text, state, statuses::text[] FROM hub.topic_move WHERE topic_id = %s", subject)
    assert sorted(moved) == sorted([(desk.org, "running", [a1]), (other.org, "running", [b1])])
    assert (_work(desk, subject)["workflow_id"], _work(desk, subject)["move_state"]) == (new.id, "running")
    assert (_work(other, subject)["workflow_id"], _work(other, subject)["move_state"]) == (their_new.id, "running")
    _drain(desk)
    assert [stored(desk, task)[1] for task in ours] == [n1, n1]
    assert [stored(other, task)[1] for task in theirs] == [m1, m1]
    found = desk.rows("SELECT org_id::text, state FROM hub.topic_move WHERE topic_id = %s", subject)
    assert sorted(found) == sorted([(desk.org, "done"), (other.org, "done")])


def _unrecorded_archive(desk: Desk, status_id: str, successor: str) -> None:
    """An archive no move names (`test_topic_move_reconcile`): the previous hub code's write."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.workflow_status SET archived_at = %s, archived_by = %s, move_to = %s WHERE id = %s",
            (desk.hub.clock(), desk.scene.admin.id, successor, status_id),
        )


def _reconciled(desk: Desk) -> int:
    """One round of the reconciliation over every topic (`moves.reconcile`): the moves it recorded."""
    recorded = 0
    for _ in range(100):
        recorded += moves.reconcile(_context(desk))
        if desk.rows("SELECT 1 FROM hub.topic_move_scan WHERE topic_id IS NULL"):
            return recorded
    raise AssertionError("the reconciliation did not go round")


def test_the_reconciliation_records_each_organizations_move_by_its_own_configuration(desk: Desk) -> None:
    """Both organizations name one topic ref, and each topic has its own workflow and tasks in a status of it. A's
    status is archived without a move (the previous code's write): the reconciliation records A's move alone, with A's
    status and A's admin, and nothing for B; the job moves A's task to the successor of A's archive and none of B's
    tasks, and the next round records nothing."""
    flow, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    ours = _tasks(desk, subject, a1, 1)
    other = _other(desk)
    _same_topic(other, subject)
    their_flow, (b1, _b2) = _flow(other)
    assert assign(other, subject, their_flow.id).status_code == 200
    theirs = _tasks(other, subject, b1, 2)
    before = [stored(other, task) for task in theirs]
    assert all(found[1] == b1 for found in before)
    _unrecorded_archive(desk, a1, a2)
    assert _reconciled(desk) == 1
    moved = desk.rows(
        "SELECT org_id::text, statuses::text[], requested_by::text FROM hub.topic_move WHERE topic_id = %s", subject
    )
    assert moved == [(desk.org, [a1], desk.scene.admin.id)]
    _drain(desk)
    assert stored(desk, ours[0])[1] == a2
    assert [stored(other, task) for task in theirs] == before
    assert _reconciled(desk) == 0
