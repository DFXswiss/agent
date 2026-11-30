"""The measured size of the hub database (HOT-37, ADR-111 sections 5 and 6).

`measure` reads the catalog only (cheap enough for every pass of the textfile job): the size of the database and of
every hub table with its indexes and TOAST. `event_kinds` counts the stored events per kind and their sealed bytes; it
reads the whole event table and is meant for the cleanup's report, not for a job.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Sizes:
    """`database`: bytes of the database; `tables`: bytes per hub table (with indexes and TOAST), largest first."""

    database: int
    tables: tuple[tuple[str, int], ...]

    def table(self, name: str) -> int:
        return dict(self.tables).get(name, 0)


def measure(connection: Connection) -> Sizes:
    """The sizes of the database and its hub tables (module docstring)."""
    database = connection.execute("SELECT pg_catalog.pg_database_size(pg_catalog.current_database())").fetchone()
    assert database is not None  # one row always
    rows = connection.execute(
        "SELECT c.relname::text, pg_catalog.pg_total_relation_size(c.oid) FROM pg_catalog.pg_class c"
        " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND c.relkind = 'r'"
        " ORDER BY 2 DESC, 1"
    ).fetchall()
    return Sizes(database=int(database[0]), tables=tuple((str(row[0]), int(row[1])) for row in rows))


def event_kinds(connection: Connection) -> dict[str, tuple[int, int]]:
    """`{kind: (events, sealed bytes)}` of the stored events."""
    rows = connection.execute(
        "SELECT kind, count(*), COALESCE(sum(size), 0) FROM hub.event GROUP BY kind ORDER BY kind"
    ).fetchall()
    return {str(row[0]): (int(row[1]), int(row[2])) for row in rows}
