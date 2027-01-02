"""A read row that has its place in the audit chain leaves the waiting table a day later (ADR-3022).

`hub.audit_read_wait` holds the audit row of a read or a write while another transaction holds the audit lock
(`agent_hub.audit.readwait`). Once the read log's sweeper appended it, `hub.audit` holds the row and `chained_seq` names
its place there; the waiting row is a second copy. Only a waiting `audit.repeat` row still needs it, which names its
first row by its `id` here, so the day runs to the time of the row chained last and not to the clock: while the queue is
behind, a first row stays until its repeat row had its turn. A row that still waits is the only record of its read and
is never removed.

The rule stands in the database (`hub.audit_read_wait_expired`, migration `20270101210100_audit_read_wait_retention`),
and the function `hub.prune_audit_read_wait` is the only way through the guard of the table. A statement looks at the
`ROWS` chained rows with the lowest places in the chain, so the rows that wait never hold it up, and a pass runs at most
`STATEMENTS` statements, each in a transaction of its own (ADR-1191).
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction

Pool = ConnectionPool[psycopg.Connection[Any]]

KEEP_HOURS = 24
"""How much older than the row chained last a chained row is when it goes; the database's rule is
`hub.audit_read_wait_expired`."""
ROWS = 250
"""The chained rows a statement looks at."""
STATEMENTS = 20
"""Statements per pass: 5,000 rows a minute."""


def prune(pool: Pool, rows: int = ROWS, statements: int = STATEMENTS) -> int:
    """Remove the oldest chained rows, until a statement removes fewer than it asked for or the pass is full."""
    total = 0
    for _ in range(statements):
        with transaction(pool) as connection:
            row = connection.execute("SELECT hub.prune_audit_read_wait(%s)", (rows,)).fetchone()
        assert row is not None  # the function always returns one row
        total += int(row[0])
        if int(row[0]) < rows:
            break
    return total
