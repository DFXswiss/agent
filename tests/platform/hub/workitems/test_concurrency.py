"""U-HUB-workitems (ADR-906 section 2, "Concurrent writes"; work package WM-03): two writers that change the
hierarchy of one workgroup at the same time never build what neither could alone - a cycle, a fourth level, a story
under a story, a sub-task on another topic than its parent, a parent beyond its bound of children - and a write the
other one made impossible is answered `409 conflict`, never a failure.

Every case is deterministic: the first writer changes the hierarchy in an open transaction and so holds the
workgroup's lock of its trees (`agent_hub.workitems.store.TREE_LOCK`, taken by the trigger `task_tree`); the second
writer - a statement on a second connection (the guard of the trigger, for every writer) or a request of the fields
route (its checks read under the same lock, which the route takes before the task's row) - is started in a thread, the
test waits until the database shows it waiting for that advisory lock, and only then the first one commits."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.workitems import store, task_fields
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import capture, fields, refusal, start, stored, task_of, topic

HIERARCHY = (409, "conflict", {"reason": "hierarchy"})


def _waiters(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
        ).fetchone()
    return int(found[0]) if found else 0


def _race(desk: Desk, first: Callable[[Any], None], second: Callable[[], Any]) -> Any:
    """`first(connection)` in an open transaction, then `second()` in a thread, which must wait for the lock of the
    trees; then `first` commits. The result (or the exception) of `second`."""
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = second()
        except BaseException as error:
            out["error"] = error

    with desk.hub.pool.connection() as connection:
        with connection.transaction():
            first(connection)
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            while _waiters(desk) == 0:
                assert time.monotonic() < deadline, "the second writer never waited for the lock of the trees"
                time.sleep(0.02)
        thread.join(10)
    assert not thread.is_alive()
    if "error" in out:
        return out["error"]
    return out["result"]


def _statement(desk: Desk, sql: str, *params: object) -> Callable[[], Any]:
    """A statement of another writer (the previous hub code, any statement) on its own connection."""

    def run() -> Any:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(sql, params)
        return None

    return run


def _set(sql: str, *params: object) -> Callable[[Any], None]:
    def run(connection: Any) -> None:
        connection.execute(sql, params)

    return run


# ------------------------------------------------------------------------------------------------ for every writer


def test_two_writers_cannot_build_a_cycle(desk: Desk) -> None:
    first, second = capture(desk), capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", second, first),
        _statement(desk, "UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", first, second),
    )
    assert isinstance(found, psycopg.errors.CheckViolation)
    assert found.diag.constraint_name == "task_tree_level"
    assert (stored(desk, first)[2], stored(desk, second)[2]) == (second, None)


@pytest.mark.parametrize("order", ["loner_first", "move_first"])
def test_two_writers_cannot_build_a_fourth_level(desk: Desk, order: str) -> None:
    epic = task_of(desk, "epic")
    story = task_of(desk, "story", epic)
    sub = task_of(desk, "subtask", story)
    loner = capture(desk)
    demote = ("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", story, loner)
    attach = ("UPDATE hub.task SET parent_id = %s WHERE id = %s", loner, sub)
    one, two = (demote, attach) if order == "loner_first" else (attach, demote)
    found = _race(desk, _set(*one), _statement(desk, *two))
    assert isinstance(found, psycopg.errors.CheckViolation)
    depth = desk.rows(
        "SELECT count(*) FROM hub.task c JOIN hub.task p ON p.id = c.parent_id JOIN hub.task g ON g.id = p.parent_id"
        " JOIN hub.task e ON e.id = g.parent_id WHERE c.wg_id = %s",
        desk.wg,
    )[0][0]
    assert depth == 0


def test_two_writers_cannot_put_a_story_under_a_story(desk: Desk) -> None:
    epic = task_of(desk, "epic")
    story = capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET issue_type = 'story' WHERE id = %s", epic),
        _statement(desk, "UPDATE hub.task SET issue_type = 'story', parent_id = %s WHERE id = %s", epic, story),
    )
    assert isinstance(found, psycopg.errors.CheckViolation)
    assert stored(desk, story)[2] is None


def test_a_new_sub_task_takes_the_topic_its_parent_committed(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    story = task_of(desk, "story", topic_id=first)
    task = capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET topic_id = %s WHERE id = %s", second, story),
        _statement(desk, "UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", story, task),
    )
    assert found is None
    assert stored(desk, task)[4] == second


# ------------------------------------------------------------------------------------------------ through the route


def _request(desk: Desk, task: str, body: dict[str, Any]) -> Callable[[], Any]:
    return lambda: fields(desk, task, body)


def test_the_route_refuses_a_cycle_another_writer_made(desk: Desk) -> None:
    first, second = capture(desk), capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", second, first),
        _request(desk, second, {"issue_type": "subtask", "parent_id": first}),
    )
    assert refusal(found) == HIERARCHY


def test_the_route_refuses_a_fourth_level_and_a_story_under_a_story(desk: Desk) -> None:
    epic = task_of(desk, "epic")
    story = task_of(desk, "story", epic)
    sub = task_of(desk, "subtask", story)
    loner = capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET issue_type = 'subtask', parent_id = %s WHERE id = %s", story, loner),
        _request(desk, sub, {"parent_id": loner}),
    )
    assert refusal(found) == HIERARCHY
    other_epic, other = task_of(desk, "epic"), capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET issue_type = 'story' WHERE id = %s", other_epic),
        _request(desk, other, {"issue_type": "story", "parent_id": other_epic}),
    )
    assert refusal(found) == HIERARCHY


def test_the_route_gives_a_new_sub_task_the_topic_its_parent_committed(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    story = task_of(desk, "story", topic_id=first)
    task = capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET topic_id = %s WHERE id = %s", second, story),
        _request(desk, task, {"issue_type": "subtask", "parent_id": story}),
    )
    assert found.status_code == 200, found.text
    assert found.json()["task"]["topic_id"] == second == stored(desk, task)[4]


def test_the_bound_of_children_counts_what_another_writer_committed(desk: Desk, monkeypatch: Any) -> None:
    monkeypatch.setattr(task_fields, "CHILDREN_MAX", 2)
    epic = task_of(desk, "epic")
    task_of(desk, "story", epic)
    second, third = capture(desk), capture(desk)
    found = _race(
        desk,
        _set("UPDATE hub.task SET issue_type = 'story', parent_id = %s WHERE id = %s", epic, second),
        _request(desk, third, {"issue_type": "story", "parent_id": epic}),
    )
    assert refusal(found) == (413, "quota_exceeded", {"quota": {"scope": "task", "limit": 2, "used": 2}})
    assert desk.rows("SELECT count(*) FROM hub.task WHERE parent_id = %s", epic)[0][0] == 2


def test_a_start_of_keys_numbers_the_task_another_writer_moved_in(desk: Desk) -> None:
    """The start waits for the organization's lock of its keys (`KEY_LOCK`), which the trigger `task_key_assign` of a
    move into the topic holds until it commits, and then numbers the moved task: no task of a started topic is left
    without a key."""
    subject = topic(desk)
    there, moved = capture(desk), capture(desk)
    desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", subject, there)
    found = _race(
        desk, _set("UPDATE hub.task SET topic_id = %s WHERE id = %s", subject, moved), lambda: start(desk, subject)
    )
    assert found.status_code == 200, found.text
    keys = desk.rows("SELECT task_id, number FROM hub.task_key WHERE topic_id = %s AND ended_at IS NULL", subject)
    assert sorted(str(task) for task, _number in keys) == sorted([there, moved])
    assert sorted(number for _task, number in keys) == [1, 2]


@pytest.mark.parametrize(
    "error", [psycopg.errors.DeadlockDetected("deadlock"), psycopg.errors.SerializationFailure("serialization")]
)
def test_a_deadlock_or_serialization_failure_is_a_conflict_never_a_failure(
    desk: Desk, monkeypatch: Any, error: Exception
) -> None:
    """Possible only beside a writer that takes the locks in another order (the previous hub code): the database
    chooses this transaction, which is rolled back, and the route answers the existing refusal."""
    task = capture(desk)

    def broken(*_args: Any) -> Any:
        raise error

    monkeypatch.setattr(store, "level_of", broken)
    assert refusal(fields(desk, task, {"issue_type": "bug"})) == HIERARCHY
    assert stored(desk, task)[0] == "task"


def test_the_trigger_is_the_guard_of_last_resort_and_answered_as_a_conflict(desk: Desk, monkeypatch: Any) -> None:
    """A check the route missed (here switched off on purpose) is refused by the trigger `task_tree`, and the route
    answers `409 conflict` instead of a failure."""
    monkeypatch.setattr(task_fields, "_tree", lambda *_args, **_options: None)
    epic = task_of(desk, "epic")
    task = capture(desk)
    assert refusal(fields(desk, task, {"issue_type": "subtask", "parent_id": epic})) == HIERARCHY
    assert stored(desk, task)[:3] == ("task", None, None)
