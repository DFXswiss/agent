"""Rule E-66 in the tests of the places that delete or overwrite: what `hub.row_history` and the archives hold."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

Pool = ConnectionPool[psycopg.Connection[Any]]
Kept = tuple[str, dict[str, Any], dict[str, Any], str, str | None]
"""`(op, row_key, old_values, sel_kind, sel_id as text)` of one history row."""


def history(pool: Pool, table: str, op: str | None = None) -> list[Kept]:
    """The history rows of `table` (of `op` when given), in the order they were written."""
    with pool.connection() as connection:
        rows = connection.execute(
            "SELECT op, row_key, old_values, sel_kind, sel_id::text FROM hub.row_history"
            " WHERE table_name = %s AND (%s::text IS NULL OR op = %s) ORDER BY changed_at, id",
            (table, op, op),
        ).fetchall()
    return [(str(found), key, old, str(kind), sel) for found, key, old, kind, sel in rows]


def archived(pool: Pool, table: str) -> list[dict[str, Any]]:
    """The rows of `<table>_removed`, in the order of removal (without the archive's own columns)."""
    with pool.connection() as connection:
        cursor = connection.execute(
            sql.SQL("SELECT * FROM {} ORDER BY removed_seq").format(sql.Identifier("hub", f"{table}_removed"))
        )
        names = [column.name for column in cursor.description or ()]
        return [
            {name: value for name, value in zip(names, row, strict=True) if name not in ("removed_seq", "removed_at")}
            for row in cursor.fetchall()
        ]


def has_archive(pool: Pool, table: str) -> bool:
    """Whether `hub.<table>_removed` exists (the owner's decision of 2026-12-14 dropped six of them,
    `agent_hub.storage.history.DELETED`)."""
    with pool.connection() as connection:
        found = connection.execute("SELECT to_regclass(%s)", (f"hub.{table}_removed",)).fetchone()
    return found is not None and found[0] is not None
