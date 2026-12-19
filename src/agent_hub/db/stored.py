"""A transaction that stores no row commits without waiting for the disk (ADR-1191 section 4).

A write route locks its rows before it decides whether anything changes: a repeated report of
`POST /v1/device/pr-outcomes` holds its tasks `FOR NO KEY UPDATE` and their attention rows `FOR UPDATE`
(`agent_hub.tasks.completion`), and every row lock is a record of the write-ahead log with a transaction ID. Such a
transaction commits like one that stored rows: its `COMMIT` waits until PostgreSQL has flushed the log to the disk,
although the locks are the only thing it wrote and nothing of them outlives the commit. On GitHub's runners a stall of
that flush put one repeated report at 417.4 ms (platform-runner run 50440132617, inventory entry V9).

`count_from_here` notes, as the first statement of the transaction, how many rows the transaction's backend has
inserted, updated and deleted so far (`_COUNTED`: PostgreSQL's counters of the current transaction, `pg_stat_xact_*`,
which also hold the rows of earlier transactions of the same connection whose figures were not yet reported).
`no_flush_unless_stored`, as its last statement, compares the counters with that note: only when they are equal - the
transaction inserted, updated and deleted no row of any table, temporary and unlogged ones included - is
`synchronous_commit` off for this transaction alone (`set_config` with `is_local`), as the replay nonce of every
signed request commits (`agent_hub.http.nonces`, "No wait for the disk"). Every transaction that stored a row commits
and waits for the flush exactly as before, and the counters only grow, so a stored row is never missed. A row lock or
an advisory lock is no row, and a lock ends with the commit whether it reached the disk or not; a crash of the database
right after such a commit loses nothing, because the transaction stored nothing. Both statements read no answer, so in
a pipeline they cost no wait of their own.
"""

from __future__ import annotations

from typing import Any

import psycopg

Connection = psycopg.Connection[Any]

_COUNTED = (
    "SELECT COALESCE(sum(pg_catalog.pg_stat_get_xact_tuples_inserted(c.oid)"
    " + pg_catalog.pg_stat_get_xact_tuples_updated(c.oid) + pg_catalog.pg_stat_get_xact_tuples_deleted(c.oid)), 0)"
    " FROM pg_catalog.pg_class c WHERE c.relkind IN ('r', 't', 'm')"
)
"""The rows the backend inserted, updated and deleted in every table, as its counters of the current transaction
hold them (module docstring)."""
NOTE = "agent_hub.rows_before"
"""The setting of the transaction that keeps the count of `count_from_here` (`set_config` with `is_local`: it ends
with the transaction)."""
_MARK = f"SELECT pg_catalog.set_config('{NOTE}', ({_COUNTED})::text, true)"
_SETTLE = (
    "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
    f" WHERE ({_COUNTED}) = NULLIF(pg_catalog.current_setting('{NOTE}', true), '')::numeric"
)
"""`synchronous_commit` off when the count equals the note; without a note of this transaction (`current_setting`
answers null, or an empty text once a transaction of the connection set it before) the comparison is not true and the
commit waits as every commit."""


def count_from_here(connection: Connection) -> None:
    """Note the count of the rows the backend stored so far; the first statement of the transaction (module
    docstring)."""
    connection.execute(_MARK)


def no_flush_unless_stored(connection: Connection) -> None:
    """The transaction's commit waits for no flush when it stored no row since `count_from_here`; its last statement
    (module docstring). Without `count_from_here` in the same transaction it changes nothing."""
    connection.execute(_SETTLE)
