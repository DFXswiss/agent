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
    "row_history",
    "context_chunk_removed",
    "audit",
)
"""The keep tables the cleanup classes remove from (`agent_hub.storage.classes`) and `audit`, from which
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
    """Vacuum the tables one by one on an autocommit owner connection (module docstring); the number skipped."""
    skipped = 0
    statement = "VACUUM (FULL, ANALYZE) {}" if full else "VACUUM (ANALYZE) {}"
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
        record = {
            "table": table,
            "before": before,
            "after": _size(connection, table),
            "seconds": round(time.monotonic() - started, 3),
        }
        print(json.dumps(record, separators=(",", ":")), file=out, flush=True)
    return skipped
