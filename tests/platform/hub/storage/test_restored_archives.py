"""U-HUB-storage: the retirement of the full archive drop of #1133 (owner's decision B of 2026-12-14, ADR-111 addendum
2026-12-14).

- `20261214104832_drop_unneeded_archives` is a no-op with the same name; `agent_hub.db.migrate.RETIRED` names the
  checksum of the text #1133 merged (the bytes of `retired_20261214104832_drop_unneeded_archives.sql.txt`), so a
  database that applied it migrates on, while any other name or checksum stays `migration_checksum_mismatch`;
- `ARCHIVES_RESTORED_BY` creates the six archives of `20261210092541_removed_archives` again, exactly as that migration
  did: on a database of the schema before #1133 (production) every archive row stays and no archive is rewritten, on a
  database that ran the old drop (DEV, STG) the archives exist empty and fill again, and a second run changes nothing.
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
from agent_hub.db.migrate import (
    RETIRED,
    Migration,
    MigrationChecksumMismatch,
    compose,
    load_migrations,
    pending,
    retired_aliases,
    run_migrate,
)
from agent_hub.storage.history import ARCHIVED, ARCHIVES_RESTORED_BY
from tests.platform.hub.backup.support import fresh_database
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
DROP = "20261214104832_drop_unneeded_archives"
DROP_VERSION = 20261214104832
RETIRED_TEXT = Path(__file__).with_name(f"retired_{DROP}.sql.txt")
"""The text of the drop as #1133 merged it (`git show 5f0a51b0a:src/agent_hub/db/migrations/<DROP>.sql`)."""
SIX = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
"""The live tables whose archives the old drop dropped."""
ARCHIVES = tuple(f"{table}_removed" for table in SIX)
Connection = psycopg.Connection[Any]


def _directory(target: Path, *, drop: bytes | None, restore: bool) -> Path:
    """The package migrations in `target`: the drop as `drop` (left out when None), `ARCHIVES_RESTORED_BY` only with
    `restore`."""
    target.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if path.stem == DROP or (path.stem == ARCHIVES_RESTORED_BY and not restore):
            continue
        shutil.copy(path, target / path.name)
    if drop is not None:
        (target / f"{DROP}.sql").write_bytes(drop)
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


# --- the retired drop ------------------------------------------------------------------------------------------------


def test_the_retired_checksum_is_the_text_1133_merged() -> None:
    raw = RETIRED_TEXT.read_bytes()
    assert {DROP_VERSION: frozenset({hashlib.sha256(raw).hexdigest()})} == RETIRED
    assert b"DROP TABLE hub.context_chunk_removed;" in raw
    now = next(item for item in load_migrations() if item.stem == DROP)
    assert now.checksum not in RETIRED[DROP_VERSION]
    assert "DROP" not in "\n".join(line for line in now.text.splitlines() if not line.startswith("--"))
    assert retired_aliases(load_migrations()) == {next(iter(RETIRED[DROP_VERSION])): now.checksum}


def test_pending_accepts_the_retired_text_for_its_version_and_name_only() -> None:
    old = next(iter(RETIRED[DROP_VERSION]))
    files = [Migration(1, "hub", "", "a" * 64), Migration(DROP_VERSION, "drop_unneeded_archives", "", "e" * 64)]
    assert pending(files, [(1, "hub", "a" * 64), (DROP_VERSION, "drop_unneeded_archives", old)]) == []
    assert pending(files, [(1, "hub", "a" * 64), (DROP_VERSION, "drop_unneeded_archives", "e" * 64)]) == []
    for applied in (
        [(1, "hub", "a" * 64), (DROP_VERSION, "drop_unneeded_archives", "f" * 64)],
        [(1, "hub", "a" * 64), (DROP_VERSION, "other_name", old)],
        [(1, "hub", old)],
    ):
        with pytest.raises(MigrationChecksumMismatch):
            pending(files, applied)


# --- (b) a database that ran the old drop (DEV, STG) -----------------------------------------------------------------


def test_a_database_that_ran_the_old_drop_migrates_on_and_gets_its_archives_back(
    hub_db: HubDatabase, migrated_db_reference: dict[str, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    dev = _directory(tmp_path / "dev", drop=RETIRED_TEXT.read_bytes(), restore=False)
    assert run_migrate(hub_db.migrate_env(), directory=dev) == (f"applied {_count(dev)}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _archives_present(owner) == []
        retired = owner.execute("SELECT checksum FROM hub.schema_version WHERE version = %s", (DROP_VERSION,))
        assert retired.fetchone() == (next(iter(RETIRED[DROP_VERSION])),)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner, hub_db) == migrated_db_reference
        assert _counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        # the row of the drop keeps the checksum of the text the database applied
        retired = owner.execute("SELECT checksum FROM hub.schema_version WHERE version = %s", (DROP_VERSION,))
        assert retired.fetchone() == (next(iter(RETIRED[DROP_VERSION])),)
    _a_nonce_moves(hub_db, "after-the-retirement")
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)


def test_another_checksum_or_name_of_the_drop_is_still_refused(hub_db: HubDatabase, tmp_path: Path) -> None:
    dev = _directory(tmp_path / "dev", drop=RETIRED_TEXT.read_bytes(), restore=False)
    assert run_migrate(hub_db.migrate_env(), directory=dev)[1] == 0
    with hub_db.admin() as admin:
        admin.execute("UPDATE hub.schema_version SET checksum = %s WHERE version = %s", ("f" * 64, DROP_VERSION))
    assert run_migrate(hub_db.migrate_env()) == ("failed checksum", 1)
    with hub_db.admin() as admin:
        admin.execute(
            "UPDATE hub.schema_version SET checksum = %s, name = 'drop_archives' WHERE version = %s",
            (next(iter(RETIRED[DROP_VERSION])), DROP_VERSION),
        )
    assert run_migrate(hub_db.migrate_env()) == ("failed checksum", 1)


# --- (a) a database of the schema before #1133 (production) ----------------------------------------------------------


def test_the_schema_before_1133_keeps_every_archive_row(
    hub_db: HubDatabase, migrated_db_reference: dict[str, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    before = _directory(tmp_path / "before", drop=None, restore=False)
    assert run_migrate(hub_db.migrate_env(), directory=before) == (f"applied {_count(before)}", 0)
    kept = tuple(f"{table}_removed" for table in ARCHIVED)
    assert set(ARCHIVES) <= set(kept)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner, hub_db) == migrated_db_reference
        for table in kept:  # a row in every archive
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
    _a_nonce_moves(hub_db, "before-the-release")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        counts = _counts(owner, kept)
        files = _files(owner)
        rows = {
            table: owner.execute(
                sql.SQL("SELECT * FROM {} ORDER BY removed_seq").format(sql.Identifier("hub", table))
            ).fetchall()
            for table in kept
        }
    assert counts["request_nonce_removed"] == 2
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, kept) == counts
        for table in kept:
            assert (
                owner.execute(
                    sql.SQL("SELECT * FROM {} ORDER BY removed_seq").format(sql.Identifier("hub", table))
                ).fetchall()
                == rows[table]
            ), table
        assert {name: node for name, node in _files(owner).items() if name in files} == files  # nothing rewritten
        assert catalog(owner, hub_db) == migrated_db_reference
    _a_nonce_moves(hub_db, "after-the-release")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert _counts(owner, ("request_nonce_removed",)) == {"request_nonce_removed": 3}
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)


# --- (c) the migration twice ------------------------------------------------------------------------------------------


def test_the_restore_migration_runs_twice_without_a_change(migrated_db: HubDatabase) -> None:
    restore = next(item for item in load_migrations() if item.stem == ARCHIVES_RESTORED_BY)
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for table in ARCHIVES:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
        reference = catalog(owner, migrated_db)
        counts = _counts(owner, ARCHIVES)
        files = _files(owner)
    for _ in range(2):
        with migrated_db.connect(migrated_db.owner_role) as owner:
            owner.execute("SET search_path = pg_catalog, pg_temp")
            owner.execute(compose(restore, migrated_db.name, migrated_db.writer_role))
            owner.commit()
        with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
            assert catalog(owner, migrated_db) == reference
            assert _counts(owner, ARCHIVES) == counts
            assert _files(owner) == files
    _a_nonce_moves(migrated_db, "after-two-runs")


def test_the_catalog_check_sees_a_missing_trigger_or_a_disabled_guard(migrated_db: HubDatabase) -> None:
    """Mutation: a migration that forgot a trigger or left an append-only trigger on its default state fails above."""
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        reference = catalog(owner, migrated_db)
        owner.execute("DROP TRIGGER outbox_receipt_removed ON hub.outbox_receipt")
        owner.execute("ALTER TABLE hub.metric_sample_removed ENABLE TRIGGER metric_sample_removed_no_change")
        found = catalog(owner, migrated_db)
    assert found["triggers"] != reference["triggers"]
    missing = set(reference["triggers"]) - set(found["triggers"])
    assert {(row[0], row[1]) for row in missing} == {
        ("outbox_receipt", "outbox_receipt_removed"),
        ("metric_sample_removed", "metric_sample_removed_no_change"),
    }


@pytest.fixture
def migrated_db_reference(tmp_path: Path) -> dict[str, list[tuple[Any, ...]]]:
    """The catalog of the six archives as `20261210092541_removed_archives` creates them, on a database migrated to
    the commit before #1133 (no drop, no restore)."""
    with fresh_database() as db:
        before = _directory(tmp_path / "reference", drop=None, restore=False)
        assert run_migrate(db.migrate_env(), directory=before)[1] == 0
        with db.connect(db.owner_role, autocommit=True) as owner:
            found = catalog(owner, db)
    assert [row[0] for row in found["rights"]] == sorted(ARCHIVES)
    return found
