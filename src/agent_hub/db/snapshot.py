"""One snapshot for a page of a list and its total (contracts/changes/LISTS-HUB-PARTS.md).

`read(pool, work)` runs `work(connection)` in one `REPEATABLE READ` transaction, so every statement of it sees the same
commits. The check of a right may write: the first access of a support person under a release is noted
(`agent_hub.support.store.note_access`). When two first requests of that person meet, the one whose snapshot is older
than the other's row gets a serialization failure; it is read once more in a new snapshot, which holds the row.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

Connection = psycopg.Connection[Any]


def read[T](pool: ConnectionPool[Connection], work: Callable[[Connection], T]) -> T:
    """The answer of `work` from one snapshot (module docstring)."""

    def attempt() -> T:
        with pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return work(connection)

    try:
        return attempt()
    except psycopg.errors.SerializationFailure:
        return attempt()
