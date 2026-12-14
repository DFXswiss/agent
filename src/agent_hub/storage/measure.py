"""The read-only figures of `agent-hub storage-cleanup --measure` (task 01a2699c): what the owner needs to decide on the
classes of `agent_hub.storage.classes`. One JSON line per figure on stdout:

- `{"measure": "tables", "tables": [{table, heap, toast, indexes, total, rows}]}`: every hub table, largest first;
  `toast` with the TOAST index, `rows` the planner's estimate (`reltuples`, -1 before the first ANALYZE).
- `{"measure": "chunks", "chunks": {table: {rows, live_bytes, file_bytes}}}`: `context_chunk` and, where it exists, its
  archive `context_chunk_removed` - `live_bytes` the stored bytes of the rows (`pg_column_size` of every column),
  `file_bytes` the files with TOAST and indexes; the difference is free space inside the files (dead rows, slack).
- `{"measure": "growth", "since", "growth": {table: [[day, rows, bytes]]}}`: the rows each keep table (`row_history`,
  the object archives and, where they exist, the archives the cleanup classes read) took per UTC day in the last
  `GROWTH_DAYS` days, by `removed_at` (`changed_at`). A table that does not exist on this hub is left out.
- `{"measure": "history", "since", "history": [[day, table_name, rows, bytes]]}`: `row_history` per day and source
  table.
- `{"measure": "events", "events": {kind: [events, sealed bytes]}}`: the stored events per kind.
- `{"measure": "audit", "since", "audit": [[action, rows]]}`: the audit rows per action of the last day.
- `{"measure": "indexes", "stats_reset", "indexes": [{table, index, bytes, scans}]}`: every hub index, largest
  first, with `idx_scan` since `stats_reset` of the database (null: never reset).

Each figure reads whole tables of the hub (the chunk table without its TOAST): run it at a quiet time.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg import sql

from agent_hub.storage import sizes
from agent_hub.storage.classes import CLASSES, ArchiveClass, exists, size_of
from agent_hub.storage.history import KEEP_TABLES

Connection = psycopg.Connection[Any]
GROWTH_DAYS = 14
CHUNK_TABLES = ("context_chunk", "context_chunk_removed")
ARCHIVES = tuple(dict.fromkeys(item.table for item in CLASSES if isinstance(item, ArchiveClass)))
"""The archives the cleanup classes read (each only where it exists)."""


def tables(connection: Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT c.relname::text, pg_catalog.pg_relation_size(c.oid),"
        " COALESCE(pg_catalog.pg_total_relation_size(NULLIF(c.reltoastrelid, 0)), 0),"
        " pg_catalog.pg_indexes_size(c.oid), pg_catalog.pg_total_relation_size(c.oid), c.reltuples::bigint"
        " FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' ORDER BY 5 DESC, 1"
    ).fetchall()
    names = ("table", "heap", "toast", "indexes", "total", "rows")
    return [dict(zip(names, (str(row[0]), *(int(value) for value in row[1:])), strict=True)) for row in rows]


def chunks(connection: Connection) -> dict[str, dict[str, int]]:
    found: dict[str, dict[str, int]] = {}
    for table in CHUNK_TABLES:
        if not exists(connection, table):
            continue
        query = sql.SQL(
            "SELECT count(*), COALESCE(sum({}), 0), pg_catalog.pg_total_relation_size(%s::regclass) FROM {} t"
        )
        row = connection.execute(
            query.format(size_of(connection, table, "t"), sql.Identifier("hub", table)), (f"hub.{table}",)
        ).fetchone()
        assert row is not None  # an aggregate returns one row
        found[table] = {"rows": int(row[0]), "live_bytes": int(row[1]), "file_bytes": int(row[2])}
    return found


def growth(connection: Connection, since: datetime) -> dict[str, list[list[Any]]]:
    found: dict[str, list[list[Any]]] = {}
    for table in dict.fromkeys((*KEEP_TABLES, *ARCHIVES)):
        if not exists(connection, table):
            continue
        column = "changed_at" if table == "row_history" else "removed_at"
        query = sql.SQL(
            "SELECT (date_trunc('day', t.{column} AT TIME ZONE 'UTC'))::date::text, count(*), COALESCE(sum({size}), 0)"
            " FROM {table} t WHERE t.{column} >= %s GROUP BY 1 ORDER BY 1"
        ).format(
            column=sql.Identifier(column), size=size_of(connection, table, "t"), table=sql.Identifier("hub", table)
        )
        rows = connection.execute(query, (since,)).fetchall()
        found[table] = [[str(row[0]), int(row[1]), int(row[2])] for row in rows]
    return found


def history(connection: Connection, since: datetime) -> list[list[Any]]:
    query = sql.SQL(
        "SELECT (date_trunc('day', t.changed_at AT TIME ZONE 'UTC'))::date::text, t.table_name, count(*),"
        " COALESCE(sum({}), 0) FROM hub.row_history t WHERE t.changed_at >= %s GROUP BY 1, 2 ORDER BY 1, 4 DESC, 2"
    ).format(size_of(connection, "row_history", "t"))
    rows = connection.execute(query, (since,)).fetchall()
    return [[str(row[0]), str(row[1]), int(row[2]), int(row[3])] for row in rows]


def audit(connection: Connection, since: datetime) -> list[list[Any]]:
    rows = connection.execute(
        "SELECT action, count(*) FROM hub.audit WHERE at >= %s GROUP BY action ORDER BY 2 DESC, 1", (since,)
    ).fetchall()
    return [[str(row[0]), int(row[1])] for row in rows]


def indexes(connection: Connection) -> tuple[str | None, list[dict[str, Any]]]:
    reset = connection.execute(
        "SELECT stats_reset FROM pg_catalog.pg_stat_database WHERE datname = pg_catalog.current_database()"
    ).fetchone()
    rows = connection.execute(
        "SELECT s.relname::text, s.indexrelname::text, pg_catalog.pg_relation_size(s.indexrelid), s.idx_scan"
        " FROM pg_catalog.pg_stat_user_indexes s WHERE s.schemaname = 'hub' ORDER BY 3 DESC, 1, 2"
    ).fetchall()
    found = [{"table": str(row[0]), "index": str(row[1]), "bytes": int(row[2]), "scans": int(row[3])} for row in rows]
    stamp = None if reset is None or reset[0] is None else reset[0].isoformat()
    return stamp, found


def measure(connection: Connection, now: datetime, emit: Callable[[dict[str, Any]], None]) -> None:
    """Every figure of the module docstring, one line each, read only."""
    since = now - timedelta(days=GROWTH_DAYS)
    day = now - timedelta(days=1)
    emit({"measure": "tables", "tables": tables(connection)})
    emit({"measure": "chunks", "chunks": chunks(connection)})
    emit({"measure": "growth", "since": since.isoformat(), "growth": growth(connection, since)})
    emit({"measure": "history", "since": since.isoformat(), "history": history(connection, since)})
    emit({"measure": "events", "events": {k: list(v) for k, v in sizes.event_kinds(connection).items()}})
    emit({"measure": "audit", "since": day.isoformat(), "audit": audit(connection, day)})
    reset, found = indexes(connection)
    emit({"measure": "indexes", "stats_reset": reset, "indexes": found})
