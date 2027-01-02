"""U-HUB-operations: the expiry job `operations.expire` with the fake clock (03-api.md section 12)."""

from __future__ import annotations

import time
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import store as attention
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import Job
from agent_hub.operations import jobs
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NO_IDENTITY, Ops


def _run(ops: Ops) -> int:
    return jobs.expire(ops.hub.app.state.hub)


def test_job_is_discovered() -> None:
    found = [job for job in concat_sequences(JOBS) if job.name == "operations.expire"]
    assert len(found) == 1
    assert isinstance(found[0], Job)
    assert found[0].run is jobs.expire


def test_accepted_without_executing_expires_after_30_minutes(
    ops: Ops, published: MemoryPublisher, op_signals: list[tuple[str, dict[str, Any]]]
) -> None:
    task, session = ops.session()
    waiting, _answer = ops.decide(session, dedupe="slow")
    running, _answer = ops.decide(session)
    ops.step(running, "executing")
    ops.hub.clock.advance(30 * 60 - 1)
    assert _run(ops) == 0
    ops.hub.clock.advance(1)
    published.clear()
    assert _run(ops) == 1
    now = ops.hub.clock()
    assert ops.operation(waiting)[:2] == ("expired", "timeout")
    assert ops.desk.rows("SELECT finished_at FROM hub.operation WHERE id = %s", waiting) == [(now,)]
    assert ops.transitions(waiting)[-1] == (3, "expired", "timeout", None)
    assert ops.slot_holder("slow") is None
    (audit,) = ops.audit(waiting)
    ((accepted,),) = ops.desk.rows("SELECT decided_at FROM hub.operation WHERE id = %s", waiting)
    assert audit[:4] == ("operation.expired", "failed", "hub", None)
    assert audit[4] == {
        "type": "github.comment",
        "error_code": "timeout",
        "duplicate_of": None,
        "local_check": None,
        **NO_IDENTITY,
        "accepted_at": format_time(accepted),
        "started_at": None,
    }
    contracts_registry().validate("audit/operation.expired.json", audit[4])
    sent = [dict(entry.data) for entry in published.items() if entry.frame == "operation"]
    assert [(frame["operation_id"], frame["state"]) for frame in sent] == [(waiting, "expired")]
    assert op_signals == [
        (
            "operation.finished",
            {
                "operation_id": waiting,
                "session_id": session,
                "task_id": task,
                "org_id": ops.desk.org,
                "type": "github.comment",
                "state": "expired",
            },
        )
    ]
    assert ops.state(running) == "executing"
    assert ops.decide(session, dedupe="slow")[1] == {"state": "accepted"}
    assert ops.step(waiting, "executing") == [(ops.outbox.position(), "rejected", "request_invalid")]
    assert ops.step(waiting, "expired", error_code="timeout")[0][1] == "ok"


def test_received_expires_after_10_minutes(ops: Ops) -> None:
    _task, session = ops.session()
    operation, _answer = ops.decide(session)
    ops.desk.execute(
        "UPDATE hub.operation SET state = 'received', decided_at = NULL, created_at = %s WHERE id = %s",
        ops.hub.clock() - timedelta(minutes=10) + timedelta(seconds=1),
        operation,
    )
    assert _run(ops) == 0
    ops.hub.clock.advance(1)
    assert _run(ops) == 1
    assert ops.operation(operation)[:2] == ("expired", "hub_unreachable")


def test_final_and_decided_states_never_expire(ops: Ops) -> None:
    _task, session = ops.session()
    done, _answer = ops.decide(session)
    ops.finish(done)
    ops.decide(session, local_check="rejected", error_code="params_invalid")
    ops.hub.clock.advance(7 * 86400)
    assert _run(ops) == 0


def test_expiry_runs_in_batches(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = ops.session()
    for _ in range(3):
        ops.decide(session)
    monkeypatch.setattr(jobs, "BATCH", 2)
    ops.hub.clock.advance(3600)
    assert _run(ops) == 3
    assert ops.desk.rows("SELECT state, count(*) FROM hub.operation GROUP BY state") == [("expired", 3)]


def test_a_batch_refreshes_the_records_of_its_tasks_together_and_each_once(
    ops: Ops, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every audited write of the hub waits while a batch holds the audit lock, so the attention records are derived
    after all expiries of the batch, not once per operation."""
    first, session = ops.session()
    second, other = ops.session()
    for owner in (session, session, other):
        ops.decide(owner)
    passes: list[set[UUID]] = []
    refresh_all = attention.refresh_all

    def counted(connection: Any, task_ids: Collection[UUID], now: datetime, effects: Any) -> set[UUID]:
        passes.append(set(task_ids))
        return refresh_all(connection, list(task_ids), now, effects)

    monkeypatch.setattr(attention, "refresh_all", counted)
    ops.hub.clock.advance(3600)
    published.clear()
    assert _run(ops) == 3
    tasks = {UUID(first), UUID(second)}
    assert passes == [tasks]
    # beside a turn the operation is part of that turn, so its expiry changes no record and sends none (ADR-4759)
    assert [entry for entry in published.items() if entry.frame == "attention"] == []
    kinds = ops.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = ANY(%s)", [*tasks])
    assert kinds == [("working", "working")] * 2


def _run_beside(ops: Ops, statement: str, *params: object) -> int:
    """A pass of the job while another transaction holds what `statement` locks; a pass that waits for it fails."""
    with ThreadPoolExecutor(1) as executor, ops.hub.pool.connection() as holder:
        with holder.transaction():
            holder.execute(statement, params)
            running = executor.submit(_run, ops)
            done, _waiting = wait([running], timeout=10)
        assert done, "the pass waited for the other transaction"
        return running.result()


def test_a_pass_without_an_overdue_operation_takes_no_audit_lock(ops: Ops) -> None:
    """ADR-1191: every audited writer waits for that lock, so the search runs before it."""
    _task, session = ops.session()
    operation, _answer = ops.decide(session)
    assert _run_beside(ops, "SELECT pg_advisory_xact_lock(%s)", AUDIT_LOCK) == 0
    assert ops.state(operation) == "accepted"


def test_a_pass_that_finds_the_audit_lock_held_leaves_the_rest_to_the_next(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-1191: no statement of the job waits for another writer of the audit chain."""
    _task, session = ops.session()
    operation, _answer = ops.decide(session)
    ops.hub.clock.advance(30 * 60)
    monkeypatch.setattr(jobs, "RETRY_SECONDS", 0.05)
    caplog.set_level("INFO", logger="agent_hub.operations")
    held = jobs.HELD
    assert _run_beside(ops, "SELECT pg_advisory_xact_lock(%s)", AUDIT_LOCK) == 0
    assert ops.state(operation) == "accepted"
    assert [record.getMessage() for record in caplog.records if record.name == "agent_hub.operations"] == [
        "metric agent_operations_expire_held_total"
    ]
    assert held + 1 == jobs.HELD
    assert _run(ops) == 1
    assert held + 1 == jobs.HELD
    assert ops.state(operation) == "expired"


def test_an_audit_lock_given_back_within_the_pass_is_tried_again(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = ops.session()
    operation, _answer = ops.decide(session)
    ops.hub.clock.advance(30 * 60)
    pauses: list[float] = []
    with ops.hub.pool.connection() as holder:
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))

        def give_back(seconds: float) -> None:
            pauses.append(seconds)
            holder.commit()

        monkeypatch.setattr(jobs, "time", SimpleNamespace(monotonic=time.monotonic, sleep=give_back))
        assert _run(ops) == 1
    assert pauses == [jobs.RETRY_PAUSE_SECONDS]
    assert ops.state(operation) == "expired"


def test_an_operation_that_starts_after_the_search_does_not_expire(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The search holds no lock, so the job reads the found operations again under the audit lock."""
    _task, session = ops.session()
    started, _answer = ops.decide(session)
    left, _answer = ops.decide(session)
    ops.hub.clock.advance(30 * 60)
    search = jobs._due

    def start_after_the_search(context: Any, now: datetime, skipped: Collection[UUID]) -> list[UUID]:
        found = search(context, now, skipped)
        assert {str(operation) for operation in found} == {started, left}
        ops.step(started, "executing")
        return found

    monkeypatch.setattr(jobs, "_due", start_after_the_search)
    assert _run(ops) == 1
    assert (ops.state(started), ops.state(left)) == ("executing", "expired")
    assert [row[1] for row in ops.transitions(started)][-1] == "executing"


def test_an_operation_another_transaction_holds_is_left_to_the_next_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The held operation is the oldest and fills a batch of its own: the pass neither waits for it nor ends or repeats
    on it, and expires the others."""
    _task, session = ops.session()
    held, _answer = ops.decide(session)
    ops.hub.clock.advance(1)
    others = [ops.decide(session)[0] for _ in range(2)]
    ops.hub.clock.advance(30 * 60)
    monkeypatch.setattr(jobs, "BATCH", 1)
    assert _run_beside(ops, "SELECT id FROM hub.operation WHERE id = %s FOR UPDATE", held) == 2
    assert [ops.state(operation) for operation in (held, *others)] == ["accepted", "expired", "expired"]
    assert _run(ops) == 1
    assert ops.state(held) == "expired"
