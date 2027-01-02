"""Wait until a test's own connections wait for a lock, read from PostgreSQL, instead of a fixed sleep.

A lock-race test holds a lock and proves that another transaction waits for it. Holding it for a fixed sleep made the
waiting statement a hub statement over the budget, which a measuring run fails (`statement_budget.py`).
`until_waiting` returns as soon as the expected number of connections of the test's own database waits for a lock
(`pg_stat_activity.wait_event_type = 'Lock'`: advisory, row, tuple and transaction locks). The holder releases at
once, so no statement waits longer than it takes to read that.

Only the test's own database counts: each worker of the run has its own database, so a lock wait of another test on
the same server never satisfies the wait. A wait that never comes fails the test after `LIMIT` seconds, so the test
cannot pass without the wait it proves.
"""

from __future__ import annotations

import time
from typing import Any, LiteralString

from psycopg_pool import ConnectionPool

WAITING = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
"""How many connections of the test's database wait for a lock."""

LIMIT = 10.0
"""The seconds a test waits for the expected lock waits before it fails."""

STEP = 0.002
"""The seconds between two reads of `WAITING`."""


def look(connection: Any, query: LiteralString = WAITING, params: tuple[Any, ...] = ()) -> int:
    """The number `query` counts in `pg_stat_activity` now, read on `connection`, also inside its open transaction.

    The first read of the activity in a transaction keeps the list of the connections for every later one in it, until
    `pg_stat_clear_snapshot()`: without it a test that looks again and again on the connection that holds the lock
    never sees a waiting connection that was opened after its first look, for example by the hub's pool."""
    connection.execute("SELECT pg_catalog.pg_stat_clear_snapshot()")
    found = connection.execute(query, params).fetchone()
    return int(found[0]) if found else 0


def waiting(pool: ConnectionPool[Any]) -> int:
    """How many connections of the test's database wait for a lock now."""
    with pool.connection() as probe:
        found = probe.execute(WAITING).fetchone()
    return int(found[0]) if found else 0


def until_waiting(pool: ConnectionPool[Any], count: int = 1, *, what: str = "the other transaction") -> None:
    """Return once at least `count` connections of the test's database wait for a lock; fail the test when they do
    not within `LIMIT` seconds (`what` names who should wait)."""
    deadline = time.monotonic() + LIMIT
    while waiting(pool) < count:
        assert time.monotonic() < deadline, f"{what} never waited for the lock ({count} expected)"
        time.sleep(STEP)
