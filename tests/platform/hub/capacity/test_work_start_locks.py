"""The lock order of `POST /v1/device/work-start` on a real PostgreSQL (`agent_hub.capacity.starts`, "Lock order"; the
deadlocks of 2026-12-18).

In production a start held its task row and waited for the global audit lock while a writer that held the audit lock
waited for the same task row (`taskstate.lock_tasks`, as `agent_hub.operations.register` takes it after the audit lock):
PostgreSQL broke the cycle and the route answered `503`. Later every start waited for that lock behind all writers of
the audit chain. Now a judgement takes the placement lock alone and only tries rows. Each test here drives two real
transactions in a fixed order - the second step starts only once PostgreSQL shows the first one waiting - so the
outcome never depends on timing: a regression deadlocks (or times out) on every run."""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import later, starts
from agent_hub.scheduler import occupancy
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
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


WAITING_FOR_LOCK = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = 0"
    " AND objid = %s AND objsubid = 1"
    " AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = pg_catalog.current_database())"
)
"""A backend of this database that waits for an advisory lock (a one-key advisory lock: `classid` the high and
`objid` the low 32 bits of the key)."""


def _wait_for_waiter(scene: Moves) -> None:
    """Return once another transaction waits for the placement lock; fail after 10 s."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if scene.desk.rows(WAITING_FOR_LOCK, occupancy.LOCK) == [(1,)]:
            return
        time.sleep(0.005)
    pytest.fail("nobody ever waited for the placement lock")


def _post(scene: Moves, body: dict[str, Any]) -> Any:
    return scene.fleet.client(scene.short).post(PATH, json=body)


LEFT = {"state": "waiting", later.POLL_AFTER: later.FIRST_POLL_MS}
"""The answer to a new ticket while another transaction holds the placement lock or a row of the start
(`later.left`)."""


def test_a_start_is_granted_while_a_writer_holds_the_audit_lock_and_keeps_no_row_from_it(scene: Moves) -> None:
    """The production cycle, step by step: a writer takes the audit lock; the start of the same task arrives and is
    judged and granted while the writer still holds it, so no try for that lock decides a start any more; the writer
    then locks the task (`taskstate.lock_task`, the statement of the production log) and gets it at once. The judgement
    changed nothing the audit chain records: it appended no row."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    audited = "SELECT count(*) FROM hub.audit WHERE action <> 'request.write'"
    before = scene.desk.rows(audited)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails here, it never hangs
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        # asked directly: the write log of the route has a row of its own for that lock (`agent_hub.audit.readwait`)
        answer = worker.submit(_dispatched, scene, request(session)).result(timeout=3)
        assert answer == {"state": "grant"}
        try:
            locked = taskstate.lock_task(writer, task)
        except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as exc:
            pytest.fail(f"the work start held the task row: {exc!r}")
        assert locked is not None
        assert locked.id == UUID(task)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    assert scene.desk.rows(audited) == before


def _dispatched(scene: Moves, body: dict[str, Any]) -> dict[str, Any]:
    """`starts.dispatch` in a transaction of its own, as the route runs it."""
    context = scene.desk.hub.app.state.hub
    with scene.desk.hub.pool.connection() as db, db.transaction():
        return starts.dispatch(
            db,
            UUID(scene.short.id),
            starts.Request(**body),
            scene.now(),
            context.config.device_online_seconds,
            effects=Effects(),
            switches=context.config.features,
        )


def test_a_placement_that_holds_the_task_and_waits_for_the_judgement_gets_its_turn(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one circle two placements could close: a writer holds the audit lock and the task row and waits for the
    placement lock (`occupancy.lock`), while the start's judgement holds that lock and comes to the same row. The
    judgement only tries the row, is rolled back and gives the lock back: the writer goes on, the start waits."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session, 9, action="close")).json() == {"state": "closed"}  # the write log's row
    original = starts._lock_owner
    booked = threading.Event()

    def books() -> None:
        with scene.desk.hub.pool.connection() as writer, writer.transaction():
            assert taskstate.lock_task(writer, task) is not None
            booked.set()
            occupancy.lock(writer)

    with ThreadPoolExecutor(max_workers=1) as worker:
        writing: list[Future[None]] = []

        def lock_owner(*args: Any, **rest: Any) -> Any:
            if not writing:
                writing.append(worker.submit(books))
                assert booked.wait(5)
                _wait_for_waiter(scene)
            return original(*args, **rest)

        monkeypatch.setattr(starts, "_lock_owner", lock_owner)
        assert _dispatched(scene, request(session)) == LEFT
        writing[0].result(timeout=5)
    assert _post(scene, request(session)).json() == {"state": "grant"}


@pytest.mark.parametrize("row", ["task", "session"])
def test_a_start_whose_task_or_session_another_writer_holds_waits_and_is_granted_after_it(
    scene: Moves, row: str
) -> None:
    """The `503` of production: a writer holds the task's or the session's row. The start only tries the row, answers at
    once that its ticket waits, and the hub's worker grants it once the writer committed; a refusal and a `close` answer
    as ever."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        held = task if row == "task" else session
        assert writer.execute(f"SELECT id FROM hub.{row} WHERE id = %s {taskstate.ROW_LOCK}", (held,)).fetchone()
        answer = worker.submit(_post, scene, request(session)).result(timeout=20)
        assert (answer.status_code, answer.json()) == (200, LEFT)
        refused = worker.submit(_post, scene, request(session, 2, action="refuse")).result(timeout=20)
        assert refused.json() == {"state": "closed"}  # it opens no ticket
        closed = worker.submit(_post, scene, request(session, 3, action="close")).result(timeout=20)
        assert closed.json() == {"state": "closed"}
    later.wait()
    assert scene.desk.rows("SELECT target IS NOT NULL FROM hub.work_start") == [(True,)]
    assert _post(scene, request(session)).json() == {"state": "grant"}


def test_polls_that_judge_nothing_never_wait_for_the_audit_lock(scene: Moves) -> None:
    """ADR-1191 (`starts._unjudged`): a writer holds the audit lock; the renewal of a live grant, a poll before its
    retry time and a `close` answer at once - each would hang until the writer commits if it took the lock, and the
    answer's timeout fails the test long before. Once the waiting ticket is due, it is judged as well
    (in its request, by the fixture `work_starts_judged_in_their_request`), and the writer still takes that ticket's
    task."""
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
        assert waits(due.json()) == ("waiting", "busy")
        assert taskstate.lock_task(writer, waiting_task) is not None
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


def test_a_call_that_judges_nothing_takes_neither_the_audit_nor_the_placement_lock(scene: Moves) -> None:
    """The renewal of a live grant, the poll of a ticket before its retry time, the poll of a held task (`moving`) and a
    `close` answer while another transaction holds both locks (`occupancy.lock`): each answer is read before they are
    given back, so a call that waited for either would not answer."""
    granted, waiting, released = (scene.task(state="working")[1] for _ in range(3))
    scene.desk.offline(scene.room)
    assert _post(scene, request(granted)).json() == {"state": "grant"}
    for ticket, session in ((2, waiting), (3, released)):
        assert waits(_post(scene, request(session, ticket)).json()) == ("waiting", "busy")
    _held(scene, released)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        occupancy.lock(writer)

        def answered(body: dict[str, Any]) -> Any:
            return worker.submit(_post, scene, body).result(timeout=20).json()  # ends a regression, bounds no time

        assert answered(request(granted)) == {"state": "grant"}
        assert answered(request(waiting, 2)) == {"state": "waiting"}
        assert answered(request(released, 3)) == {"state": "moving"}
        assert answered(request(granted, action="close")) == {"state": "closed"}
        assert answered(request(granted, 100, action="close")) == {"state": "closed"}  # a ticket never opened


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


def _meanwhile(scene: Moves, monkeypatch: pytest.MonkeyPatch, change: str, *params: object) -> None:
    """The next poll without the placement lock is overtaken after its unlocked read: `change` commits before it takes
    the ticket's row."""
    original = starts._unjudged_locked

    def overtaken(*args: Any, **rest: Any) -> dict[str, Any]:
        scene.desk.execute(change, *params)
        return original(*args, **rest)

    monkeypatch.setattr(starts, "_unjudged_locked", overtaken)


def test_a_ticket_closed_after_the_unlocked_read_answers_closed(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """The race of `_unjudged_locked`: its unlocked read found the ticket open, then another request closed it."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    closes = "UPDATE hub.work_start SET closed_at = now(), target = NULL WHERE session_id = %s"
    _meanwhile(scene, monkeypatch, closes, session)
    assert _post(scene, request(session)).json() == {"state": "closed"}


def test_a_ticket_that_became_due_after_the_unlocked_read_is_judged(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other race of `_unjudged_locked`: its unlocked read found a live grant, then another request voided that
    grant and its retry time passed (`_Judge`); the savepoint is rolled back and the poll is judged under the placement
    lock - the device is free again, so it is granted."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    voids = "UPDATE hub.work_start SET target = NULL, granted_at = NULL, retry_at = %s WHERE session_id = %s"
    _meanwhile(scene, monkeypatch, voids, scene.now(), session)
    assert _post(scene, request(session)).json() == {"state": "grant"}


def test_a_poll_whose_ticket_another_transaction_holds_answers_only_a_wait_or_a_move(scene: Moves) -> None:
    """A judgement or a report of the ticket holds its row: a poll that judges nothing answers at once and changes
    nothing. A live grant it cannot renew is no answer: the ticket waits, the worker renews the grant once the row is
    free, and the next poll answers it - as a plain grant, also where an earlier hub stored the order to give reserve
    VMs back (`yield_pool`, contracts/changes/ADR-5856.md)."""
    _, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    assert _post(scene, request(session)).json() == {"state": "grant"}
    columns = "expires_at, retry_at, target, yield_pool FROM hub.work_start"
    for yields in (False, True):
        scene.desk.execute("UPDATE hub.work_start SET yield_pool = %s", yields)
        assert _answer_of_a_held_ticket(scene, session, columns) == LEFT
        later.wait()
        renewed = scene.desk.rows("SELECT expires_at, target IS NOT NULL, yield_pool FROM hub.work_start")
        assert renewed == [(scene.now() + starts.LEASE, True, yields)]
        assert _post(scene, request(session)).json() == {"state": "grant"}
    scene.desk.execute("UPDATE hub.work_start SET target = NULL, granted_at = NULL, reason = 'busy'")
    assert _answer_of_a_held_ticket(scene, session, columns) == {"state": "waiting"}
    _held(scene, session)
    assert _answer_of_a_held_ticket(scene, session, columns) == {"state": "moving"}


def _answer_of_a_held_ticket(scene: Moves, session: str, columns: str) -> dict[str, Any]:
    before = scene.desk.rows(f"SELECT {columns}")
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        writer.execute("SELECT 1 FROM hub.work_start WHERE session_id = %s FOR UPDATE", (session,))
        scene.desk.hub.clock.advance(0.5)  # a write would move `expires_at`; the retry time never passes
        answer = worker.submit(_post, scene, request(session)).result(timeout=3)
        assert scene.desk.rows(f"SELECT {columns}") == before  # read while the row is held: the worker writes after it
    return dict(answer.json())


@pytest.mark.parametrize(
    ("change", "answer"),
    [
        # another request of the same ticket judged it meanwhile and granted it: the poll renews that grant
        ("target = %(device)s, granted_at = %(now)s, expires_at = %(now)s + interval '30 seconds'", "grant"),
        # another request of the same ticket judged it meanwhile and set its next retry time: the poll waits. Not
        # `starts.RETRY`, so a second judgement would show in the row
        ("retry_at = %(now)s + interval '5 seconds'", "waiting"),
    ],
)
def test_a_due_poll_answers_what_a_judgement_made_meanwhile_decided(scene: Moves, change: str, answer: str) -> None:
    """The race of the judged path: a due poll meets the held placement lock and its judgement is left to the hub's
    worker; another request of the same ticket is judged meanwhile. Under the lock the worker reads the ticket again and
    keeps what that judgement decided instead of judging it a second time, and the next poll answers it."""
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
        occupancy.lock(writer)
        polled = worker.submit(_post, scene, request(session, 2)).result(timeout=3)
        assert polled.json() == LEFT  # its next judgement is about to come
        _wait_for_waiter(scene)
        judged = f"UPDATE hub.work_start SET {change} WHERE session_id = %(session)s"
        writer.execute(judged, {**values, "session": session})
    later.wait()
    assert _post(scene, request(session, 2)).json() == {"state": answer}
    if answer == "waiting":
        kept = scene.desk.rows("SELECT retry_at FROM hub.work_start WHERE session_id = %s", session)
        assert kept == [(values["now"] + timedelta(seconds=5),)]
