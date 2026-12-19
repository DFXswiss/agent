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

A sequence's `nextval` stores no row, but its new state reaches the disk with the commit's flush; so the note also
holds the value of every sequence the role may read (`pg_sequence_last_value`), and each `nextval` - of this
transaction or of another session in between - changes it and makes the commit wait. A `setval` may leave that value
as it was (`setval(s, n, false)` on a sequence never called reads null before and after), so the role must not be able
to call it: while the role holds `UPDATE` on any sequence (what `setval` needs, and what lets a role advance a sequence
it cannot read), nothing is noted and every commit waits. The hub's writer holds `USAGE` alone on its sequences; an
owner or a superuser holds `UPDATE` on them and is never noted. The one other change without a row, a transactional
`pg_logical_emit_message`, is not seen; the hub emits none, and a transaction that does must not be noted.

Every transaction that stored a row or changed a sequence commits and waits for the flush exactly as before. A row lock
or an advisory lock is no row, and a lock ends with the commit whether it reached the disk or not; a crash of the
database right after such a commit loses nothing, because the transaction stored nothing. Both statements read no
answer, so in a pipeline they cost no wait of their own.
"""

from __future__ import annotations

from typing import Any

import psycopg

Connection = psycopg.Connection[Any]

_ROWS = (
    "SELECT COALESCE(pg_catalog.jsonb_object_agg(s.oid::text, s.n), '{}'::jsonb) FROM (SELECT c.oid,"
    " pg_catalog.pg_stat_get_xact_tuples_inserted(c.oid) + pg_catalog.pg_stat_get_xact_tuples_updated(c.oid)"
    " + pg_catalog.pg_stat_get_xact_tuples_deleted(c.oid) AS n FROM pg_catalog.pg_class c"
    " WHERE c.relkind IN ('r', 't', 'm')) s WHERE s.n <> 0"
)
"""The rows the backend inserted, updated and deleted, per table with a count (its OID as key), as its counters of the
current transaction hold them (module docstring)."""
_READABLE = (
    "CASE WHEN c.relkind = 'S' AND NOT pg_catalog.pg_is_other_temp_schema(c.relnamespace)"
    " THEN pg_catalog.has_sequence_privilege(c.oid, 'SELECT,USAGE') ELSE false END"
)
"""The row of `pg_class c` is a sequence the role may read (`CASE`: the privilege is asked of sequences alone, whatever
order the planner evaluates the conditions in)."""
_UNSEEN = "CASE WHEN c.relkind = 'S' THEN pg_catalog.has_sequence_privilege(c.oid, 'UPDATE') ELSE false END"
"""The row of `pg_class c` is a sequence the role may `setval` (module docstring)."""
_SEQUENCES = (
    "SELECT COALESCE(pg_catalog.jsonb_object_agg(s.oid::text, s.state), '{}'::jsonb) FROM (SELECT c.oid,"
    f" CASE WHEN {_READABLE} THEN pg_catalog.pg_sequence_last_value(c.oid) END AS state, {_READABLE} AS readable"
    " FROM pg_catalog.pg_class c) s WHERE s.readable"
)
"""The value of every sequence the role may read, per sequence (its OID as key; null before its first value): a
sequence's `nextval` is no row, but its new state is made durable by the commit (module docstring)."""
_COUNTED = f"SELECT pg_catalog.jsonb_build_object('rows', ({_ROWS}), 'sequences', ({_SEQUENCES}))"
"""What the transaction's backend stored so far, compared at the end (module docstring)."""
_COUNTING = (
    "pg_catalog.current_setting('track_counts')::boolean"
    f" AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class c WHERE {_UNSEEN})"
)
"""PostgreSQL counts rows, and the role may `setval` no sequence (module docstring)."""
NOTE = "agent_hub.rows_before"
"""The setting of the transaction that keeps the counts of `count_from_here` (`set_config` with `is_local`: it ends
with the transaction)."""
_MARK = f"SELECT pg_catalog.set_config('{NOTE}', CASE WHEN {_COUNTING} THEN ({_COUNTED})::text ELSE '' END, true)"
"""The counts and the sequences' values, or an empty note while PostgreSQL counts nothing or the role may `setval`."""
_SETTLE = (
    "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
    f" WHERE {_COUNTING} AND ({_COUNTED}) = NULLIF(pg_catalog.current_setting('{NOTE}', true), '')::jsonb"
)
"""`synchronous_commit` off when PostgreSQL counts, every sequence is seen, and every table's count and every
sequence's state equal the note; without a note of this transaction (`current_setting` answers null, or an empty text
once a transaction of the connection set it before) the comparison is not true and the commit waits as every
commit."""


def count_from_here(connection: Connection) -> None:
    """Note the counts of the rows the backend stored so far; the first statement of the transaction (module
    docstring)."""
    connection.execute(_MARK)


def no_flush_unless_stored(connection: Connection) -> None:
    """The transaction's commit waits for no flush when it stored no row and changed no sequence since
    `count_from_here`; its last statement (module docstring). Without `count_from_here` in the same transaction it
    changes nothing. Not for a transaction that emits a logical decoding message (module docstring)."""
    connection.execute(_SETTLE)
