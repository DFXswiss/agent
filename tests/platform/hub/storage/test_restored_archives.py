"""U-HUB-storage: the six archives after the full drop of #1133 (the owner's decision of 2026-12-15, ADR-111 addendum
2026-12-15, „löschen“; runbook hub-storage section 8).

- `20261214104832_drop_unneeded_archives` stays as merged and drops the six archives with their rows wherever it runs;
  `ARCHIVES_RESTORED_BY` creates them again exactly as `20261210092541_removed_archives` did, wherever they are missing;
- the plain path (DEV and STG, migrated with the drop before the restore existed): the drop runs, then the restore -
  the archives exist empty and fill again;
- the release to production: a database of the schema before #1133 with rows in every archive, migrated by the code
  that carries both files, runs the drop and then the restore in one run - the six archives exist again, empty, with
  their catalog as before; the object archives and every other table keep their rows and their files; the drop's
  row has its merged checksum; a run that fails rolls back the drop with everything else, so every archive row is
  still there and the previous release accepts the database;
- the restore migration runs twice without a change.

The paths above end at the restore: the migration after it, `NARROWED_BY` (decision B), changes the copy triggers and
is tested in `test_narrowed_archives.py`; a fresh database of the whole chain has the archives as the restore created
them, with the triggers `NARROWED_BY` leaves.
"""

from __future__ import annotations

import hashlib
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
SIX = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
"""The live tables whose archives the drop drops."""
ARCHIVES = tuple(f"{table}_removed" for table in SIX)
Connection = psycopg.Connection[Any]


def _directory(target: Path, *, drop: bool, restore: bool) -> Path:
    """The package migrations in `target`: the drop only with `drop`, `ARCHIVES_RESTORED_BY` only with `restore`, never
    `NARROWED_BY` (the step after the restore, module docstring)."""
    target.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if (path.stem == DROP and not drop) or (path.stem == ARCHIVES_RESTORED_BY and not restore):
            continue
        if path.stem == NARROWED_BY:
            continue
        shutil.copy(path, target / path.name)
    return target


def _count(directory: Path) -> int:
    return len(load_migrations(directory))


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


# --- the drop as merged, and no step by hand -------------------------------------------------------------------------


def test_the_drop_keeps_its_merged_bytes_and_the_runbook_marks_it_applied_nowhere() -> None:
    """The release runs the drop as merged (its checksum stays), and the runbook gives no step that would store the
    drop's row by hand: such a row would make the release skip the drop and keep the rows the owner had deleted."""
    drop = next(item for item in load_migrations() if item.stem == DROP)
    raw = (MIGRATIONS / f"{DROP}.sql").read_bytes()
    assert (drop.version, drop.name, drop.checksum) == (20261214104832, "drop_unneeded_archives", DROP_CHECKSUM)
    assert hashlib.sha256(raw).hexdigest() == DROP_CHECKSUM
    assert not hasattr(migrate, "RECORDED_ONLY")
    text = RUNBOOK.read_text(encoding="utf-8")
    assert "INSERT INTO hub.schema_version" not in text
    assert f"pg_advisory_xact_lock({MIGRATE_LOCK})" not in text


# --- the release to production ----------------------------------------------------------------------------------------

Production = tuple[tuple[str, ...], dict[str, int], dict[str, int], dict[str, list[str]]]


def _all_counts(connection: Connection) -> dict[str, int]:
    """The rows of every table of the schema `hub`."""
    names = [
        str(row[0])
        for row in connection.execute(
            "SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relkind = 'r' ORDER BY 1"
        ).fetchall()
    ]
    return _counts(connection, tuple(names))


def _archive_files(connection: Connection) -> dict[str, list[str]]:
    """Per archive the data files of the table, its TOAST table and every index (TOAST index included)."""
    rows = connection.execute(
        "SELECT t.relname::text, pg_relation_filepath(r.oid) FROM pg_class t"
        " JOIN pg_namespace n ON n.oid = t.relnamespace AND n.nspname = 'hub'"
        " JOIN pg_class r ON r.oid = t.oid OR r.oid = t.reltoastrelid"
        " OR r.oid IN (SELECT i.indexrelid FROM pg_index i WHERE i.indrelid IN (t.oid, t.reltoastrelid))"
        " WHERE t.relname = ANY(%s) ORDER BY 1, 2",
        (list(ARCHIVES),),
    ).fetchall()
    found: dict[str, list[str]] = {}
    for table, path in rows:
        found.setdefault(str(table), []).append(str(path))
    return found


def _bytes_on_disk(db: HubDatabase, paths: list[str]) -> int:
    """The bytes the files at `paths` (relative to the data directory) hold now; a missing file holds none."""
    with db.admin() as admin:
        total = 0
        for path in paths:
            row = admin.execute("SELECT (pg_stat_file(%s, true)).size", (path,)).fetchone()
            total += int(row[0] or 0) if row else 0
        return total


def _production(db: HubDatabase, tmp_path: Path) -> Production:
    """A database in the state of production before the release: the schema before #1133, a row in every archive
    (one chunk large enough for TOAST), a request nonce moved by its trigger and a live nonce; the archives' counts,
    the counts of every table and the archives' files."""
    before = _directory(tmp_path / "before", drop=False, restore=False)
    assert run_migrate(db.migrate_env(), directory=before) == (f"applied {_count(before)}", 0)
    kept = tuple(f"{table}_removed" for table in (*ARCHIVED, *NOT_ARCHIVED))
    assert set(ARCHIVES) <= set(kept)
    with db.connect(db.owner_role, autocommit=True) as owner:
        for table in kept:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
        owner.execute(  # 64 KiB that do not compress: stored in the TOAST table of the chunk archive
            "INSERT INTO hub.context_chunk_removed (ct) SELECT decode(string_agg(md5(random()::text), ''), 'hex')"
            " FROM generate_series(1, 4096)"
        )
    _a_nonce_moves(db, "before-the-release")
    with db.connect(db.writer_role, autocommit=True) as writer:
        writer.execute("INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'live', now())")
    with db.connect(db.owner_role, autocommit=True) as owner:
        return kept, _counts(owner, kept), _all_counts(owner), _archive_files(owner)


def _kept_tables(found: dict[str, int]) -> dict[str, int]:
    """Every table but the six archives and the migrations' own record."""
    return {table: rows for table, rows in found.items() if table not in (*ARCHIVES, "schema_version")}


def test_the_release_drops_the_archive_rows_and_restores_the_archives_empty(
    hub_db: HubDatabase, reference: dict[str, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    """The owner's decision of 2026-12-15: the release runs the drop, then the restore, in one run. The six archives
    exist again, empty, as `20261210092541_removed_archives` made them; their old files (table, TOAST, indexes) hold no
    byte any more at the commit, without `VACUUM FULL`; the object archives and every other table keep their rows."""
    kept, counts, every, files = _production(hub_db, tmp_path)
    assert counts["request_nonce_removed"] == 2
    assert counts["context_chunk_removed"] == 2
    assert {table: counts[table] for table in kept if table not in ARCHIVES} == {
        "context_object_removed": 1,
        "attachment_object_removed": 1,
    }
    assert every["request_nonce"] == 1
    old = [path for table in ARCHIVES for path in files[table]]
    assert len(files["context_chunk_removed"]) >= 3  # the table, its TOAST table and TOAST index, its indexes
    assert _bytes_on_disk(hub_db, files["context_chunk_removed"]) > 64 * 1024
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        tables = {name: node for name, node in _files(owner).items() if name not in ARCHIVES}
    release = _directory(tmp_path / "release", drop=True, restore=True)
    count = _count(release)
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner, hub_db) == reference
        assert _counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert {name: node for name, node in _files(owner).items() if name in tables} == tables  # nothing rewritten
        after = _all_counts(owner)
        assert _kept_tables(after) == _kept_tables(every)  # object archives, live tables, audit: every row stays
        assert after["schema_version"] == every["schema_version"] + count - _count(tmp_path / "before")
        applied = owner.execute(
            "SELECT name, checksum FROM hub.schema_version WHERE version = 20261214104832"
        ).fetchall()
        assert applied == [("drop_unneeded_archives", DROP_CHECKSUM)]
        assert set(old).isdisjoint(path for paths in _archive_files(owner).values() for path in paths)
    assert _bytes_on_disk(hub_db, old) == 0
    _a_nonce_moves(hub_db, "after-the-release")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, ("request_nonce_removed",)) == {"request_nonce_removed": 1}
    assert run_migrate(hub_db.migrate_env(), directory=release) == (f"unchanged {count}", 0)


def test_a_failed_release_leaves_no_row_of_the_drop_and_the_previous_code_accepts_the_database(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """The way back of a release (the previous image's `agent-hub migrate` before its hub starts) needs a database that
    holds only versions the previous code knows: a red run rolls back the drop - its row, its DROP TABLEs - with
    everything else in the one transaction of `agent-hub migrate`, so every archive row is still there."""
    kept, counts, _every, _files = _production(hub_db, tmp_path)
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
