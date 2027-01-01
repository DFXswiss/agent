"""The archive of removed context chunks keeps 72 hours (ADR-3022).

`hub.context_chunk_removed` takes the sealed chunks a retention or a cleanup removes from `hub.context_chunk`
(`agent_hub.storage.history`). It is a safety window for a wrong removal, not a second store: a chunk older than
`KEEP_HOURS` goes for good, the oldest first. The rule stands in the database (`hub.context_archive_expired`,
migration `20261226200100_bounded_retention`), and the function `hub.prune_context_archive` is the only way through the
append-only guard. The row of the object (`hub.context_object_removed`: owner, size, digest, times) stays.

A chunk holds up to 2 MiB, about a thousand rows of the table's TOAST, so a statement removes `CHUNKS` of them and a
pass at most `STATEMENTS` statements, each in a transaction of its own (ADR-1191: every statement within its maximum).
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage.counts import Pruned

Pool = ConnectionPool[psycopg.Connection[Any]]

KEEP_HOURS = 72
"""How long a removed chunk is kept; the database's rule is `hub.context_archive_expired`."""
CHUNKS = 2
"""Chunks removed per statement."""
STATEMENTS = 100
"""Statements per pass."""


def prune(pool: Pool, chunks: int = CHUNKS, statements: int = STATEMENTS) -> Pruned:
    """Remove the oldest expired chunks, until a statement finds fewer than it asked for or the pass is full."""
    total = Pruned()
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute(
                "SELECT pruned_chunks, pruned_bytes FROM hub.prune_context_archive(%s)", (chunks,)
            ).fetchone()
        assert row is not None  # the function always returns one row
        found = Pruned(int(row[0]), int(row[1]))
        total += found
        if found.events < chunks:
            break
    return total
