"""U-HUB-workflows (ADR-906 section 12, invariant 6; inventory V-PR2190-b): the reconciliation of the job
`workflows.moves` (`moves.reconcile`) and what a change of a topic's workflow keeps for it (`store.put_topic_workflow`).

A task may hold a status that is no live status of its topic's workflow and that no move names: a write of the previous
hub code during a rolling deploy, which knows no `hub.topic_move` (an archive, another workflow for a topic), or a task
written under the previous trigger that committed after the migration recorded the moves. The database records no move
for such a write. The job finds it instead: it goes round every topic, a bounded number per pass, each in a transaction
of its own, and records the move of every such status (its cursor in `hub.topic_move_scan`; it never ends, it starts
again). A change of the topic's workflow does not look for such a status - it probes only the live statuses of its old
workflow and those of the topic's move (`moves.held_of`) -, but it carries the successor of every status the old mapping
names and of every archived status of the old workflow into the new mapping, so the status ends there once the
reconciliation recorded its move. Going back to a workflow such a status belongs to is taken (the limit of the rollout,
ADR-906 section 12, point 2).

The previous code's writes are written here as it writes them: the same rows, no `hub.topic_move` (`_old_code`);
`_unrecorded` writes such a row in a transaction of its own as well, for a status no move names whoever wrote it."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import pytest

from agent_hub.workflows import moves
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import assign, audited, refusal, topic
from tests.platform.hub.workflows.test_topic_move import (
    _changed,
    _context,
    _drain,
    _flow,
    _held,
    _read,
    _row,
    _statements,
    _tasks,
    _unannounced,
)


def _old_code(desk: Desk, query: str, *params: object) -> None:
    """A write as the previous hub code makes it during a rolling deploy: the same row, no `hub.topic_move`."""
    desk.execute(query, *params)


def _unrecorded(desk: Desk, query: str, *params: object) -> None:
    """A write that leaves a status no move names (module docstring)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(query, params)


def _archive(desk: Desk, status: str, successor: str, write: Any = _unrecorded) -> None:
    write(
        desk,
        "UPDATE hub.workflow_status SET archived_at = %s, archived_by = %s, move_to = %s WHERE id = %s",
        desk.hub.clock(),
        desk.scene.admin.id,
        successor,
        status,
    )


def _old_workflow(desk: Desk, subject: str, workflow: str, mapping: dict[str, str], write: Any = _old_code) -> None:
    """The previous code gives `subject` another workflow."""
    pairs = ", ".join(f'"{source}": "{target}"' for source, target in mapping.items())
    write(
        desk,
        "UPDATE hub.topic_workflow SET workflow_id = %s, mapping = %s::jsonb, updated_by = %s, updated_at = %s"
        " WHERE topic_id = %s AND org_id = %s",
        workflow,
        "{" + pairs + "}",
        desk.scene.admin.id,
        desk.hub.clock(),
        subject,
        desk.org,
    )


def _moves(desk: Desk) -> list[Any]:
    return desk.rows("SELECT topic_id::text, state, statuses::text[] FROM hub.topic_move ORDER BY topic_id")


def _cursor(desk: Desk) -> tuple[str, str] | None:
    found = desk.rows("SELECT org_id::text, topic_id::text FROM hub.topic_move_scan")
    return None if not found or found[0][1] is None else (found[0][0], found[0][1])


def _round(desk: Desk) -> int:
    """Passes of the reconciliation until it went round every topic once: the moves it recorded."""
    recorded = moves.reconcile(_context(desk))
    for _ in range(1000):
        if _cursor(desk) is None:
            return recorded
        recorded += moves.reconcile(_context(desk))
    raise AssertionError("the reconciliation did not go round")


def _settle(desk: Desk) -> None:
    """Move and reconcile until a round after the moves finds nothing left."""
    for _ in range(20):
        _drain(desk)
        if not _round(desk):
            return
    raise AssertionError("the reconciliation did not settle")


def _topics(desk: Desk, count: int) -> tuple[list[str], str, str]:
    """`count` topics of one workflow, each with one task in its first status: the topics in the order the
    reconciliation goes round them (the key of `hub.topic_workflow`), and the workflow's two statuses."""
    flow, (a1, a2) = _flow(desk)
    made = [topic(desk) for _ in range(count)]
    for subject in made:
        assert assign(desk, subject, flow.id).status_code == 200
        _tasks(desk, subject, a1, 1)
    ordered = [row[0] for row in desk.rows("SELECT topic_id::text FROM hub.topic_workflow ORDER BY org_id, topic_id")]
    assert sorted(ordered) == sorted(made)
    return ordered, a1, a2


# ------------------------------------------------------------------------------------------------ the reconciliation


def test_a_status_no_move_names_is_found_by_the_reconciliation_and_moved(desk: Desk) -> None:
    flow, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    _archive(desk, a1, a2)
    assert _moves(desk) == []
    assert moves.reconcile(_context(desk)) == 1
    assert _row(desk, subject) == ("running", 0, None, 1, desk.scene.admin.id)
    assert _moves(desk) == [(subject, "running", [a1])]
    _drain(desk)
    assert _held(desk, tasks) == [a2, a2]
    rows = [row for row in audited(desk, "task.fields") if row[2] in tasks and row[3].get("cause")]
    assert {row[3]["cause"] for row in rows} == {"status_archived"}
    # nothing is left: the next round records nothing
    assert _round(desk) == 0
    assert _unannounced(desk) == []


def test_the_reconciliation_reads_a_topic_one_status_at_a_time(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reconciliation reads the statuses a topic's tasks hold without a skip scan (ADR-1191: every statement of the
    hub within the maximum): a skip scan steps in one statement over the dead index entries of every status the topic's
    tasks left - a move of the previous hub code during the rollout leaves them until vacuum, and its first read of
    90,000 of them took 130.3 ms with a cold cache (inventory M-PR2190). It probes each status of the organization that
    is no live one of the topic's workflow, one statement per status (`moves.PROBE_SQL`), and records what it found."""
    flow, (a1, a2) = _flow(desk)
    _flow(desk)  # another workflow of the organization: its two statuses are candidates as well
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    _tasks(desk, subject, a1, 2)
    _archive(desk, a1, a2)
    sent = _statements(monkeypatch)
    assert moves.reconcile(_context(desk)) == 1
    monkeypatch.undo()
    assert not [query for query in sent if "WITH RECURSIVE" in query]
    probes = [query for query in sent if query == moves.PROBE_SQL]
    # one each for the archived a1 and the other workflow's two statuses, at least
    assert len(probes) >= 3, sent
    assert _moves(desk) == [(subject, "running", [a1])]
    _drain(desk)
    assert _round(desk) == 0
    held = {row[0] for row in desk.rows("SELECT status_id::text FROM hub.task WHERE topic_id = %s", subject)}
    assert held == {a2}


def test_the_reconciliation_goes_round_in_bounded_passes_and_starts_again(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two topics per pass: the first pass looks at the first two topics and keeps its place, the second at the third
    and starts again; a status no move names that appears behind the place is found when the job comes round again."""
    monkeypatch.setattr(moves, "SCAN_TOPICS", 2)
    ordered, a1, a2 = _topics(desk, 3)
    assert moves.reconcile(_context(desk)) == 0
    assert _cursor(desk) == (desk.org, ordered[1])
    _archive(desk, a1, a2)
    assert moves.reconcile(_context(desk)) == 1
    assert _cursor(desk) is None
    assert [row[0] for row in _moves(desk)] == [ordered[2]]
    assert moves.reconcile(_context(desk)) == 2
    assert _cursor(desk) == (desk.org, ordered[1])
    assert sorted(row[0] for row in _moves(desk)) == sorted(ordered)
    assert moves.reconcile(_context(desk)) == 0
    assert _cursor(desk) is None


def test_a_lock_failure_in_a_pass_loses_no_topic(desk: Desk) -> None:
    """The second topic's row is held by another transaction longer than the pass waits (`ROW_LOCK_WAIT_MS`): the pass
    keeps the first topic's move, stops before the second and keeps its place; the next pass starts with the second."""
    ordered, a1, a2 = _topics(desk, 3)
    _archive(desk, a1, a2)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute(
            "SELECT 1 FROM hub.topic_workflow WHERE org_id = %s AND topic_id = %s FOR UPDATE", (desk.org, ordered[1])
        )
        assert moves.reconcile(_context(desk)) == 1
    assert _cursor(desk) == (desk.org, ordered[0])
    assert [row[0] for row in _moves(desk)] == [ordered[0]]
    assert moves.reconcile(_context(desk)) == 2
    assert sorted(row[0] for row in _moves(desk)) == sorted(ordered)
    _drain(desk)
    assert {row[0] for row in desk.rows("SELECT status_id::text FROM hub.task WHERE status_id IS NOT NULL")} == {a2}


def test_a_pass_records_no_move_beside_a_configuration_write_in_flight(desk: Desk) -> None:
    """The archive of A1 is taken back in a transaction that has not committed yet; it holds the workflow's row
    `FOR UPDATE`, as every write that changes where a task of the topic goes does (`store.put_workflow`). The pass reads
    the topic's configuration only under its rows `FOR SHARE`, as a step does (`moves._hold_configuration`): it waits
    for the write no longer than `ROW_LOCK_WAIT_MS`, records nothing from the configuration the write replaces and
    keeps its place; after the commit A1 is live again and the next round records no move of it."""
    ordered, a1, a2 = _topics(desk, 1)
    ((flow,),) = desk.rows("SELECT workflow_id FROM hub.workflow_status WHERE id = %s", a1)
    _archive(desk, a1, a2)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.workflow WHERE id = %s FOR UPDATE", (flow,))
        holder.execute(
            "UPDATE hub.workflow_status SET archived_at = NULL, archived_by = NULL, move_to = NULL WHERE id = %s", (a1,)
        )
        assert moves.reconcile(_context(desk)) == 0
        assert _moves(desk) == []
        assert _cursor(desk) is None
    assert _round(desk) == 0
    assert _moves(desk) == []
    assert desk.rows("SELECT status_id::text FROM hub.task WHERE topic_id = %s", ordered[0]) == [(a1,)]


def test_an_error_no_pass_expects_ends_the_pass_before_its_topic_and_logs_only_its_kind(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The first topic of a pass fails with an error that is no lock wait (a defect): the pass records nothing, keeps
    its place where the pass before left it, and logs the error's kind, never its text; the next pass looks at that
    topic again."""
    monkeypatch.setattr(moves, "SCAN_TOPICS", 1)
    ordered, a1, a2 = _topics(desk, 2)
    assert moves.reconcile(_context(desk)) == 0
    assert _cursor(desk) == (desk.org, ordered[0])
    _archive(desk, a1, a2)

    class Broken:
        def __init__(self, _pool: Any) -> None:
            pass

        def __enter__(self) -> Any:
            raise RuntimeError("the text of the defect")

        def __exit__(self, *_args: object) -> None:
            return None

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR, logger=moves.LOG.name):
        patched.setattr(moves, "transaction", Broken)
        assert moves.reconcile(_context(desk)) == 0
    assert "the reconciliation of a topic failed with RuntimeError" in caplog.text
    assert "the text of the defect" not in caplog.text
    assert _cursor(desk) == (desk.org, ordered[0])
    assert _moves(desk) == []
    assert moves.reconcile(_context(desk)) == 1
    assert [row[0] for row in _moves(desk)] == [ordered[1]]


def test_a_topic_that_keeps_failing_is_passed_over_and_its_round_does_not_settle(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The first topic fails in every pass (a defect of its data): after `FAILURES_MAX` passes in a row that failed at
    it, the next pass passes over it - logging the IDs of the topic and its organization - and goes on, so one topic
    never stops the round for every other. A round that passed over a topic does not settle (`settled_at`): no move
    reads as `reconciled` and no archive of the previous code is taken back by it; the next round looks at the topic
    again, and settles once it could."""
    ordered, a1, a2 = _topics(desk, 2)
    _archive(desk, a1, a2)
    held = moves.held

    def failing(connection: Any, org: UUID, subject: UUID) -> list[UUID]:
        if str(subject) == ordered[0]:
            raise RuntimeError("a defect of the topic")
        return held(connection, org, subject)

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR, logger=moves.LOG.name):
        patched.setattr(moves, "held", failing)
        for _ in range(moves.FAILURES_MAX):
            assert moves.reconcile(_context(desk)) == 0
            assert _moves(desk) == []
        assert moves.reconcile(_context(desk)) == 1
        assert [row[0] for row in _moves(desk)] == [ordered[1]]
        assert f"passes over the topic {ordered[0]} of the organization {desk.org}" in caplog.text
        assert "a defect of the topic" not in caplog.text
        assert desk.rows("SELECT settled_at FROM hub.topic_move_scan") == [(None,)]
    assert _round(desk) == 1
    assert sorted(row[0] for row in _moves(desk)) == sorted(ordered)
    ((settled,),) = desk.rows("SELECT settled_at FROM hub.topic_move_scan")
    assert settled is not None


def test_a_place_the_pass_could_not_keep_is_looked_at_again_and_records_nothing_twice(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another transaction holds the place of the round longer than a pass waits: the pass records the move of its
    topic, logs that its place was not kept and leaves it where it was; the next pass looks at the same topic again,
    which records nothing twice, and moves on."""
    monkeypatch.setattr(moves, "SCAN_TOPICS", 1)
    ordered, a1, a2 = _topics(desk, 3)
    assert moves.reconcile(_context(desk)) == 0
    _archive(desk, a1, a2)
    with (
        desk.hub.pool.connection() as holder,
        holder.transaction(),
        caplog.at_level(logging.WARNING, logger=moves.LOG.name),
    ):
        holder.execute("SELECT 1 FROM hub.topic_move_scan WHERE id = 1 FOR UPDATE")
        assert moves.reconcile(_context(desk)) == 1
    assert "the place of the reconciliation was not kept" in caplog.text
    assert _cursor(desk) == (desk.org, ordered[0])
    assert [row[0] for row in _moves(desk)] == [ordered[1]]
    assert moves.reconcile(_context(desk)) == 0
    assert _cursor(desk) == (desk.org, ordered[1])
    assert [row[0] for row in _moves(desk)] == [ordered[1]]


# ------------------------------------------------------------------------------------------ what a change keeps


def test_a_change_before_the_reconciliation_keeps_the_successor_of_a_status_no_move_names(desk: Desk) -> None:
    """The topic's tasks hold A1, which no move names, after the topic was given B with `{A1: B2}`; before the job
    comes to the topic, an admin gives it C with `{B2: C2}`. The change records no move of A1 - it reads no status
    beyond the live ones of B and those of the topic's move -, but its mapping carries the old mapping's A1 to C2,
    not to the default status of the category, which A1 alone in C would read as; the reconciliation records the
    move."""
    old, (a1, _a2) = _flow(desk)
    new, (_b1, b2) = _flow(desk)
    third, (_c1, c2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    _old_workflow(desk, subject, new.id, {a1: b2}, write=_unrecorded)
    assert _moves(desk) == []
    answer = assign(desk, subject, third.id, {b2: c2})
    assert answer.status_code == 200, answer.text
    (mapping,) = desk.rows("SELECT mapping FROM hub.topic_workflow WHERE topic_id = %s", subject)[0]
    assert mapping[a1] == c2
    assert _moves(desk) == []
    _settle(desk)
    assert _moves(desk) == [(subject, "done", [])]
    assert _held(desk, tasks) == [c2, c2]


def test_going_back_to_a_workflow_whose_status_no_move_names_is_held_is_taken(desk: Desk) -> None:
    """The topic's tasks still hold A1 of its earlier workflow A, unnamed: giving the topic A back is taken - the change
    does not look for a status no move names - and the tasks keep A1, which is live again, so the reconciliation finds
    nothing to move (the limit of the rollout, ADR-906 section 12, point 2). Once a round recorded the move, going back
    is refused while a task waits, as for every move."""
    old, (a1, _a2) = _flow(desk)
    new, (b1, _b2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 1)
    _old_workflow(desk, subject, new.id, {a1: b1}, write=_unrecorded)
    back = assign(desk, subject, old.id)
    assert back.status_code == 200, back.text
    _settle(desk)
    assert _held(desk, tasks) == [a1]
    assert _moves(desk) == []


def test_the_read_tells_whether_a_round_has_looked_at_the_topic_since_its_move(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move's read names `reconciled`: whether a round of the reconciliation that began after the move's statuses
    were last added has gone over every topic - before that a task of the topic may still hold a status no move names
    (a write of the previous code). Not while the move runs nor right after its steps ended it (each pass of the job
    starts with a pass of the reconciliation, left out here, so the steps alone end the move); after a round; not again
    after a later change of the topic, until the next round."""
    subject, _tasks_moved, _new, own = _changed(desk, count=2)
    assert _read(desk, subject)["move"]["reconciled"] is False
    monkeypatch.setattr(moves, "reconcile", lambda _context: 0)
    _drain(desk)
    monkeypatch.undo()
    found = _read(desk, subject)["move"]
    assert (found["state"], found["reconciled"]) == ("done", False)
    _round(desk)
    found = _read(desk, subject)["move"]
    assert (found["state"], found["reconciled"]) == ("done", True)
    third, (c1, _c2) = _flow(desk)
    assert assign(desk, subject, third.id, {own[0]: c1}).status_code == 200
    assert _read(desk, subject)["move"]["reconciled"] is False
    _settle(desk)
    found = _read(desk, subject)["move"]
    assert (found["state"], found["reconciled"]) == ("done", True)


def test_an_archive_no_move_names_is_taken_back_only_after_the_round_looked_at_it(desk: Desk) -> None:
    """The previous code archives A1 of the topic's workflow and records no move: a task that holds A1 waits for a
    move no row names yet. Taking the archive back reads the moves (`store._waiting`), which name no task of A1, so it
    is refused `409 moving` as long as no round of the reconciliation that began after that archive went over every
    topic. The round records the move, the job moves the task to A2, and then the take-back is accepted: A1 is live
    again and the task keeps A2. An archive of this code records its moves itself and is taken back at once
    (`test_topic_move.test_a_status_whose_archive_is_taken_back_leaves_the_move`)."""
    flow, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 1)
    _archive(desk, a1, a2)
    assert _moves(desk) == []
    # the workflow as it was before the archive: A1 live again
    back = flow.put()
    assert refusal(back) == (409, "conflict", {"reason": "moving"}), back.text
    _settle(desk)
    assert _held(desk, tasks) == [a2]
    back = flow.put()
    assert back.status_code == 200, back.text
    assert _held(desk, tasks) == [a2]


# -------------------------------------- the previous code's changes: found by the reconciliation, no trigger needed


def test_a_change_of_the_previous_code_is_found_and_finished_by_the_job(desk: Desk) -> None:
    """No trigger records it: the reconciliation does, and the job moves the tasks by the mapping the previous code
    stored."""
    old, (a1, a2) = _flow(desk)
    new, own = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 3) + _tasks(desk, subject, a2, 1)
    _old_workflow(desk, subject, new.id, {a1: own[0]})
    assert _moves(desk) == []
    assert moves.reconcile(_context(desk)) == 1
    assert _row(desk, subject) == ("running", 0, None, 1, desk.scene.admin.id)
    assert sorted(_moves(desk)[0][2]) == sorted([a1, a2])
    assert _read(desk, subject)["move"]["pending"] == 4
    _settle(desk)
    # a1 by the mapping, a2 (unnamed) by the default status of its category
    held = _held(desk, tasks)
    assert held[:3] == [own[0]] * 3
    assert held[3] != a2
    assert _row(desk, subject)[0] == "done"
    rows = [row for row in audited(desk, "task.fields") if row[2] in tasks and row[3].get("cause")]
    assert sorted(row[2] for row in rows) == sorted(tasks)
    assert {row[3]["cause"] for row in rows} == {"workflow_change"}


def test_an_archive_of_the_previous_code_is_found_for_every_topic_that_holds_the_status(desk: Desk) -> None:
    flow, (a1, a2) = _flow(desk)
    holding, empty = topic(desk), topic(desk)
    for subject in (holding, empty):
        assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, holding, a1, 2)
    _archive(desk, a1, a2, write=_old_code)
    assert _moves(desk) == []
    _settle(desk)
    assert [row[0] for row in _moves(desk)] == [holding]
    assert _held(desk, tasks) == [a2, a2]
    rows = [row for row in audited(desk, "task.fields") if row[2] in tasks and row[3].get("cause")]
    assert {row[3]["cause"] for row in rows} == {"status_archived"}


def test_a_change_of_the_previous_code_after_a_move_of_the_new_code_takes_the_same_row(desk: Desk) -> None:
    subject, tasks, _new, own = _changed(desk, count=2)
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 2
    third, (c1, _c2) = _flow(desk)
    _old_workflow(desk, subject, third.id, {own[0]: c1})
    assert _row(desk, subject)[:4] == ("done", 0, None, 1)
    # the request's done move (generation 1) taken up again by the reconciliation under generation 2
    assert moves.reconcile(_context(desk)) == 1
    assert _row(desk, subject)[:4] == ("running", 0, None, 2)
    _settle(desk)
    assert _held(desk, tasks) == [c1, c1]


def test_a_change_of_the_previous_code_while_a_move_runs_is_finished_by_the_configuration_at_each_step(
    desk: Desk,
) -> None:
    """The previous code gives the topic a third workflow while the move of the new code still runs: the job moves
    every task by the configuration as it is at its step (the old code carries the mapping forward)."""
    old, (a1, _a2) = _flow(desk)
    new, own = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    assert assign(desk, subject, new.id, {a1: own[0]}).status_code == 200
    third, (c1, _c2) = _flow(desk)
    _old_workflow(desk, subject, third.id, {a1: c1, own[0]: c1})
    assert _row(desk, subject)[:4] == ("running", 0, None, 1)
    _settle(desk)
    assert _held(desk, tasks) == [c1, c1]


def test_a_return_of_the_previous_code_and_a_new_departure_lose_no_task(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new job moved the last tasks of A (its cursor stands on A, high, until its next probe finds A empty); the
    previous code gives the topic A again - no task holds A -, moves the tasks back into A, IDs below the cursor
    included, and gives the topic a third workflow before the job's next step. The move ends without them (they are
    below its cursor); the reconciliation then finds A held and named by no running move, and the job moves them."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    old, (a1, _a2) = _flow(desk)
    new, (b1, _b2) = _flow(desk)
    third, (c1, _c2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    assert assign(desk, subject, new.id, {a1: b1}).status_code == 200
    assert moves.run(_context(desk)) == 2
    assert desk.rows("SELECT cursor_status, cursor FROM hub.topic_move WHERE topic_id = %s", subject) == [
        (UUID(a1), max(UUID(task) for task in tasks))
    ]
    _old_workflow(desk, subject, old.id, {b1: a1})
    _old_code(desk, "UPDATE hub.task SET status_id = %s WHERE id = ANY(%s::uuid[])", a1, tasks)
    _old_workflow(desk, subject, third.id, {a1: c1})
    _settle(desk)
    assert _held(desk, tasks) == [c1, c1]
    assert _unannounced(desk) == []


def test_an_archive_taken_back_by_the_previous_code_and_archived_again_loses_no_task(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for an archive: the previous code takes the archive of A back after the job moved its last tasks,
    moves the tasks back into A and archives A again before the job's next step."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    flow, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    gone = next(item for item in flow.statuses if item["status_id"] == a1)
    gone["archived"], gone["move_to"] = True, a2
    response = flow.put()
    assert response.status_code == 200, response.text
    assert moves.run(_context(desk)) == 2
    assert desk.rows("SELECT cursor_status FROM hub.topic_move WHERE topic_id = %s", subject) == [(UUID(a1),)]
    _old_code(
        desk, "UPDATE hub.workflow_status SET archived_at = NULL, archived_by = NULL, move_to = NULL WHERE id = %s", a1
    )
    _old_code(desk, "UPDATE hub.task SET status_id = %s WHERE id = ANY(%s::uuid[])", a1, tasks)
    _archive(desk, a1, a2, write=_old_code)
    _settle(desk)
    assert _held(desk, tasks) == [a2, a2]
    assert _unannounced(desk) == []
