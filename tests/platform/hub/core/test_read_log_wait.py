"""A read never waits for a writer of the audit chain (ADR-063 section 3 amendment of 2026-12-18, ADR-1191): while
another transaction holds the global audit lock, the first row of a read key is stored in `hub.audit_read_wait` and
committed before `ReadLog.admit` returns, and the read log's sweeper appends it to the chain once the lock is free
(`agent_hub.audit.readwait`). In production a `GET /v1/orgs/{org}/pulls/open-counts` waited 3558 ms for that lock.

Each test holds the lock in a real transaction of its own, so a regression blocks `admit` and fails on the bound of
`future.result`, never by timing."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, read_audit, verify_chain
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.core.test_read_log import make_row, stored

Pool = ConnectionPool[psycopg.Connection[Any]]
WAITING = "SELECT id, action, chained_seq FROM hub.audit_read_wait ORDER BY id"


@contextmanager
def audit_lock_held(pool: Pool) -> Iterator[None]:
    """Another transaction holds the global audit lock until the block ends (a chain writer before its commit)."""
    with pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def waiting_rows(pool: Pool) -> list[tuple[Any, ...]]:
    with pool.connection() as connection:
        return [tuple(row) for row in connection.execute(WAITING).fetchall()]


def test_a_read_does_not_wait_for_the_audit_lock_and_is_chained_later(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with audit_lock_held(hub_pool), ThreadPoolExecutor(max_workers=1) as worker:
        # a regression waits for the lock here until the block ends: `result` fails after 10 s
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)  # a repeat in the window only counts
        # committed before the answer: the read's record, outside the chain while the lock is held
        [(waiting_id, action, chained_seq)] = waiting_rows(hub_pool)
        assert (action, chained_seq) == ("read.me", None)
        # the sweeper does not wait for the lock either: nothing is appended, the window stays open
        assert log.flush(all_windows=False) == 0
        assert log.pending() == 1
    assert stored(hub_pool) == []
    # the lock is free: the sweeper appends the waiting row, then the repeat that names its place
    assert log.flush() == 1
    first, repeat = stored(hub_pool)
    assert first.row.action == "read.me"
    assert (first.row.actor_id, first.row.at) == (row.actor_id, row.at)
    assert repeat.row.action == "audit.repeat"
    assert dict(repeat.row.detail) == {"action": "read.me", "repeats": 1, "first_seq": first.seq, "window_s": 300}
    assert waiting_rows(hub_pool) == [(waiting_id, "read.me", first.seq)]
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_free_lock_appends_the_read_at_once(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    log.admit(make_row())
    assert [item.row.action for item in stored(hub_pool)] == ["read.me"]
    assert waiting_rows(hub_pool) == []


def test_a_row_waiting_from_another_process_is_appended_once(hub_pool: Pool) -> None:
    """Two hub processes: the first stores a waiting row, the second's sweeper appends it; the first learns its place
    and writes its repeat with it, and no pass appends the row twice."""
    first_log, other_log = ReadLog(hub_pool), ReadLog(hub_pool)
    row = make_row()
    with audit_lock_held(hub_pool), ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(first_log.admit, row).result(timeout=10)
        worker.submit(first_log.admit, row).result(timeout=10)
    assert other_log.flush() == 0  # the other process has no window, but appends the waiting row
    assert readwait.chain(hub_pool) == {}  # nothing waits any more
    assert first_log.flush() == 1
    with hub_pool.connection() as connection:
        actions = [item.row.action for item in read_audit(connection)]
        assert verify_chain(connection).ok
    assert actions == ["read.me", "audit.repeat"]
