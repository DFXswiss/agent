"""U-HUB-operations: the outbox extensions - `operation.finished` and `subagent.finished` signals (inputs of HUB-15)
and the dedupe slot release after `failed` reported through the outbox."""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.operations import outbox as operations_outbox
from agent_hub.outbox import chains
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.outbox.support import item

SignalLog = list[tuple[str, dict[str, Any]]]
WAIT_SECONDS = 30


def _waiting(holder: psycopg.Connection[Any]) -> int:
    """The lock waits of other backends of the test database."""
    found = holder.execute(
        "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
        " WHERE NOT l.granted AND a.datname = current_database() AND l.pid <> pg_backend_pid()"
    ).fetchone()
    return int(found[0]) if found is not None else 0


def test_a_failed_step_takes_the_audit_lock_before_the_operation_row(ops: Ops, migrated_db: HubDatabase) -> None:
    """ADR-063 section 4, addendum of 2026-12-15: `operation.result` gets no `event.append` row, so a push of only that
    event and a `failed` step does not hold the audit lock from its event phase. The handler takes it before the
    operation row and the dedupe slot, as a registration does (audit lock, then the slot): while another transaction
    holds the audit lock, the push waits with the row and the slot free."""
    _task, session = ops.session()
    operation, _answer = ops.decide(session, dedupe="lock-order")
    ops.step(operation, "executing")
    seq = ops.outbox.position() + 1
    event = ops.scene.session_event(ops.device, session, "operation.result", ref=operation)
    failed = {
        "operation_id": operation,
        "state": "failed",
        "at": ops.outbox.now(-0.01),
        "error_code": "upstream_error",
        "retryable": True,
        "result_event_id": str(event["header"]["id"]),
    }
    items = [ops.outbox.event(seq, event), item(seq + 1, "operation_transition", failed)]
    outcomes: list[list[tuple[int, str, str | None]]] = []
    thread = threading.Thread(target=lambda: outcomes.append(ops.outbox.statuses(*items)))
    with psycopg.connect(migrated_db.writer_url) as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        thread.start()
        deadline = time.monotonic() + WAIT_SECONDS
        while _waiting(holder) < 1:
            assert time.monotonic() < deadline, "the push waits for the audit lock"
            time.sleep(0.05)
        with psycopg.connect(migrated_db.writer_url) as probe, probe.transaction():
            row = probe.execute(
                "SELECT id::text FROM hub.operation WHERE id = %s FOR UPDATE NOWAIT", (operation,)
            ).fetchone()
            slot = probe.execute(
                "SELECT operation_id::text FROM hub.dedupe_slot WHERE operation_id = %s FOR UPDATE NOWAIT",
                (operation,),
            ).fetchall()
        assert (row, slot) == ((operation,), [(operation,)])
    thread.join(timeout=60)
    assert not thread.is_alive()
    assert outcomes == [[(seq, "ok", None), (seq + 1, "ok", None)]]
    assert ops.state(operation) == "failed"
    assert ops.slot_holder("lock-order") is None


def test_handlers_extend_the_base_chains() -> None:
    found = chains.chains()
    assert found["operation_transition"][-1] is operations_outbox.operation_finished
    assert found["session_transition"][-1] is operations_outbox.subagent_finished


def test_operation_finished_once_per_final_state(ops: Ops, op_signals: SignalLog) -> None:
    task, session = ops.session()
    operation, _answer = ops.decide(session, dedupe="f")
    ops.step(operation, "executing")
    assert op_signals == []
    ops.finish(operation, "failed")
    expected = {
        "operation_id": operation,
        "session_id": session,
        "task_id": task,
        "org_id": ops.desk.org,
        "state": "failed",
    }
    assert op_signals == [("operation.finished", expected)]
    assert ops.slot_holder("f") is None
    seq = ops.outbox.position() + 1
    again: dict[str, Any] = {
        "operation_id": operation,
        "state": "failed",
        "at": ops.outbox.now(),
        "error_code": "upstream_error",
    }
    again.update(
        {
            "retryable": True,
            "result_event_id": ops.desk.rows(
                "SELECT result_event_id::text FROM hub.operation WHERE id = %s", operation
            )[0][0],
        }
    )
    assert ops.outbox.statuses(item(seq, "operation_transition", again)) == [(seq, "ok", None)]
    assert len(op_signals) == 1


def test_refused_step_signals_nothing(ops: Ops, op_signals: SignalLog) -> None:
    _task, session = ops.session()
    operation, _answer = ops.decide(session, local_check="rejected", error_code="params_invalid")
    assert ops.step(operation, "expired", error_code="timeout")[0][1] == "rejected"
    assert op_signals == []


def test_subagent_finished_when_a_child_ends(ops: Ops, op_signals: SignalLog) -> None:
    task, session = ops.session()
    child = ops.decide(session, "subagent.request")[1]["child_session_id"]
    ops.scene.sessions[child] = (task, ops.desk.wg)
    seq = ops.outbox.position() + 1
    states = ["vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "working"]
    items = [ops.outbox.transition(seq + index, child, state) for index, state in enumerate(states)]
    ops.outbox.ok(*items)
    assert op_signals == []
    seq = ops.outbox.position() + 1
    ops.outbox.ok(ops.outbox.transition(seq, child, "stopping"), ops.outbox.transition(seq + 1, child, "stopped"))
    assert op_signals == [
        (
            "subagent.finished",
            {"session_id": child, "parent_session_id": session, "task_id": task, "org_id": ops.desk.org},
        )
    ]
    ops.outbox.ok(ops.outbox.transition(ops.outbox.position() + 1, child, "stopped"))
    assert len(op_signals) == 1


def test_main_session_end_is_no_subagent_signal(ops: Ops, op_signals: SignalLog) -> None:
    _task, session = ops.session()
    ops.outbox.ok(ops.outbox.transition(1, session, "failed", "agent_exited"))
    assert op_signals == []
