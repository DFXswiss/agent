"""U-HUB-scheduler (ADR-2964): the placement of a waiting session never waits for the global audit lock.

The scenes are those of `test_remote_children.py` and `test_child_retry.py`: `device` (the parent's) without room and
`other_device`, which gets room once the sessions wait. Another connection holds what a writer of the audit chain holds
(`_holding`), and the waiting sessions are placed by the job (`jobs.sweep`) or the scheduler's worker
(`agent_hub.scheduler.signals`) all the same, or give way without a deadlock and come back in the same pass.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.audit import chain
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit, verify_chain
from agent_hub.models.access import ACCESS_LOCK
from agent_hub.operations import placement
from agent_hub.scheduler import jobs, occupancy, reschedule
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions import child_retry
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.operations import test_child_retry as attempts
from tests.platform.hub.operations import test_remote_children as children
from tests.platform.hub.operations.support import Ops

TAKE = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
BLOCKED = "SELECT count(*) FROM pg_catalog.pg_locks WHERE pid = %s AND NOT granted"
WAIT_S = 30.0
"""How long a scene waits for a step of the other thread before it fails."""


@contextmanager
def _holding(database: HubDatabase, *keys: int) -> Iterator[psycopg.Connection[Any]]:
    """Another connection whose open transaction holds the advisory locks `keys` until the block ends."""
    with psycopg.connect(database.writer_url) as holder, holder.transaction():
        for key in keys:
            holder.execute(TAKE, (key,))
        yield holder


def _free(database: HubDatabase, key: int) -> bool:
    """Whether another connection gets the advisory lock `key` at once."""
    with psycopg.connect(database.writer_url) as other, other.transaction():
        row = other.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (key,)).fetchone()
    return row == (True,)


def _audited(ops: Ops) -> int:
    return int(ops.desk.rows("SELECT count(*) FROM hub.audit")[0][0])


def _chain_ok(ops: Ops) -> bool:
    with ops.hub.pool.connection() as connection:
        return verify_chain(connection).ok


def _held(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The lines of the sessions a pass left for a held lock."""
    return [record.getMessage() for record in caplog.records if "reschedule.held" in record.getMessage()]


def _short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bounded wait of a placement is 20 ms in this test, which meets it."""
    monkeypatch.setattr(occupancy, "TRY_WAIT_MS", 20)
    monkeypatch.setattr(chain, "BRIEF_WAIT_MS", 20)


def _blocked(watcher: psycopg.Connection[Any], pid: int) -> None:
    """Return once the backend `pid` waits for a lock."""
    ends = time.monotonic() + WAIT_S
    while watcher.execute(BLOCKED, (pid,)).fetchone() == (0,):
        assert time.monotonic() < ends, "the other writer never waited"
        time.sleep(0.002)


def _waiting_children(ops: Ops, monkeypatch: pytest.MonkeyPatch, count: int) -> list[str]:
    """`count` first children, each of a task of its own, that wait while the other device has room for them all."""
    made = [children._requested(ops, children._leftover_parent(ops), 1, monkeypatch)[0] for _ in range(count)]
    children._capacity(ops, ops.scene.other_device, children=count + 1)
    return made


# --- the acceptance: the audit lock is held the whole time -----------------------------------------------------------


@pytest.mark.parametrize("way", ["job", "worker"])
def test_waiting_subagents_are_placed_while_another_connection_holds_the_audit_lock(
    ops: Ops,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    way: str,
) -> None:
    """Another connection holds the audit lock from before the pass until after it. Every waiting subagent is placed by
    one pass of the job, or by the worker after one signal; none is logged as held. The placements append no audit row,
    and the chain verifies."""
    made = _waiting_children(ops, monkeypatch, 3)
    before = _audited(ops)
    with _holding(migrated_db, AUDIT_LOCK), caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        if way == "job":
            assert jobs.sweep(ops.hub.app.state.hub) == 3
        else:
            scheduler_signals.bind(ops.hub.app.state.hub)
            signals.emit("sessions.waiting", wg_id=UUID(ops.desk.wg))
        scheduler_signals.wait()
        assert [children._waiting(ops, child)[0] for child in made] == [ops.scene.other_device.id] * 3
    assert _held(caplog) == []
    assert _audited(ops) == before
    assert _chain_ok(ops)


@attempts.SWITCH
def test_a_waiting_attempt_is_placed_while_another_connection_holds_the_audit_lock(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, anywhere: bool
) -> None:
    """The next attempt of a subagent its device refused, with the switch `child_anywhere` on and off."""
    other = ops.scene.other_device
    attempts._announce(ops, ops.device, other)
    ops.desk.offline(other)
    _task, _parent, _operation, child = attempts._child(ops)
    attempts._refuse(ops, child)
    [(attempt, _state, device, _reason, _hold)] = attempts._attempts(ops, child)
    assert device is None
    attempts._switched(monkeypatch, anywhere)
    ops.desk.online(other, CAPACITY)
    attempts._room(ops, other, 3)
    before = _audited(ops)
    with _holding(migrated_db, AUDIT_LOCK):
        assert jobs.sweep(ops.hub.app.state.hub) == 1
        assert children._waiting(ops, attempt)[0] == other.id
    assert _audited(ops) == before


def test_a_waiting_main_session_is_placed_while_another_connection_holds_the_audit_lock(
    ops: Ops, migrated_db: HubDatabase
) -> None:
    """A main session as well: the first pass gives its task the reason it waits for, the next places it."""
    for device in (ops.device, ops.scene.other_device):
        ops.desk.offline(device)
    task, session = ops.desk.started()
    before = _audited(ops)
    with _holding(migrated_db, AUDIT_LOCK):
        ops.desk.execute("UPDATE hub.task SET state_reason = 'capacity_exhausted' WHERE id = %s", task)
        assert jobs.sweep(ops.hub.app.state.hub) == 0
        assert ops.desk.task(task)["state_reason"] == "device_offline"
    ops.desk.online(ops.device)
    with _holding(migrated_db, AUDIT_LOCK):
        assert jobs.sweep(ops.hub.app.state.hub) == 1
        assert ops.desk.session(session)["device_id"] == ops.device.id
    assert _audited(ops) == before


# --- the request of a first child keeps its state until the placement's commit ----------------------------------------


def test_a_request_that_is_ending_is_never_placed(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A writer ended the child's `subagent.request` and has not committed: the pass finds the request's row held and
    places nothing. Once it committed, the next pass ends the child without a device."""
    [child] = _waiting_children(ops, monkeypatch, 1)
    hub, wg = ops.hub.app.state.hub, [UUID(ops.desk.wg)]
    with _holding(migrated_db, AUDIT_LOCK) as writer:
        writer.execute(
            "UPDATE hub.operation SET state = 'failed', finished_at = now()"
            " WHERE id = (SELECT origin_operation_id FROM hub.session WHERE id = %s)",
            (child,),
        )
        with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
            assert reschedule.reschedule(hub, wg) == 0
    assert _held(caplog) == [f"reschedule.held session={child} lock=row"]
    assert children._waiting(ops, child)[:2] == (None, "requested")
    assert reschedule.reschedule(hub, wg) == 0
    assert children._end_of(ops, child) == ("stopped", None, None)
    assert _chain_ok(ops)


def test_a_request_that_ends_during_the_placement_waits_for_its_commit(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other direction: the pass read that the request lives, and a writer ends it before the pass commits. The
    writer waits for the placement and then sees the child on its device."""
    [child] = _waiting_children(ops, monkeypatch, 1)
    real = child_retry.waiting
    seen: list[object] = []
    with (
        psycopg.connect(migrated_db.writer_url) as writer,
        psycopg.connect(migrated_db.writer_url, autocommit=True) as watcher,
    ):

        def end() -> None:
            with writer.transaction():
                writer.execute(TAKE, (AUDIT_LOCK,))
                writer.execute(
                    "UPDATE hub.operation SET state = 'failed', finished_at = now()"
                    " WHERE id = (SELECT origin_operation_id FROM hub.session WHERE id = %s)",
                    (child,),
                )
                seen.append(writer.execute("SELECT device_id FROM hub.session WHERE id = %s", (child,)).fetchone())

        ending = threading.Thread(target=end)

        def read(connection: Any, session_id: Any) -> child_retry.Waiting | None:
            found = real(connection, session_id)
            ending.start()
            _blocked(watcher, writer.info.backend_pid)
            return found

        monkeypatch.setattr(child_retry, "waiting", read)
        assert reschedule.reschedule(ops.hub.app.state.hub, [UUID(ops.desk.wg)]) == 1
        ending.join(WAIT_S)
        assert not ending.is_alive()
    assert seen == [(UUID(ops.scene.other_device.id),)]


# --- the lock order --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("holds", ["task", "access"])
def test_a_booking_writer_and_a_placement_never_deadlock(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, holds: str
) -> None:
    """A writer of the first kind (`occupancy`, "Lock order") holds the audit lock and the child's task row, or the
    access lock, and asks for the placement lock (`occupancy.lock`) while the placement holds that one and asks for what
    the writer holds. The placement gives way, the writer gets the lock and commits, and the same pass comes back and
    places the child."""
    [child] = _waiting_children(ops, monkeypatch, 1)
    _short_wait(monkeypatch)
    failed: list[BaseException] = []
    turns: list[int] = []
    with (
        psycopg.connect(migrated_db.writer_url) as writer,
        psycopg.connect(migrated_db.writer_url, autocommit=True) as watcher,
    ):
        writer.execute(TAKE, (AUDIT_LOCK,))
        if holds == "task":
            writer.execute(children._HOLD["task"], (child,))
        else:
            writer.execute(TAKE, (ACCESS_LOCK,))

        def book() -> None:
            try:
                occupancy.lock(writer)
                writer.commit()
            except BaseException as error:
                failed.append(error)

        booking = threading.Thread(target=book)

        def meet() -> None:
            """The placement holds its lock: first the writer comes to it, in the next round the writer is done."""
            turns.append(1)
            if len(turns) == 1:
                booking.start()
                _blocked(watcher, writer.info.backend_pid)
            else:
                booking.join(WAIT_S)
                assert not booking.is_alive()

        if holds == "task":
            locked = reschedule._locked

            def rows(connection: Any, task_id: UUID, session_id: UUID) -> Any:
                meet()
                return locked(connection, task_id, session_id)

            monkeypatch.setattr(reschedule, "_locked", rows)
        else:
            place = child_retry.place

            def choosing(connection: Any, *args: Any, **kwargs: Any) -> None:
                meet()
                connection.execute(TAKE, (ACCESS_LOCK,))
                place(connection, *args, **kwargs)

            monkeypatch.setattr(child_retry, "place", choosing)
        assert reschedule.reschedule(ops.hub.app.state.hub, [UUID(ops.desk.wg)]) == 1
    assert failed == []
    assert len(turns) == 2
    assert children._waiting(ops, child)[0] == ops.scene.other_device.id


def test_a_held_placement_lock_is_logged_after_the_last_round_and_the_next_pass_places(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    [child] = _waiting_children(ops, monkeypatch, 1)
    _short_wait(monkeypatch)
    turned = children._turns(monkeypatch)
    hub, wg = ops.hub.app.state.hub, [UUID(ops.desk.wg)]
    with _holding(migrated_db, occupancy.LOCK), caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert reschedule.reschedule(hub, wg) == 0
    assert _held(caplog) == [f"reschedule.held session={child} lock=placement"]
    assert turned == [child] * reschedule.ROUNDS
    assert reschedule.reschedule(hub, wg) == 1


# --- what belongs under the audit lock --------------------------------------------------------------------------------


def test_endings_wait_briefly_for_the_audit_lock_and_hold_up_no_placement(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Two overdue children and a younger one while another connection holds the audit lock: the pass places the younger
    one and names the two others with that lock; each round waits for it once, not once per child. With the lock free
    the next pass ends both, and the chain verifies."""
    overdue, young = children._overdue_and_young(ops, monkeypatch, 2)
    _short_wait(monkeypatch)
    waits: list[int] = []
    brief = chain.brief_audit_lock

    def counted(connection: Any) -> None:
        waits.append(1)
        brief(connection)

    monkeypatch.setattr(reschedule, "brief_audit_lock", counted)
    hub, wg = ops.hub.app.state.hub, [UUID(ops.desk.wg)]
    with _holding(migrated_db, AUDIT_LOCK), caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert reschedule.reschedule(hub, wg) == 1
        assert children._device_of(ops, young) == ops.scene.other_device.id
    assert _held(caplog) == [f"reschedule.held session={child} lock=audit" for child in overdue]
    assert len(waits) == reschedule.ROUNDS
    assert reschedule.reschedule(hub, wg) == 0
    assert [children._end_of(ops, child) for child in overdue] == [children.OVERDUE_END] * 2
    assert _chain_ok(ops)


def test_a_placement_that_comes_to_an_audit_row_is_done_again_under_the_audit_lock(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A placement that appends an audit row is rolled back whole and done once more with the audit lock first: the
    session is placed once and the row is in the chain once."""
    [child] = _waiting_children(ops, monkeypatch, 1)
    place = child_retry.place

    def audited(connection: Any, *args: Any, **kwargs: Any) -> None:
        place(connection, *args, **kwargs)
        append_audit(connection, AuditRow(at=ops.hub.clock(), actor_kind="hub", action="read.me", result="ok"))

    monkeypatch.setattr(child_retry, "place", audited)
    before = _audited(ops)
    assert reschedule.reschedule(ops.hub.app.state.hub, [UUID(ops.desk.wg)]) == 1
    assert children._waiting(ops, child)[0] == ops.scene.other_device.id
    assert _audited(ops) == before + 1
    assert _chain_ok(ops)


# --- several waiting children -----------------------------------------------------------------------------------------

COPIES = """
WITH source AS (
    SELECT s, o, t FROM hub.session s JOIN hub.operation o ON o.id = s.origin_operation_id
    JOIN hub.session_transition t ON t.session_id = s.id AND t.seq = 1 WHERE s.id = %s
), made AS (
    SELECT source.*, gen_random_uuid() AS session_id, gen_random_uuid() AS operation_id, (n + 1)::text AS path
    FROM source, pg_catalog.generate_series(1, %s) AS n
), operations AS (
    INSERT INTO hub.operation SELECT (jsonb_populate_record(o, jsonb_build_object('id', operation_id))).* FROM made
), sessions AS (
    INSERT INTO hub.session SELECT (jsonb_populate_record(
        s, jsonb_build_object('id', session_id, 'origin_operation_id', operation_id, 'agent_path', path))).* FROM made
)
INSERT INTO hub.session_transition
SELECT (jsonb_populate_record(t, jsonb_build_object('session_id', session_id))).* FROM made
"""
"""Further waiting first children like the one given (its ID, their number), each with a live request of its own."""
WAITING = 5


def test_waiting_children_hold_the_placement_lock_for_one_decision_at_a_time(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`WAITING` children wait and another connection holds the audit lock: one pass places them all, each in a turn of
    its own that takes the placement lock once and commits before the next one begins, so another transaction waits for
    one decision at most, never for the whole pass."""
    [child] = children._requested(ops, children._leftover_parent(ops), 1, monkeypatch)
    ops.desk.execute(COPIES, child, WAITING - 1)
    room = 2 * WAITING * placement.CHILD_MIB
    ops.desk.set_capacity(
        ops.scene.other_device,
        {**CAPACITY, "vm_memory_budget_mib": room, "memory_free_mib": room, "vm_slots_free": 200},
    )
    locks: list[int] = []
    turns: list[tuple[int, int, bool]] = []
    take, turn = occupancy.lock_alone, reschedule._turn

    def counted_lock(connection: Any) -> None:
        take(connection)
        locks.append(1)

    def counted_turn(*args: Any, **kwargs: Any) -> int:
        before = len(locks)
        done = turn(*args, **kwargs)
        turns.append((len(locks) - before, done, _free(migrated_db, occupancy.LOCK)))
        return done

    monkeypatch.setattr(occupancy, "lock_alone", counted_lock)
    monkeypatch.setattr(reschedule, "_turn", counted_turn)
    with _holding(migrated_db, AUDIT_LOCK):
        placed = reschedule.reschedule(ops.hub.app.state.hub, [UUID(ops.desk.wg)])
    assert placed == WAITING
    assert turns == [(1, 1, True)] * WAITING  # one lock, one child, and the lock is free after each turn
