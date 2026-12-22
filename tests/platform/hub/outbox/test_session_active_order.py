"""U-HUB-outbox (V57, migration `20261222182519_session_active_order`): the order key `hub.session.active_at` and the
numbers of open sessions (`hub.session_open_count` and `hub.session_open_delta`) that `GET /v1/monitoring/overview`
reads instead of every visible session never drift from what they derive from: the newest transition's `received_at`
(else `created_at`) of each session, and the open sessions (`ended_at` IS NULL) per workgroup and VM (`''`: none).

The triggers keep both for every writer: the hub's creation of a session and its transitions, the links of `vm_state`
(one statement over every open session of a device and workgroup), the end of a session, a direct write and a delete.
Each step compares them with the derived truth, before and after the fold of the job `monitoring.session_counts`.

No writer waits for another one's counts (#2093 Review 1): the triggers only insert delta rows, so the scene that made
two writers deadlock on the counter rows of an earlier draft and eight parallel starts in one workgroup run with a
`lock_timeout` of 50 ms while every other writer's transaction stays open."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg

from agent_hub.monitoring.read import fold_session_counts
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, new_vm

_ACTIVE_DRIFT = (
    "SELECT s.id FROM hub.session s WHERE s.active_at IS DISTINCT FROM COALESCE((SELECT t.received_at"
    " FROM hub.session_transition t WHERE t.session_id = s.id ORDER BY t.seq DESC LIMIT 1), s.created_at)"
)
_COUNTED = (
    "SELECT wg_id::text, vm_id, sum(sessions)::integer FROM (SELECT wg_id, vm_id, sessions FROM hub.session_open_count"
    " UNION ALL SELECT wg_id, vm_id, sessions FROM hub.session_open_delta) x GROUP BY 1, 2 HAVING sum(sessions) <> 0"
    " ORDER BY 1, 2"
)
"""The open numbers as the overview reads them: the folded totals and the delta rows, summed."""
_DERIVED = (
    "SELECT wg_id::text, COALESCE(vm_id, ''), count(*)::integer FROM hub.session WHERE ended_at IS NULL"
    " GROUP BY 1, 2 ORDER BY 1, 2"
)
_DELTAS = "SELECT count(*) FROM hub.session_open_delta"
LOCK_TIMEOUT = "SET lock_timeout = '50ms'"
"""A writer that waited for another one's lock fails at once instead of waiting (`LockNotAvailable`)."""


def _assert_no_drift(outbox: Outbox) -> list[tuple[Any, ...]]:
    """No session whose `active_at` differs from its derivation, and the summed numbers equal the derived ones; then the
    fold moves every delta row into the totals, which then equal the derived numbers alone (no row of 0 kept); the
    numbers."""
    assert outbox.desk.rows(_ACTIVE_DRIFT) == []
    counted = outbox.desk.rows(_COUNTED)
    assert counted == outbox.desk.rows(_DERIVED)
    with outbox.hub.pool.connection() as connection:
        fold_session_counts(connection)
    assert outbox.desk.rows(_DELTAS) == [(0,)]
    assert outbox.desk.rows("SELECT wg_id::text, vm_id, sessions FROM hub.session_open_count ORDER BY 1, 2") == counted
    return counted


def _active_at(outbox: Outbox, session: str) -> Any:
    return outbox.desk.rows("SELECT active_at FROM hub.session WHERE id = %s", session)[0][0]


def _copy_sql(connection: psycopg.Connection[Any], active_at: str) -> str:
    """An insert of a copy of a session row (`%s` its new ID and the template's ID) with `active_at` as given."""
    columns = [
        str(row[0])
        for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'session'"
            " AND column_name NOT IN ('id', 'active_at', 'agent_path') ORDER BY ordinal_position"
        ).fetchall()
    ]
    names = ", ".join(columns)
    return (
        f"INSERT INTO hub.session (id, active_at, {names}) SELECT %s, {active_at}, {names}"
        " FROM hub.session WHERE id = %s"
    )


def test_the_order_key_and_the_open_numbers_follow_every_writer(outbox: Outbox, owner: psycopg.Connection[Any]) -> None:
    _task, first = outbox.session()
    _task, second = outbox.session()
    _task, foreign = outbox.session(outbox.scene.other_device)
    assert sum(row[2] for row in _assert_no_drift(outbox)) == 3
    # `vm_state` links the open sessions of the device and workgroup in one statement, and a replacement moves them
    vm, replacement = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, vm, "assigning"))
    assert (outbox.desk.wg, vm, 2) in _assert_no_drift(outbox)
    # a transition moves the order key of its session to its `received_at`, in the transaction that stores it
    before = _active_at(outbox, first)
    outbox.ok(outbox.transition(2, first, "idle"))
    assert _active_at(outbox, first) > before
    _assert_no_drift(outbox)
    outbox.ok(outbox.vm(3, replacement, "running"))
    assert (outbox.desk.wg, replacement, 2) in _assert_no_drift(outbox)
    # the end of a session takes it out of the numbers; the total of a number that reaches 0 goes
    outbox.ok(outbox.transition(4, first, "stopping"), outbox.transition(5, first, "stopped"))
    assert (outbox.desk.wg, replacement, 1) in _assert_no_drift(outbox)
    outbox.ok(outbox.transition(6, second, "stopping"), outbox.transition(7, second, "stopped"))
    assert all(row[1] != replacement for row in _assert_no_drift(outbox))
    # a direct write of the link, of the end and back, and a delete
    outbox.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, foreign)
    _assert_no_drift(outbox)
    outbox.desk.execute("UPDATE hub.session SET ended_at = now() WHERE id = %s", foreign)
    assert _assert_no_drift(outbox) == []
    outbox.desk.execute("UPDATE hub.session SET ended_at = NULL, vm_id = NULL WHERE id = %s", foreign)
    assert _assert_no_drift(outbox) == [(outbox.desk.wg, "", 1)]
    with owner.transaction():
        owner.execute("DELETE FROM hub.session WHERE id = %s", (foreign,))
    assert _assert_no_drift(outbox) == []
    # the delete of an ended session changes no number: no delta row
    with owner.transaction():
        owner.execute("DELETE FROM hub.session WHERE id = %s", (second,))
    assert outbox.desk.rows(_DELTAS) == [(0,)]
    assert _assert_no_drift(outbox) == []


def test_a_transition_of_another_writer_moves_the_key_at_its_commit(
    outbox: Outbox, owner: psycopg.Connection[Any]
) -> None:
    """A writer that stores transitions without the session's row (the previous hub code, a seed) moves the key to the
    newest of them (the one of the highest `seq`) by the deferred trigger, before its commit ends."""
    _task, session = outbox.session()
    newest = outbox.hub.clock() + timedelta(minutes=5)
    with owner.transaction():
        owner.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
            " SELECT %s, m.seq + k, 'idle', NULL, %s, %s - make_interval(mins => 2 - k)"
            " FROM (SELECT COALESCE(max(seq), 0) AS seq FROM hub.session_transition WHERE session_id = %s) m,"
            " generate_series(1, 2) k",
            (session, newest, newest, session),
        )
    assert _active_at(outbox, session) == newest
    _assert_no_drift(outbox)


def test_an_inserted_session_takes_its_newest_transition_and_never_a_given_key(
    outbox: Outbox, owner: psycopg.Connection[Any]
) -> None:
    """A copy of a session row (a seed, the previous hub code) gets the key its transitions derive, whatever it names;
    only a restore (`agent_hub.restoring`) writes the exported key, and derives it like any insert when the row names
    none."""
    _task, session = outbox.session()
    outbox.ok(outbox.transition(1, session, "idle"))
    copy, restored, unnamed = (f"0193002d-0000-7000-8000-0000000000a{n}" for n in (1, 2, 3))
    given = _copy_sql(owner, "created_at - interval '1 day'")
    with owner.transaction():
        owner.execute(given, (copy, session))
    with owner.transaction():
        owner.execute("SET LOCAL agent_hub.restoring = 'on'")
        owner.execute(given, (restored, session))
        owner.execute(_copy_sql(owner, "NULL"), (unnamed, session))
    keys = {
        str(row[0]): row[1]
        for row in owner.execute(
            "SELECT s.id, s.active_at - c.created_at FROM hub.session s, hub.session c WHERE c.id = %s"
            " AND s.id IN (%s, %s, %s)",
            (session, copy, restored, unnamed),
        ).fetchall()
    }
    assert keys[copy].total_seconds() == 0  # no transition of its own: its creation
    assert keys[restored].days == -1  # as written
    assert keys[unnamed].total_seconds() == 0  # a restored row without a key: derived
    assert [str(row[0]) for row in outbox.desk.rows(_ACTIVE_DRIFT)] == [restored]
    assert outbox.desk.rows(_COUNTED) == outbox.desk.rows(_DERIVED) == [(outbox.desk.wg, "", 4)]


def test_a_fold_gives_way_to_a_fold_that_holds_the_lock(outbox: Outbox, migrated_db: HubDatabase) -> None:
    """Only one fold runs at a time: while another transaction holds the fold's advisory lock, `fold_session_counts`
    answers -1 and leaves every delta row in place; after the lock is released the next fold takes them in."""
    outbox.session()
    outbox.session()
    pending = outbox.desk.rows(_DELTAS)[0][0]
    assert pending > 0
    holder = migrated_db.connect(migrated_db.writer_role)
    try:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.session_open_fold', 0))")
        with outbox.hub.pool.connection() as connection:
            assert fold_session_counts(connection) == -1
        assert outbox.desk.rows(_DELTAS) == [(pending,)]
        holder.rollback()
    finally:
        holder.close()
    with outbox.hub.pool.connection() as connection:
        assert fold_session_counts(connection) == pending
    assert outbox.desk.rows(_DELTAS) == [(0,)]
    assert _assert_no_drift(outbox) == outbox.desk.rows(_DERIVED)


def _writer(database: HubDatabase) -> psycopg.Connection[Any]:
    """A connection of the hub's writer role whose statements give up after 50 ms of waiting for a lock."""
    connection = database.connect(database.writer_role)
    connection.execute(LOCK_TIMEOUT)
    connection.commit()
    return connection


def test_writers_of_the_same_workgroup_and_vm_never_wait_for_each_others_counts(
    outbox: Outbox, migrated_db: HubDatabase
) -> None:
    """The deadlock scene of #2093 Review 1 (T1 ends a session on VM X and then starts a session, as `failover.move` and
    `retry.start` do, while T2 links an open session without a VM to X in one statement, as `handlers_vm` does) and
    eight session starts in one workgroup, each transaction kept open while the next starts, plus a ninth that ends
    another session on the same VM: every statement runs with a lock timeout of 50 ms while all the others are open, so
    none waited for another one's counts. Each start's statement time is printed."""
    vm = new_vm()
    _task, on_vm = outbox.session()
    _task, other_on_vm = outbox.session()
    outbox.ok(outbox.vm(1, vm, "running"))
    _task, without_vm = outbox.session()
    templates = [outbox.session()[1] for _ in range(8)]
    first, second = _writer(migrated_db), _writer(migrated_db)
    starts = [_writer(migrated_db) for _ in templates]
    ender = _writer(migrated_db)
    copy = _copy_sql(first, "NULL")
    try:
        first.execute("UPDATE hub.session SET ended_at = now() WHERE id = %s", (on_vm,))
        second.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s AND vm_id IS NULL", (vm, without_vm))
        first.execute(copy, ("0193002d-0000-7000-8000-0000000000b0", without_vm))
        seconds = []
        for n, (connection, template) in enumerate(zip(starts, templates, strict=True)):
            started = time.perf_counter()
            connection.execute(copy, (f"0193002d-0000-7000-8000-0000000000c{n}", template))
            seconds.append(time.perf_counter() - started)
        ender.execute("UPDATE hub.session SET ended_at = now() WHERE id = %s", (other_on_vm,))
        print(f"\nparallel starts, statement ms: {[round(value * 1000, 1) for value in seconds]}")
        for connection in (first, second, *starts, ender):
            connection.commit()
    finally:
        for connection in (first, second, *starts, ender):
            connection.close()
    counted = _assert_no_drift(outbox)
    assert (outbox.desk.wg, vm, 1) in counted  # the linked one; both sessions it held before ended
