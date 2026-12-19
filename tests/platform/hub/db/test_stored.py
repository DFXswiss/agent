"""A transaction that stores no row commits without waiting for the disk (agent_hub.db.stored, ADR-1191 section 4)."""

from __future__ import annotations

from typing import Any

import psycopg

from agent_hub.db import stored
from tests.platform.hub.conftest import HubDatabase

FIRST, SECOND = "0190f0f0-0000-7000-8000-000000000001", "0190f0f0-0000-7000-8000-000000000002"
INSERT = "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', now())"


def committed_with(writer: psycopg.Connection[Any], *statements: tuple[str, tuple[Any, ...]], note: bool = True) -> str:
    """`synchronous_commit` at the commit of a transaction that runs the statements between the note and the settle."""
    with writer.transaction():
        if note:
            stored.count_from_here(writer)
        for statement, params in statements:
            writer.execute(statement, params)
        stored.no_flush_unless_stored(writer)
        found = writer.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
    assert found is not None
    return str(found[0])


def test_only_a_transaction_that_stores_no_row_waits_for_no_flush(writer: psycopg.Connection[Any]) -> None:
    assert committed_with(writer) == "off"
    assert committed_with(writer, (INSERT, (FIRST,))) == "on"
    # rows the connection stored in the transaction before are no rows of this one (the counters hold them until the
    # backend reports them)
    assert committed_with(writer) == "off"
    # a row lock is no stored row; an update and a delete are
    lock = ("SELECT id FROM hub.principal WHERE id = %s FOR UPDATE", (FIRST,))
    assert committed_with(writer, lock) == "off"
    assert committed_with(writer, lock, ("UPDATE hub.principal SET kind = kind WHERE id = %s", (FIRST,))) == "on"
    assert committed_with(writer, (INSERT, (SECOND,))) == "on"
    assert committed_with(writer, ("DELETE FROM hub.principal WHERE id = %s", (SECOND,))) == "on"
    # a row stored in a savepoint that was rolled back counts as well: the commit waits
    with writer.transaction():
        stored.count_from_here(writer)
        try:
            with writer.transaction():
                writer.execute(INSERT, (FIRST,))  # the key exists: refused, its subtransaction rolled back
        except psycopg.errors.UniqueViolation:
            pass
        stored.no_flush_unless_stored(writer)
        found = writer.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
    assert found == ("on",)


def test_without_the_note_of_its_own_transaction_the_commit_waits(writer: psycopg.Connection[Any]) -> None:
    assert committed_with(writer, note=False) == "on"  # never noted on this connection
    assert committed_with(writer) == "off"
    assert committed_with(writer, note=False) == "on"  # the note of the transaction before ended with it


def test_counts_that_vanish_with_a_dropped_table_are_a_change(migrated_db: HubDatabase) -> None:
    """A table whose uncounted rows of an earlier transaction disappear from the counters with its `DROP` is no equal
    count: compared table by table, the vanished count and the catalog's changed rows make the commit wait, whatever
    the sum of all counts (Review 1 of #1737: 18 rows of a dropped table against 5 new rows and the catalog's)."""
    with migrated_db.admin() as admin:
        admin.execute("CREATE TABLE hub.counted_once (n int)")
        admin.execute("CREATE TABLE hub.counted_twice (n int)")
        admin.execute("INSERT INTO hub.counted_once SELECT generate_series(1, 18)")
        assert committed_with(admin) == "off"  # the 18 rows stay in the connection's counters, noted as they are
        dropped = (
            ("INSERT INTO hub.counted_twice SELECT generate_series(1, 5)", ()),
            ("DROP TABLE hub.counted_once", ()),
        )
        assert committed_with(admin, *dropped) == "on"
        assert committed_with(admin, ("TRUNCATE hub.counted_twice", ())) == "on"


def test_a_changed_sequence_is_a_change(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    """`nextval` and `setval` store no row, but the commit makes the sequence's new state durable, so it waits; a
    sequence the role may advance but not read leaves nothing noted, so every commit waits (Review 2 of #1737)."""
    with migrated_db.admin() as admin:
        admin.execute("CREATE SEQUENCE hub.counted_sequence")
        assert committed_with(admin) == "off"
        assert committed_with(admin, ("SELECT pg_catalog.nextval('hub.counted_sequence')", ())) == "on"
        assert committed_with(admin, ("SELECT pg_catalog.setval('hub.counted_sequence', 5000)", ())) == "on"
        assert committed_with(admin) == "off"
        admin.execute(f"GRANT UPDATE ON SEQUENCE hub.counted_sequence TO {migrated_db.writer_role}")
        assert committed_with(writer) == "on"  # the writer may advance it but cannot read it
        assert committed_with(writer, ("SELECT pg_catalog.nextval('hub.counted_sequence')", ())) == "on"
        admin.execute(f"GRANT SELECT ON SEQUENCE hub.counted_sequence TO {migrated_db.writer_role}")
        assert committed_with(writer) == "off"
        assert committed_with(writer, ("SELECT pg_catalog.nextval('hub.counted_sequence')", ())) == "on"


def test_while_postgresql_counts_nothing_every_commit_waits(migrated_db: HubDatabase) -> None:
    """`track_counts` off (a superuser's setting): no row is counted, so nothing is noted and a transaction that stores
    a row commits and waits as every commit (Review 1 of #1737)."""
    with migrated_db.admin() as admin:
        admin.execute("SET track_counts = off")
        assert committed_with(admin) == "on"
        assert committed_with(admin, (INSERT, (FIRST,))) == "on"
        admin.execute("SET track_counts = on")
        assert committed_with(admin) == "off"
