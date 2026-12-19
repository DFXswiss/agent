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


def test_counts_that_vanish_with_a_dropped_table_are_a_change(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """A table whose uncounted rows of an earlier transaction disappear from the counters with its `DROP` - by another
    session between the note and the settle - is no equal count: compared table by table, the vanished count makes the
    commit wait, whatever the sum of all counts (Review 1 of #1737: 18 rows of a dropped table against 5 new rows). A
    `TRUNCATE` changes the catalog's rows and waits as well."""
    role = migrated_db.writer_role
    with migrated_db.admin() as admin:
        admin.execute("CREATE TABLE hub.counted_once (n int)")
        admin.execute("CREATE TABLE hub.counted_twice (n int)")
        admin.execute(f"GRANT INSERT, TRUNCATE ON hub.counted_once, hub.counted_twice TO {role}")
        writer.execute("INSERT INTO hub.counted_once SELECT generate_series(1, 18)")
        assert committed_with(writer) == "off"  # the 18 rows stay in the connection's counters, noted as they are
        with writer.transaction():
            stored.count_from_here(writer)
            writer.execute("INSERT INTO hub.counted_twice SELECT generate_series(1, 5)")
            admin.execute("DROP TABLE hub.counted_once")  # another session, between the note and the settle
            stored.no_flush_unless_stored(writer)
            found = writer.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
        assert found == ("on",)
        assert committed_with(writer, ("TRUNCATE hub.counted_twice", ())) == "on"


SUM = (
    "SELECT COALESCE(sum(pg_catalog.pg_stat_get_xact_tuples_inserted(c.oid)"
    " + pg_catalog.pg_stat_get_xact_tuples_updated(c.oid) + pg_catalog.pg_stat_get_xact_tuples_deleted(c.oid)), 0)"
    " FROM pg_catalog.pg_class c WHERE c.relkind IN ('r', 't', 'm')"
)
"""The single sum of every table's count, which #1737's first head compared (Review 1 of #1737)."""


def summed(writer: psycopg.Connection[Any]) -> int:
    found = writer.execute(SUM).fetchone()
    assert found is not None
    return int(found[0])


def test_a_dropped_table_is_a_change_where_a_single_sum_would_match(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """The case a single sum of all counts misses (Review 1 of #1737): the transaction's own `DROP` of a table with K
    counted rows removes K from the counters while 5 new rows and the D catalog rows of the drop add exactly K - the sum
    is the same before and after, the counts of the tables are not."""
    role = migrated_db.writer_role
    with migrated_db.admin() as admin:
        for table in ("hub.scratch", "hub.counted_once", "hub.counted_twice"):
            admin.execute(f"CREATE TABLE {table} (n int)")
            admin.execute(f"ALTER TABLE {table} OWNER TO {role}")
    with writer.transaction():  # D: the catalog rows one such drop counts
        before = summed(writer)
        writer.execute("DROP TABLE hub.scratch")
        catalog = summed(writer) - before
    assert catalog > 0
    with writer.transaction():
        writer.execute("INSERT INTO hub.counted_once SELECT generate_series(1, %s)", (5 + catalog,))
        stored.count_from_here(writer)
        noted = summed(writer)
        writer.execute("INSERT INTO hub.counted_twice SELECT generate_series(1, 5)")
        writer.execute("DROP TABLE hub.counted_once")
        assert summed(writer) == noted  # a single sum would match
        stored.no_flush_unless_stored(writer)
        found = writer.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
    assert found == ("on",)


def test_a_changed_sequence_is_a_change(migrated_db: HubDatabase, writer: psycopg.Connection[Any]) -> None:
    """`nextval` stores no row, but the commit makes the sequence's new value durable, so it waits; a role that may
    `setval` a sequence - `setval(s, n, false)` may leave the value it reads as it was - is never noted (Review 2 of
    #1737), and neither is a superuser or an owner, who hold `UPDATE` on every sequence."""
    role = migrated_db.writer_role
    with migrated_db.admin() as admin:
        assert committed_with(admin) == "on"  # a superuser may `setval` every sequence
        admin.execute("CREATE SEQUENCE hub.counted_sequence")
        admin.execute("CREATE SEQUENCE hub.never_called")
        admin.execute(f"GRANT USAGE ON SEQUENCE hub.counted_sequence, hub.never_called TO {role}")
        assert committed_with(writer) == "off"
        assert committed_with(writer, ("SELECT pg_catalog.nextval('hub.counted_sequence')", ())) == "on"
        assert committed_with(writer, ("SELECT pg_catalog.nextval('hub.never_called')", ())) == "on"  # its first value
        assert committed_with(writer) == "off"
        admin.execute("CREATE SEQUENCE hub.set_sequence")
        admin.execute(f"GRANT UPDATE ON SEQUENCE hub.set_sequence TO {role}")
        assert committed_with(writer) == "on"  # the writer may `setval` it: nothing is noted
        setval = ("SELECT pg_catalog.setval('hub.set_sequence', 7000, false)", ())  # never called: reads null after it
        assert committed_with(writer, setval) == "on"
        admin.execute(f"REVOKE UPDATE ON SEQUENCE hub.set_sequence FROM {role}")
        assert committed_with(writer) == "off"


def test_while_postgresql_counts_nothing_every_commit_waits(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any]
) -> None:
    """`track_counts` off (a superuser's setting, here for the writer's new connections): no row is counted, so nothing
    is noted and a transaction that stores a row commits and waits as every commit (Review 1 of #1737)."""
    role, name = migrated_db.writer_role, migrated_db.name
    assert committed_with(writer) == "off"
    with migrated_db.admin() as admin:
        admin.execute(f"ALTER ROLE {role} IN DATABASE {name} SET track_counts = off")
        with migrated_db.connect(role, autocommit=True) as uncounted:
            assert committed_with(uncounted) == "on"
            assert committed_with(uncounted, (INSERT, (FIRST,))) == "on"
        admin.execute(f"ALTER ROLE {role} IN DATABASE {name} RESET track_counts")
