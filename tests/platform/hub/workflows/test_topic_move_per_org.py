"""U-HUB-workflows (ADR-906 section 1, "A topic's identity"; inventory V-PR2190-b): a topic ref is unique only within
its organization, and the move of a topic's tasks belongs to the organization whose change recorded it. Two
organizations that name the same topic ref keep their own configuration through every read and write of it, through
the job that moves the tasks and through the job's reconciliation: neither organization's change, read, move or retry
reads, changes or moves anything of the other's topic, and the hub refuses neither organization the ref."""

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
    mapping: A's move runs. Organization B names the same ref, gives its topic its own workflow B1 and puts a task in a
    status of it. B's change neither reads nor overwrites A's configuration, records no move for A's tasks and leaves
    A's move alone; the job moves A's tasks by A's mapping and leaves B's task where it is."""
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
    theirs_flow, (b1, _b2) = _flow(other)
    answer = assign(other, subject, theirs_flow.id)
    assert answer.status_code == 200, answer.text
    theirs = _tasks(other, subject, b1, 1)
    # each organization keeps its own row and A's move is A's alone
    rows = desk.rows("SELECT org_id::text, workflow_id::text FROM hub.topic_workflow WHERE topic_id = %s", subject)
    assert sorted(rows) == sorted([(desk.org, new.id), (other.org, theirs_flow.id)])
    moved = desk.rows("SELECT org_id::text, state, statuses::text[] FROM hub.topic_move WHERE topic_id = %s", subject)
    assert moved == [(desk.org, "running", [a1])]
    assert (_work(desk, subject)["workflow_id"], _work(desk, subject)["move_state"]) == (new.id, "running")
    assert (_work(other, subject)["workflow_id"], _work(other, subject)["move_state"]) == (theirs_flow.id, None)
    _drain(desk)
    assert [stored(desk, task)[1] for task in ours] == [n1, n1]
    assert stored(other, theirs[0])[1] == b1
    # B gives its topic another workflow: its own move, A's done move untouched
    again, (c1, _c2) = _flow(other)
    assert assign(other, subject, again.id, {b1: c1}).status_code == 200
    moved = desk.rows(
        "SELECT org_id::text, state FROM hub.topic_move WHERE topic_id = %s ORDER BY org_id = %s", subject, desk.org
    )
    assert moved == [(other.org, "running"), (desk.org, "done")]
    _drain(desk)
    assert stored(other, theirs[0])[1] == c1
    assert [stored(desk, task)[1] for task in ours] == [n1, n1]


def _unrecorded_archive(desk: Desk, status_id: str, successor: str) -> None:
    """An archive no move names (`test_topic_move_reconcile`): the previous hub code's write."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_catalog.set_config('agent_hub.moves_recorded', 'on', true)")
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
    """Both organizations name one topic ref, each with its own workflow and a task in a status of it. A's status is
    archived without a move (the previous code's write): the reconciliation records A's move alone, with A's status and
    A's admin, and B's topic none. Then B's status as well: B's own move, and the job moves each task to the successor
    of its own organization's archive."""
    flow, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    ours = _tasks(desk, subject, a1, 1)
    other = _other(desk)
    _same_topic(other, subject)
    theirs_flow, (b1, b2) = _flow(other)
    assert assign(other, subject, theirs_flow.id).status_code == 200
    theirs = _tasks(other, subject, b1, 1)
    _unrecorded_archive(desk, a1, a2)
    assert _reconciled(desk) == 1
    moved = desk.rows(
        "SELECT org_id::text, statuses::text[], requested_by::text FROM hub.topic_move WHERE topic_id = %s", subject
    )
    assert moved == [(desk.org, [a1], desk.scene.admin.id)]
    _unrecorded_archive(other, b1, b2)
    assert _reconciled(desk) == 1
    moved = desk.rows(
        "SELECT org_id::text, statuses::text[] FROM hub.topic_move WHERE topic_id = %s ORDER BY org_id = %s",
        subject,
        desk.org,
    )
    assert moved == [(other.org, [b1]), (desk.org, [a1])]
    _drain(desk)
    assert stored(desk, ours[0])[1] == a2
    assert stored(other, theirs[0])[1] == b2
    assert _reconciled(desk) == 0
