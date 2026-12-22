"""U-HUB-outbox (V57, migration `20261222182519_session_active_order`): the order key `hub.session.active_at` and the
numbers of open sessions `hub.session_open_count` that `GET /v1/monitoring/overview` reads instead of every visible
session never drift from what they derive from: the newest transition's `received_at` (else `created_at`) of each
session, and the open sessions (`ended_at` IS NULL) per workgroup and VM (`''`: none).

The triggers keep both for every writer: the hub's creation of a session and its transitions, the links of `vm_state`
(one statement over every open session of a device and workgroup), the end of a session, a direct write and a delete.
Each step compares them with the derived truth."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg

from tests.platform.hub.outbox.support import Outbox, new_vm

_ACTIVE_DRIFT = (
    "SELECT s.id FROM hub.session s WHERE s.active_at IS DISTINCT FROM COALESCE((SELECT t.received_at"
    " FROM hub.session_transition t WHERE t.session_id = s.id ORDER BY t.seq DESC LIMIT 1), s.created_at)"
)
_COUNTED = "SELECT wg_id::text, vm_id, sessions FROM hub.session_open_count ORDER BY 1, 2"
_DERIVED = (
    "SELECT wg_id::text, COALESCE(vm_id, ''), count(*)::integer FROM hub.session WHERE ended_at IS NULL"
    " GROUP BY 1, 2 ORDER BY 1, 2"
)


def _assert_no_drift(outbox: Outbox) -> list[tuple[Any, ...]]:
    """No session whose `active_at` differs from its derivation, and the stored numbers equal the derived ones (no row
    of 0 kept); the numbers."""
    assert outbox.desk.rows(_ACTIVE_DRIFT) == []
    counted = outbox.desk.rows(_COUNTED)
    assert counted == outbox.desk.rows(_DERIVED)
    return counted


def _active_at(outbox: Outbox, session: str) -> Any:
    return outbox.desk.rows("SELECT active_at FROM hub.session WHERE id = %s", session)[0][0]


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
    # the end of a session takes it out of the numbers; the row of a number that reaches 0 goes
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
    only a restore (`agent_hub.restoring`) writes the exported key."""
    _task, session = outbox.session()
    outbox.ok(outbox.transition(1, session, "idle"))
    copy, restored = "0193002d-0000-7000-8000-0000000000a1", "0193002d-0000-7000-8000-0000000000a2"
    columns = [
        str(row[0])
        for row in owner.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'session'"
            " AND column_name NOT IN ('id', 'active_at', 'agent_path') ORDER BY ordinal_position"
        ).fetchall()
    ]
    names = ", ".join(columns)
    copied = (
        f"INSERT INTO hub.session (id, active_at, {names}) SELECT %s, created_at - interval '1 day', {names}"
        " FROM hub.session WHERE id = %s"
    )
    with owner.transaction():
        owner.execute(copied, (copy, session))
    with owner.transaction():
        owner.execute("SET LOCAL agent_hub.restoring = 'on'")
        owner.execute(copied, (restored, session))
    keys = {
        str(row[0]): row[1]
        for row in owner.execute(
            "SELECT s.id, s.active_at - c.created_at FROM hub.session s, hub.session c WHERE c.id = %s"
            " AND s.id IN (%s, %s)",
            (session, copy, restored),
        ).fetchall()
    }
    assert keys[copy].total_seconds() == 0  # no transition of its own: its creation
    assert keys[restored].days == -1  # as written
    counted = _assert_no_drift_but(outbox, restored)
    assert sum(row[2] for row in counted) == 3


def _assert_no_drift_but(outbox: Outbox, kept: str) -> list[tuple[Any, ...]]:
    """`_assert_no_drift` for every session but `kept`, whose restored key stays as written."""
    assert [str(row[0]) for row in outbox.desk.rows(_ACTIVE_DRIFT)] == [kept]
    counted = outbox.desk.rows(_COUNTED)
    assert counted == outbox.desk.rows(_DERIVED)
    return counted
