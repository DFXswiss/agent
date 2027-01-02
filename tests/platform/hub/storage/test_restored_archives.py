"""U-HUB-storage: the six archives after the full drop of #1133 (owner's decision B of 2026-12-14, ADR-111 addendum
2026-12-14; runbook hub-storage section 8).

- `20261214104832_drop_unneeded_archives` stays as merged and drops the six archives wherever it runs;
  `ARCHIVES_RESTORED_BY` creates them again exactly as `20261210092541_removed_archives` did, wherever they are missing;
- the plain path (DEV and STG, migrated with the drop before the restore existed): the drop runs, then the restore -
  the archives exist empty and fill again; production must never take it (the owner's decision R2, about 49 GB of
  archive rows);
- the release to production: a database of the schema before #1133 with rows in every archive, migrated by the code
  that carries both files, gets the row of the drop without the drop running (`migrate.RECORDED_ONLY`) - every archive
  row stays, no archive is rewritten, and a new delete is copied; a run that fails leaves no row of the drop, so the
  previous release still accepts the database;
- the former operator step (an INSERT by hand, no longer in the runbook) still ends in the same state;
- the restore migration runs twice without a change.

These paths end before `EMPTIED_BY`, which deletes the rows of the six archives (the owner's decision of 2026-12-15)
and is tested in `test_emptied_archives.py`; a fresh database has the archives as the restore made them.
They also end at the restore for the copy triggers: `NARROWED_BY` (decision B) changes them and is tested in
`test_narrowed_archives.py`; a fresh database of the whole chain has the triggers `NARROWED_BY` leaves.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import MIGRATE_LOCK, compose, load_migrations, run_migrate
from agent_hub.storage.history import ARCHIVED, ARCHIVES_RESTORED_BY, NARROWED_BY, NOT_ARCHIVED
from tests.platform.hub.backup.support import fresh_database
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
RUNBOOK = Path(__file__).resolve().parents[4] / "docs" / "platform" / "runbooks" / "hub-storage.md"
DROP = "20261214104832_drop_unneeded_archives"
DROP_CHECKSUM = "0a120e49f47b8dee70c9eb9215d3998fc353982e069ce2aa96eba8710dd4969e"
"""The hex SHA-256 of the drop's bytes on develop, as `migration_files.read_file` computes it."""
OPERATOR_INSERT = (
    "INSERT INTO hub.schema_version (version, name, checksum, applied_at)\n"
    f"  VALUES (20261214104832, 'drop_unneeded_archives', '{DROP_CHECKSUM}', pg_catalog.now());"
)
"""The former operator step of the runbook hub-storage, section 8 (with the advisory lock of `agent-hub migrate`)."""
EMPTIED_BY = "20261215011719_empty_six_archives"
"""The migration after the restore that empties the six archives (`test_emptied_archives.py`)."""
SIX = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
"""The live tables whose archives the drop drops."""
ARCHIVES = tuple(f"{table}_removed" for table in SIX)
Connection = psycopg.Connection[Any]


def _directory(target: Path, *, drop: bool, restore: bool, without: tuple[str, ...] = ()) -> Path:
    """The package migrations in `target`: the drop only with `drop`, `ARCHIVES_RESTORED_BY` only with `restore`, never
    `EMPTIED_BY` and `NARROWED_BY` (the steps after the restore, module docstring), none of the stems `without`, and
    never a migration that requires one left out."""
    out = {EMPTIED_BY, NARROWED_BY, *without} | ({DROP} if not drop else set())
    out |= {ARCHIVES_RESTORED_BY} if not restore else set()
    while more := {item.stem for item in load_migrations() if out & set(item.requires)} - out:
        out |= more
    target.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if path.stem not in out:
            shutil.copy(path, target / path.name)
    return target


def _count(directory: Path) -> int:
    return len(load_migrations(directory))


DISK_SERIES = "20261219200000_disk_series"
"""The disk columns of the metric archives (#1865); it requires `NARROWED_BY`, so the paths here end before it."""


def disk_series_columns() -> set[tuple[str, str]]:
    """`(archive, column)` of every column `DISK_SERIES` adds to an archive."""
    text = (MIGRATIONS / f"{DISK_SERIES}.sql").read_text(encoding="utf-8")
    found: set[tuple[str, str]] = set()
    for block in re.findall(r"ALTER TABLE hub\.(\w+_removed)\b(.*?);", text, re.S):
        found |= {(block[0], column) for column in re.findall(r"ADD COLUMN (\w+)", block[1])}
    return found


def catalog(connection: Connection, db: HubDatabase) -> dict[str, list[tuple[Any, ...]]]:
    """What the six archives are in the catalog: columns, indexes, the copy and append-only triggers with their state,
    the trigger functions with their rights, and the rights on the tables (the roles named by their part)."""

    def named(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
        def one(value: Any) -> Any:
            if not isinstance(value, str):
                return value
            return value.replace(db.owner_role, "<owner>").replace(db.writer_role, "<writer>")

        return [tuple(one(value) for value in row) for row in rows]

    columns = connection.execute(
        "SELECT c.relname::text, a.attnum, a.attname::text, format_type(a.atttypid, a.atttypmod), a.attnotnull,"
        " a.attidentity::text, pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a"
        " JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
        " WHERE n.nspname = 'hub' AND c.relname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped ORDER BY 1, 2",
        (list(ARCHIVES),),
    ).fetchall()
    indexes = connection.execute(
        "SELECT tablename::text, indexname::text, indexdef FROM pg_indexes"
        " WHERE schemaname = 'hub' AND tablename = ANY(%s) ORDER BY 1, 2",
        (list(ARCHIVES),),
    ).fetchall()
    triggers = connection.execute(
        "SELECT c.relname::text, t.tgname::text, t.tgenabled::text, p.proname::text, t.tgtype FROM pg_trigger t"
        " JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE n.nspname = 'hub' AND NOT t.tgisinternal"
        " AND ((c.relname = ANY(%s) AND p.proname = c.relname || '_removed') OR c.relname = ANY(%s)) ORDER BY 1, 2",
        (list(SIX), list(ARCHIVES)),
    ).fetchall()
    functions = connection.execute(
        "SELECT p.proname::text, p.prosecdef, p.proconfig::text, p.prosrc, p.proacl::text FROM pg_proc p"
        " JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'hub' AND p.proname = ANY(%s) ORDER BY 1",
        (list(ARCHIVES),),
    ).fetchall()
    rights = connection.execute(
        "SELECT c.relname::text, c.relacl::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' AND c.relname = ANY(%s) ORDER BY 1",
        (list(ARCHIVES),),
    ).fetchall()
    return {
        "columns": named(columns),
        "indexes": named(indexes),
        "triggers": named(triggers),
        "functions": named(functions),
        "rights": named(rights),
    }


def _counts(connection: Connection, tables: tuple[str, ...]) -> dict[str, int]:
    found: dict[str, int] = {}
    for table in tables:
        row = connection.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("hub", table))).fetchone()
        assert row is not None
        found[table] = int(row[0])
    return found


def _rows(connection: Connection, table: str) -> list[tuple[Any, ...]]:
    query = sql.SQL("SELECT * FROM {} ORDER BY removed_seq").format(sql.Identifier("hub", table))
    return connection.execute(query).fetchall()


def _files(connection: Connection) -> dict[str, int]:
    """The file of every table of the schema `hub` (a rewrite gives a table a new one)."""
    rows = connection.execute(
        "SELECT c.relname::text, c.relfilenode FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r'"
    ).fetchall()
    return {str(name): int(node) for name, node in rows}


def _archives_present(connection: Connection) -> list[str]:
    rows = connection.execute(
        "SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' AND c.relname = ANY(%s) ORDER BY 1",
        (list(ARCHIVES),),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _a_nonce_moves(db: HubDatabase, nonce: str) -> None:
    """A deleted live row is copied into its archive: a request nonce, deleted by the writer like the purge does."""
    with db.connect(db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', %s, now())", (nonce,)
        )
        writer.execute("DELETE FROM hub.request_nonce WHERE nonce = %s", (nonce,))
        assert writer.execute(
            "SELECT key_id, owner_kind FROM hub.request_nonce_removed WHERE nonce = %s", (nonce,)
        ).fetchall() == [("platform-root", "hub")]


@pytest.fixture
def reference(tmp_path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """The catalog of the six archives as `20261210092541_removed_archives` creates them, on a database migrated to
    the state before #1133 (no drop, no restore)."""
    with fresh_database() as db:
        before = _directory(tmp_path / "reference", drop=False, restore=False)
        assert run_migrate(db.migrate_env(), directory=before)[1] == 0
        with db.connect(db.owner_role, autocommit=True) as owner:
            found = catalog(owner, db)
    assert [row[0] for row in found["rights"]] == sorted(ARCHIVES)
    return found


# --- the former operator step (no longer needed, still harmless) ------------------------------------------------------


def test_the_operator_step_names_the_drop_as_migrate_stores_it() -> None:
    drop = next(item for item in load_migrations() if item.stem == DROP)
    raw = (MIGRATIONS / f"{DROP}.sql").read_bytes()
    assert (drop.version, drop.name, drop.checksum) == (20261214104832, "drop_unneeded_archives", DROP_CHECKSUM)
    assert hashlib.sha256(raw).hexdigest() == DROP_CHECKSUM
    assert MIGRATE_LOCK == 742180100
    # the runbook gives the step no longer: since the owner's decision of 2026-12-15 the rows go with `EMPTIED_BY`
    text = RUNBOOK.read_text(encoding="utf-8")
    assert OPERATOR_INSERT not in text
    assert "SELECT pg_catalog.pg_advisory_xact_lock(742180100);" not in text


def test_the_operator_step_keeps_every_archive_row_of_the_schema_before_1133(
    hub_db: HubDatabase, reference: dict[str, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    before = _directory(tmp_path / "before", drop=False, restore=False)
    release = _directory(tmp_path / "release", drop=True, restore=True)
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {_count(before)}", 0)
    kept = tuple(f"{table}_removed" for table in (*ARCHIVED, *NOT_ARCHIVED))
    assert set(ARCHIVES) <= set(kept)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner, hub_db) == reference
        for table in kept:  # a row in every archive
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
    _a_nonce_moves(hub_db, "before-the-release")
    with hub_db.connect(hub_db.owner_role) as owner:  # the operator step, as the runbook gives it
        owner.execute("SELECT pg_catalog.pg_advisory_xact_lock(742180100)")
        owner.execute(OPERATOR_INSERT)
        owner.commit()
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        counts = _counts(owner, kept)
        rows = {table: _rows(owner, table) for table in kept}
        files = _files(owner)
    assert counts["request_nonce_removed"] == 2
    count = _count(release)
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, kept) == counts
        for table in kept:
            assert _rows(owner, table) == rows[table], table
        assert {name: node for name, node in _files(owner).items() if name in files} == files  # nothing rewritten
        assert catalog(owner, hub_db) == reference
    _a_nonce_moves(hub_db, "after-the-release")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, ("request_nonce_removed",)) == {"request_nonce_removed": 3}
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"unchanged {count}", 0)


# --- the release to production without an operator step --------------------------------------------------------------


def test_recorded_only_needs_the_merged_drop_and_the_restore(tmp_path: Path) -> None:
    both = load_migrations()
    assert migrate.recorded_only(both) == frozenset({20261214104832})
    assert migrate.RECORDED_ONLY == ((DROP, DROP_CHECKSUM, ARCHIVES_RESTORED_BY),)
    assert migrate.recorded_only(load_migrations(_directory(tmp_path / "dropped", drop=True, restore=False))) == set()
    changed = _directory(tmp_path / "changed", drop=True, restore=True)
    with (changed / f"{DROP}.sql").open("a", encoding="utf-8") as file:
        file.write("-- other bytes\n")
    assert migrate.recorded_only(load_migrations(changed)) == set()


Production = tuple[tuple[str, ...], dict[str, int], dict[str, Any], dict[str, int]]


def _production(db: HubDatabase, tmp_path: Path) -> Production:
    """A database in the state of production before the release: the schema before #1133, a row in every archive and a
    request nonce moved by its trigger; its archive counts, rows and table files."""
    before = _directory(tmp_path / "before", drop=False, restore=False)
    assert run_migrate(db.migrate_env(), directory=before) == (f"applied {_count(before)}", 0)
    kept = tuple(f"{table}_removed" for table in (*ARCHIVED, *NOT_ARCHIVED))
    assert set(ARCHIVES) <= set(kept)
    with db.connect(db.owner_role, autocommit=True) as owner:
        for table in kept:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
    _a_nonce_moves(db, "before-the-release")
    with db.connect(db.owner_role, autocommit=True) as owner:
        return kept, _counts(owner, kept), {table: _rows(owner, table) for table in kept}, _files(owner)


def test_the_release_records_the_drop_and_keeps_every_archive_row(
    hub_db: HubDatabase, reference: dict[str, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    kept, counts, rows, files = _production(hub_db, tmp_path)
    assert counts["request_nonce_removed"] == 2
    release = _directory(tmp_path / "release", drop=True, restore=True)
    count = _count(release)
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, kept) == counts
        for table in kept:
            assert _rows(owner, table) == rows[table], table
        assert {name: node for name, node in _files(owner).items() if name in files} == files  # nothing rewritten
        assert catalog(owner, hub_db) == reference
        applied = owner.execute(
            "SELECT name, checksum FROM hub.schema_version WHERE version = 20261214104832"
        ).fetchall()
        assert applied == [("drop_unneeded_archives", DROP_CHECKSUM)]
    _a_nonce_moves(hub_db, "after-the-release")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, ("request_nonce_removed",)) == {"request_nonce_removed": 3}
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"unchanged {count}", 0)


OUTSIDE = "20261214164819_routing_indexes"
"""A migration outside a transaction (`-- transaction: none`, `agent_hub.db.migrate`), applied after the transaction
of the other pending files."""


def _drop_row(owner: Connection) -> list[tuple[Any, ...]]:
    return owner.execute(
        "SELECT version, name, checksum FROM hub.schema_version WHERE version = 20261214104832"
    ).fetchall()


def test_the_release_records_the_drop_while_a_migration_outside_a_transaction_is_pending(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """The drop is recorded without running and a pending migration outside a transaction runs after the transaction:
    every archive row stays, the indexes of that migration are built, the run prints `applied`."""
    before = _directory(tmp_path / "before", drop=False, restore=False, without=(OUTSIDE,))
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {_count(before)}", 0)
    kept = tuple(f"{table}_removed" for table in ARCHIVED)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for table in kept:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
        counts = _counts(owner, kept)
    release = _directory(tmp_path / "release", drop=True, restore=True)
    count = _count(release)
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, kept) == counts
        assert _drop_row(owner) == [(20261214104832, "drop_unneeded_archives", DROP_CHECKSUM)]
        valid = owner.execute(
            "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid"
            " WHERE c.relname = 'audit_session_action' AND i.indisvalid"
        ).fetchone()
        assert valid == (1,)
        outside = owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = 20261214164819").fetchone()
        assert outside == (1,)
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"unchanged {count}", 0)


def test_a_failed_release_leaves_no_row_of_the_drop_and_the_previous_code_accepts_the_database(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """The way back of a release (the previous image's `agent-hub migrate` before its hub starts) needs a database that
    holds only versions the previous code knows: a red run rolls back the row of the drop with everything else."""
    kept, counts, _rows_before, _files_before = _production(hub_db, tmp_path)
    failing = _directory(tmp_path / "failing", drop=True, restore=True)
    (failing / "29991231235959_fails.sql").write_text(
        "-- 29991231235959_fails: a migration that fails after the drop and the restore\nSELECT 1 / 0;\n",
        encoding="utf-8",
    )
    assert run_migrate(hub_db.migrate_env(), directory=failing) == ("failed migrate", 1)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        row = owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = 20261214104832").fetchone()
        assert row == (0,)
        assert _counts(owner, kept) == counts
    before = tmp_path / "before"
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"unchanged {_count(before)}", 0)


# --- the plain path ---------------------------------------------------------------------------------------------------


def test_the_plain_path_drops_and_restores_empty_archives_that_fill_again(
    hub_db: HubDatabase, reference: dict[str, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    before = _directory(tmp_path / "before", drop=False, restore=False)
    assert run_migrate(hub_db.migrate_env(), directory=before)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for table in ARCHIVES:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
    dropped = _directory(tmp_path / "dropped", drop=True, restore=False)  # DEV and STG since #1133
    assert run_migrate(hub_db.migrate_env(), directory=dropped) == (f"applied {_count(dropped)}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _archives_present(owner) == []
    release = _directory(tmp_path / "release", drop=True, restore=True)
    count = _count(release)
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner, hub_db) == reference
        assert _counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
    _a_nonce_moves(hub_db, "after-the-restore")
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"unchanged {count}", 0)


def test_a_fresh_database_runs_drop_and_restore_and_has_the_archives(
    migrated_db: HubDatabase, reference: dict[str, list[tuple[Any, ...]]]
) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        found = catalog(owner, migrated_db)
        # the archives as the restore created them; their copy triggers are those `NARROWED_BY` leaves, which also
        # adds `received_through` to the rollups and their archive
        added = [row for row in found["columns"] if row[0] == "metric_rollup_removed" and row[2] == "received_through"]
        assert len(added) == 1
        # and the disk columns `DISK_SERIES` adds after the narrowing, which it requires
        disk = [row for row in found["columns"] if (row[0], row[2]) in disk_series_columns()]
        assert len(disk) == len(disk_series_columns())
        added += disk
        # and where the bytes of a removed piece lie (`20270102141400_context_bytes_outside`, ADR-5846)
        outside = {("context_chunk_removed", "size"), ("context_chunk_removed", "place")}
        pieces = [row for row in found["columns"] if (row[0], row[2]) in outside]
        assert len(pieces) == len(outside)
        added += pieces
        assert [row for row in found["columns"] if row not in added] == reference["columns"]
        for part in ("indexes", "rights"):
            assert found[part] == reference[part], part
        applied = owner.execute("SELECT checksum FROM hub.schema_version WHERE version = 20261214104832").fetchone()
        assert applied == (DROP_CHECKSUM,)


# --- the restore migration twice --------------------------------------------------------------------------------------


def test_the_restore_migration_runs_twice_without_a_change(hub_db: HubDatabase, tmp_path: Path) -> None:
    restore = next(item for item in load_migrations() if item.stem == ARCHIVES_RESTORED_BY)
    migrated_db = hub_db  # the release up to the restore
    release = _directory(tmp_path / "release", drop=True, restore=True)
    assert run_migrate(hub_db.migrate_env(), directory=release)[1] == 0
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for table in ARCHIVES:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
        before = catalog(owner, migrated_db)
        counts = _counts(owner, ARCHIVES)
        files = _files(owner)
    for _ in range(2):
        with migrated_db.connect(migrated_db.owner_role) as owner:
            owner.execute("SET search_path = pg_catalog, pg_temp")
            owner.execute(compose(restore, migrated_db.name, migrated_db.writer_role))
            owner.commit()
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
            assert catalog(owner, migrated_db) == before
            assert _counts(owner, ARCHIVES) == counts
            assert _files(owner) == files
    _a_nonce_moves(migrated_db, "after-two-runs")


def test_the_catalog_check_sees_a_missing_trigger_or_a_disabled_guard(migrated_db: HubDatabase) -> None:
    """Mutation: a migration that forgot a trigger or left an append-only trigger on its default state fails above."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        before = catalog(owner, migrated_db)
        owner.execute("DROP TRIGGER metric_rollup_removed ON hub.metric_rollup")
        owner.execute("ALTER TABLE hub.metric_sample_removed ENABLE TRIGGER metric_sample_removed_no_change")
        found = catalog(owner, migrated_db)
    missing = set(before["triggers"]) - set(found["triggers"])
    assert {(row[0], row[1]) for row in missing} == {
        ("metric_rollup", "metric_rollup_removed"),
        ("metric_sample_removed", "metric_sample_removed_no_change"),
    }
