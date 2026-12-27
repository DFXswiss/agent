"""The connections for a test's own statements: outside the hub's pool (`seeding`), or on it (`storing`).

The statement guard (`tests/platform/hub/statement_budget.py`) times every statement on a connection of the hub's pool
(`agent_hub.db.pool.open_pool`, `agent_hub.http.timing.TimedCursor`), whoever runs it: a test that seeds its scene or
prepares a step with its own SQL on such a connection makes that SQL a statement the guard counts, and a heavy seed
fails the test although no hub code ran it. A test's own statements therefore run here: on a connection of its own, with
the same role and database as the pool's (`kwargs` of the pool), never lent by the pool and never timed. Code of the
hub never runs here, so nothing the guard must see is hidden (the guard itself is unchanged).

A test that stores its scene on the hub's pool all the same uses `storing`: the guard times every statement of it as
before, and only its `COMMIT` does not wait until the write-ahead log is on the disk. A `COMMIT` that waits takes as
long as the disk of the test machine stalls, over 100 ms on a busy one (F-PR2306), and a database that is dropped after
the test gains nothing by the wait. A stall can still hold up any statement in another way, such as a full buffer of the
log. The commits of the hub's own routes and jobs stay as the hub's code makes them."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

NO_DISK_WAIT = "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
"""The commit of the running transaction does not wait for the flush of the log; the next one of the connection does as
the connection is set."""


@contextmanager
def seeding(pool: Any) -> Iterator[psycopg.Connection[Any]]:
    """A connection with the role and database of the hub's `pool`, outside it: one transaction, committed when the
    block ends without an error, rolled back otherwise, then closed. The served hub's pool names its `lane` beside the
    parameters of the connection (`agent_hub.db.opener.ServedConnection`), which PostgreSQL does not know."""
    with psycopg.connect(**{name: value for name, value in pool.kwargs.items() if name != "lane"}) as connection:
        yield connection


@contextmanager
def storing(pool: Any) -> Iterator[psycopg.Connection[Any]]:
    """A connection of the hub's `pool` in one transaction with which a test stores its own data, committed when the
    block ends without an error and rolled back otherwise. Its commit does not wait for the flush of the log
    (`NO_DISK_WAIT`), so a slow flush under the test is no slow statement of the hub."""
    with pool.connection() as connection, connection.transaction():
        connection.execute(NO_DISK_WAIT)
        yield connection
