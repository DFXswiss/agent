"""Replace every connection of a test's pool by a new one, as a restart does, and no connection more.

A closed connection given back is discarded, and the pool opens another in its place, each in a worker of its own.
`ConnectionPool.wait` returns once the pool's minimum is there, for the pools of the tests one. Who borrows the next
one before it is open makes the pool grow: it opens an additional connection, which the test knows nothing of and did
not prepare, and a later request may run on it. So `renewed` waits until all of them are open before it borrows them.
"""

from __future__ import annotations

import time
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

LIMIT = 30.0
"""The seconds `renewed` waits for the connections before it fails the test."""

STEP = 0.005
"""The seconds between two looks at the pool."""


def renewed(pool: ConnectionPool[Any]) -> list[psycopg.Connection[Any]]:
    """Every connection of `pool` closed, replaced by a new one and borrowed: the caller prepares them and gives each
    back with `putconn`."""
    for connection in _every(pool):
        connection.close()
        pool.putconn(connection)
    return _every(pool)


def _every(pool: ConnectionPool[Any]) -> list[psycopg.Connection[Any]]:
    """Borrow every connection of the pool, once each of them is open and lent to nobody; also one the pool opens
    meanwhile, because another thread borrowed one in between."""
    deadline = time.monotonic() + LIMIT
    while True:
        found = pool.get_stats()
        size, idle = found.get("pool_size", 0), found.get("pool_available", 0)
        if size == idle > 0:
            break
        assert time.monotonic() < deadline, f"{idle} of the pool's {size} connections are open and idle"
        time.sleep(STEP)
    lent: list[psycopg.Connection[Any]] = []
    while len(lent) < pool.get_stats().get("pool_size", 0):
        lent.append(pool.getconn())
    return lent
