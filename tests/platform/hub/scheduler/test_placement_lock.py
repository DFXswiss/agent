"""U-HUB-scheduler (ADR-2964): the placement lock (`agent_hub.scheduler.occupancy`, "Lock order"), the block without the
audit lock (`agent_hub.audit.chain.without_audit_lock`) and the scheduler's two threads: work that waits for the audit
lock holds up no placement."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.audit import chain
from agent_hub.audit.chain import AUDIT_LOCK, AuditHeld, AuditNeeded, AuditRow
from agent_hub.http import maximum
from agent_hub.scheduler import jobs, occupancy
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import model_retry
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.scheduler.test_reschedule import waiting
from tests.platform.hub.tasks.support import Desk

HELD = "SELECT objid::bigint FROM pg_catalog.pg_locks WHERE pid = %s AND locktype = 'advisory' AND granted ORDER BY 1"
WAIT_S = 30.0


@pytest.fixture
def pair(migrated_db: HubDatabase) -> Iterator[tuple[psycopg.Connection[Any], psycopg.Connection[Any]]]:
    """Two connections of the writer role: the one under test and another transaction."""
    with psycopg.connect(migrated_db.writer_url) as mine, psycopg.connect(migrated_db.writer_url) as other:
        yield mine, other
        mine.rollback()
        other.rollback()


def _locks(connection: psycopg.Connection[Any]) -> list[int]:
    """The advisory locks the connection's transaction holds."""
    return [int(row[0]) for row in connection.execute(HELD, (connection.info.backend_pid,)).fetchall()]


def _row(desk_time: Any) -> AuditRow:
    return AuditRow(at=desk_time, actor_kind="hub", action="read.me", result="ok")


def test_a_booking_writer_takes_both_locks_and_a_placement_only_its_own(
    pair: tuple[psycopg.Connection[Any], psycopg.Connection[Any]],
) -> None:
    mine, _other = pair
    occupancy.lock(mine)
    assert _locks(mine) == sorted([AUDIT_LOCK, occupancy.LOCK])
    mine.rollback()
    assert occupancy.try_lock(mine)
    assert _locks(mine) == sorted([AUDIT_LOCK, occupancy.LOCK])
    mine.rollback()
    with chain.without_audit_lock(mine):
        occupancy.lock_alone(mine)
        occupancy.lock(mine)
        chain.wait_audit_lock(mine)
        chain.try_audit_lock(mine)
        assert _locks(mine) == [occupancy.LOCK]
    chain.wait_audit_lock(mine)
    assert _locks(mine) == sorted([AUDIT_LOCK, occupancy.LOCK])


@pytest.mark.parametrize("key", [AUDIT_LOCK, occupancy.LOCK])
def test_a_tried_booking_gives_up_while_either_lock_is_held(
    pair: tuple[psycopg.Connection[Any], psycopg.Connection[Any]], key: int
) -> None:
    mine, other = pair
    other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (key,))
    assert not occupancy.try_lock(mine)
    mine.rollback()
    with pytest.raises(AuditHeld):
        occupancy.tried(mine)
    mine.rollback()
    other.rollback()
    occupancy.tried(mine)


def test_the_brief_waits_end_with_the_lock_that_was_held(
    pair: tuple[psycopg.Connection[Any], psycopg.Connection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, other = pair
    assert chain.BRIEF_WAIT_MS < maximum.DEFAULT_MS
    assert occupancy.TRY_WAIT_MS < chain.BRIEF_WAIT_MS
    monkeypatch.setattr(chain, "BRIEF_WAIT_MS", 20)
    monkeypatch.setattr(occupancy, "TRY_WAIT_MS", 20)
    occupancy.lock(other)
    with pytest.raises(AuditHeld):
        chain.brief_audit_lock(mine)
    mine.rollback()
    with pytest.raises(occupancy.PlacementHeld):
        occupancy.lock_alone(mine)
    mine.rollback()
    other.rollback()
    chain.brief_audit_lock(mine)
    assert _locks(mine) == [AUDIT_LOCK]


def test_no_audit_row_is_appended_or_lost_without_the_audit_lock(
    pair: tuple[psycopg.Connection[Any], psycopg.Connection[Any]], desk: Desk
) -> None:
    """Inside the block an append raises, a tried append answers as while the lock is held, and the block concerns only
    its own connection; outside it both append."""
    mine, other = pair
    row = _row(desk.hub.clock())
    with chain.without_audit_lock(mine):
        with pytest.raises(AuditNeeded):
            chain.append_audit(mine, row)
        assert chain.try_append_audits(mine, [row]) is None
        with pytest.raises(AuditNeeded):
            chain.need_audit_lock(mine)
        chain.need_audit_lock(other)
        assert not chain.is_without_audit_lock(other)
        chain.append_audit(other, row)
        other.commit()
    assert _locks(mine) == []
    chain.need_audit_lock(mine)
    chain.append_audit(mine, row)
    mine.commit()
    assert chain.verify_chain(mine).ok


def test_work_that_waits_for_the_audit_lock_holds_up_no_placement(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The failover sweep after a retirement and the attempts of the job's `catch_up` stand still; a signal and the
    job's next sweep still place, and once the work ends the retired device's workgroups are passed as well."""
    gate, begun = threading.Event(), threading.Event()

    def blocked(_context: Any) -> int:
        begun.set()
        assert gate.wait(WAIT_S)
        return 0

    monkeypatch.setattr(scheduler_signals, "failover_sweep", blocked)
    monkeypatch.setattr(model_retry, "catch_up", blocked)
    _, first = waiting(desk)
    context = desk.hub.app.state.hub
    scheduler_signals.bind(context)
    try:
        signals.emit("device.retired", device_id=UUID(desk.scene.other_device.id))
        assert begun.wait(WAIT_S)
        desk.online(desk.scene.device)
        signals.emit("device.presence", device_id=UUID(desk.scene.device.id), online=1)
        while (drain := scheduler_signals._PLACING.drain.get("drain")) is not None:
            drain.result(WAIT_S)
        assert desk.session(first)["device_id"] == desk.scene.device.id
        _, second = waiting(desk)
        desk.online(desk.scene.device)
        assert jobs.sweep(context) == 1
        assert desk.session(second)["device_id"] == desk.scene.device.id
        assert jobs.sweep(context) == 0
        # `catch_up` and `follow_vms`, each pending once however often the job ran
        assert len(scheduler_signals._WRITING.pending) == 2
    finally:
        gate.set()
        scheduler_signals.wait()
    assert not scheduler_signals._WRITING.drain


def test_a_failing_placement_keeps_neither_the_attempts_nor_the_leftovers_from_running(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[str] = []

    def broken(*_args: Any) -> int:
        raise RuntimeError("database gone")

    monkeypatch.setattr(jobs, "reschedule", broken)
    monkeypatch.setattr(jobs, "end_leftovers", lambda _context: ran.append("leftovers"))
    monkeypatch.setattr(model_retry, "catch_up", lambda _context: ran.append("attempts"))
    with pytest.raises(RuntimeError, match="database gone"):
        jobs.sweep(desk.hub.app.state.hub)
    scheduler_signals.wait()
    assert sorted(ran) == ["attempts", "leftovers"]


def test_the_attempts_of_a_hub_without_a_context_wait_for_the_next_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_context: Any) -> int:
        raise AssertionError("no hub context is bound")

    monkeypatch.setattr(model_retry, "catch_up", never)
    monkeypatch.setattr(scheduler_signals, "_context", {})
    scheduler_signals.catch_up()
    scheduler_signals.catch_up_later()
    assert not scheduler_signals._WRITING.pending
