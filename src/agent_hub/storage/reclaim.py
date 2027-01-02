"""Giving the space of removed rows back to the file system (HOT-37, ADR-111 section 1): `agent-hub storage-reclaim`.

PostgreSQL reuses the space of deleted rows for new rows of the same table (autovacuum marks it free), so after the
cleanup the tables stop growing at once; the files keep their size until a table is rewritten. The choice:

- **`VACUUM (FULL, ANALYZE)`, one table at a time** (the default). It rewrites only the live rows into a new file
  (the disk needs room for that copy) and needs an `ACCESS EXCLUSIVE` lock on that one table for the time of the
  copy - about a minute per GB that remains (for `event` the rows kept after the terminal recordings went). Every
  statement runs with a `lock_timeout` (`--lock-timeout-ms`, default 5 s): a table the live hub holds busy is
  skipped and reported, never waited for in a queue that would block the hub's own statements behind the vacuum;
  run it again later for the skipped ones. Readers and writers of a locked table wait, each holding a connection of
  the hub's pool: device pushes and checkpoint uploads are retried by the runner, so nothing is lost, but a large
  table (`context_chunk` holds tens of GB, ADR-111 addendum of 2026-12-08) can stall the whole hub for the copy - run
  that one with the hub stopped, or with `--plain`. Do not run it during a backup (`agent-hub export`): the backup
  holds an `ACCESS SHARE` lock on every exported table for its whole run (`agent_hub.backup.export`), so the
  `VACUUM FULL` of every table waits its lock timeout and is skipped, and the hub's queries on that table queue
  behind each wait; `--plain` does not wait for these locks, but it frees no row deleted after the backup's snapshot
  began.
- **`pg_repack`** would rewrite without the long lock, but it needs a server extension installed by a superuser and
  a client of the server's exact version on the host; for tables that are small after the cleanup this buys seconds
  at the price of a new privileged component. Not used.
- **`--plain`**: `VACUUM (ANALYZE)` without `FULL` - no exclusive lock, gives back only empty pages at the end of a
  table; for a hub that cannot spare even a short lock.

It runs as the database owner (`AGENT_HUB_OWNER_DATABASE`, like `agent-hub migrate`): only the owner may vacuum the
hub's tables. One JSON line per table on stdout: `{"table", "before", "after", "seconds"}` or `{"table", "skipped":
"lock_timeout"}`.

**The database's frozen-ID bookkeeping is a step of its own.** A plain `VACUUM` of a table ends with a database-wide
step after the table's work is committed: it updates the database's oldest unfrozen transaction (`datfrozenxid`, its
row of `pg_database`) under the database's frozen-ID lock. That step waits for any other session that does the same at
that moment - above all an autovacuum worker, which holds the lock while it waits for the database's row itself - and
its wait counts against `lock_timeout` like the table's. Before 2026-12-16 such a wait reported a table that was not
busy and whose rewrite was already done as `skipped` (the busy-table test of `tests/platform/hub/storage/test_cleanup`
in run 49758868584). So each table is vacuumed with `SKIP_DATABASE_STATS` (PostgreSQL 16, as `vacuumdb` does it) and
the step runs once at the end, `VACUUM (ONLY_DATABASE_STATS)`, after at least one table was vacuumed. Its lock timeout
is reported as `{"step": "database_stats", "skipped": "lock_timeout"}` and skips no table: the next `VACUUM` of the
database, an autovacuum worker's or the next run's, makes up for it.
"""

from __future__ import annotations

import json
import time
from typing import Any, TextIO

import psycopg
from psycopg import sql

TABLES = ("outbox_receipt", "metric_sample", "context_object", "context_chunk", "event")
"""The tables the cleanup and the retention jobs remove many rows from, roughly small to large after the cleanup."""
CLEANED = (
    "request_nonce_removed",
    "outbox_receipt_removed",
    "metric_sample_removed",
    "audit_read_wait",
    "row_history",
    "context_chunk_removed",
    "audit",
)
"""The keep tables the cleanup classes remove from (`agent_hub.storage.classes`), `audit_read_wait`, whose chained rows
the job `storage.audit_wait_retention` removes, and `audit`, from which
`agent-hub audit prune-reads` removes the legacy read rows once (ADR-063 addendum of 2026-12-15): only with `--table`,
never in a default run - `context_chunk_removed` can hold tens of GB, `row_history` every kept update and `audit` every
action of the hub, and the copy holds the hub's writes into them for the time (for `audit` every request that writes a
row). A table that does not exist on this hub (an archive dropped by
`20261214104832_drop_unneeded_archives`) is reported as `{"table", "skipped": "missing"}`."""
CHOICES = TABLES + CLEANED
DEFAULT_LOCK_TIMEOUT_MS = 5000


def _size(connection: psycopg.Connection[Any], table: str) -> int:
    row = connection.execute("SELECT pg_catalog.pg_total_relation_size(%s::regclass)", (f"hub.{table}",)).fetchone()
    assert row is not None  # one row always
    return int(row[0])


def reclaim(
    connection: psycopg.Connection[Any],
    out: TextIO,
    *,
    tables: tuple[str, ...] = TABLES,
    full: bool = True,
    lock_timeout_ms: int = DEFAULT_LOCK_TIMEOUT_MS,
) -> int:
    """Vacuum the tables one by one on an autocommit owner connection, then the database's frozen-ID step once (module
    docstring); the number of tables skipped."""
    skipped = 0
    vacuumed = False
    statement = "VACUUM (FULL, ANALYZE, SKIP_DATABASE_STATS) {}" if full else "VACUUM (ANALYZE, SKIP_DATABASE_STATS) {}"
    connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, false)", (f"{lock_timeout_ms}ms",))
    for table in tables:
        found = connection.execute("SELECT pg_catalog.to_regclass(%s) IS NOT NULL", (f"hub.{table}",)).fetchone()
        if not (found and found[0]):
            print(json.dumps({"table": table, "skipped": "missing"}), file=out, flush=True)
            continue
        before = _size(connection, table)
        started = time.monotonic()
        try:
            connection.execute(sql.SQL(statement).format(sql.Identifier("hub", table)))
        except psycopg.errors.LockNotAvailable:
            skipped += 1
            print(json.dumps({"table": table, "skipped": "lock_timeout"}), file=out, flush=True)
            continue
        vacuumed = True
        record = {
            "table": table,
            "before": before,
            "after": _size(connection, table),
            "seconds": round(time.monotonic() - started, 3),
        }
        print(json.dumps(record, separators=(",", ":")), file=out, flush=True)
    if vacuumed:
        try:
            connection.execute("VACUUM (ONLY_DATABASE_STATS)")
        except psycopg.errors.LockNotAvailable:
            print(json.dumps({"step": "database_stats", "skipped": "lock_timeout"}), file=out, flush=True)
    return skipped
