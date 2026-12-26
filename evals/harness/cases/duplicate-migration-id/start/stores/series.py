"""One migration of a store, and how a store applies its series."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Migration:
    ident: str
    sql: str
    requires: str | None = None
    """The full ID of the migration this one builds on, of the same series."""


def apply(connection: sqlite3.Connection, series: Sequence[Migration]) -> None:
    """Run every migration the database does not have yet, in the order of the IDs."""
    connection.execute("CREATE TABLE IF NOT EXISTS applied (ident text PRIMARY KEY)")
    known = {row[0] for row in connection.execute("SELECT ident FROM applied")}
    for migration in sorted(series, key=lambda found: found.ident):
        if migration.ident not in known:
            connection.execute(migration.sql)
            connection.execute("INSERT INTO applied VALUES (?)", (migration.ident,))
