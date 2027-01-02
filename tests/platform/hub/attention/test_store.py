"""U-HUB-attention (store): the record follows every writer of its inputs in the writer's transaction - task and
session transitions, prompts, closing, operation registrations, outbox steps and the expiry job - with the rules of
`seq` and `since`, the `attention` frame for the workgroup's readers and the signal `task.attention` (ADR-076
sections 1, 2 and 4; KOR-39)."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.pq import TransactionStatus

import agent_hub
from agent_hub import signals
from agent_hub.attention import jobs, standstill, store
from agent_hub.attention import signals as attention_signals
from agent_hub.attention.derive import Attention, derive
from agent_hub.features import PULL_SUPERVISION, Switches
from agent_hub.http.timing import TimedConnection, TimedCursor
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions import prompts
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import Audience, MemoryPublisher, Published
from agent_hub.stream.sse import UNKNOWN, frame_wg
from agent_hub.supervision import jobs as supervision_jobs
from agent_hub.supervision import store as supervision_store
from tests.platform.hub.attention import test_inputs_timing
from tests.platform.hub.attention.support import Situation, attention_frames
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id

REFRESH_WAITS = 5
"""The most waits of a refresh that changes its records, fewer than the statements it sends."""
OWN_LINKS = re.compile(
    r"Subquery Scan on (\w+) .*(?:\n +Filter: .*)?\n +->  Limit .*"
    r"\n +->  Index Scan.* using pr_link_task_ended on .*\n +Index Cond: \(task_id = t\.id\)"
)
"""In a text plan, the alias of a subquery that is a limited read of the ended links of the task `t` itself."""


@pytest.fixture
def occasions() -> Iterator[list[dict[str, Any]]]:
    """Every `task.attention` signal (the discovered subscribers stay)."""
    seen: list[dict[str, Any]] = []

    def record(_name: str, ids: Mapping[str, Any]) -> None:
        seen.append({key: str(value) for key, value in ids.items()})

    found = {name: list(items) for name, items in signals.configure().items()}
    found.setdefault(store.SIGNAL, []).append(record)
    signals.configure(found)
    yield seen
    signals.configure()


def _state_at(situation: Situation, task: str) -> Any:
    return situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task)[0][0]


def test_a_new_task_waits_for_its_start_and_works_with_a_new_occasion(
    situation: Situation, published: MemoryPublisher
) -> None:
    task, session = situation.started()
    created = situation.record(task)
    assert created is not None
    assert (created.kind, created.seq, created.since) == (("pending", "starting"), 1, _state_at(situation, task))
    assert (created.ref_kind, created.ref_id, created.subagents_total, created.subagents_active) == (None, None, 0, 0)
    sent = attention_frames(published)
    assert sent[-1][0] == situation.desk.wg
    with situation.hub.pool.connection() as connection:
        assert sent[-1][1] == store.row_json(connection, task)
        assert store.row_json(connection, new_id()) is None
    situation.step(session, "working")
    working = situation.record(task)
    assert working is not None
    assert (working.kind, working.seq, working.since) == (("working", "working"), 2, situation.hub.clock())
    situation.step(session, "idle")
    done = situation.record(task)
    assert done is not None
    assert (done.kind, done.seq, done.since) == (("done", "idle"), 3, situation.hub.clock())


def test_a_question_needs_a_decision_until_the_next_prompt(
    situation: Situation, published: MemoryPublisher, occasions: list[dict[str, Any]]
) -> None:
    task, session = situation.working()
    operation = situation.ask(session)
    assert situation.kind(task) == ("working", "working")  # the agent still works: not yet a question
    situation.step(session, "idle")
    asked = situation.record(task)
    assert asked is not None
    assert (asked.kind, asked.ref_kind, asked.ref_id, asked.seq) == (
        ("needs_decision", "question"),
        "operation",
        operation,
        3,
    )
    assert asked.since == situation.hub.clock()
    assert occasions == [
        {
            "task_id": task,
            "org_id": situation.desk.org,
            "wg_id": situation.desk.wg,
            "owner_id": situation.scene.writer.id,
            "category": "needs_decision",
            "reason": "question",
            "seq": "3",
            "task_state": "idle",
        }
    ]
    assert attention_frames(published)[-1][1]["reason"] == "question"
    situation.prompt(task)  # the answer, in the transaction that stores the prompt
    answered = situation.record(task)
    assert answered is not None
    assert (answered.kind, answered.seq, answered.ref_id) == (("pending", "device"), 4, None)  # not taken yet
    assert len(occasions) == 1


def test_another_question_while_waiting_is_a_new_occasion_in_the_same_group(
    situation: Situation, occasions: list[dict[str, Any]]
) -> None:
    task, session = situation.working()
    situation.ask(session)
    situation.step(session, "idle")
    first = situation.record(task)
    approval = situation.ask(session, "human.approval")
    second = situation.record(task)
    assert first is not None
    assert second is not None
    assert (second.kind, second.ref_id, second.seq, second.since) == (
        ("needs_decision", "approval"),
        approval,
        first.seq + 1,
        situation.hub.clock(),  # its own beginning, not that of the question (ADR-4783)
    )
    assert second.since > first.since
    assert [item["reason"] for item in occasions] == ["question", "approval"]
    assert situation.refresh(task) is False  # the same derivation again changes nothing
    assert len(occasions) == 2


def test_a_question_stays_open_through_the_turns_the_platform_starts(
    situation: Situation, occasions: list[dict[str, Any]]
) -> None:
    """The case of 2026-12-14 (ADR-076 addendum 2026-12-14): the main session asked, went idle, and the platform woke it
    because a subagent's turn ended (`working` with `platform_prompt`); nobody had answered, so the question stays the
    task's open question while it works and after it went idle again, without a second notice."""
    task, session = situation.working()
    question = situation.ask(session)
    situation.step(session, "idle")
    asked = situation.record(task)
    assert asked is not None
    assert (asked.kind, asked.ref_id, asked.seq) == (("needs_decision", "question"), question, 3)
    situation.step(session, "working", prompts.PLATFORM_TURN)  # a subagent's finish wakes it
    working = situation.record(task)
    assert working == asked
    # a question of the turn it works in now shows once that turn ended; the open one stays until then
    approval = situation.ask(session, "human.approval")
    assert situation.record(task) == asked
    situation.step(session, "idle")
    again = situation.record(task)
    assert again is not None
    assert (again.kind, again.ref_id, again.seq, again.since) == (
        ("needs_decision", "approval"),
        approval,
        4,
        situation.hub.clock(),  # its own beginning, not that of the question (ADR-4783)
    )
    situation.step(session, "working", prompts.PLATFORM_TURN)
    situation.step(session, "idle")
    assert situation.record(task) == again
    assert [item["reason"] for item in occasions] == ["question", "approval"]  # once per question
    situation.prompt(task)  # the person's answer ends both
    assert situation.kind(task) == ("pending", "device")


def test_a_turn_a_person_typed_into_the_pane_answers_the_question(situation: Situation) -> None:
    task, session = situation.working()
    situation.ask(session)
    situation.step(session, "idle")
    assert situation.kind(task) == ("needs_decision", "question")
    situation.step(session, "working", prompts.TYPED_TURN)
    assert situation.kind(task) == ("working", "working")
    situation.step(session, "idle")
    assert situation.kind(task) == ("done", "idle")


def test_a_report_after_a_typed_answer_books_the_task(situation: Situation) -> None:
    """Review 1 of #1229: the record and the booking of a report read one definition of a person's input
    (`store.person_input`), so a report of the turn a person typed into the pane books the task once it ends."""
    task, session = situation.working()
    situation.ask(session)
    situation.step(session, "idle")
    situation.step(session, "working", prompts.TYPED_TURN)
    situation.succeeded(session, "task.complete")
    situation.step(session, "idle")
    assert situation.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("closed",)]
    assert situation.kind(task) == ("done", "closed")


def test_a_question_before_the_cut_off_counts_only_while_the_record_shows_it(
    situation: Situation, occasions: list[dict[str, Any]]
) -> None:
    """Review 1 of #1229: the migration 20261214195512_open_questions stored `asked_since` for every task with a record,
    so the deploy re-opens no question the earlier rule had closed and notifies nothing again; a question the record
    shows at the deploy stays until a person answers it."""
    task, session = situation.working()
    shown = situation.ask(session)
    situation.step(session, "idle")
    asked = situation.record(task)
    assert asked is not None
    other, other_session = situation.working()
    situation.ask(other_session)  # asked in the turn that works now: the record shows `working`
    situation.hub.clock.advance(1)
    situation.desk.execute("UPDATE hub.task_attention SET asked_since = %s", situation.hub.clock())
    situation.step(session, "working", prompts.PLATFORM_TURN)
    situation.step(session, "idle")
    assert situation.record(task) == asked
    assert asked.ref_id == shown
    situation.step(other_session, "idle")
    assert situation.kind(other) == ("done", "idle")
    assert [item["task_id"] for item in occasions] == [task]


def test_the_question_of_a_failed_main_session_stays_open_for_the_next_one(
    situation: Situation, occasions: list[dict[str, Any]]
) -> None:
    """A failure of the session's own work is `blocked/session_failed` without a question; with an open question the
    record keeps the question (a person's answer starts the next main session), also once a next main session of the
    task works - until a person answered."""
    task, session = situation.working()
    question = situation.ask(session)
    situation.step(session, "idle")
    asked = situation.record(task)
    situation.step(session, "failed", "oom")
    assert situation.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("failed",)]
    assert situation.record(task) == asked
    situation.hub.clock.advance(1)
    situation.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
        new_id(),
        task,
        situation.desk.org,
        situation.desk.wg,
        situation.scene.writer.id,
        situation.scene.device.id,
        situation.hub.clock(),
    )
    situation.desk.execute("UPDATE hub.task SET state = 'working' WHERE id = %s", task)
    stands = "SELECT stands_since IS NULL FROM hub.task_attention WHERE task_id = %s"
    assert situation.desk.rows(stands, task) == [(False,)]
    assert situation.refresh(task) is True  # only the standstill ended (ADR-4783): the next session works
    assert situation.desk.rows(stands, task) == [(True,)]
    assert situation.record(task) == asked
    assert situation.refresh(task) is False
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_id) == (("needs_decision", "question"), question)
    assert [item["reason"] for item in occasions] == ["question"]


def test_a_report_of_the_task_done_books_it_although_an_old_question_is_open(situation: Situation) -> None:
    """Nothing waits for the answer of a question recorded before ADR-2911: `task.complete` in a later turn books the
    task (`completion.agent_done`), and its record no longer shows the question."""
    task, session = situation.working()
    situation.ask(session)
    situation.step(session, "idle")
    situation.step(session, "working", prompts.PLATFORM_TURN)
    situation.succeeded(session, "task.complete")
    situation.step(session, "idle")  # the end of the turn, where `agent_done` would book it
    assert situation.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("closed",)]
    assert situation.kind(task) == ("done", "closed")


def test_a_question_asked_a_moment_before_working_is_reported_counts(situation: Situation) -> None:
    """The guest may report `working` only after the agent's first operation of the turn (HOT-09: the first prompt
    waits for the platform tools); the turn is bounded by the end of the previous one."""
    task, session = situation.started()
    situation.ask(session)
    situation.step(session, "working")
    situation.step(session, "idle")
    assert situation.kind(task) == ("needs_decision", "question")
    # the second turn: a question asked before its `working` is reported counts as well, the first one no longer
    situation.prompt(task)
    second = situation.ask(session)
    situation.step(session, "working")
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_id) == (("needs_decision", "question"), second)


def test_a_refused_operation_counts_until_the_same_type_succeeds(situation: Situation) -> None:
    task, session = situation.working()
    refused = situation.refused(session, "github.push", "github_not_connected")
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_kind, record.ref_id) == (
        ("needs_decision", "connection_missing"),
        "operation",
        refused,
    )
    situation.prompt(task)
    situation.step(session, "working")
    situation.refused(session, "github.push", "secret_detected")
    situation.succeeded(session, "github.push")
    situation.step(session, "idle")
    assert situation.kind(task) == ("done", "idle")


def test_the_newest_operation_that_matters_decides(situation: Situation) -> None:
    task, session = situation.working()
    situation.refused(session, "github.push", "github_not_connected")
    refused = situation.refused(session, "github.commit", "branch_protected")
    situation.refused(session, "github.commit", "no_changes")  # the agent's own business
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_id) == (("blocked", "operation_refused"), refused)


def test_an_open_question_comes_before_a_refused_operation(situation: Situation) -> None:
    task, session = situation.working()
    question = situation.ask(session)
    situation.refused(session, "github.commit", "branch_protected")
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_id) == (("needs_decision", "question"), question)


def test_running_operations_and_their_steps_refresh_the_record(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "github.comment")
    assert situation.kind(task) == ("working", "working")  # no machine is busy with it yet: the turn is the work
    situation.ops.step(operation, "executing")
    assert situation.kind(task) == ("working", "operation")
    situation.ops.finish(operation)
    assert situation.kind(task) == ("working", "working")
    waiting, _answer = situation.ops.decide(session, "github.comment")
    assert situation.kind(task) == ("working", "working")
    situation.hub.clock.advance(31 * 60)
    assert operation_jobs.expire(situation.hub.app.state.hub) == 1
    assert situation.ops.state(waiting) == "expired"
    assert situation.kind(task) == ("working", "working")


def test_subagents_are_counted_and_keep_the_task_running(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    record = situation.record(task)
    assert record is not None
    # a subagent that waits for its place is not active
    assert (record.kind, record.subagents_total, record.subagents_active) == (("working", "working"), 1, 0)
    situation.step(child, "working")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.subagents_total, record.subagents_active) == (("working", "working"), 1, 1)
    situation.step(session, "idle")
    assert situation.kind(task) == ("working", "subagents")
    situation.step(child, "idle")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.subagents_total, record.subagents_active) == (("done", "idle"), 1, 0)
    situation.step(child, "stopped")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.subagents_total, record.subagents_active) == (("done", "idle"), 1, 0)


def test_failed_tasks(situation: Situation, occasions: list[dict[str, Any]]) -> None:
    task, session = situation.working()
    situation.step(session, "failed", "budget_exceeded")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_kind, record.ref_id) == (("needs_decision", "credit_empty"), "session", session)
    other, other_session = situation.working()
    # a failure of the session's own work: one of the platform gets its automatic next attempt first (HOT-51)
    situation.step(other_session, "failed", "oom")
    assert situation.kind(other) == ("blocked", "session_failed")
    assert [(item["reason"], item["task_state"]) for item in occasions] == [
        ("credit_empty", "failed"),
        ("session_failed", "failed"),
    ]


def test_a_credit_stop_of_an_idle_session_needs_a_decision(situation: Situation) -> None:
    task, session = situation.working()
    situation.step(session, "idle", "budget_exceeded")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_kind, record.ref_id) == (("needs_decision", "credit_empty"), "session", session)


def test_scheduling_without_a_reachable_or_assigned_device(situation: Situation) -> None:
    situation.desk.offline(situation.scene.device)
    task = situation.desk.create(situation.scene.writer).json()["task"]["task_id"]
    record = situation.record(task)
    assert record is not None
    # the answer left the task queued (`pending`); the scheduler placed after it and found no device (ADR-2431)
    assert (record.kind, record.seq) == (("blocked", "device_unreachable"), 2)
    situation.desk.execute(
        "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE wg_id = %s", situation.desk.wg
    )
    assert situation.refresh(task) is True
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_kind, record.seq) == (("needs_decision", "device_missing"), None, 3)


def test_closing_and_reopening(situation: Situation, published: MemoryPublisher) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.step(child, "working")
    situation.hub.clock.advance(1)
    response = situation.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    closed = situation.record(task)
    assert closed is not None
    # the close sends its subagent to its end (`stopping`), which is no work (ADR-4759)
    assert situation.desk.rows("SELECT state FROM hub.session WHERE id = %s", child) == [("stopping",)]
    assert (closed.kind, closed.seq, closed.subagents_active) == (("done", "closed"), 3, 0)
    published.clear()
    situation.step(session, "stopped")
    situation.step(child, "stopped")
    assert situation.record(task) == closed
    assert attention_frames(published) == []  # nothing of the record changed
    situation.prompt(task)
    reopened = situation.record(task)
    assert reopened is not None
    assert (reopened.category, reopened.seq) == ("pending", 4)
    assert situation.ops.state(operation) == "accepted"


def test_a_refresh_of_closed_tasks_reads_only_what_their_records_need(situation: Situation) -> None:
    """`read_closed_all` gives a closed task the record, the counters of its subagents and the time of its last state
    change that the full read gives (`read_inputs_all`), and reads a task that is not closed in full; `refresh_all`
    with `closed` stores the same record."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    _operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.step(child, "working")
    response = situation.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    other, _session = situation.working()
    ids = [UUID(task), UUID(other)]
    # what the close left, a subagent on its way to its end, and one that still works, as between the close and the
    # stop of the sessions in one transaction
    for state, active in (("stopping", 0), ("working", 1), ("stopping", 0)):
        situation.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, child)
        with situation.hub.pool.connection() as connection:
            light = store.read_closed_all(connection, ids, situation.hub.clock())
            full = store.read_inputs_all(connection, ids, situation.hub.clock())
        assert light[UUID(other)] == full[UUID(other)]
        closed, read = light[UUID(task)], full[UUID(task)]
        assert (derive(closed.inputs), closed.subagents_total, closed.subagents_active, closed.state_at) == (
            derive(read.inputs),
            read.subagents_total,
            read.subagents_active,
            read.state_at,
        )
        assert (derive(closed.inputs), closed.subagents_total, closed.subagents_active) == (
            Attention("done", "closed"),
            1,
            active,
        )
    before = situation.record(task)
    with situation.hub.pool.connection() as connection, connection.transaction():
        changed = store.refresh_all(connection, ids, situation.hub.clock(), Effects(), closed=True)
    assert UUID(task) not in changed  # nothing of the closed task's record changed
    assert situation.record(task) == before


def test_a_refresh_waits_a_few_times_whatever_it_reads(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh runs under the audit lock, which every writer of the hub waits for: outside a pipeline each of its
    statements is a wait of its own. Every statement goes out in pipeline mode, and a task that goes idle, which reads
    the most, waits for its rows, for the reads that follow them, for the written record and at the pipeline's end
    (`TimedConnection._timed_wait`), several tasks as often as one. In the caller's pipeline it opens none, and the
    caller's goes on."""
    watched: list[Any] = []
    waits: list[Any] = []
    sent: list[bool] = []
    wait, execute = TimedConnection._timed_wait, TimedCursor.execute

    def waited(connection: Any, *args: Any, **kwargs: Any) -> Any:
        if connection in watched:
            waits.append(connection)
        return wait(connection, *args, **kwargs)

    def executed(cursor: TimedCursor, query: Any, *args: Any, **kwargs: Any) -> TimedCursor:
        if cursor.connection in watched:
            sent.append(bool(cursor.connection.pgconn.pipeline_status))
        return execute(cursor, query, *args, **kwargs)

    def idle() -> str:
        task, session = situation.working()
        situation.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
        situation.desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
        return task

    one, several, within = [idle()], [idle() for _ in range(4)], [idle()]
    monkeypatch.setattr(TimedConnection, "_timed_wait", waited)
    monkeypatch.setattr(TimedCursor, "execute", executed)
    found = []
    for tasks in (one, several):
        waits.clear()
        sent.clear()
        with situation.hub.pool.connection() as connection, connection.transaction():
            watched.append(connection)
            changed = store.refresh_all(connection, tasks, situation.hub.clock(), Effects())
            watched.clear()
            assert changed == {UUID(task) for task in tasks}
            assert not connection.pgconn.pipeline_status
        assert len(sent) > REFRESH_WAITS, sent
        assert all(sent), sent
        found.append(len(waits))
    assert 0 < found[0] == found[1] <= REFRESH_WAITS
    with situation.hub.pool.connection() as connection, connection.transaction(), connection.pipeline():
        assert store.refresh_all(connection, within, situation.hub.clock(), Effects()) == {UUID(within[0])}
        assert connection.pgconn.pipeline_status
    for task in (*one, *several, *within):
        assert situation.kind(task) == ("done", "idle")


def test_an_unknown_task_has_no_record(situation: Situation) -> None:
    assert situation.refresh(new_id()) is False
    assert situation.desk.rows("SELECT count(*) FROM hub.task_attention") == [(0,)]


def test_a_lost_row_is_derived_again_with_its_task_state_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.step(session, "idle")
    situation.desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", task)
    situation.hub.clock.advance(60)
    assert situation.refresh(task) is True
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.seq, record.since) == (("done", "idle"), 1, _state_at(situation, task))


def test_concurrent_refreshes_of_one_task_serialize_on_the_row(situation: Situation) -> None:
    task, session = situation.working()
    situation.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    situation.desk.execute("UPDATE hub.task SET state = 'idle' WHERE id = %s", task)
    results: list[bool] = []
    pid: list[int] = []
    hub = situation.hub
    with hub.pool.connection() as first, first.transaction():
        assert store.refresh(first, task, hub.clock(), Effects()) is True

        def second() -> None:
            with hub.pool.connection() as connection, connection.transaction():
                pid.append(connection.info.backend_pid)
                results.append(store.refresh(connection, task, hub.clock(), Effects()))

        thread = threading.Thread(target=second)
        thread.start()
        # the first commits as soon as the second waits for its lock (`pg_locks`), not after a fixed sleep that made
        # the waiting statement a hub statement over the budget (`tests/platform/hub/statement_budget.py`)
        deadline = time.monotonic() + 10
        with hub.pool.connection() as probe:
            while (
                not pid
                or probe.execute("SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted", pid).fetchone() is None
            ):
                assert time.monotonic() < deadline, "the second refresh never waited for the first one's lock"
                time.sleep(0.002)
        assert results == []  # waits for the first transaction
    thread.join(timeout=10)
    assert results == [False]  # derives from the committed state: nothing left to change
    record = situation.record(task)
    assert record is not None
    # the start (`pending`), the work and the end of the turn: the second refresh adds none
    assert (record.kind, record.seq) == (("done", "idle"), 3)


def test_the_inputs_of_a_record_are_read_without_compilation(situation: Situation) -> None:
    """The estimate of the statement passes the limits of the JIT compilation by a part most tasks never read, and the
    compilation took about two seconds under the audit lock: every way that reads the inputs turns it off first. The
    rehearsal alone does not: its transaction begins without it (`agent_hub.operations.rehearsal.BEGIN`)."""
    task, _session = situation.working()
    hub, key = situation.hub, UUID(task)
    ways: dict[str, Callable[[Any], object]] = {
        "refresh": lambda connection: store.refresh(connection, task, hub.clock(), Effects()),
        "moved": lambda connection: store.moved(connection, [key], hub.clock()),
        "read": lambda connection: store.read_inputs_all(connection, [key], hub.clock()),
    }
    for name, way in ways.items():
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL jit = on")
            way(connection)
            assert connection.execute("SHOW jit").fetchone() == ("off",), name


def _watched_reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bool, str]]:
    """Of every read of the inputs on a connection of the hub's pool from now on: whether a transaction was open, and
    the setting `jit` the server had just before the statement."""
    begins = store._INPUTS_ALL.partition("{")[0]
    reads: list[tuple[bool, str]] = []
    execute = TimedCursor.execute

    def watched(cursor: TimedCursor, query: Any, *args: Any, **kwargs: Any) -> TimedCursor:
        if isinstance(query, str) and query.startswith(begins):
            connection = cursor.connection
            # without autocommit the statement itself opens the transaction when none is open yet
            inside = not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE
            # a plain cursor: the question is the test's own, no statement of the hub
            found = psycopg.Cursor(connection).execute("SHOW jit").fetchone()
            assert found is not None
            reads.append((inside, str(found[0])))
        return execute(cursor, query, *args, **kwargs)

    monkeypatch.setattr(TimedCursor, "execute", watched)
    return reads


def test_every_reader_of_the_inputs_has_a_transaction_without_compilation(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pulls.NO_JIT` holds for the transaction alone: in autocommit it ends before the statement it is for. The writers
    of a task, each job that reads the inputs and the supervision, run as the hub runs them, have both the transaction
    and the setting when the statement is sent. `test_inputs_timing.py` measures the reads that way. A job that looks
    for its tasks itself gets one right before it runs: the scheduler's pass after a new task derives the record of
    every waiting one, so a task inserted earlier may have nothing left to read."""
    context = situation.hub.app.state.hub
    wg, owner = situation.desk.wg, situation.scene.writer.id
    task, session = situation.working()
    key = UUID(task)
    monkeypatch.setattr(supervision_store, "candidates", lambda *_args: [key])
    monkeypatch.setattr(supervision_jobs, "_after", [supervision_store.FIRST])
    supervised = SimpleNamespace(
        pool=context.pool,
        clock=context.clock,
        config=SimpleNamespace(features=Switches("dev", frozenset({PULL_SUPERVISION}))),
    )

    def backfill() -> None:
        situation.insert_task(wg, owner)  # without a record
        jobs.backfill(context)

    def recheck() -> None:
        situation.insert_task(wg, owner, state="scheduling")  # waits for a device
        jobs.recheck(context)

    def standstill_count() -> None:
        underived = situation.insert_task(wg, owner)
        # a record without a next step of the hub (`hub_next`)
        situation.insert_record(underived, wg, owner, ("working", "working"), situation.hub.clock())
        standstill.count(context)

    ways: dict[str, Callable[[], object]] = {
        "a new task": situation.working,
        "a transition": lambda: situation.step(session, "idle"),
        "a prompt": lambda: situation.prompt(task),
        "attention.backfill": backfill,
        "attention.recheck": recheck,
        "the events of the pull requests": lambda: jobs.follow(context, [key]),
        "the signals": lambda: attention_signals.follow(context, [key]),
        "attention.standstill": standstill_count,
        "supervision.sweep": lambda: supervision_jobs.sweep(supervised),
    }
    reads = _watched_reads(monkeypatch)
    for name, way in ways.items():
        reads.clear()
        way()
        assert reads, f"{name} read no inputs"
        assert set(reads) == {(True, "off")}, name


def test_no_module_with_an_autocommit_connection_reads_the_inputs() -> None:
    """The readers the test above does not run: a module that opens a connection in autocommit, where `pulls.NO_JIT`
    would be lost, imports nothing of the attention area. One that needs both hands the read a transaction and is
    named here with it."""
    root = Path(agent_hub.__file__).parent
    autocommit = re.compile(r'autocommit ?= ?True|"autocommit": True|\bsingle\(')
    attention = re.compile(r"(?:from|import) agent_hub\.attention\b|from agent_hub import [^\n]*\battention\b")
    texts = {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8") for path in root.rglob("*.py")}
    opening = {name for name, text in texts.items() if autocommit.search(text)}
    reading = {name for name, text in texts.items() if attention.search(text)}
    # both searches find what they are for
    assert "db/pool.py" in opening
    assert {"supervision/facts.py", "sessions/taskstate.py"} <= reading
    assert sorted(opening & reading) == []


def test_a_sequential_scan_is_found_by_the_whole_name_of_its_table(migrated_db: HubDatabase) -> None:
    """Real plans of the server: each listed table is found alone, with an alias and without one, also where its name is
    the beginning of another one's, and a table that is not listed is not found as one whose name begins it."""
    with migrated_db.admin() as admin:
        for setting in ("enable_indexscan", "enable_indexonlyscan", "enable_bitmapscan"):
            admin.execute(f"SET {setting} = off")
        for table in (*test_inputs_timing.SCANNED, "pr_link_pull"):
            for alias in ("", " x"):
                rows = admin.execute(f"EXPLAIN SELECT * FROM hub.{table}{alias}").fetchall()
                plan = "\n".join(str(line) for (line,) in rows)
                assert f"Seq Scan on {table}" in plan, plan
                expected = [table] if table in test_inputs_timing.SCANNED else []
                assert test_inputs_timing.scanned(plan) == expected, plan


def test_the_inputs_of_a_task_are_read_beside_many_rows_of_another_one(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another task holds 20,000 links, a watch row of each and as many operations. Whether the planner knows the task
    or not (its custom and its generic plan), the statement finds an open link, one that is not closed and a running
    operation by the indexes that lead with the task and scans none of these tables (`test_inputs_timing.scanned`).
    The other task's rows are never read as this task's."""
    monkeypatch.setattr(test_inputs_timing, "ROWS", 20_000)
    task, other = test_inputs_timing._seed(migrated_db)
    now = datetime.now(UTC)
    query, _params = store._inputs_query([task], now)
    numbered = query.replace("%(tasks)s", "$1").replace("%(now)s", "$2").replace("%%", "%")
    with migrated_db.admin() as admin:
        admin.execute(f"VACUUM (ANALYZE) {', '.join(test_inputs_timing.SEEDED)}")
        admin.execute(f"PREPARE inputs AS {numbered}", prepare=False)
        for mode in ("force_custom_plan", "force_generic_plan"):
            admin.execute(f"SET plan_cache_mode = {mode}")
            found = psycopg.ClientCursor(admin).execute("EXPLAIN EXECUTE inputs(%s, %s)", ([task], now)).fetchall()
            plan = "\n".join(str(line) for (line,) in found)
            assert not test_inputs_timing.scanned(plan), (mode, plan)
            # the links whose merge the hub booked while their review facts are missing (`obligations.FACTS_PENDING`, at
            # most `completion.CLOSES_LINKS` of the task) name their task themselves: only the alias of a subquery the
            # plan reads from the task's own links
            own_links = OWN_LINKS.findall(plan)
            for index in ("pr_link_task_open", "pr_link_task_kept", "pr_link_task_ended", "operation_task_running"):
                # an index named without this condition would be walked over the rows of every task
                keys = {key.strip() for scan, key in pairwise(plan.splitlines()) if index in scan}
                if index == "operation_task_running":
                    # an instruction to a subagent of the task is found through that subagent (ADR-4686)
                    keys.discard("Index Cond: (task_id = c.task_id)")
                    # what still runs in the task of such a link (`pending.pending_sql`)
                    keys -= {f"Index Cond: (task_id = {alias}.task_id)" for alias in own_links}
                assert keys == {"Index Cond: (task_id = t.id)"}, (mode, index, plan)
        with admin.transaction():
            reads = store.read_inputs_all(admin, [task, other], now)
    # no link of the other task is named, so nothing is known of its pull requests
    assert (reads[task].inputs.pull, reads[task].inputs.operation_running) == (None, False)
    assert (reads[other].inputs.pull, reads[other].inputs.operation_running) == ("pull_unread", True)


def test_a_connection_keeps_the_plan_of_the_inputs_from_its_first_refresh_on(hub_pool: Any) -> None:
    """A connection nobody prepared (opened after a restart of the database) plans the statement once, not in each of
    its first five refreshes under the audit lock; both forms of it, of an open task and of a closed one. Without
    `prepare` the server holds neither after the first use."""
    kept = "SELECT generic_plans, custom_plans FROM pg_prepared_statements WHERE statement LIKE %s"
    now = datetime.now(UTC)
    unknown = [UUID(int=1)]
    for query, params in (store._inputs_query(unknown, now), (store._CLOSED_INPUTS, (unknown,))):
        with hub_pool.connection() as connection, connection.transaction():
            for uses in (1, 2):
                assert store._send_inputs(connection, query, params).fetchall() == []
                # the text before its first parameter
                found = connection.execute(kept, (query[:30] + "%",), prepare=False).fetchall()
                assert found == [(uses, 0)]


def test_an_attention_frame_reaches_only_the_readers_of_its_workgroup() -> None:
    org, wg = UUID(int=5), UUID(int=6)
    with_wg = Published(Audience("org", org), store.FRAME, {"task_id": str(UUID(int=7))}, wg_id=wg)
    assert frame_wg(with_wg) == wg
    assert frame_wg(Published(Audience("org", org), store.FRAME, {"task_id": str(UUID(int=7))})) == UNKNOWN


@pytest.mark.parametrize("op_type", ["human.question", "human.approval"])
def test_a_subagent_cannot_ask_a_person_and_its_refusal_is_not_the_main_sessions(
    situation: Situation, op_type: str
) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.hub.clock.advance(1)
    asked, refusal = situation.ops.decide(child, op_type)
    assert refusal == {"state": "denied", "error_code": "rights_denied"}
    assert situation.ops.audit(asked)[-1][:2] == ("operation.denied", "denied")
    situation.step(child, "stopped")
    situation.step(session, "idle")
    assert situation.kind(task) == ("done", "idle")
