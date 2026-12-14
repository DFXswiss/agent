"""U-HUB-worklogs (ADR-906 section 9; work package WM-16b): two writers of one task's time at the same time - logs,
voids, edits and the fields route's write of the estimates - never count a log twice, never lose a change of the
remaining estimate and never void or replace one log twice; the loser is answered `409 conflict`, never a failure.

Every case is deterministic: the first writer holds the task's row lock in an open transaction, as every write of the
time takes it first (step 3 of `agent_hub.workitems.store.LOCK_ORDER`), and makes its change; the second writer - a
request of a route - is started in a thread, the test waits until the database shows it waiting for that lock, and only
then the first one commits."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from tests.platform.hub.watchers.support import execute
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.worklogs.support import capture, estimates, log, logged, spent

VOIDED = (409, "conflict", {"reason": "voided"})


def _waiters(board: Board) -> int:
    found = board.rows("SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'")
    return int(found[0][0])


def _race(board: Board, task: str, first: Callable[[Any], None], second: Callable[[], httpx.Response]) -> Any:
    """`first(connection)` under the task's row lock in an open transaction, then `second()` in a thread, which must
    wait for that lock; then `first` commits. The answer of `second` as `(status, error, detail)`."""
    out: dict[str, Any] = {}

    def run() -> None:
        out["answer"] = second()

    with board.scene.world.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
            first(connection)
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            while _waiters(board) == 0:
                assert time.monotonic() < deadline, "the second writer never waited for the task's row"
                time.sleep(0.02)
        thread.join(10)
    assert not thread.is_alive()
    answer = out["answer"]
    body = answer.json()
    return answer.status_code, body.get("error"), body.get("detail")


def _void_now(worklog: str, user: str) -> Callable[[Any], None]:
    def run(connection: Any) -> None:
        connection.execute("UPDATE hub.work_log SET voided_at = now(), voided_by = %s WHERE id = %s", (user, worklog))

    return run


def test_two_voids_of_one_log_void_it_once(board: Board) -> None:
    writer = board.scene.writer
    task = capture(board, writer)
    worklog = log(board, writer, task, 3600)["worklog"]["worklog_id"]
    found = _race(
        board,
        task,
        _void_now(worklog, writer.id),
        lambda: writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={}),
    )
    assert found == VOIDED
    assert spent(board, task) == 0
    assert board.rows("SELECT count(*) FROM hub.audit WHERE task_id = %s AND action = 'task.worklog_void'", task) == [
        (0,)
    ]


def test_two_edits_of_one_log_replace_it_once(board: Board) -> None:
    writer = board.scene.writer
    task = capture(board, writer)
    worklog = log(board, writer, task, 3600)["worklog"]["worklog_id"]
    found = _race(board, task, _void_now(worklog, writer.id), lambda: logged(writer, task, 600, replaces_id=worklog))
    assert found == VOIDED
    assert spent(board, task) == 0
    assert board.rows("SELECT count(*) FROM hub.work_log WHERE task_id = %s", task) == [(1,)]


def test_a_void_beside_an_edit_of_one_log_counts_nothing_twice(board: Board) -> None:
    """The edit voids the log and adds its replacement; the void that waited finds the log voided."""
    writer = board.scene.writer
    task = capture(board, writer)
    worklog = log(board, writer, task, 3600)["worklog"]["worklog_id"]

    def edit(connection: Any) -> None:
        _void_now(worklog, writer.id)(connection)
        connection.execute(
            "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by,"
            " replaces_id) SELECT gen_random_uuid(), org_id, task_id, user_id, started_at, 600, now(), user_id, id"
            " FROM hub.work_log WHERE id = %s",
            (worklog,),
        )

    found = _race(board, task, edit, lambda: writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={}))
    assert found == VOIDED
    assert spent(board, task) == 600


def test_two_logs_lower_the_remaining_estimate_both(board: Board) -> None:
    """No lost update: the second log reads the remaining estimate the first one committed."""
    writer = board.scene.writer
    task = capture(board, writer)
    execute(board, "UPDATE hub.task SET remaining_seconds = 10000 WHERE id = %s", task)

    def first(connection: Any) -> None:
        connection.execute("UPDATE hub.task SET remaining_seconds = remaining_seconds - 3600 WHERE id = %s", (task,))

    found = _race(board, task, first, lambda: logged(writer, task, 1800))
    assert found[0] == 200
    assert estimates(board, task) == (None, 10000 - 3600 - 1800)


@pytest.mark.parametrize("route", ["void", "edit"])
def test_a_deadlock_beside_another_writer_is_a_conflict_and_stores_nothing(board: Board, route: str) -> None:
    """A writer outside the one order (the previous hub code during a rollout) holds the log's row and then asks for
    the task's row, which the void or the edit holds while it waits for the log's row: the database ends the route's
    transaction, which waited first, and the route answers `409 conflict` (`hierarchy`, the answer of
    `agent_hub.workitems.store.concurrent`), never a `5xx`; nothing of the void or the edit is stored."""
    writer = board.scene.writer
    task = capture(board, writer)
    worklog = log(board, writer, task, 3600)["worklog"]["worklog_id"]
    out: dict[str, Any] = {}

    def run() -> None:
        if route == "void":
            out["answer"] = writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={})
        else:
            out["answer"] = logged(writer, task, 600, replaces_id=worklog)

    with board.scene.world.hub.pool.connection() as connection:
        with connection.transaction():
            # the log's row lock, by an update that changes nothing (the trigger `work_log_kept` allows it)
            connection.execute("UPDATE hub.work_log SET voided_at = NULL WHERE id = %s", (worklog,))
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            while _waiters(board) == 0:
                assert time.monotonic() < deadline, "the void never waited for the log's row"
                time.sleep(0.02)
            connection.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        thread.join(10)
    assert not thread.is_alive()
    answer = out["answer"]
    assert (answer.status_code, answer.json()["error"], answer.json()["detail"]) == (
        409,
        "conflict",
        {"reason": "hierarchy"},
    )
    assert spent(board, task) == 3600
    assert board.rows("SELECT count(*) FROM hub.work_log WHERE task_id = %s", task) == [(1,)]
    assert board.rows(
        "SELECT count(*) FROM hub.audit WHERE task_id = %s AND action IN ('task.worklog', 'task.worklog_void')", task
    ) == [(1,)]


def test_a_log_beside_the_fields_route_loses_no_estimate(board: Board) -> None:
    """The fields route's write of the estimates takes the same row lock: a log that waited reads the estimate it
    committed, and a write of the route that waited for a log overwrites what that log left."""
    writer = board.scene.writer
    task = capture(board, writer)

    def route(connection: Any) -> None:
        connection.execute("UPDATE hub.task SET estimate_seconds = 7200 WHERE id = %s", (task,))

    found = _race(board, task, route, lambda: logged(writer, task, 1800))
    assert found[0] == 200
    assert estimates(board, task) == (7200, 5400)

    def logged_first(connection: Any) -> None:
        connection.execute("UPDATE hub.task SET remaining_seconds = 0 WHERE id = %s", (task,))

    found = _race(
        board,
        task,
        logged_first,
        lambda: writer.browser.put(f"/v1/tasks/{task}/fields", json={"remaining_seconds": 100}),
    )
    assert found[0] == 200
    assert estimates(board, task) == (7200, 100)
