"""The lock order of `POST /v1/device/work-start` on a real PostgreSQL (`agent_hub.capacity.starts`, "Lock order"; the
deadlocks of 2026-12-18).

In production a start held its task row and waited for the global audit lock (`occupancy.lock`) while a writer that
held the audit lock waited for the same task row (`taskstate.lock_tasks`, as `agent_hub.operations.register` takes it
after the audit lock): PostgreSQL broke the cycle and the route answered `503`. Each test here drives two real
transactions in a fixed order - the second step starts only once PostgreSQL shows the first one waiting - so the
outcome never depends on timing: a regression deadlocks (or times out) on every run."""

from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.sessions import taskstate
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH, request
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
    """Return once another transaction waits for the audit lock; fail after 10 s."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if scene.desk.rows(WAITING_FOR_AUDIT, AUDIT_LOCK) == [(1,)]:
            return
        time.sleep(0.02)
    pytest.fail("the work start never waited for the audit lock")


def _post(scene: Moves, body: dict[str, Any]) -> Any:
    return scene.fleet.client(scene.short).post(PATH, json=body)


def test_a_writer_under_the_audit_lock_takes_the_task_a_waiting_start_wants(scene: Moves) -> None:
    """The production cycle, step by step: a writer takes the audit lock; the start of the same task arrives and waits
    for that lock; the writer then locks the task (`taskstate.lock_task`, the statement of the production log). The
    start holds no row while it waits, so the writer gets the task at once and commits, and the start is granted."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    with ThreadPoolExecutor(max_workers=1) as worker, scene.desk.hub.pool.connection() as writer:
        started: Future[Any] | None = None
        with writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails here, it never hangs
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            started = worker.submit(_post, scene, request(session))
            _wait_for_audit_waiter(scene)
            try:
                locked = taskstate.lock_task(writer, task)
            except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as exc:
                pytest.fail(f"the waiting work start held the task row: {exc!r}")
            assert locked is not None
            assert locked.id == UUID(task)
        answer = started.result(timeout=20)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"state": "grant"}


def test_a_start_never_waits_for_a_task_another_writer_holds(scene: Moves) -> None:
    """A writer holds the task row (`lock_task`, the first lock of every writer of the tasks area, which takes the
    audit lock after it): the start takes the audit lock, finds the task held and answers `busy` at once - `503` with
    `Retry-After: 1`, nothing stored - instead of waiting for the row under the audit lock; its `close` needs no row.
    Once the writer committed, the same poll is granted."""
    task, session = scene.task(state="working")
    scene.desk.offline(scene.room)
    with (
        ThreadPoolExecutor(max_workers=1) as worker,
        scene.desk.hub.pool.connection() as writer,
        writer.transaction(),
    ):
        assert taskstate.lock_task(writer, task) is not None
        for action in ("poll", "refuse"):
            answer = worker.submit(_post, scene, request(session, action=action)).result(timeout=20)
            assert answer.status_code == 503, answer.text
            assert answer.headers["Retry-After"] == "1"
        assert scene.desk.rows("SELECT count(*) FROM hub.work_start WHERE session_id = %s", session) == [(0,)]
        closed = worker.submit(_post, scene, request(session, action="close")).result(timeout=20)
        assert closed.json() == {"state": "closed"}
    assert _post(scene, request(session)).json() == {"state": "grant"}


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
