"""U-HUB-sprints (ADR-906 section 4; work package WM-07): concurrent writers of sprints and of the tasks they hold -
one active sprint per board, a task planned into a sprint that is being completed, the capacity of a sprint - and the
place of the organization's lock of its sprints in the one lock order (`agent_hub.workitems.store.LOCK_ORDER`, place
2c): before the task's row, taken by a request that names `sprint_id`, `parent_id`, `issue_type` or `type_id` and by
every act on a sprint, never by a write of another field; a reopen racing a completion leaves no open task in the closed
sprint.

Every case is deterministic: the first writer holds the lock in an open transaction and makes its change; the second
writer - a request of a route - is started in a thread, the test waits until the database shows it waiting for the
advisory lock (or sees it finish without waiting), and only then the first one commits."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.workplan import store
from agent_hub.workplan.locks import SPRINT_LOCK
from tests.platform.hub.sprints.support import (
    END,
    START,
    act,
    active,
    fields,
    in_topic,
    plan,
    planned,
    refusal,
    scrum,
    sprint_id,
    sprint_of,
    state,
)
from tests.platform.hub.tasks.support import Desk


def _waiting(desk: Desk) -> list[str]:
    """The lock types the other sessions wait for (`pg_locks`), e.g. `advisory` or `tuple`/`transactionid`."""
    found = desk.rows("SELECT l.locktype FROM pg_locks l WHERE NOT l.granted")
    return [str(row[0]) for row in found]


def _hold(desk: Desk, first: Callable[[Any], None], second: Callable[[], httpx.Response], *, waits: bool = True) -> Any:
    """`first(connection)` in an open transaction that holds the organization's lock of its sprints, then `second()` in
    a thread; with `waits` the test sees it wait for the advisory lock before `first` commits, else it ends before."""
    out: dict[str, Any] = {}

    def run() -> None:
        out["answer"] = second()

    with desk.scene.world.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (SPRINT_LOCK, desk.org))
            first(connection)
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            if waits:
                while "advisory" not in _waiting(desk):
                    assert time.monotonic() < deadline, "the second writer never waited for the lock of the sprints"
                    time.sleep(0.02)
            else:
                thread.join(10)
                assert not thread.is_alive(), "the second writer waited for the lock of the sprints"
        thread.join(10)
    assert not thread.is_alive()
    answer = out["answer"]
    body = answer.json()
    return answer.status_code, body.get("error"), body.get("detail")


def test_two_starts_of_one_board_leave_one_active_sprint(desk: Desk) -> None:
    board, _topic = scrum(desk)
    first, second = sprint_of(desk, board), sprint_of(desk, board)

    def started(connection: Any) -> None:
        connection.execute(
            "UPDATE hub.sprint SET state = 'active', start_date = %s, end_date = %s, started_at = now(),"
            " started_by = %s WHERE id = %s",
            (START, END, desk.scene.writer.id, first),
        )

    found = _hold(desk, started, lambda: act(desk, second, "start", start_date=START, end_date=END))
    assert found == (409, "conflict", {"reason": "sprint_active"})
    assert (state(desk, first), state(desk, second)) == (("active", False), ("planned", False))


def test_a_task_planned_into_a_sprint_that_is_being_completed_is_refused(desk: Desk) -> None:
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    (task,) = in_topic(desk, topic_id, 1)

    def completed(connection: Any) -> None:
        connection.execute(
            "UPDATE hub.sprint SET state = 'closed', completed_at = now(), completed_by = %s WHERE id = %s",
            (desk.scene.writer.id, sprint),
        )

    found = _hold(desk, completed, lambda: plan(desk, task, sprint))
    assert found == (400, "request_invalid", {"pointers": ["/sprint_id"]})
    assert sprint_id(desk, task) is None


def test_two_writers_never_overfill_a_sprint(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    first, second = in_topic(desk, topic_id, 2)
    monkeypatch.setattr(store, "CAPACITY", 1)

    def filled(connection: Any) -> None:
        connection.execute("UPDATE hub.task SET sprint_id = %s WHERE id = %s", (sprint, first))

    found = _hold(desk, filled, lambda: plan(desk, second, sprint))
    assert found == (413, "quota_exceeded", {"quota": {"scope": "sprint", "limit": 1, "used": 2}})
    assert (sprint_id(desk, first), sprint_id(desk, second)) == (sprint, None)


def test_a_sprint_act_waits_for_a_planning_request(desk: Desk) -> None:
    """Completing a sprint holds the lock before its rows: an act on a sprint waits for every planning request of the
    organization that holds it, and then reads what it committed."""
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    (task,) = in_topic(desk, topic_id, 1)

    def planning(connection: Any) -> None:
        connection.execute("UPDATE hub.task SET sprint_id = %s WHERE id = %s", (sprint, task))

    found = _hold(desk, planning, lambda: act(desk, sprint, "complete"))
    assert found[0] == 200
    assert sprint_id(desk, task) is None  # the completion saw the task and moved it to the backlog


def test_a_write_of_the_type_takes_the_lock_of_the_sprints(desk: Desk) -> None:
    """A type can make a task with a parent a sub-task, which puts it into its parent's sprint, so a write of the type
    holds the lock before the task's row, as a write of the sprint or the parent does (`SPRINT_FIELDS`)."""
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    found = _hold(desk, lambda connection: None, lambda: fields(desk, task, {"issue_type": "bug"}))
    assert found[0] == 200
    assert sprint_id(desk, task) == sprint


def test_a_task_reopened_while_its_sprint_is_completed_leaves_the_sprint(desk: Desk) -> None:
    """A completion takes the audit lock before the tasks of its sprint, as every writer of a task does
    (`agent_hub.sessions.taskstate`): a reopen of one of them, whose state change holds that lock, makes the completion
    wait, and the completion then sees the task open and moves it; no open task stays in the closed sprint."""
    board, topic_id = scrum(desk)
    sprint = active(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint)
    assert fields(desk, task, {"status": "completed"}).status_code == 200
    out: dict[str, Any] = {}
    with desk.scene.world.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute(
                "UPDATE hub.task SET state = 'idle', closed_at = NULL, completed_by = NULL, status = 'todo'"
                " WHERE id = %s",
                (task,),
            )
            thread = threading.Thread(target=lambda: out.setdefault("answer", act(desk, sprint, "complete")))
            thread.start()
            deadline = time.monotonic() + 10
            while "advisory" not in _waiting(desk):
                assert time.monotonic() < deadline, "the completion never waited for the reopen"
                time.sleep(0.02)
        thread.join(10)
    assert not thread.is_alive()
    assert out["answer"].status_code == 200
    assert out["answer"].json()["to_backlog"] == 1
    assert (state(desk, sprint), sprint_id(desk, task)) == (("closed", False), None)


@pytest.mark.parametrize("body", [{"status": "inProgress"}, {"points": 3}, {"urgency": "high"}])
def test_a_write_of_another_field_takes_no_lock_of_the_sprints(desk: Desk, body: dict[str, Any]) -> None:
    board, topic_id = scrum(desk)
    (task,) = in_topic(desk, topic_id, 1)
    planned(desk, task, sprint_of(desk, board))
    found = _hold(desk, lambda connection: None, lambda: fields(desk, task, body), waits=False)
    assert found[0] == 200


def test_the_lock_of_the_sprints_comes_before_the_task_s_row(desk: Desk) -> None:
    """A planning request waits for the lock of the sprints without holding the task's row: another writer of the task
    takes the row at once meanwhile (no lock-order inversion with the writers of a sprint's tasks)."""
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    (task,) = in_topic(desk, topic_id, 1)
    out: dict[str, Any] = {}
    with desk.scene.world.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (SPRINT_LOCK, desk.org))
            thread = threading.Thread(target=lambda: out.setdefault("answer", plan(desk, task, sprint)))
            thread.start()
            deadline = time.monotonic() + 10
            while "advisory" not in _waiting(desk):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            with desk.scene.world.hub.pool.connection() as other, other.transaction():
                other.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE NOWAIT", (task,))
        thread.join(10)
    assert out["answer"].status_code == 200
    assert sprint_id(desk, task) == sprint


def test_a_deadlock_of_a_sprint_act_is_a_conflict(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """No two writers of this release close a circle (the lock comes first); a deadlock the database still chose a
    sprint act for (the previous hub code during a rollout) is `409 conflict`, never a failure."""
    board, _topic = scrum(desk)
    sprint = sprint_of(desk, board)

    def deadlock(*args: Any, **kwargs: Any) -> None:
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    monkeypatch.setattr(store, "lock_sprints", deadlock)
    assert refusal(act(desk, sprint, "start", start_date=START, end_date=END)) == (
        409,
        "conflict",
        {"reason": "hierarchy"},
    )
    assert state(desk, sprint) == ("planned", False)
