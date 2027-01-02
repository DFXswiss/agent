"""U-HUB-boards (ADR-906 section 3; the one lock order `agent_hub.workitems.store.LOCK_ORDER`, place 2b; work package
WM-05): concurrent writers of ranks and of boards.

Every case is deterministic, as the races of WM-03 are: the first writer holds a lock in an open transaction, the
second - a request of a route or a statement on another connection - is started in a thread and seen waiting for that
advisory lock in `pg_stat_activity`, and only then the first one commits. Two moves into one gap, a move beside a
create and two creates never take one rank; a board written beside a status that goes is judged against what the
change committed; a write of other fields waits for no rank.

A move takes the organization's lock of its ranks, then the audit lock, then the rows of its tasks without waiting for
them; it reads its gap after that."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.boards import rank, ranks
from agent_hub.errors import HubError
from tests.platform.hub.boards.support import (
    Flow,
    assign,
    capture,
    column,
    fields,
    move,
    order,
    put_board,
    rank_many,
    rank_of,
    refusal,
    status,
    topic,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk


def _waiters(desk: Desk, event: str = "advisory") -> int:
    """The sessions that wait for a lock of the kind `event` (`advisory`, or any lock for "")."""
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND (%s = '' OR wait_event = %s)",
            (event, event),
        ).fetchone()
    return int(found[0]) if found else 0


def _race(desk: Desk, first: Callable[[Any], None], second: Callable[[], Any], event: str = "advisory") -> Any:
    """`first(connection)` in an open transaction, then `second()` in a thread, which must wait for a lock (an advisory
    one unless `event` says otherwise); then `first` commits. The result (or the exception) of `second`."""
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
            while _waiters(desk, event) == 0:
                assert time.monotonic() < deadline, "the second writer never waited for the lock"
                time.sleep(0.02)
        thread.join(10)
    assert not thread.is_alive()
    return out.get("error", out.get("result"))


def _hold_and_move(desk: Desk, task: str, value: str) -> Callable[[Any], None]:
    """The first writer: the organization's lock of its ranks, then a new rank for `task`. A move also takes the audit
    lock between the two; it is left out here, since the second writer waits for the lock of the ranks before it."""

    def run(connection: Any) -> None:
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]
        connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (value, task))

    return run


def test_two_moves_into_one_gap_take_two_ranks(desk: Desk) -> None:
    first, second, one, two = (capture(desk) for _ in range(4))
    middle = rank.between(rank_of(desk, first), rank_of(desk, second))
    found = _race(desk, _hold_and_move(desk, one, middle), lambda: move(desk, two, after=first))
    assert found.status_code == 200, found.text
    assert order(desk, [first, second, one, two]) == [first, two, one, second]
    values = [rank_of(desk, task) for task in (first, second, one, two)]
    assert len(set(values)) == 4


def test_a_create_waits_for_no_move_and_stands_after_it(desk: Desk) -> None:
    """A writer holds `RANK_LOCK` and a new rank at the end, as a move does, and has not committed; a create of the same
    organization neither waits for that lock nor takes the rank, and its task stands after the moved one. The audit
    lock, which a move holds as well, is left out: a create waits for it like every writer of an audit row."""
    first, last = capture(desk), capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]
        low, high = ranks.gap(connection, desk.org, rank_of(desk, last), True, [UUID(first)])  # type: ignore[arg-type]
        moved = ranks.fill(low, rank.limit(low, high), 1)[0]
        connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (moved, first))
        started = time.monotonic()
        created = capture(desk)
        assert time.monotonic() - started < 5
        assert _waiters(desk) == 0
    assert rank_of(desk, first) == moved
    assert order(desk, [first, last, created]) == [last, first, created]


def test_a_move_to_the_end_waits_for_a_create_and_stays_below_it(desk: Desk) -> None:
    """A create took its rank and has not committed when a move to the end starts. The insert holds the audit lock (the
    trigger `task_core_pull_titles`), which the move takes after the lock of the ranks and before its task's row and its
    gap: the move waits there, the insert commits, and only then the move reads its gap, in which it sees the new task.
    It stands between the last task and the new one and takes no rank of a new task's form, so both commit."""
    first, last = capture(desk), capture(desk)
    created = new_id()

    def create(connection: Any) -> None:
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            (created, last),
        )

    found = _race(desk, create, lambda: move(desk, first, after=last))
    assert found.status_code == 200, found.text
    moved = rank_of(desk, first)
    assert not rank.insert_form(moved)
    found = desk.rows("SELECT rank FROM hub.task WHERE org_id = %s", desk.org)
    assert len({row[0] for row in found}) == len(found) == 3
    assert order(desk, [first, last, created]) == [last, first, created]


def test_two_inserts_of_the_previous_code_take_two_ranks(desk: Desk) -> None:
    template = capture(desk)

    def insert(connection: Any) -> None:
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            (new_id(), template),
        )

    def other() -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            insert(connection)

    # the second insert waits for the first one's row of the task counter (`task_number`), never for a rank lock: each
    # takes its own head on that row
    assert _race(desk, insert, other, event="") is None
    found = desk.rows("SELECT rank FROM hub.task WHERE org_id = %s", desk.org)
    assert len({row[0] for row in found}) == len(found) == 3


def test_a_move_of_many_beside_a_move_of_one(desk: Desk) -> None:
    first, second, one, two = (capture(desk) for _ in range(4))
    middle = rank.between(rank_of(desk, first), rank_of(desk, second))
    found = _race(desk, _hold_and_move(desk, one, middle), lambda: rank_many(desk, [two], after=first))
    assert found.status_code == 200, found.text
    assert order(desk, [first, second, one, two]) == [first, two, one, second]


def test_a_write_of_other_fields_waits_for_no_rank(desk: Desk) -> None:
    task = capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]
        started = time.monotonic()
        assert fields(desk, task, {"urgency": "high"}).status_code == 200
        assert time.monotonic() - started < 5


def test_a_board_written_beside_a_status_that_goes(desk: Desk) -> None:
    flow = Flow(desk)
    review = new_id()
    flow.statuses.append(status(review, "inProgress"))
    flow.saved()
    topic_id = topic(desk)
    assert assign(desk, topic_id, flow.id).status_code == 200

    def archive(connection: Any) -> None:
        # the organization's lock of its configuration, as the archive of a status takes it first
        connection.execute("SELECT pg_advisory_xact_lock(742180906, hashtext(%s))", (desk.org,))
        connection.execute("UPDATE hub.workflow_status SET archived_at = now() WHERE id = %s", (review,))

    found = _race(desk, archive, lambda: put_board(desk, new_id(), [column(new_id(), review)], topic_id=topic_id))
    assert refusal(found) == (400, "request_invalid", {"pointers": ["/columns/0/statuses/0"]})


@pytest.mark.parametrize("error", [psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure])
def test_a_deadlock_of_a_move_is_a_conflict(error: type[Exception]) -> None:
    with pytest.raises(HubError) as refused, ranks.concurrent():
        raise error("detected")
    assert (refused.value.code, refused.value.detail) == ("conflict", {"reason": "rank"})


def test_the_lock_order_of_a_move(desk: Desk) -> None:
    """The fields route takes the organization's lock of its ranks (place 2b of `LOCK_ORDER`), then the audit lock, then
    the task's row: while another writer holds the rank lock, a move waits for it without holding the audit lock or the
    task's row, so a write of the task's other fields, which takes both, is not blocked by the waiting move."""
    task, anchor = capture(desk), capture(desk)
    plain: dict[str, int] = {}

    def first(connection: Any) -> None:
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]

    def second() -> Any:
        return move(desk, task, after=anchor)

    out: dict[str, Any] = {}
    with desk.hub.pool.connection() as connection:
        with connection.transaction():
            first(connection)
            thread = threading.Thread(target=lambda: out.setdefault("found", second()))
            thread.start()
            deadline = time.monotonic() + 10
            while _waiters(desk) == 0:
                assert time.monotonic() < deadline
                time.sleep(0.02)
            # the waiting move holds neither the audit lock nor the task's row: this write goes through at once
            plain["status"] = fields(desk, task, {"urgency": "low"}).status_code
        thread.join(10)
    assert plain == {"status": 200}
    assert out["found"].status_code == 200
    assert order(desk, [task, anchor]) == [anchor, task]
