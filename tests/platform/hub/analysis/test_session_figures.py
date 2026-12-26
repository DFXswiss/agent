"""U-HUB-analysis (kept figures per session, V54, migration `20261226123000_session_figures`): the figures of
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
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World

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
    assert _rows(reads, _DELTAS) == [(0,)]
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
