"""Connection pool of the writer role and the transaction helper (02-data-model.md section 1.4).

The hub process connects only as the writer (`AGENT_HUB_DATABASE`). Every pooled connection acts as its login role,
resolves names in `pg_catalog`, then `hub`, with `pg_temp` last, and works in UTC.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any, LiteralString

import psycopg
from psycopg_pool import ConnectionPool

from agent_core.record.connection import ConnectionString
from agent_hub.http.timing import TimedConnection, TimedCursor, attributed

SESSION: LiteralString = "SET ROLE NONE; SET search_path = pg_catalog, hub, pg_temp; SET TIME ZONE 'UTC'"
"""The session settings as one simple query: one round trip instead of one per statement and the transaction around
them. The pool resets every connection after every borrower (`reset`), so these statements ran beside every request
of the hub; one at a time they took more of the process than the routes of a page (owner rule 2026-12-12: the pages
load within 100 ms)."""


POOL_OWNER = "pool"
"""The owner of the pool's own statements (`thread pool`, `agent_hub.http.timing`): the settings of a new connection,
and the `ROLLBACK` and `reset` of a returned one. The pool's check of a connection it lends (`check_connection`) runs in
the borrower's thread and counts under the borrower's owner, not under this one."""


class HubPool(ConnectionPool[psycopg.Connection[Any]]):
    """The hub's pool: psycopg_pool's own, with the return of a connection counted under `thread pool`. The return has
    no public hook: `_return_connection` is psycopg_pool's private one, and
    `test_timing.test_the_pool_owns_the_return_of_a_connection` fails when it is no longer called."""

    def _return_connection(self, conn: psycopg.Connection[Any], *args: Any, **kwargs: Any) -> None:
        with attributed(POOL_OWNER, "thread"):
            super()._return_connection(conn, *args, **kwargs)


def _session(connection: psycopg.Connection[Any], query: LiteralString) -> None:
    """Run the settings `query` (statements without parameters) as one simple query, outside a transaction; leaves the
    connection idle and as it was (no autocommit). Never prepared: a prepared statement holds one command only. It
    counts under `thread pool`."""
    connection.autocommit = True
    try:
        with attributed(POOL_OWNER, "thread"):
            connection.execute(query, prepare=False)
    finally:
        connection.autocommit = False


def configure(connection: psycopg.Connection[Any]) -> None:
    """Session settings of every new pooled connection; leaves the connection idle. Its cursors time every statement
    (`agent_hub.http.timing.TimedCursor`), these settings and the `reset` after every borrower included."""
    connection.cursor_factory = TimedCursor
    _session(connection, SESSION)


def reset(connection: psycopg.Connection[Any]) -> None:
    """Undo what a borrower changed in the session (settings, role) before the connection is lent again."""
    _session(connection, "RESET ALL; " + SESSION)


def open_pool(
    dsn: ConnectionString,
    *,
    min_size: int = 1,
    max_size: int = 10,
    timeout: float = 30.0,
    name: str = "agent-hub",
) -> ConnectionPool[psycopg.Connection[Any]]:
    """An open pool for `dsn` (the writer's connection string); waits until `min_size` connections exist. Its
    connections time the commands they send themselves (`TimedConnection`) and their cursors every statement."""
    pool: ConnectionPool[psycopg.Connection[Any]] = HubPool(
        "",
        connection_class=TimedConnection,
        kwargs=dsn.connect_kwargs(),
        min_size=min_size,
        max_size=max_size,
        timeout=timeout,
        name=name,
        configure=configure,
        reset=reset,
        check=ConnectionPool.check_connection,
        open=False,
    )
    try:
        pool.open(wait=True, timeout=timeout)
    except BaseException:
        pool.close()
        raise
    return pool


@contextmanager
def single(pool: ConnectionPool[psycopg.Connection[Any]]) -> Iterator[psycopg.Connection[Any]]:
    """A pooled connection for one read statement, outside a transaction (autocommit): no `BEGIN` and no `COMMIT`
    around it, two round trips less than `transaction` (ADR-1191: the reads every signed request makes, the key of its
    session and the check of its audit rows). One statement sees one snapshot either way; a block that runs more than
    one statement, or writes, takes `transaction`. The connection goes back to the pool without autocommit (a broken
    one, which the pool discards, as it is: the error of the statement is the one that rises)."""
    with pool.connection() as connection:
        connection.autocommit = True
        try:
            yield connection
        finally:
            with suppress(psycopg.Error):
                connection.autocommit = False


@contextmanager
def transaction(pool: ConnectionPool[psycopg.Connection[Any]]) -> Iterator[psycopg.Connection[Any]]:
    """A pooled connection inside one transaction: committed on normal exit, rolled back on an exception."""
    with pool.connection() as connection, connection.transaction():
        yield connection
