"""U-HUB-db (ADR-1191 section 4, `agent_hub.db.pool.check`): the pool lends an idle connection that shows no sign of a
break without a round trip, and a connection whose backend ended is still found and replaced before it is lent."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as hub_pool_module
from agent_hub.db.pool import open_pool
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase

Pool = ConnectionPool[psycopg.Connection[Any]]


@pytest.fixture
def one(migrated_db: HubDatabase) -> Iterator[Pool]:
    """A pool of exactly one connection, so every borrow gets the same one until it is replaced."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=1)
    try:
        yield pool
    finally:
        pool.close()


def backend(pool: Pool) -> int:
    with pool.connection() as connection:
        row = connection.execute("SELECT pg_catalog.pg_backend_pid()").fetchone()
    assert row is not None
    return int(row[0])


def settled(pool: Pool) -> None:
    """Wait until the pool's worker has reset the returned connection and put it back (it does so after the return)."""
    for _ in range(200):
        if pool.get_stats().get("pool_available", 0) == 1:
            return
        time.sleep(0.01)
    raise AssertionError("the pool did not take its connection back")


def test_a_healthy_connection_is_lent_without_a_round_trip(one: Pool) -> None:
    """The hub's own statement figures of a borrow that runs nothing: no statement at all (psycopg_pool's check sent
    an empty query on every lending, counted under the borrower as `(empty statement)`)."""
    backend(one)
    settled(one)
    owner = "pool check"
    with timing.attributed(owner), one.connection():
        pass
    assert [item for item in timing.TIMINGS.snapshot().statements if item.owner == f"job {owner}"] == []


def test_a_connection_whose_backend_ended_is_replaced_before_it_is_lent(
    one: Pool, writer: psycopg.Connection[Any]
) -> None:
    """The server ended the idle connection's backend (a restart, an administrator): its socket has the server's
    message and the end of the stream to read, so the full check runs, fails, and the pool lends a new connection."""
    first = backend(one)
    settled(one)
    assert writer.execute("SELECT pg_catalog.pg_terminate_backend(%s)", (first,)).fetchone() == (True,)
    for _ in range(200):  # the backend's exit reaches the socket
        found = writer.execute("SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE pid = %s", (first,)).fetchone()
        if found == (0,):
            break
        time.sleep(0.01)
    assert backend(one) != first


def test_a_closed_connection_is_checked_and_refused(one: Pool) -> None:
    """A closed connection is never lent as it is: the full check raises, so the pool discards it."""
    with one.connection() as connection:
        lent = connection
    lent.close()
    with pytest.raises(psycopg.OperationalError):
        hub_pool_module.check(lent)


def test_a_socket_that_cannot_be_polled_is_not_quiet(one: Pool) -> None:
    """`_quiet` answers False when the socket cannot be polled (here: the connection is closed), so the full check
    decides."""
    with one.connection() as connection:
        lent = connection
        assert hub_pool_module._quiet(connection)
    lent.close()
    assert not hub_pool_module._quiet(lent)
