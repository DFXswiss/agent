"""A transaction that stores no row commits without waiting for the disk (ADR-1191 section 4).

A write route locks its rows before it decides whether anything changes: a repeated report of
`POST /v1/device/pr-outcomes` holds its tasks `FOR NO KEY UPDATE` and their attention rows `FOR UPDATE`
(`agent_hub.tasks.completion`), and every row lock is a record of the write-ahead log with a transaction ID. Such a
transaction commits like one that stored rows: its `COMMIT` waits until PostgreSQL has flushed the log to the disk,
although the locks are the only thing it wrote and nothing of them outlives the commit. On GitHub's runners a stall of
that flush put one repeated report at 417.4 ms (platform-runner run 50440132617, inventory entry V9).

`count_from_here` notes, as the first statement of the transaction, how many rows the transaction's backend has
inserted, updated and deleted so far in each table (`_COUNTED`: PostgreSQL's counters of the current transaction,
`pg_stat_xact_*`, which also hold the rows of earlier transactions of the same connection whose figures were not yet
reported; every table with a count, catalogs included). `no_flush_unless_stored`, as its last statement, compares the
counters with that note table by table: only when every table has the same count - the transaction inserted, updated
and deleted no row of any table, temporary and unlogged ones included - is `synchronous_commit` off for this
transaction alone (`set_config` with `is_local`), as the replay nonce of every signed request commits
(`agent_hub.http.nonces`, "No wait for the disk").

Within one transaction a table's count only grows with each row the transaction inserts, updates or deletes, also in a
savepoint rolled back later. The counts go down or vanish only where the catalog changes as well - a `TRUNCATE` of the
table, its `DROP` in this or another session -, and a changed catalog row is a row of `pg_class` and its neighbours, so
the comparison by table finds it. PostgreSQL counts only while `track_counts` is on (the default; a superuser's
setting): with it off nothing is noted, the comparison is not true and every commit waits as before.

Every transaction that stored a row commits and waits for the flush exactly as before. A row lock or an advisory lock
is no row, and a lock ends with the commit whether it reached the disk or not; a crash of the database right after
such a commit loses nothing, because the transaction stored nothing. Both statements read no answer, so in a pipeline
they cost no wait of their own.
"""

from __future__ import annotations

from typing import Any

import psycopg

Connection = psycopg.Connection[Any]

_COUNTED = (
    "SELECT COALESCE(pg_catalog.jsonb_object_agg(s.oid::text, s.n), '{}'::jsonb) FROM (SELECT c.oid,"
    " pg_catalog.pg_stat_get_xact_tuples_inserted(c.oid) + pg_catalog.pg_stat_get_xact_tuples_updated(c.oid)"
    " + pg_catalog.pg_stat_get_xact_tuples_deleted(c.oid) AS n FROM pg_catalog.pg_class c"
    " WHERE c.relkind IN ('r', 't', 'm')) s WHERE s.n <> 0"
)
"""The rows the backend inserted, updated and deleted, per table with a count (its OID as key), as its counters of the
current transaction hold them (module docstring)."""
_COUNTING = "pg_catalog.current_setting('track_counts')::boolean"
"""PostgreSQL counts rows (module docstring)."""
NOTE = "agent_hub.rows_before"
"""The setting of the transaction that keeps the counts of `count_from_here` (`set_config` with `is_local`: it ends
with the transaction)."""
_MARK = f"SELECT pg_catalog.set_config('{NOTE}', CASE WHEN {_COUNTING} THEN ({_COUNTED})::text ELSE '' END, true)"
"""The counts, or an empty note while PostgreSQL counts nothing."""
_SETTLE = (
    "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
    f" WHERE {_COUNTING} AND ({_COUNTED}) = NULLIF(pg_catalog.current_setting('{NOTE}', true), '')::jsonb"
)
"""`synchronous_commit` off when PostgreSQL counts and every table's count equals the note; without a note of this
transaction (`current_setting` answers null, or an empty text once a transaction of the connection set it before) the
comparison is not true and the commit waits as every commit."""


def count_from_here(connection: Connection) -> None:
    """Note the counts of the rows the backend stored so far; the first statement of the transaction (module
    docstring)."""
    connection.execute(_MARK)


def no_flush_unless_stored(connection: Connection) -> None:
    """The transaction's commit waits for no flush when it stored no row since `count_from_here`; its last statement
    (module docstring). Without `count_from_here` in the same transaction it changes nothing."""
    connection.execute(_SETTLE)
