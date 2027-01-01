"""`migrated_dsn` copies a store that `migrate` migrated once per test process (`storecopy.py`) instead of applying
every migration for each test: the copy must be the store `migrate` leaves in an empty database - the same schema, the
same rows and the same applied migrations - and a database of its own."""

from __future__ import annotations

from typing import Any

import psycopg

from agent_runner.store.migrate import load_migrations, migrate
from tests.platform.migrations import order

from .storecopy import store_copy


def _contents(dsn: str) -> tuple[order.Snapshot, list[tuple[Any, ...]]]:
    """The catalog of the store with the rows of every table, and the applied migrations."""
    with psycopg.connect(dsn) as conn:
        applied = conn.execute("SELECT version, name, checksum FROM runner.schema_version ORDER BY version").fetchall()
        return order.snapshot(conn, "runner"), applied


def test_a_copy_equals_a_migrated_store(runner_dsn: str, migrated_dsn: str) -> None:
    assert migrate(runner_dsn).status == "applied"
    migrated, applied = _contents(runner_dsn)
    copied, copied_applied = _contents(migrated_dsn)
    assert order.differences(migrated, copied) == []
    assert copied_applied == applied
    assert len(applied) == len(load_migrations())
    assert migrate(migrated_dsn).status == "unchanged"


def test_every_copy_is_a_database_of_its_own(runner_pg_admin: str, runner_template: str, migrated_dsn: str) -> None:
    """What one test writes reaches neither another copy nor the template the next copies come from."""
    with psycopg.connect(migrated_dsn, autocommit=True) as conn:
        conn.execute("CREATE TABLE runner.written_by_a_test (id integer)")
    with store_copy(runner_pg_admin, runner_template) as other, psycopg.connect(other) as conn:
        assert conn.execute("SELECT to_regclass('runner.written_by_a_test')").fetchone() == (None,)
