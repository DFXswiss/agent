"""The lock order of `POST /v1/device/work-start` on a real PostgreSQL (`agent_hub.capacity.starts`, "Lock order"; the
deadlocks of 2026-12-18).

In production a start held its task row and waited for the global audit lock (`occupancy.lock`) while a writer that
held the audit lock waited for the same task row (`taskstate.lock_tasks`, as `agent_hub.operations.register` takes it
after the audit lock): PostgreSQL broke the cycle and the route answered `503`. Each test here drives two real
transactions in a fixed order - the second step starts only once PostgreSQL shows the first one waiting - so the
outcome never depends on timing: a regression deadlocks (or times out) on every run."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import later, starts
from agent_hub.sessions import taskstate
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request, waits
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOM)
    desk.online(desk.scene.other_device, ROOM)
    return Moves(desk, fleet)


WAITING_FOR_AUDIT = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = 0"
    " AND objid = %s AND objsubid = 1"
    " AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())"
)
"""A backend of this database that waits for the global audit lock (a one-key advisory lock: `classid` the high and
`objid` the low 32 bits of the key)."""


def _wait_for_audit_waiter(scene: Moves) -> None:
    """Return once another transaction waits for the audit lock (the hub's worker, again and again for
    `later.WORKER_WAIT_MS`); fail after 10 s."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if scene.desk.rows(WAITING_FOR_AUDIT, AUDIT_LOCK) == [(1,)]:
            return
        time.sleep(0.005)
    pytest.fail("no judgement ever waited for the audit lock")


def _post(scene: Moves, body: dict[str, Any]) -> Any:
    return scene.fleet.client(scene.short).post(PATH, json=body)


LEFT = {"state": "waiting", later.POLL_AFTER: later.POLL_AFTER_MS}
"""The answer of a request that is to be judged while another transaction holds the audit lock (`later.left`)."""


def test_a_writer_under_the_audit_lock_takes_the_task_a_waiting_start_wants(scene: Moves) -> None:
    """The production cycle, step by step: a writer takes the audit lock; the start of the same task arrives and is
    answered while the writer still holds it (V23), its judgement waits for that lock on the hub's worker; the writer
    then locks the task (`taskstate.lock_task`, the statement of the production log). Neither the request nor the
    worker holds a row while it waits, so the writer gets the task at once and commits, and the start is granted."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails here, it never hangs
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        answer = worker.submit(_post, scene, request(session)).result(timeout=3)
        assert answer.status_code == 200, answer.text
        assert answer.json() == LEFT
        _wait_for_audit_waiter(scene)
        try:
            locked = taskstate.lock_task(writer, task)
        except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as exc:
            pytest.fail(f"the waiting work start held the task row: {exc!r}")
        assert locked is not None
        assert locked.id == UUID(task)
    later.wait()
    assert _post(scene, request(session)).json() == {"state": "grant"}


def test_a_start_never_waits_for_a_task_another_writer_holds(scene: Moves) -> None:
    """A transaction holds the task row without the audit lock: no writer of the hub does since the one lock order
    (`agent_hub.sessions.taskstate`: `lock_task` takes the audit lock first, and `test_row_locks` keeps every writer to
    it), so a writer that holds the row holds the audit lock and the start waits for that lock holding no row (the test
    above). The start's `SKIP LOCKED` stays the guard for a row held all the same: the start takes the audit lock, finds
    the task held and answers `busy` at once - `503` with `Retry-After: 1`, nothing stored - instead of waiting for the
    row under the audit lock; its `close` needs no row. Once the holder committed, the same poll is granted."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        held = writer.execute(f"SELECT id FROM hub.task WHERE id = %s {taskstate.ROW_LOCK}", (task,)).fetchone()
        assert held is not None
        for action in ("poll", "refuse"):
            answer = worker.submit(_post, scene, request(session, action=action)).result(timeout=20)
            assert answer.status_code == 503, answer.text
            assert answer.headers["Retry-After"] == "1"
        assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
        closed = worker.submit(_post, scene, request(session, action="close")).result(timeout=20)
        assert closed.json() == {"state": "closed"}
    assert _post(scene, request(session)).json() == {"state": "grant"}


def test_polls_that_judge_nothing_never_wait_for_the_audit_lock(scene: Moves) -> None:
    """ADR-1191 (`starts._unjudged`): a writer holds the audit lock; the renewal of a live grant, a poll before its
    retry time and a `close` answer at once - each would hang until the writer commits if it took the lock, and the
    answer's timeout fails the test long before. Once the waiting ticket is due, its poll is to be judged: it answers
    at once as well, and its judgement waits for the audit lock on the hub's worker while it holds no row, so the writer
    still takes that ticket's task."""
    _task, granted = scene.task(state="working")
    waiting_task, waiting = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(granted)).json() == {"state": "grant"}
    assert waits(_post(scene, request(waiting, 2)).json()) == ("waiting", "busy")
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SET LOCAL lock_timeout = '5s'")
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        for session, ticket, state in ((granted, 1, "grant"), (waiting, 2, "waiting")):
            answer = worker.submit(_post, scene, request(session, ticket)).result(timeout=3)
            assert answer.status_code == 200, answer.text
            assert answer.json() == {"state": state}
        closed = worker.submit(_post, scene, request(granted, 3, action="close")).result(timeout=3)
        assert closed.json() == {"state": "closed"}
        scene.desk.hub.clock.advance(3)  # the waiting ticket is due: it is judged under the placement lock
        due = worker.submit(_post, scene, request(waiting, 2)).result(timeout=3)
        assert due.json() == LEFT
        _wait_for_audit_waiter(scene)
        try:
            locked = taskstate.lock_task(writer, waiting_task)
        except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as exc:
            pytest.fail(f"the judged poll held its task row while it waited: {exc!r}")
        assert locked is not None
    later.wait()
    judged = scene.desk.rows("SELECT target, reason, retry_at FROM hub.work_start WHERE session_id = %s", waiting)
    # the device's one grant is still the first session's
    assert judged == [(None, "busy", scene.now() + starts.RETRY)]


def test_a_held_poll_answers_moving_and_ends_at_the_backstop_without_the_audit_lock(scene: Moves) -> None:
    """A ticket whose task's release was asked answers `moving` while a writer holds the audit lock, and the backstop
    ends it there as well (`starts.BACKSTOP`): neither needs a judgement."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    scene.desk.online(scene.short, {**ROOM, "memory_free_mib": 1})
    assert _post(scene, request(session)).json() == {"state": "grant"}
    assert waits(_post(scene, request(session, action="refuse")).json()) == ("waiting", "refused")
    scene.desk.hub.clock.advance(4)
    scene.desk.online(scene.room, ROOM)
    assert _post(scene, request(session)).json() == {"state": "moving"}
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert worker.submit(_post, scene, request(session)).result(timeout=3).json() == {"state": "moving"}
        scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
        ended = worker.submit(_post, scene, request(session)).result(timeout=3).json()
    assert ended["state"] == starts.IMPOSSIBLE
    assert ended["reason"] == starts.WAIT
    assert _post(scene, request(session)).json() == {"state": "closed"}


def test_a_grant_voided_without_the_audit_lock_reserves_no_disk_any_more(scene: Moves) -> None:
    """The unlocked path voids a grant as the judged path does (#1855, `disk.reservations` counts a grant by its
    `granted_at`): a granted ticket whose task's release is then asked answers `moving` without the audit lock, and
    neither its target nor its grant time is left behind, so its disk is no longer reserved on the device."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    granted = "SELECT target IS NOT NULL, granted_at IS NOT NULL FROM hub.work_start WHERE session_id = %s"
    assert scene.desk.rows(granted, session) == [(True, True)]
    _held(scene, session)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert worker.submit(_post, scene, request(session)).result(timeout=3).json() == {"state": "moving"}
    assert scene.desk.rows(granted, session) == [(False, False)]


def test_an_unjudged_poll_checks_the_session_and_the_size_like_a_judged_one(scene: Moves) -> None:
    """The renewal path keeps the checks of the judged path: a size the device's class does not offer is refused, and
    a session that is no longer live ends its ticket."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    [(vm_class,)] = scene.desk.rows("SELECT vm_class FROM hub.device WHERE id = %s", scene.short.id)
    scene.desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", scene.short.id)
    assert _post(scene, request(session)).is_error
    scene.desk.execute("UPDATE hub.device SET vm_class = %s WHERE id = %s", vm_class, scene.short.id)
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert _post(scene, request(session)).json() == {"state": "closed"}
    assert _post(scene, request(session)).json() == {"state": "closed"}


def _held(scene: Moves, session: str) -> None:
    """The task's release to the other device is asked: the session's ticket is held."""
    scene.desk.execute(
        "UPDATE hub.session SET release_requested_at = %s, release_target = %s, release_cut = false,"
        " release_need_mib = 4096 WHERE id = %s",
        scene.now(),
        scene.room.id,
        session,
    )


def test_a_refusal_is_judged_and_meets_the_checks_of_the_judged_path(scene: Moves) -> None:
    """A `refuse` is never answered without the placement lock (`starts._unjudged`): it meets every check of the
    judged path - another size than its ticket's, a held task (`moving`, and the backstop ends it), a closed ticket and
    a session that is no longer live."""
    _, session = scene.task(state="working")
    _, other = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    assert waits(_post(scene, request(other, 2)).json()) == ("waiting", "busy")
    scene.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", other)
    assert _post(scene, request(other, 2, action="refuse")).json() == {"state": "closed"}  # no longer live
    assert _post(scene, {**request(session, action="refuse"), "cpus": 4}).is_error  # not the ticket's size
    _held(scene, session)
    assert _post(scene, request(session, action="refuse")).json() == {"state": "moving"}
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()))
    ended = _post(scene, request(session, action="refuse")).json()
    assert (ended["state"], ended["reason"]) == (starts.IMPOSSIBLE, starts.WAIT)
    assert _post(scene, request(session, action="refuse")).json() == {"state": "closed"}  # the ended ticket


WAITING_FOR_TICKET = (
    "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname = pg_catalog.current_database()"
    " AND wait_event_type = 'Lock' AND query LIKE '%%FROM hub.work_start%%FOR UPDATE%%'"
)
"""A backend of this database that waits for the row of a ticket (`FOR UPDATE` of `hub.work_start`)."""


def _wait_for(scene: Moves, query: str, *params: object) -> None:
    """Return once `query` counts one waiting backend; fail after 10 s."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if scene.desk.rows(query, *params) == [(1,)]:
            return
        time.sleep(0.02)
    pytest.fail(f"no request waited: {query}")


def test_a_ticket_closed_while_the_unlocked_path_waits_for_its_row_answers_closed(scene: Moves) -> None:
    """The race of `_unjudged_locked`: its unlocked read found the ticket open, then another request closed it while
    this one waited for the ticket's row; the poll answers `closed` and opens nothing."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    with ThreadPoolExecutor(max_workers=1) as worker, scene.desk.hub.pool.connection() as writer:
        with writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '5s'")
            writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
            polled = worker.submit(_post, scene, request(session))
            _wait_for(scene, WAITING_FOR_TICKET)
            writer.execute(
                "UPDATE hub.work_start SET closed_at = now(), target = NULL WHERE session_id = %s", (session,)
            )
        assert polled.result(timeout=10).json() == {"state": "closed"}


def test_a_ticket_that_became_due_while_the_unlocked_path_waited_is_judged(scene: Moves) -> None:
    """The other race of `_unjudged_locked`: its unlocked read found a live grant, then another request voided that
    grant and its retry time passed while this one waited for the ticket's row (`_Judge`); the savepoint is rolled
    back and the poll is judged under the placement lock - the device is free again, so it is granted."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    with ThreadPoolExecutor(max_workers=1) as worker, scene.desk.hub.pool.connection() as writer:
        with writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '5s'")
            writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
            polled = worker.submit(_post, scene, request(session))
            _wait_for(scene, WAITING_FOR_TICKET)
            writer.execute(
                "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s WHERE session_id = %s",
                (scene.now(), session),
            )
        assert polled.result(timeout=10).json() == {"state": "grant"}


@pytest.mark.parametrize(
    ("change", "answer"),
    [
        # another request of the same ticket judged it meanwhile and granted it: the poll renews that grant
        ("target = %(device)s, granted_at = %(now)s, expires_at = %(now)s + interval '30 seconds'", "grant"),
        # another request of the same ticket judged it meanwhile and set its next retry time: the poll waits
        ("retry_at = %(now)s + interval '3 seconds'", "waiting"),
    ],
)
def test_a_due_poll_answers_what_a_judgement_made_meanwhile_decided(scene: Moves, change: str, answer: str) -> None:
    """The race of the judged path: a due poll meets the held audit lock and its judgement is left to the hub's worker;
    another request of the same ticket is judged meanwhile. Under the lock the worker reads the ticket again and keeps
    what that judgement decided instead of judging it a second time, and the next poll answers it."""
    _, granted = scene.task(state="working")
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(granted)).json() == {"state": "grant"}
    assert waits(_post(scene, request(session, 2)).json()) == ("waiting", "busy")
    scene.desk.hub.clock.advance(3)  # due
    values = {"device": scene.short.id, "now": scene.now()}
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SET LOCAL lock_timeout = '5s'")
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        polled = worker.submit(_post, scene, request(session, 2)).result(timeout=3)
        assert polled.json() == LEFT
        _wait_for_audit_waiter(scene)
        judged = f"UPDATE hub.work_start SET {change} WHERE session_id = %(session)s"
        writer.execute(judged, {**values, "session": session})
    later.wait()
    assert _post(scene, request(session, 2)).json() == {"state": answer}


def test_a_start_never_waits_for_a_session_another_writer_holds(scene: Moves) -> None:
    """The same for the session row: a writer of the session (`transitions.lock_session`, after its task, which it may
    have committed or not yet taken) holds it; the start answers `busy` instead of waiting under the audit lock."""
    _task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute(f"SELECT id FROM hub.session WHERE id = %s {taskstate.ROW_LOCK}", (session,))
        answer = worker.submit(_post, scene, request(session)).result(timeout=20)
        assert answer.status_code == 503, answer.text
    assert _post(scene, request(session)).json() == {"state": "grant"}
