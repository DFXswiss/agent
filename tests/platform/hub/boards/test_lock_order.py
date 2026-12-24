"""U-HUB-boards (ADR-906 section 3, "Concurrent writes"; the one lock order `agent_hub.workitems.store.LOCK_ORDER`,
place 2b; work package WM-05): only a move takes the organization's lock of its ranks (`RANK_LOCK`), before the rows
of the tasks and the audit lock; no insert of a task takes it, in either state of the switch, so a create waits for no
move and meets no writer that takes the audit lock first - the previous hub code's insert included.

The races are deterministic: a third connection holds a lock in an open transaction, the create is started in a thread
and seen waiting (or seen not waiting), and only then the third connection goes on. Every statement of the third
connection has a `statement_timeout`, so a wait the design forbids fails the test instead of hanging it."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.boards import rank, ranks
from agent_hub.tasks import fields as task_fields_route
from agent_hub.tasks import service
from agent_hub.workitems import store
from tests.platform.hub.boards.support import capture, fields, move, rank_many, rank_of, refusal, topic
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.worklogs import support as worklogs

WAIT = 10.0


def _waiting(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ).fetchone()
    return int(found[0]) if found else 0


def _create(desk: Desk, topic_id: str | None) -> Callable[[], httpx.Response]:
    def run() -> httpx.Response:
        task, by = new_id(), desk.scene.writer
        events = [desk.scene.wg_event(by, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
        body: dict[str, Any] = {"task_id": task, "wg_id": desk.wg, "events": events}
        if topic_id is not None:
            body["topic_id"] = topic_id
        return by.browser.post("/v1/tasks", json=body)

    return run


class _Run:
    def __init__(self, work: Callable[[], Any]) -> None:
        self.result: Any = None
        self.thread = threading.Thread(target=self._run, args=(work,))
        self.thread.start()

    def _run(self, work: Callable[[], Any]) -> None:
        try:
            self.result = work()
        except BaseException as error:
            self.result = error

    def done(self) -> Any:
        self.thread.join(WAIT * 3)
        assert not self.thread.is_alive()
        return self.result


def _insert_beside_a_create(desk: Desk, topic_id: str | None) -> httpx.Response:
    """The reviewer's race: a third connection holds the audit lock; a create of the organization starts and waits for
    it; the third connection then inserts a task without a rank, as the previous hub code does after its audit row,
    and commits. With a lock of the ranks on the create this was a deadlock; without one, both go through."""
    template = capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '5s'")
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        create = _Run(_create(desk, topic_id))
        deadline = time.monotonic() + WAIT
        while _waiting(desk) == 0:
            assert time.monotonic() < deadline, "the create never waited for the audit lock"
            time.sleep(0.02)
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            (new_id(), template),
        )
    created = create.done()
    assert isinstance(created, httpx.Response), created
    return created


@pytest.mark.parametrize("with_topic", [False, True])
def test_an_insert_after_the_audit_lock_beside_a_create_never_deadlocks(desk: Desk, with_topic: bool) -> None:
    created = _insert_beside_a_create(desk, topic(desk) if with_topic else None)
    assert created.status_code == 200, created.text
    found = desk.rows("SELECT rank FROM hub.task WHERE org_id = %s", desk.org)
    assert len({row[0] for row in found}) == len(found) == 3


@switched_off
@pytest.mark.parametrize("with_topic", [False, True])
def test_switched_off_an_insert_after_the_audit_lock_beside_a_create_never_deadlocks(
    desk: Desk, with_topic: bool
) -> None:
    created = _insert_beside_a_create(desk, topic(desk) if with_topic else None)
    assert created.status_code == 200, created.text


def _creates_beside_a_held_rank_lock(desk: Desk) -> None:
    """A move holds `RANK_LOCK` (as long as it likes); every create of the organization goes through without waiting."""
    subject = topic(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]
        started = time.monotonic()
        answers = _Run(lambda: [_create(desk, None)(), _create(desk, subject)()]).done()
        assert [answer.status_code for answer in answers] == [200, 200], [answer.text for answer in answers]
        assert time.monotonic() - started < WAIT
        assert _waiting(desk) == 0


def test_a_create_waits_for_no_lock_of_the_ranks(desk: Desk) -> None:
    _creates_beside_a_held_rank_lock(desk)


@switched_off
def test_switched_off_a_create_waits_for_no_lock_of_the_ranks(desk: Desk) -> None:
    _creates_beside_a_held_rank_lock(desk)


def test_a_move_waits_for_a_held_lock_of_the_ranks(desk: Desk) -> None:
    first, second = capture(desk), capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]
        moved = _Run(lambda: move(desk, second, before=first))
        deadline = time.monotonic() + WAIT
        while _waiting(desk) == 0:
            assert time.monotonic() < deadline, "the move never waited for the lock of the ranks"
            time.sleep(0.02)
    assert moved.done().status_code == 200


def test_a_move_beside_an_insert_that_names_its_task_never_deadlocks(desk: Desk) -> None:
    """Review 2 of #1554: a move in the rank writes a key of the task (`task_rank_unique`), so its update takes the row
    `FOR UPDATE`. Three transactions: X holds the audit lock; I holds the task's row `FOR KEY SHARE` (an insert that
    names the task, as `POST /v1/device/pr-involvement`) and waits for the audit lock; F, the move, then starts; X
    last locks the task as a writer (`taskstate.lock_task`). The move takes the audit lock before the task's row (the
    one lock order of `agent_hub.sessions.taskstate`), so it queues behind I holding no lock of the row, and X locks the
    task at once; then I commits and the move takes the row `FOR UPDATE` (`taskstate.KEY_ROWS`), free by then. Had the
    move taken a writer's lock and upgraded it at its update, X would wait for the move, the move for I and I for X.
    Bounded: X's statements have a `statement_timeout`, its wait is asserted below 0.5 s, every thread is joined."""
    from agent_hub.sessions import taskstate  # noqa: PLC0415

    first, second = capture(desk), capture(desk)

    def share() -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL statement_timeout = '15s'")
            connection.execute("SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", (second,))
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))

    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SET LOCAL statement_timeout = '5s'")
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        inserting = _Run(share)
        deadline = time.monotonic() + WAIT
        while _waiting(desk) < 1:
            assert time.monotonic() < deadline, "the insert never waited for the audit lock"
            time.sleep(0.02)
        moved = _Run(lambda: move(desk, second, before=first))
        while _waiting(desk) < 2:
            assert time.monotonic() < deadline, "the move never waited for the audit lock"
            time.sleep(0.02)
        started = time.monotonic()
        assert taskstate.lock_task(holder, second) is not None
        assert time.monotonic() - started < 0.5  # the writer never waited for the move
    assert inserting.done() is None
    answer = moved.done()
    assert isinstance(answer, httpx.Response), answer
    assert answer.status_code == 200, answer.text
    assert rank_of(desk, second) < rank_of(desk, first)


def test_a_drop_with_a_spread_beside_an_insert_that_names_a_neighbour_never_deadlocks(desk: Desk) -> None:
    """Review 1 of #1554 on 5e041ba: a drop (`rank` with `status`) into a gap too narrow for a midpoint shifts a
    neighbour, whose `rank` is a key too. I, an insert that names the neighbour, holds its row `FOR KEY SHARE` and
    takes the audit lock next, as `append_audit` after such an insert does. The drop takes the audit lock before every
    task row (the one lock order of `agent_hub.sessions.taskstate`) and locks the neighbours when it plans the spread
    without waiting (`ranks.lock_neighbours`, `taskstate.KEY_ROWS`): it answers `409 conflict` (`rank`) at once and
    moves nothing, and I takes the audit lock at once; waited for under the audit lock, the neighbour's row would make
    the drop wait for I and I for it (`DeadlockDetected` after `deadlock_timeout`). Once I committed, the same drop goes
    through. Bounded: I's statements have a `statement_timeout`, its wait for the audit lock is asserted below 0.5 s,
    the drop's thread is joined."""
    first, neighbour = capture(desk), capture(desk)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "1", first)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", "1" + "0" * (rank.MAX - 2) + "2", neighbour)
    mover = capture(desk)
    shifted_from, moved_from = rank_of(desk, neighbour), rank_of(desk, mover)
    with desk.hub.pool.connection() as inserter, inserter.transaction():
        inserter.execute("SET LOCAL statement_timeout = '5s'")
        inserter.execute("SELECT 1 FROM hub.task WHERE id = %s FOR KEY SHARE", (neighbour,))
        refused = _Run(lambda: move(desk, mover, after=first, status="inProgress")).done()
        assert isinstance(refused, httpx.Response), refused
        assert refusal(refused) == (409, "conflict", {"reason": "rank"})
        started = time.monotonic()
        inserter.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert time.monotonic() - started < 0.5  # the drop holds no audit lock and waits for nothing
    assert (rank_of(desk, neighbour), rank_of(desk, mover)) == (shifted_from, moved_from)  # nothing moved
    answer = move(desk, mover, after=first, status="inProgress")
    assert answer.status_code == 200, answer.text
    assert rank_of(desk, first) < rank_of(desk, mover) < rank_of(desk, neighbour)
    assert rank_of(desk, neighbour) != shifted_from  # the spread shifted the neighbour


# ------------------------------------------------------------------------------------------------ the order itself


def _recorded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The order in which the paths take the steps of `LOCK_ORDER`: the tree, keys and ranks lock, the task's row,
    `append_events` and every audit row."""
    order: list[str] = []

    def spy(name: str, module: Any, attribute: str) -> None:
        original = getattr(module, attribute)

        def recorded(*args: Any, **kwargs: Any) -> Any:
            order.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(module, attribute, recorded)

    spy("tree", store, "lock_tree")
    spy("keys", store, "lock_keys")
    spy("ranks", store, "lock_ranks")
    spy("ranks", ranks, "lock_ranks")
    spy("row", service, "task_for_write")
    spy("row", task_fields_route, "lock_task")  # the fields route locks the row after its one check of the right
    spy("events", service, "append_events")
    spy("audit", service, "audit")
    spy("audit", task_fields_route, "audit")
    spy("audit", task_fields_route, "hold")  # the task's own row, appended with the request's next append
    spy("audit", ranks, "append_audit")
    spy("audit", ranks, "append_audits")  # a move of many appends its rows together
    return order


def test_only_a_move_takes_the_lock_of_the_ranks_and_before_the_rows(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, subject = capture(desk), capture(desk), topic(desk)
    order = _recorded(monkeypatch)
    for topic_id in (None, subject):
        assert _create(desk, topic_id)().status_code == 200
        assert "ranks" not in order
        assert order.index("events") < order.index("audit")
        order.clear()
    assert move(desk, second, before=first).status_code == 200
    assert order.index("ranks") < order.index("row") < order.index("audit")
    order.clear()
    assert rank_many(desk, [first], before=second).status_code == 200
    assert order.index("ranks") < order.index("audit")
    assert order.count("ranks") == 1
    order.clear()
    assert fields(desk, first, {"urgency": "high"}).status_code == 200
    assert "ranks" not in order


@pytest.mark.parametrize(
    ("extra", "reason"), [({}, "rank"), ({"urgency": "high"}, "rank"), ({"topic_id": "TOPIC"}, "hierarchy")]
)
def test_a_deadlock_of_a_move_answers_the_reason_of_what_it_names(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, extra: dict[str, str], reason: str
) -> None:
    first, second, subject = capture(desk), capture(desk), topic(desk)

    def broken(*_args: Any) -> Any:
        raise psycopg.errors.DeadlockDetected("deadlock")

    monkeypatch.setattr(store, "lock_ranks", broken)
    named = {name: subject if value == "TOPIC" else value for name, value in extra.items()}
    answer = fields(desk, second, {"rank": {"before_task_id": first}, **named})
    assert refusal(answer) == (409, "conflict", {"reason": reason})


def _exhausted(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The organization's source one below its last head: one create still gets a rank, the last head, above every
    other; the next one is `409 conflict` (`rank`) and stores nothing."""
    first = capture(desk)
    owner.execute("UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (rank.HEADS - 2, desk.org))
    last = capture(desk)
    assert rank_of(desk, last) == rank.head(rank.HEADS - 1)
    assert rank_of(desk, first) < rank_of(desk, last)
    before = desk.rows("SELECT count(*) FROM hub.task")
    assert refusal(_create(desk, None)()) == (409, "conflict", {"reason": "rank"})
    assert refusal(_create(desk, topic(desk))()) == (409, "conflict", {"reason": "rank"})
    assert desk.rows("SELECT count(*) FROM hub.task") == before


def test_no_rank_left_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    _exhausted(desk, owner)


# ------------------------------------------------------------------------- a deadlock is a conflict, never a failure


def _scope_head_held(desk: Desk) -> bool:
    """Whether another transaction holds the row lock of the workgroup's `scope_head` now: a probe that never waits
    (`NOWAIT`), so it proves who holds the row without making anybody wait for it."""
    with desk.hub.pool.connection() as probe:
        try:
            with probe.transaction():
                probe.execute("SELECT 1 FROM hub.scope_head WHERE scope_id = %s FOR UPDATE NOWAIT", (desk.wg,))
        except psycopg.errors.LockNotAvailable:
            return True
    return False


def _create_holding_the_scope_head(desk: Desk, topic_id: str | None) -> httpx.Response:
    """The order a create takes its rows in (`agent_hub.workitems.store.LOCK_ORDER`, step 3): a third connection holds
    the row of the organization's task counter; the create waits for it at its insert while it already holds its
    workgroup's `scope_head` row (`append_events`), which a probe that never waits finds held. So a create takes the
    `scope_head` row before the task counter, and no hub path of this release takes them the other way round, so they
    never deadlock each other. The counter is let go as soon as the create waits for it (`lock_waits`), so the create's
    statement waits only as long as the test needs to see that."""
    capture(desk)  # the organization's task counter exists
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '20s'")
        connection.execute("SELECT 1 FROM hub.task_counter WHERE org_id = %s FOR UPDATE", (desk.org,))
        create = _Run(_create(desk, topic_id))
        until_waiting(desk.hub.pool, what="the create (for the task counter)")
        assert _scope_head_held(desk), "the create waits for the task counter without holding its scope_head row"
    created = create.done()
    assert isinstance(created, httpx.Response), created
    return created


@pytest.mark.parametrize("with_topic", [False, True])
def test_a_create_takes_its_scope_head_before_the_task_counter(desk: Desk, with_topic: bool) -> None:
    created = _create_holding_the_scope_head(desk, topic(desk) if with_topic else None)
    assert created.status_code == 200, created.text


DEADLOCK_ONCE = (
    "CREATE FUNCTION hub.test_deadlock_once() RETURNS trigger LANGUAGE plpgsql AS $$"
    " BEGIN RAISE EXCEPTION 'deadlock detected (test)' USING ERRCODE = '40P01'; END $$;"
    " CREATE TRIGGER test_deadlock_once BEFORE INSERT ON hub.task FOR EACH ROW"
    " EXECUTE FUNCTION hub.test_deadlock_once()"
)
"""A test-only trigger: the next insert of a task ends with the database's code of a deadlock (`40P01`), as when the
database chose the create as the victim of a deadlock - without a real one, whose detection makes the create's
statement wait `deadlock_timeout` (the statement budget, `tests/platform/hub/statement_budget.py`)."""


@contextmanager
def _deadlock_once(owner: psycopg.Connection[Any]) -> Iterator[None]:
    owner.execute(DEADLOCK_ONCE)
    try:
        yield
    finally:
        owner.execute("DROP TRIGGER test_deadlock_once ON hub.task; DROP FUNCTION hub.test_deadlock_once()")


def _create_deadlock_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any], with_topic: bool) -> None:
    """A create the database chose as a deadlock's victim (`40P01` at its insert) is `409 conflict` (`hierarchy`,
    `agent_hub.tasks.service._concurrent`) and stores nothing."""
    capture(desk)  # the organization's task counter exists
    subject = topic(desk) if with_topic else None
    before = desk.rows("SELECT count(*) FROM hub.task")
    with _deadlock_once(owner):
        created = _create(desk, subject)()
    assert refusal(created) == (409, "conflict", {"reason": "hierarchy"})
    assert desk.rows("SELECT count(*) FROM hub.task") == before


@pytest.mark.parametrize("with_topic", [False, True])
def test_a_deadlock_of_a_create_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any], with_topic: bool) -> None:
    _create_deadlock_is_a_conflict(desk, owner, with_topic)


@switched_off
@pytest.mark.parametrize("with_topic", [False, True])
def test_switched_off_a_deadlock_of_a_create_is_a_conflict(
    desk: Desk, owner: psycopg.Connection[Any], with_topic: bool
) -> None:
    _create_deadlock_is_a_conflict(desk, owner, with_topic)


@pytest.mark.parametrize("error", [psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure])
def test_a_deadlock_of_a_move_of_many_after_its_rows_is_a_conflict(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    """The audit rows of `POST /v1/tasks/rank` come after its lock and its rows: a deadlock there (with a writer that
    holds the audit lock and waits for a moved row, as the previous hub code may) is `409 conflict` (`rank`), and
    nothing moves."""
    first, second = capture(desk), capture(desk)
    ranks_before = (rank_of(desk, first), rank_of(desk, second))

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise error("detected")

    monkeypatch.setattr(ranks, "append_audits", broken)
    assert refusal(rank_many(desk, [first], after=second)) == (409, "conflict", {"reason": "rank"})
    assert (rank_of(desk, first), rank_of(desk, second)) == ranks_before


# --------------------------------------------------------------------- the write routes of work logs (WM-16b)


def _worklogs_beside_a_held_rank_lock(desk: Desk) -> None:
    """A move holds `RANK_LOCK`; a work log and its void on a task of the organization go through without waiting."""
    task = capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        ranks.lock_ranks(connection, desk.org)  # type: ignore[arg-type]
        started = time.monotonic()
        logged = _Run(lambda: worklogs.logged(desk.scene.writer, task)).done()
        assert logged.status_code == 200, logged.text
        worklog = logged.json()["worklog"]["worklog_id"]
        voided = _Run(
            lambda: desk.scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={})
        ).done()
        assert voided.status_code == 200, voided.text
        assert time.monotonic() - started < WAIT
        assert _waiting(desk) == 0


def test_the_write_routes_of_work_logs_wait_for_no_lock_of_the_ranks(desk: Desk) -> None:
    _worklogs_beside_a_held_rank_lock(desk)


def test_the_write_routes_of_work_logs_take_no_lock_of_the_ranks(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    task = capture(desk)
    order = _recorded(monkeypatch)
    logged = worklogs.logged(desk.scene.writer, task)
    assert logged.status_code == 200, logged.text
    worklog = logged.json()["worklog"]["worklog_id"]
    voided = desk.scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={})
    assert voided.status_code == 200, voided.text
    assert "ranks" not in order
    assert {"tree", "keys"}.isdisjoint(order)


def test_another_refusal_of_an_insert_stays_what_it_is() -> None:
    with pytest.raises(psycopg.errors.CheckViolation), ranks.inserting():
        raise psycopg.errors.CheckViolation("another check")


@switched_off
def test_switched_off_no_rank_left_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    _exhausted(desk, owner)
