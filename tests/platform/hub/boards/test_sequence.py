"""U-HUB-boards (ADR-906 section 3, "The rank"; work package WM-05): the source of the ranks of new tasks is the
organization's own row `hub.task_counter` (`rank_last`, `rank_offset`). The rank is hub-internal - no client reads it
(what a reader can fetch is compared for unseen creates and spreads in `test_unseen.py`) -; these tests check the
source itself.

- Another organization's or another workgroup's creates change nothing in the ranks of a reader's tasks: each new
  head is the database's clock at its insert (at the level of the organization and of the workgroup).
- A head written from outside - on insert or on update - raises the organization's source, so the next create is
  answered 200 and stands after it (the restore: `tests/platform/hub/backup/test_roundtrip.py`).
- A head another writer took first is `409 conflict` (`rank`); no head left - also at the type's maximum - is `409`."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.boards import rank, ranks
from agent_hub.errors import HubError
from tests.platform.hub.boards.support import capture, move, rank_many, rank_of, refusal, second_wg
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

INSERT = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, rank)"
    " SELECT %s, %s, wg_id, owner_id, state, created_at, state_at, last_activity_at, %s FROM hub.task WHERE id = %s"
)
BIGINT_MAX = 2**63 - 1


def create(desk: Desk) -> Any:
    """`POST /v1/tasks` of a task without a topic: the answer."""
    task, by = new_id(), desk.scene.writer
    events = [desk.scene.wg_event(by, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
    return by.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events})


def _clock(desk: Desk) -> int:
    ((found,),) = desk.rows("SELECT floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint")
    return int(found)


def _timed(desk: Desk, make: Any) -> tuple[str, int, int]:
    """`(task, clock before, clock after)` of a create."""
    before = _clock(desk)
    task = make()
    return task, before, _clock(desk)


def _head_is_the_time(desk: Desk, timed: tuple[str, int, int]) -> None:
    task, before, after = timed
    found = rank.number(rank_of(desk, task))
    assert found is not None
    assert before <= found <= after, (before, found, after)


def _last(desk: Desk) -> int | None:
    ((found,),) = desk.rows("SELECT rank_last FROM hub.task_counter WHERE org_id = %s", desk.org)
    return None if found is None else int(found)


def test_creates_of_another_organization_change_no_rank(desk: Desk) -> None:
    """The reviewer's reproduction: the organization creates a task, five tasks are inserted for another
    organization - one of them with a head ahead of the clock -, the organization creates a second task: its heads are
    the times of its own inserts."""
    first = _timed(desk, lambda: capture(desk))
    own = _last(desk)
    other = new_id()
    with desk.hub.pool.connection() as connection, connection.transaction():
        for _ in range(4):
            connection.execute(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
                " SELECT %s, %s, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
                " WHERE id = %s",
                (new_id(), other, first[0]),
            )
        connection.execute(INSERT, (new_id(), other, rank.head(FUTURE), first[0]))
    assert _last(desk) == own  # the other organization's inserts left this organization's source alone
    second = _timed(desk, lambda: capture(desk))
    for timed in (first, second):
        _head_is_the_time(desk, timed)
    assert desk.rows("SELECT count(*) FROM hub.task_counter WHERE org_id = %s AND rank_last IS NOT NULL", other) == [
        (1,)
    ]


def test_a_head_is_the_clock_at_the_insert_not_at_the_transaction_start(desk: Desk) -> None:
    """A create whose transaction began earlier - it waited, as a create waits for the commit of the one before it on
    the counter row - takes the clock at its insert (`clock_timestamp()`), never the start of its transaction
    (`now()`): a head is the moment of the insert."""
    template = capture(desk)
    task = new_id()
    with desk.hub.pool.connection() as connection, connection.transaction():
        # the transaction begins, then waits idle in Python: a `pg_sleep` here was a statement over the budget
        # (`tests/platform/hub/statement_budget.py`)
        connection.execute("SELECT 1")
        time.sleep(0.3)
        ((start, before),) = connection.execute(
            "SELECT floor(extract(epoch FROM now()) * 1000000)::bigint,"
            " floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint"
        ).fetchall()
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            (task, template),
        )
    found = rank.number(rank_of(desk, task))
    assert found is not None
    assert before - start >= 300_000
    assert found >= before > start


def test_creates_of_another_workgroup_change_no_rank(desk: Desk) -> None:
    """The same at the level of the workgroup: a reader of the first workgroup learns nothing of the five tasks an
    admin created in a second one from the heads of their own two tasks."""
    hidden = second_wg(desk)
    first = _timed(desk, lambda: capture(desk))
    for _ in range(5):
        capture(desk, actor=desk.scene.admin, wg=hidden)
    second = _timed(desk, lambda: capture(desk))
    for timed in (first, second):
        _head_is_the_time(desk, timed)


def test_a_move_tells_nothing_of_a_task_of_another_workgroup(desk: Desk) -> None:
    """A reader of the first workgroup moves a task right after their anchor, where an admin moved a task of a second
    workgroup before: the rank answered is the one the anchor alone gives - the midpoint below the next head and the
    moved task's own salt -, whatever stands there unseen."""
    hidden_wg = second_wg(desk)
    mover = capture(desk)
    anchor = capture(desk)
    hidden = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    assert move(desk, hidden, after=anchor, actor=desk.scene.admin).status_code == 200
    answer = move(desk, mover, after=anchor)
    assert answer.status_code == 200, answer.text
    low = rank_of(desk, anchor)
    top = rank.ceiling(low) or ""
    (expected,) = ranks.with_salt([rank.between(low, top)], low, top, [UUID(mover)])
    assert rank_of(desk, mover) == expected
    assert "rank" not in answer.json()["task"]
    assert rank_of(desk, hidden) != expected


def test_a_move_of_many_tells_nothing_of_a_task_of_another_workgroup(desk: Desk) -> None:
    """The same through `POST /v1/tasks/rank`: the gap is the one between the tasks the mover reads."""
    hidden_wg = second_wg(desk)
    mover = capture(desk)
    anchor = capture(desk)
    hidden = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    low = rank_of(desk, anchor)
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", low + "5", hidden)  # right after the anchor, unseen
    answer = rank_many(desk, [mover], after=anchor)
    assert answer.status_code == 200, answer.text
    top = rank.ceiling(low) or ""
    (expected,) = ranks.with_salt([rank.between(low, top)], low, top, [UUID(mover)])
    assert rank_of(desk, mover) == expected
    assert [row["task_id"] for row in answer.json()["tasks"]] == [mover]


def test_a_move_whose_rank_an_unseen_task_holds_takes_the_one_below(desk: Desk) -> None:
    """The rank the anchor gives is held by a task of another workgroup (three digits of two IDs alike, set here by a
    statement): the move narrows its gap below it and is answered 200, its task right after the anchor."""
    hidden_wg = second_wg(desk)
    mover = capture(desk)
    anchor = capture(desk)
    hidden = capture(desk, actor=desk.scene.admin, wg=hidden_wg)
    low = rank_of(desk, anchor)
    top = rank.ceiling(low) or ""
    (taken,) = ranks.with_salt([rank.between(low, top)], low, top, [UUID(mover)])
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", taken, hidden)
    answer = move(desk, mover, after=anchor)
    assert answer.status_code == 200, answer.text
    assert low < rank_of(desk, mover) < taken


def _uuid_with(test: Any) -> UUID:
    found = 0
    while not test(ranks.salt(UUID(int=found))):
        found += 1
    return UUID(int=found)


def test_a_salt_never_breaks_the_order_nor_makes_a_head() -> None:
    late = _uuid_with(lambda value: value[0] > "5")
    # `b` + salt would pass the next rank: the midpoint moves down towards the rank before it
    assert ranks.with_salt(["b"], "a", "b5", [late]) == [rank.between("a", "b") + ranks.salt(late)]
    early = _uuid_with(lambda value: value[0] < "5")
    assert ranks.with_salt(["b"], "a", "b5", [early]) == ["b" + ranks.salt(early)]
    head = _uuid_with(lambda value: value[-1] == "i")
    (found,) = ranks.with_salt(["0000000a"], "00000001", "1", [head])  # `0000000a` + salt would be a head
    assert not rank.insert_form(found)
    assert "00000001" < found < "1"
    assert found.endswith(ranks.salt(head))
    # a salted rank equal to the next one does not fit either: the midpoint moves down
    (equal,) = ranks.with_salt(["b"], "a", "b" + ranks.salt(late), [late])
    assert "a" < equal < "b" + ranks.salt(late)
    # no salted rank fits within the longest rank: the midpoint stays as it is
    assert ranks.with_salt(["x" * 39], "x" * 38 + "w", "z", [early]) == ["x" * 39]


@switched_off
def test_switched_off_a_new_head_is_the_time(desk: Desk) -> None:
    _head_is_the_time(desk, _timed(desk, lambda: capture(desk)))


def _explicit(desk: Desk, value: str, *, update: bool) -> str:
    """A task with the explicit rank `value`: inserted with it, or updated to it."""
    template = capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        if update:
            connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (value, template))
            return template
        task = new_id()
        connection.execute(INSERT, (task, desk.org, value, template))
    return task


FUTURE = 3_000_000_000_000_000  # microseconds since 1970: in the year 2065


@pytest.mark.parametrize("update", [False, True])
def test_a_create_after_an_explicit_high_head_stands_after_it(desk: Desk, update: bool) -> None:
    written = _explicit(desk, rank.head(FUTURE), update=update)
    assert _last(desk) == FUTURE
    answer = create(desk)
    assert answer.status_code == 200, answer.text
    task = answer.json()["task"]["task_id"]
    assert rank_of(desk, task) == rank.head(FUTURE + 1) > rank_of(desk, written)


def _ahead_of_the_clock_counts_nothing(desk: Desk) -> None:
    """The source stands ahead of the clock (an explicit head of 2065, as after a restore onto a clock behind or a
    clock stepped back): the first create takes one above it, and the heads after it follow the clock again - a reader
    of the first workgroup sees between their two tasks the time between the two inserts, not the six creates (five of
    them in a workgroup the reader cannot read) that took the heads between."""
    hidden = second_wg(desk)
    _explicit(desk, rank.head(FUTURE), update=False)
    assert rank_of(desk, capture(desk)) == rank.head(FUTURE + 1)
    first = _timed(desk, lambda: capture(desk))
    for _ in range(5):
        capture(desk, actor=desk.scene.admin, wg=hidden)
    second = _timed(desk, lambda: capture(desk))
    values = [rank.number(rank_of(desk, task)) for task, _before, _after in (first, second)]
    assert values[0] is not None
    assert values[1] is not None
    distance = values[1] - values[0]
    assert second[1] - first[2] <= distance <= second[2] - first[1], (distance, first, second)
    assert values[0] > FUTURE + 1


def test_two_creates_in_one_microsecond_take_two_heads(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The clock stands still for one transaction (a function `clock_timestamp` first on its search path): the first
    insert takes the head of that moment, the second one one above it - never the same head."""
    template = capture(desk)
    owner.execute("CREATE SCHEMA frozen")
    owner.execute(
        "CREATE FUNCTION frozen.clock_timestamp() RETURNS timestamptz LANGUAGE sql"
        " AS $$ SELECT timestamptz '2060-01-01 00:00:00+00' $$"
    )
    owner.execute("GRANT USAGE ON SCHEMA frozen TO PUBLIC")
    # 2060-01-01 in microseconds since 1970: ahead of the real clock, whose head the template took
    moment = 2_840_140_800_000_000
    tasks = [new_id(), new_id()]
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL search_path = frozen, pg_catalog, hub, public")
        for task in tasks:
            connection.execute(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
                " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
                " WHERE id = %s",
                (task, template),
            )
    assert [rank_of(desk, task) for task in tasks] == [rank.head(moment), rank.head(moment + 1)]


def test_heads_ahead_of_the_clock_follow_the_clock_and_count_nothing(desk: Desk) -> None:
    _ahead_of_the_clock_counts_nothing(desk)


@switched_off
def test_switched_off_heads_ahead_of_the_clock_follow_the_clock(desk: Desk) -> None:
    _ahead_of_the_clock_counts_nothing(desk)


@switched_off
def test_switched_off_a_create_after_an_explicit_high_head_stands_after_it(desk: Desk) -> None:
    written = _explicit(desk, rank.head(FUTURE), update=False)
    assert rank_of(desk, capture(desk)) > rank_of(desk, written)


def test_an_explicit_low_head_or_a_moved_rank_leaves_the_source_alone(desk: Desk) -> None:
    capture(desk)
    last = _last(desk)
    _explicit(desk, rank.head(1), update=False)
    assert _last(desk) != 1
    later = _last(desk)
    _explicit(desk, "0000000001s", update=True)  # no head: nothing to do
    assert later is not None
    assert last is not None
    assert later >= last


def test_a_head_taken_first_by_another_writer_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The source set back below a stored head (as no writer of the hub does): the create that takes that head is
    `409 conflict` (`rank`) and stores nothing; the next one takes the following value and is created."""
    _explicit(desk, rank.head(FUTURE), update=False)
    owner.execute("UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (FUTURE - 1, desk.org))
    before = desk.rows("SELECT count(*) FROM hub.task")
    assert refusal(create(desk)) == (409, "conflict", {"reason": "rank"})
    assert desk.rows("SELECT count(*) FROM hub.task") == before
    owner.execute("UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (FUTURE, desk.org))
    answer = create(desk)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("offset", [-1, rank.HEADS, BIGINT_MAX])
def test_an_offset_out_of_range_is_refused_by_the_database(
    desk: Desk, owner: psycopg.Connection[Any], offset: int
) -> None:
    """An offset written from outside below 0 or from the number of heads on is refused (`task_counter_rank_offset`),
    so the trigger's sum of the clock and the offset never passes the type; the stored offset stays."""
    capture(desk)
    with pytest.raises(psycopg.errors.CheckViolation) as refused:
        owner.execute("UPDATE hub.task_counter SET rank_offset = %s WHERE org_id = %s", (offset, desk.org))
    assert refused.value.diag.constraint_name == "task_counter_rank_offset"
    assert desk.rows("SELECT rank_offset FROM hub.task_counter WHERE org_id = %s", desk.org) == [(0,)]
    owner.execute("UPDATE hub.task_counter SET rank_offset = %s WHERE org_id = %s", (rank.HEADS - 1, desk.org))
    assert refusal(create(desk)) == (409, "conflict", {"reason": "rank"})  # far past the last head: no head left


@pytest.mark.parametrize("last", [rank.HEADS - 1, BIGINT_MAX])
def test_no_head_left_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any], last: int) -> None:
    """The last head taken, or a stored last value at the type's maximum: `409 conflict` (`rank`), nothing stored."""
    capture(desk)
    owner.execute("UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (last, desk.org))
    before = desk.rows("SELECT count(*) FROM hub.task")
    assert refusal(create(desk)) == (409, "conflict", {"reason": "rank"})
    assert desk.rows("SELECT count(*) FROM hub.task") == before


def test_a_new_organization_s_first_head(desk: Desk) -> None:
    """An insert whose organization has no counter row yet (a task inserted with an explicit number) still gets its
    head from a row of its own."""
    template = capture(desk)
    other = new_id()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number)"
            " SELECT %s, %s, wg_id, owner_id, state, created_at, state_at, last_activity_at, 7 FROM hub.task"
            " WHERE id = %s",
            (new_id(), other, template),
        )
    assert desk.rows("SELECT last, rank_last IS NOT NULL FROM hub.task_counter WHERE org_id = %s", other) == [(7, True)]


class _Unique(psycopg.errors.UniqueViolation):
    def __init__(self, constraint: str) -> None:
        super().__init__("duplicate")
        self.constraint = constraint

    @property
    def diag(self) -> Any:
        return SimpleNamespace(constraint_name=self.constraint)


def test_a_duplicate_rank_of_a_move_is_a_conflict_and_another_duplicate_stays() -> None:
    with pytest.raises(HubError) as refused, ranks.concurrent():
        raise _Unique(ranks.UNIQUE)
    assert (refused.value.code, refused.value.detail) == ("conflict", {"reason": "rank"})
    with pytest.raises(psycopg.errors.UniqueViolation), ranks.concurrent():
        raise _Unique("task_pkey")
    with pytest.raises(psycopg.errors.UniqueViolation), ranks.inserting():
        raise _Unique("task_pkey")
