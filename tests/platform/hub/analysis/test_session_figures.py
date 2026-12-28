"""U-HUB-analysis (kept figures per session, V54, migrations `20261226123000_session_figures` and
`20261226190500_session_figure_identity`, `20261227042814_session_figure_waiting`,
`20261227073010_session_figure_locked`): the figures of
`GET /v1/device/workgroups/{wg}/usage` come from `hub.session_figure` and `hub.session_figure_delta` and never drift
from the sessions, usage counters, charges and operations: after every kind of write, before and after the fold of the
job `analysis.session_figures`."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.analysis import figures
from agent_hub.analysis.reads import FAILED_STATES, OPERATION_STATES
from agent_hub.jobs import Job
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.analysis.support import Reads
from tests.platform.hub.analysis.test_usage_timing import _FIGURES, _HOLD, _WAITING
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id

_TRUTH = """
SELECT s.id, s.task_id, coalesce(u.requests, 0), coalesce(u.input_tokens, 0), coalesce(u.output_tokens, 0),
  coalesce(u.cache_read_tokens, 0), coalesce(u.cache_write_tokens, 0), coalesce(u.cost_micro_usd, 0),
  (SELECT coalesce(sum(c.amount_micro_usd), 0) FROM hub.charge c WHERE c.session_id = s.id)::bigint,
  (extract(epoch FROM coalesce(s.ended_at, %(now)s) - s.created_at) * 1000)::bigint,
  (SELECT count(*) FROM hub.operation o WHERE o.session_id = s.id),
  (SELECT count(*) FROM hub.operation o WHERE o.session_id = s.id AND o.state = ANY(%(failed)s))
FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id
WHERE s.wg_id = %(wg)s AND s.created_at >= %(since)s AND s.created_at < %(until)s
"""
"""The figures as the route read them before: from the operations and charges of every session."""
_DELTAS = "SELECT count(*) FROM hub.session_figure_delta"
_FOLDABLE = _DELTAS + " d WHERE EXISTS (SELECT FROM hub.session_figure f WHERE f.session_id = d.session_id)"
"""The changes the job takes: those of the sessions that are there."""


@pytest.fixture
def reads(world: World, fleet: Fleet) -> Reads:
    return Reads.build(world, fleet)


def _rows(reads: Reads, query: str, params: Any = None) -> list[tuple[Any, ...]]:
    with reads.hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def _sum(rows: list[tuple[int, ...]]) -> tuple[int, ...]:
    return tuple(sum(row[index] for row in rows) for index in range(len(figures.FIGURES)))


def _assert_equal(reads: Reads, since: datetime | None = None, until: datetime | None = None) -> None:
    """Total, sessions and tasks of a period carry the figures of the tables themselves."""
    low, high = since or reads.ago(days=80), until or reads.now() + timedelta(seconds=1)
    params = {"wg": reads.wg, "since": low, "until": high, "now": reads.now(), "failed": list(FAILED_STATES)}
    truth = {row[0]: (row[1], tuple(int(value) for value in row[2:])) for row in _rows(reads, _TRUTH, params)}
    tasks = {task for task, _values in truth.values()}
    with reads.hub.pool.connection() as connection:
        total = figures.total(connection, reads.wg, low, high, reads.now())
        each = figures.of_sessions(connection, list(truth), reads.now())
        by_task = figures.of_tasks(connection, reads.wg, list(tasks), low, high, now=reads.now())
    assert total == (len(truth), len(tasks), _sum([values for _task, values in truth.values()]))
    assert each == {session: values for session, (_task, values) in truth.items()}
    of_task = {task: [values for owner, values in truth.values() if owner == task] for task in tasks}
    assert by_task == {task: (len(rows), _sum(rows)) for task, rows in of_task.items()}


def _fold(reads: Reads) -> int:
    folded = figures.run_fold(reads.hub.app.state.hub)
    assert _rows(reads, _FOLDABLE) == [(0,)]
    return folded


def _scene(reads: Reads) -> tuple[list[str], list[str]]:
    """Twelve sessions of five tasks over 40 days, running and ended, with counters, charges and operations."""
    chosen = random.Random(54)
    tasks = [reads.task(reads.ago(days=41)) for _ in range(5)]
    sessions, operations = [], []
    for index in range(12):
        start = reads.ago(days=chosen.random() * 40, milliseconds=chosen.random() * 1000)
        ended = None if index % 3 == 0 else start + timedelta(seconds=chosen.random() * 9000)
        session = reads.session(
            chosen.choice(tasks), start, state="working" if ended is None else "stopped", ended=ended
        )
        sessions.append(session)
        if index % 4:
            reads.usage(session, chosen.randrange(50), chosen.randrange(100_000), chosen.randrange(100_000))
        for number in range(chosen.randrange(4)):
            reads.charge(session, chosen.randrange(1, 5000), 100 * index + number + 1)
        for _ in range(chosen.randrange(6)):
            state = chosen.choice(sorted(OPERATION_STATES))
            operations.append(reads.operation(session, start + timedelta(minutes=1), state=state))
    return sessions, operations


def test_the_figures_follow_every_write(reads: Reads, owner: psycopg.Connection[Any]) -> None:
    sessions, operations = _scene(reads)
    _assert_equal(reads)
    assert _fold(reads) > 0
    _assert_equal(reads)
    writes: list[tuple[str, tuple[Any, ...]]] = [
        (
            "UPDATE hub.usage_counter SET requests = requests + 1, input_tokens = input_tokens + 7,"
            " cache_read_tokens = 3, cost_micro_usd = cost_micro_usd + 11",
            (),
        ),
        ("UPDATE hub.session SET ended_at = %s WHERE id = ANY(%s::uuid[])", (reads.now(), sessions[:4])),
        ("UPDATE hub.session SET ended_at = NULL WHERE id = %s", (sessions[1],)),
        ("UPDATE hub.operation SET state = 'failed', duplicate_of = NULL", ()),
        ("UPDATE hub.operation SET state = 'succeeded' WHERE id = ANY(%s::uuid[])", (operations[:9],)),
    ]
    for statement, params in writes:
        reads.execute(statement, *params)
        assert _rows(reads, _DELTAS) != [(0,)], statement
        _assert_equal(reads)
    _fold(reads)
    _assert_equal(reads)
    with owner.transaction():  # no route deletes these rows; the figures would follow all the same
        owner.execute("DELETE FROM hub.operation WHERE id = ANY(%s::uuid[])", (operations[5:12],))
        owner.execute("DELETE FROM hub.usage_counter WHERE session_id = %s", (sessions[2],))
    _assert_equal(reads)
    _fold(reads)
    _assert_equal(reads)


@pytest.mark.parametrize("folded", [False, True], ids=["changes waiting", "folded"])
def test_a_usage_counter_that_moves_takes_its_figures_with_it(reads: Reads, *, folded: bool) -> None:
    start = reads.ago(hours=3)
    left, right, plain = (reads.session(reads.task(start), start) for _ in range(3))
    reads.usage(left, 5, 8000, 300)
    reads.usage(plain, 2, 1600, 40)
    if folded:
        _fold(reads)
    # the same statement also counts on: the old session loses what it had, the new one gets the new values
    reads.execute(
        "UPDATE hub.usage_counter SET session_id = %s, requests = requests + 1, cost_micro_usd = 7"
        " WHERE session_id = %s",
        right,
        left,
    )
    _assert_equal(reads)
    # equal counters: only the session changes
    reads.execute("UPDATE hub.usage_counter SET session_id = %s WHERE session_id = %s", left, plain)
    _assert_equal(reads)
    _fold(reads)
    _assert_equal(reads)


def _own(reads: Reads, session: str) -> tuple[int, ...]:
    with reads.hub.pool.connection() as connection:
        [values] = figures.of_sessions(connection, [session], reads.now()).values()
    return values


def _full(reads: Reads) -> str:
    """An ended session with a counter, charges and operations."""
    start = reads.ago(hours=3)
    session = reads.session(reads.task(start), start, state="stopped", ended=reads.ago(hours=2))
    reads.usage(session, 5, 8000, 300)
    for number, amount in enumerate((11, 22)):
        reads.charge(session, amount, number + 1)
    for state in ("succeeded", "failed", "failed"):
        reads.operation(session, reads.ago(hours=2), state=state)
    return session


@pytest.mark.parametrize("folded", [False, True], ids=["changes waiting", "folded"])
def test_a_session_that_comes_back_has_its_figures_again(
    reads: Reads, owner: psycopg.Connection[Any], *, folded: bool
) -> None:
    """The counters, charges and operations of a deleted session stay stored; the job leaves the changes of a session
    that is not there, and the insert reads them again."""
    session = _full(reads)
    before = _own(reads, session)
    assert before == (5, 8000, 4000, 2000, 1000, 300, 33, 3_600_000, 3, 2)
    if folded:
        _fold(reads)
    with owner.transaction():
        owner.execute("CREATE TEMP TABLE gone AS SELECT * FROM hub.session WHERE id = %s", (session,))
        owner.execute("DELETE FROM hub.session WHERE id = %s", (session,))
    _assert_equal(reads)
    reads.execute("UPDATE hub.usage_counter SET requests = requests + 1 WHERE session_id = %s", session)
    if folded:
        assert _fold(reads) == 0
        assert _rows(reads, _DELTAS) == [(1,)]  # the change of the session that is gone waits
    with owner.transaction():
        owner.execute("INSERT INTO hub.session SELECT * FROM gone")
    for _ in range(2):
        assert _own(reads, session) == (6, *before[1:])
        _assert_equal(reads)
        _fold(reads)
    assert _rows(reads, _DELTAS) == [(0,)]


def test_a_change_beside_the_open_insert_of_a_session_is_kept(
    reads: Reads, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """A change committed after an insert that is still open took its figures is in none of them: the job must not
    take it before the session is there."""
    session = _full(reads)
    before = _own(reads, session)
    _fold(reads)
    with owner.transaction():
        owner.execute("CREATE TEMP TABLE gone AS SELECT * FROM hub.session WHERE id = %s", (session,))
        owner.execute("DELETE FROM hub.session WHERE id = %s", (session,))
    with owner.transaction():
        owner.execute("INSERT INTO hub.session SELECT * FROM gone")
        reads.execute("UPDATE hub.usage_counter SET requests = requests + 1 WHERE session_id = %s", session)
        assert figures.run_fold(reads.hub.app.state.hub) == 0
    for folded in (1, 0):
        assert _own(reads, session) == (6, *before[1:])
        _assert_equal(reads)
        assert _fold(reads) == folded


def test_the_job_gives_way_to_a_session_that_goes_and_comes_back_at_once(
    reads: Reads, owner: psycopg.Connection[Any]
) -> None:
    """The session's row goes and another one comes in one open transaction: the job adds no change to the old one."""
    session = _full(reads)
    before = _own(reads, session)
    _fold(reads)
    with owner.transaction():
        owner.execute("CREATE TEMP TABLE gone AS SELECT * FROM hub.session WHERE id = %s", (session,))
        owner.execute("DELETE FROM hub.session WHERE id = %s", (session,))
        owner.execute("INSERT INTO hub.session SELECT * FROM gone")
        reads.execute("UPDATE hub.usage_counter SET requests = requests + 1 WHERE session_id = %s", session)
        assert figures.run_fold(reads.hub.app.state.hub) == 0
    for folded in (1, 0):
        assert _own(reads, session) == (6, *before[1:])
        _assert_equal(reads)
        assert _fold(reads) == folded


@pytest.mark.parametrize("last", ["delete", "id"])
def test_the_job_never_waits_for_a_session_another_writer_moves(
    reads: Reads, owner: psycopg.Connection[Any], *, last: str
) -> None:
    """A transaction holds the row of a session it moved and then needs the lock of the fold, to delete the session or
    to give it another ID: the fold leaves that session's changes and takes the others, so none of the two waits for
    the other."""
    held, start = _full(reads), reads.ago(hours=3)
    free = reads.session(reads.task(start), start, state="stopped", ended=reads.ago(hours=2))
    reads.usage(free, 5, 8000, 300)
    _fold(reads)
    for session in (held, free):
        reads.execute("UPDATE hub.usage_counter SET requests = requests + 1 WHERE session_id = %s", session)
    expected = _own(reads, free)
    waited = "SELECT session_id::text FROM hub.session_figure_delta"
    with owner.transaction():
        owner.execute("SET LOCAL lock_timeout = '5s'")
        owner.execute("UPDATE hub.session SET created_at = created_at - interval '1 hour' WHERE id = %s", (held,))
        with reads.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '1s'")
            assert figures.fold(connection) == 1
        assert {row[0] for row in _rows(reads, waited)} == {held}
        assert _own(reads, free) == expected
        if last == "delete":
            owner.execute("DELETE FROM hub.session WHERE id = %s", (held,))
        else:
            owner.execute("UPDATE hub.session SET id = %s WHERE id = %s", (new_id(), held))
    _assert_equal(reads)
    _fold(reads)
    _assert_equal(reads)


def test_a_step_full_of_the_changes_of_a_held_session_takes_those_of_the_others(
    reads: Reads, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest changes are those of a held session, more than a step takes: the step takes the ones behind them."""
    held, start = _full(reads), reads.ago(hours=3)
    free = [reads.session(reads.task(start), start, state="stopped", ended=reads.ago(hours=2)) for _ in range(2)]
    for session in free:
        reads.usage(session, 5, 8000, 300)
    _fold(reads)
    for session in (held, held, held, *free, free[0]):
        reads.execute("UPDATE hub.usage_counter SET requests = requests + 1 WHERE session_id = %s", session)
    waiting = "SELECT session_id::text FROM hub.session_figure_delta ORDER BY id"
    assert [row[0] for row in _rows(reads, waiting)] == [held, held, held, *free, free[0]]
    monkeypatch.setattr(figures, "FOLD_ROWS", 2)
    with owner.transaction():
        owner.execute("UPDATE hub.session SET created_at = created_at - interval '1 hour' WHERE id = %s", (held,))
        with reads.hub.pool.connection() as connection:
            assert [figures.fold(connection) for _ in range(3)] == [2, 1, 0]
        assert [row[0] for row in _rows(reads, waiting)] == [held, held, held]
        _assert_equal(reads)
    assert _fold(reads) == 4  # the counter's three changes and the runtime's
    _assert_equal(reads)


def test_the_changes_of_a_held_session_go_with_the_next_pass(reads: Reads, owner: psycopg.Connection[Any]) -> None:
    session = _full(reads)
    _fold(reads)
    reads.execute("UPDATE hub.usage_counter SET requests = requests + 1 WHERE session_id = %s", session)
    with owner.transaction():
        owner.execute("UPDATE hub.session SET created_at = created_at - interval '1 hour' WHERE id = %s", (session,))
        assert figures.run_fold(reads.hub.app.state.hub) == 0
    _assert_equal(reads)
    assert _fold(reads) == 2  # the counter's change and the runtime's
    _assert_equal(reads)


@pytest.mark.parametrize("folded", [False, True], ids=["changes waiting", "folded"])
def test_a_session_with_a_new_id_has_the_figures_of_that_id(
    reads: Reads, owner: psycopg.Connection[Any], *, folded: bool
) -> None:
    """The counter, charges and operations name a session by its ID without a foreign key: those that move with it
    count, before or after the session takes the ID."""
    session, moved = _full(reads), new_id()
    before = _own(reads, session)
    if folded:
        _fold(reads)
    with owner.transaction():
        owner.execute("UPDATE hub.usage_counter SET session_id = %s WHERE session_id = %s", (moved, session))
        owner.execute("UPDATE hub.session SET id = %s WHERE id = %s", (moved, session))
        owner.execute("UPDATE hub.operation SET session_id = %s WHERE session_id = %s", (moved, session))
    # the charges are append-only: they stay with the old ID, which no session has
    after = (*before[:6], 0, *before[7:])
    for _ in range(2):
        assert _own(reads, moved) == after
        _assert_equal(reads)
        _fold(reads)
    assert _rows(reads, "SELECT count(*) FROM hub.session_figure WHERE session_id = %s", (session,)) == [(0,)]


def test_a_write_that_changes_no_figure_writes_no_delta(reads: Reads) -> None:
    sessions, _operations = _scene(reads)
    running = reads.operation(sessions[0], reads.ago(minutes=5), state="received")
    _fold(reads)
    for state in ("accepted", "executing", "succeeded"):
        reads.execute("UPDATE hub.operation SET state = %s WHERE id = %s", state, running)
    reads.execute("UPDATE hub.usage_counter SET context_used_tokens = context_used_tokens + 5")
    reads.execute("UPDATE hub.session SET model_id = 'other' WHERE id = %s", sessions[0])
    assert _rows(reads, _DELTAS) == [(0,)]
    _assert_equal(reads)


@pytest.mark.parametrize("state", sorted(OPERATION_STATES))
def test_the_triggers_count_the_failed_states_of_the_route(reads: Reads, state: str) -> None:
    session = reads.session(reads.task(reads.ago(hours=2)), reads.ago(hours=2))
    first = reads.operation(session, reads.ago(hours=1), state=state)
    failed = int(state in FAILED_STATES)
    kept = "SELECT sum(operations)::int, sum(failed_operations)::int FROM hub.session_figure_delta"
    assert _rows(reads, kept) == [(1, failed)]
    after = "succeeded" if failed else "failed"
    reads.execute("UPDATE hub.operation SET state = %s, duplicate_of = NULL WHERE id = %s", after, first)
    assert _rows(reads, kept) == [(1, 1 - failed)]


def test_the_period_bounds_the_sessions(reads: Reads) -> None:
    sessions, _operations = _scene(reads)
    starts = [
        row[0] for row in _rows(reads, "SELECT created_at FROM hub.session WHERE wg_id = %s ORDER BY 1", (reads.wg,))
    ]
    assert len(starts) == len(sessions)
    for folded in (False, True):
        if folded:
            _fold(reads)
        _assert_equal(reads, starts[2], starts[7])
        _assert_equal(reads, starts[7], starts[7] + timedelta(microseconds=1))
        _assert_equal(reads, reads.ago(days=79), reads.ago(days=70))


def test_a_rolled_back_write_changes_no_figure(reads: Reads, migrated_db: HubDatabase) -> None:
    _scene(reads)
    _fold(reads)
    writer = migrated_db.connect(migrated_db.writer_role)
    try:
        writer.execute("UPDATE hub.usage_counter SET requests = requests + 1")
        writer.execute("UPDATE hub.operation SET state = 'expired', duplicate_of = NULL")
        writer.rollback()
    finally:
        writer.close()
    assert _rows(reads, _DELTAS) == [(0,)]
    _assert_equal(reads)


def test_writers_never_wait_for_each_others_figures_or_the_fold(reads: Reads, migrated_db: HubDatabase) -> None:
    """Two writers book operations of one session and stay open, while the fold runs: with a lock timeout of 50 ms none
    of them waits."""
    session = reads.session(reads.task(reads.ago(hours=3)), reads.ago(hours=3))
    pair = [reads.operation(session, reads.ago(hours=2), state="accepted") for _ in range(2)]
    writers = [migrated_db.connect(migrated_db.writer_role) for _ in pair]
    try:
        for connection, operation in zip(writers, pair, strict=True):
            connection.execute("SET lock_timeout = '50ms'")
            connection.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", (operation,))
        assert figures.run_fold(reads.hub.app.state.hub) == 2
        for connection in writers:
            connection.commit()
    finally:
        for connection in writers:
            connection.close()
    _assert_equal(reads)
    _fold(reads)
    _assert_equal(reads)


def test_a_pass_folds_in_bounded_steps_and_gives_way_to_another(
    reads: Reads, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = reads.session(reads.task(reads.ago(hours=3)), reads.ago(hours=3))
    for _ in range(9):
        reads.operation(session, reads.ago(hours=2))
    holder = migrated_db.connect(migrated_db.writer_role)
    try:
        holder.execute("SELECT pg_advisory_xact_lock(hashtextextended('hub.session_figure_fold', 0))")
        with reads.hub.pool.connection() as connection:
            assert figures.fold(connection) == -1
        assert figures.run_fold(reads.hub.app.state.hub) == 0
        holder.rollback()
    finally:
        holder.close()
    monkeypatch.setattr(figures, "FOLD_ROWS", 4)
    with reads.hub.pool.connection() as connection:
        assert figures.fold(connection) == 4
    _assert_equal(reads)
    assert _fold(reads) == 5
    _assert_equal(reads)


def test_the_job_is_registered() -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert found["analysis.session_figures"].interval_seconds == figures.FOLD_SECONDS == 10


_HELD, _FREE = 30, 200
_OTHERS = (_HELD + 1, _FREE)
"""The sessions no other transaction holds: the first one's number and how many."""


@pytest.mark.parametrize(
    ("parts", "taken"),
    [
        pytest.param([(9, *_OTHERS), (3, 1, _HELD), (180, 1, _HELD), (200, *_OTHERS)], 209, id="held-between"),
        pytest.param([(199, 1, _HELD), (200, *_OTHERS)], 1, id="one-less-held-than-a-step-looks-at"),
        pytest.param([(200, 1, _HELD), (200, *_OTHERS)], 0, id="as-many-held-as-a-step-looks-at"),
        pytest.param([(1_500, _HELD + 1, 50)], 1_000, id="none-held"),
    ],
)
def test_a_step_looks_at_a_bounded_number_of_changes_and_takes_the_free_ones(
    reads: Reads, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, parts: list[Any], taken: int
) -> None:
    """Steps of at most 10 changes, at most 100 of them, beside a transaction that holds 30 sessions: a step looks at
    the first 200 waiting changes and takes only those of the sessions that are free. `parts`: the waiting changes in
    their order, each with its number of changes, first session and number of sessions."""
    monkeypatch.setattr(figures, "FOLD_ROWS", 10)
    with migrated_db.admin() as admin:
        admin.execute(_FIGURES, {"wg": reads.wg, "now": reads.now(), "held": _HELD, "free": _FREE})
        for changes, first, sessions in parts:
            admin.execute(_WAITING, {"changes": changes, "first": first, "sessions": sessions})
    steps = [figures.FOLD_ROWS]
    with migrated_db.admin() as holder, holder.transaction():
        holder.execute(_HOLD, {"held": _HELD})
        with reads.hub.pool.connection() as connection:
            while steps[-1] == figures.FOLD_ROWS and len(steps) <= 100:
                steps.append(figures.fold(connection))
    assert sum(steps[1:]) == taken
    assert _rows(reads, _DELTAS) == [(sum(part[0] for part in parts) - taken,)]
    assert _rows(reads, "SELECT coalesce(sum(requests), 0) FROM hub.session_figure") == [(taken,)]
