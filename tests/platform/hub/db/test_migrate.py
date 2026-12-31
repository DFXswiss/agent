"""U-HUB-migrate and MIG-01 (hub): `agent-hub migrate` (02-data-model.md section 6).

Applies on an empty database (the schema before 0001), `unchanged` on re-run, forward migration on top of an applied
schema, checksum mismatch, refusal of a superuser, of the writer role and of a role that does not own the database,
the lock timeout, and output of exactly one line without configuration values or database error text. `agent-hub
migrate --plan` (`run_plan`, ADR-504 section 9): the applied and pending migrations, late ones marked, read-only, with
the same refusals and the same promise about its output.
"""

from __future__ import annotations

import hashlib
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import (
    MIGRATE_LOCK,
    OWNER_VARIABLE,
    WRITER_VARIABLE,
    Migration,
    MigrationChecksumMismatch,
    MigrationFileError,
    load_migrations,
    pending,
    run_migrate,
    run_plan,
)
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
PACKAGE = load_migrations(MIGRATIONS)
COUNT = len(PACKAGE)
"""The number of migrations the package ships."""
NUMBERED = sum(1 for migration in PACKAGE if not migration.is_id)
"""The number of numbered migrations the package ships (the baseline of ADR-504); numbered test files follow them."""
ID = max([migration.version for migration in PACKAGE if migration.is_id], default=20261203101529) + 1
"""An ID of ADR-504 (the UTC time a migration was created) above every ID the package ships, so a test migration
with it is the newest one and never late."""


def _name(offset: int, name: str) -> str:
    """The file name of a numbered test migration `offset` places after the last numbered package migration."""
    return f"{NUMBERED + offset:04d}_{name}.sql"


def _copy_migrations(target: Path, *, numbered_only: bool = False) -> Path:
    """The package migrations in `target`; with `numbered_only` only the numbered ones, the series of a hub of the
    release before ADR-504."""
    target.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if not numbered_only or path.name[4] == "_":
            shutil.copy(path, target / path.name)
    return target


def _versions(db: HubDatabase) -> list[tuple[Any, ...]]:
    with db.admin() as admin:
        return admin.execute("SELECT version, name, checksum FROM hub.schema_version ORDER BY version").fetchall()


def _version_type(db: HubDatabase) -> str:
    with db.admin() as admin:
        row = admin.execute(
            "SELECT data_type FROM information_schema.columns"
            " WHERE table_schema = 'hub' AND table_name = 'schema_version' AND column_name = 'version'"
        ).fetchone()
    assert row is not None
    return str(row[0])


def _schema_exists(db: HubDatabase) -> bool:
    with db.admin() as admin:
        row = admin.execute("SELECT count(*) FROM pg_namespace WHERE nspname = 'hub'").fetchone()
    return row == (1,)


# --- files -----------------------------------------------------------------------------------------------------------


def test_the_package_migrations_are_a_gapless_series() -> None:
    migrations = load_migrations()
    numbered = [m.version for m in migrations if not m.is_id]
    assert numbered == list(range(1, len(numbered) + 1))
    first = migrations[0]
    assert (first.version, first.name) == (1, "hub")
    assert first.checksum == hashlib.sha256((MIGRATIONS / "0001_hub.sql").read_bytes()).hexdigest()


def test_non_sql_files_are_ignored(tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / "README.md").write_text("notes")
    assert load_migrations(directory) == load_migrations(MIGRATIONS)


@pytest.mark.parametrize("name", ["1_hub.sql", "0002-hub.sql", "0002_Hub.sql", "0002_.sql"])
def test_a_badly_named_file_is_refused(tmp_path: Path, name: str) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / name).write_text("SELECT 1;")
    with pytest.raises(MigrationFileError):
        load_migrations(directory)


def test_a_gap_in_the_numbering_is_refused(tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / _name(2, "late")).write_text("SELECT 1;")
    with pytest.raises(MigrationFileError):
        load_migrations(directory)


def test_pending_refuses_unknown_or_changed_versions() -> None:
    files = [Migration(1, "hub", "", "a" * 64), Migration(2, "next", "", "b" * 64)]
    assert pending(files, []) == files
    assert pending(files, [(1, "hub", "a" * 64)]) == files[1:]
    assert pending(files, [(2, "next", "b" * 64), (1, "hub", "a" * 64)]) == []
    for applied in (
        [(1, "hub", "c" * 64)],
        [(1, "other", "a" * 64)],
        [(2, "next", "b" * 64)],
        [(1, "hub", "a" * 64), (2, "next", "b" * 64), (3, "x", "d" * 64)],
    ):
        with pytest.raises(MigrationChecksumMismatch) as caught:
            pending(files, applied)
        assert caught.value.code == "migration_checksum_mismatch"


def test_pending_takes_the_applied_versions_as_a_set() -> None:
    # ADR-504 section 3: an ID may be applied after a newer one (a late migration); numbers stay a prefix.
    files = [
        Migration(1, "hub", "", "a" * 64),
        Migration(ID, "early", "", "b" * 64),
        Migration(ID + 5, "later", "", "c" * 64),
    ]
    assert pending(files, [(1, "hub", "a" * 64), (ID + 5, "later", "c" * 64)]) == [files[1]]
    assert pending(files, [(ID + 5, "later", "c" * 64), (ID, "early", "b" * 64), (1, "hub", "a" * 64)]) == []
    with pytest.raises(MigrationChecksumMismatch):
        pending(files, [(ID, "early", "b" * 64)])
    with pytest.raises(MigrationChecksumMismatch):
        pending(files, [(1, "hub", "a" * 64), (ID + 5, "other", "c" * 64)])


# --- MIG-01 ----------------------------------------------------------------------------------------------------------


def test_applies_on_an_empty_database_and_is_unchanged_on_rerun(hub_db: HubDatabase) -> None:
    assert run_migrate(hub_db.migrate_env()) == (f"applied {COUNT}", 0)
    checksum = hashlib.sha256((MIGRATIONS / "0001_hub.sql").read_bytes()).hexdigest()
    assert _versions(hub_db)[0] == (1, "hub", checksum)
    assert [row[0] for row in _versions(hub_db)] == [migration.version for migration in PACKAGE]
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {COUNT}", 0)
    assert len(_versions(hub_db)) == COUNT


def test_the_schema_is_owned_by_the_owner_role(migrated_db: HubDatabase) -> None:
    with migrated_db.admin() as admin:
        owners = admin.execute(
            "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' UNION SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'hub'"
        ).fetchall()
    assert owners == [(migrated_db.owner_role,)]


def test_a_later_migration_applies_on_the_previous_schema_with_data(
    migrated_db: HubDatabase, writer: psycopg.Connection[Any], tmp_path: Path
) -> None:
    writer.execute(
        "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', now())",
        ("0190f0f0-0000-7000-8000-000000000001",),
    )
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_note.sql").write_text(
        "ALTER TABLE hub.principal ADD COLUMN note_seq integer NULL;\n"
        "GRANT SELECT ON hub.schema_version TO {writer};\n"
        "SELECT '{{}}'::jsonb, 10 % 3;\n"
    )
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)
    assert _versions(migrated_db)[-1][:2] == (ID, "note")
    assert writer.execute("SELECT count(*), max(note_seq) FROM hub.principal").fetchone() == (1, None)
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"unchanged {COUNT + 1}", 0)
    # The package itself knows only its own versions: a database ahead of the code is refused.
    assert run_migrate(migrated_db.migrate_env()) == ("failed checksum", 1)


def test_a_failing_migration_rolls_back_every_pending_file(hub_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / _name(1, "broken")).write_text("SELECT 1 / 0;\n")
    assert run_migrate(hub_db.migrate_env(), directory=directory) == ("failed migrate", 1)
    assert not _schema_exists(hub_db)


def test_a_changed_applied_file_is_a_checksum_mismatch(migrated_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    with (directory / "0001_hub.sql").open("a") as handle:
        handle.write("\n-- edited after it was applied\n")
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == ("failed checksum", 1)


def test_a_changed_checksum_row_is_a_checksum_mismatch(migrated_db: HubDatabase) -> None:
    with migrated_db.admin() as admin:
        admin.execute("UPDATE hub.schema_version SET checksum = %s", ("0" * 64,))
    assert run_migrate(migrated_db.migrate_env()) == ("failed checksum", 1)


def test_bad_files_fail_step_files(hub_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / _name(1, "latin")).write_bytes(b"-- caf\xe9\n")
    expected = f"failed files: encoding: {_name(1, 'latin')}"
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (expected, 1)
    (directory / _name(1, "latin")).unlink()
    (directory / _name(3, "gap")).write_text("SELECT 1;")
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (f"failed files: gap: {_name(3, 'gap')}", 1)
    assert not _schema_exists(hub_db)


def test_two_migrations_with_one_number_name_both_files(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The hub release of 2026-12-10: two migrations numbered 0106 (`0106_central_executor`, `0106_production_logs`)
    stopped the release with only `failed files`. The line names the rule and both files; nothing is applied."""
    directory = _copy_migrations(tmp_path / "m")
    (directory / _name(1, "production_logs")).write_text("SELECT 1;\n")
    (directory / _name(1, "central_executor")).write_text("SELECT 2;\n")
    line = f"failed files: duplicate: {_name(1, 'central_executor')} {_name(1, 'production_logs')}"
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (line, 1)
    assert run_plan(hub_db.migrate_env(), directory=directory) == ([line], 1)
    assert not _schema_exists(hub_db)


def test_an_undecodable_file_list_fails_step_files_without_names(
    hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory whose listing cannot be decoded names no file: the line stays `failed files`."""

    def undecodable(directory: object = None) -> list[Migration]:
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")

    monkeypatch.setattr(migrate, "load_migrations", undecodable)
    assert run_migrate(hub_db.migrate_env()) == ("failed files", 1)
    assert not _schema_exists(hub_db)


# --- IDs (ADR-504) ---------------------------------------------------------------------------------------------------


def test_an_id_migration_applies_after_the_numbers_on_a_fresh_database(hub_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_id_note.sql").write_text(
        f"-- {ID}_id_note: a column\n-- requires: 0001_hub\nALTER TABLE hub.principal ADD COLUMN id_note text NULL;\n"
    )
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)
    assert _versions(hub_db)[-1][:2] == (ID, "id_note")
    assert _version_type(hub_db) == "bigint"
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (f"unchanged {COUNT + 1}", 0)


def test_a_fresh_database_with_numbers_only_is_widened_too(hub_db: HubDatabase) -> None:
    assert run_migrate(hub_db.migrate_env()) == (f"applied {COUNT}", 0)
    assert _version_type(hub_db) == "bigint"


def test_an_integer_version_column_is_widened_on_an_unchanged_run(hub_db: HubDatabase, tmp_path: Path) -> None:
    # A hub of the release before ADR-504: only numbers applied, into an `integer` column.
    numbered = _copy_migrations(tmp_path / "m", numbered_only=True)
    assert run_migrate(hub_db.migrate_env(), directory=numbered) == (f"applied {NUMBERED}", 0)
    with hub_db.admin() as admin:
        admin.execute("ALTER TABLE hub.schema_version ALTER COLUMN version TYPE integer")
    assert _version_type(hub_db) == "integer"
    assert run_migrate(hub_db.migrate_env(), directory=numbered) == (f"unchanged {NUMBERED}", 0)
    assert _version_type(hub_db) == "bigint"
    with hub_db.admin() as admin:
        privilege = "SELECT has_table_privilege(%s, 'hub.schema_version', 'SELECT')"
        assert admin.execute(privilege, (hub_db.writer_role,)).fetchone() == (True,)


def test_an_integer_column_is_widened_before_the_first_id_migration(hub_db: HubDatabase, tmp_path: Path) -> None:
    # A hub of the release before ADR-504: numbers applied into an `integer` column, now the IDs are pending.
    numbered = _copy_migrations(tmp_path / "numbered", numbered_only=True)
    assert run_migrate(hub_db.migrate_env(), directory=numbered) == (f"applied {NUMBERED}", 0)
    with hub_db.admin() as admin:
        admin.execute("ALTER TABLE hub.schema_version ALTER COLUMN version TYPE integer")
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_first.sql").write_text("SELECT 1;\n")
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)
    assert _versions(hub_db)[-1][:2] == (ID, "first")
    assert _version_type(hub_db) == "bigint"


def test_a_hub_with_every_numbered_migration_applies_the_ids_once(hub_db: HubDatabase, tmp_path: Path) -> None:
    # A hub that migrated a develop head before the IDs (every numbered file, 0108_outside_claims included) takes the
    # package's IDs as pending and applies each once; a row for a version the files name differently is refused.
    numbered = _copy_migrations(tmp_path / "m", numbered_only=True)
    assert run_migrate(hub_db.migrate_env(), directory=numbered) == (f"applied {NUMBERED}", 0)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {COUNT}", 0)
    assert [row[0] for row in _versions(hub_db)] == [migration.version for migration in PACKAGE]
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {COUNT}", 0)
    with hub_db.admin() as admin:
        admin.execute("UPDATE hub.schema_version SET name = 'central_executor' WHERE version = 106")
    assert run_migrate(hub_db.migrate_env()) == ("failed checksum", 1)


def test_a_late_id_applies_after_a_newer_one(migrated_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID + 5}_newer.sql").write_text("SELECT 1;\n")
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)
    # Another branch merged an ID created earlier: existing databases apply it after the newer one.
    (directory / f"{ID}_older.sql").write_text("ALTER TABLE hub.principal ADD COLUMN late_note text NULL;\n")
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 2}", 0)
    assert [row[0] for row in _versions(migrated_db)][-2:] == [ID, ID + 5]


def test_an_unmet_requirement_fails_step_files(hub_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_needs.sql").write_text(f"-- requires: {ID + 1}_later\nSELECT 1;\n")
    (directory / f"{ID + 1}_later.sql").write_text("SELECT 1;\n")
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (f"failed files: requires: {ID}_needs.sql", 1)
    assert not _schema_exists(hub_db)


# --- migrations outside a transaction --------------------------------------------------------------------------------


def _outside(text: str) -> Migration:
    return Migration(ID, "outside", text, "a" * 64)


def test_only_the_header_line_marks_a_migration_outside_a_transaction() -> None:
    assert migrate.outside_transaction(
        _outside("-- x: y\n-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n")
    )
    assert not migrate.outside_transaction(_outside("-- x: y\n\nSELECT 1;\n-- transaction: none\n"))
    assert not migrate.outside_transaction(_outside(""))


def test_the_statements_of_a_migration_outside_a_transaction() -> None:
    text = (
        "-- head\n-- transaction: none\n\nDROP INDEX CONCURRENTLY IF EXISTS hub.x;\n"
        "CREATE INDEX CONCURRENTLY x\n  ON hub.audit (at) WHERE action = 'a.b';\n-- tail\n"
    )
    parts = migrate.statements(_outside(text))
    assert [part.text for part in parts] == [
        "DROP INDEX CONCURRENTLY IF EXISTS hub.x;",
        "CREATE INDEX CONCURRENTLY x\n  ON hub.audit (at) WHERE action = 'a.b';",
    ]
    assert {(part.version, part.name, part.checksum) for part in parts} == {(ID, "outside", "a" * 64)}


ACCEPTED = (
    "-- transaction: none\n"
    "DROP INDEX CONCURRENTLY IF EXISTS hub.principal_kind_split;\n"
    "-- a comment between statements\n\n"
    "create unique index\n  concurrently if not exists principal_kind_split ON hub.principal (id, lower(kind))\n"
    "  INCLUDE (created_at) WHERE kind IN ('user', 'agent') AND (length(kind) + 1) * 2 / 2 >= 1\n"
    "  AND kind::text != 'x' AND kind <> 'y-z_w v';\n"
    "DROP INDEX CONCURRENTLY hub.principal_kind_split;\n"
)


def test_every_piece_of_an_accepted_file_is_a_complete_statement(migrated_db: HubDatabase) -> None:
    """The property of the allow-list (`agent_hub.db.migration_files`): each piece `statements` cuts from an accepted
    file runs on PostgreSQL on its own, one at a time on an autocommit connection as `agent-hub migrate` sends them -
    a piece that was not a complete statement, or that held two, would fail (`CREATE INDEX CONCURRENTLY` cannot run in
    a statement of several). Files: this pull request's migration and one with the other accepted forms."""
    files = [next(item for item in PACKAGE if item.name == "routing_indexes"), _outside(ACCEPTED)]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for migration in files:
            for part in migrate.statements(migration):
                owner.execute(migrate.compose(part, migrated_db.name, migrated_db.writer_role))
    assert _index(migrated_db, "audit_session_action") is not None
    assert _index(migrated_db, "principal_kind_split") is None  # created, then dropped by the last piece


def test_compose_sends_each_piece_of_a_file_outside_a_transaction_as_written(hub_db: HubDatabase) -> None:
    """`compose` (develop's, which binds only `{database}` and `{writer}` and keeps every other brace) on the pieces of
    `statements`: the allow-list of a statement holds no brace, so no piece holds a placeholder, a doubled brace or a
    quantifier, and the text sent is the piece's text. A brace is taken only in a comment line, which no piece keeps."""
    commented = _outside("-- transaction: none\n-- {writer} {{x}} {0,15}\n" + ACCEPTED.split("\n", 1)[1])
    files = [next(item for item in PACKAGE if item.name == "routing_indexes"), _outside(ACCEPTED), commented]
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for migration in files:
            parts = migrate.statements(migration)
            assert parts
            for part in parts:
                assert "{" not in part.text
                assert "}" not in part.text
                assert migrate.compose(part, hub_db.name, hub_db.writer_role).as_string(owner) == part.text
    for brace in ("{writer}", "{{0}}", "'a{0,15}'", "{0,15}"):
        statement = f"CREATE INDEX CONCURRENTLY a ON hub.principal (id) WHERE kind = {brace};\n"
        with pytest.raises(ValueError, match="character"):
            migrate.statements(_outside(f"-- transaction: none\n{statement}"))


def test_a_file_outside_a_transaction_that_cannot_be_split_fails_step_files(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_block.sql").write_text("-- transaction: none\nDO $$ BEGIN PERFORM 1; END $$;\n")
    assert run_migrate(hub_db.migrate_env(), directory=directory) == (f"failed files: outside: {ID}_block.sql", 1)
    assert not _schema_exists(hub_db)


OUTSIDE_FILE = (
    "-- transaction: none\n"
    "DROP INDEX CONCURRENTLY IF EXISTS hub.principal_created_outside;\n"
    "CREATE INDEX CONCURRENTLY principal_created_outside ON hub.principal (created_at);\n"
)
BROKEN = "CREATE INDEX CONCURRENTLY broken_outside ON hub.no_such_table (x);\n"
"""A statement of the allow-list that fails when it runs."""


def _index(db: HubDatabase, name: str) -> tuple[Any, ...] | None:
    with db.admin() as admin:
        return admin.execute(
            "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relname = %s",
            (name,),
        ).fetchone()


def test_a_migration_outside_a_transaction_runs_after_the_others(migrated_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_outside.sql").write_text(OUTSIDE_FILE)
    (directory / f"{ID + 1}_inside.sql").write_text("ALTER TABLE hub.principal ADD COLUMN inside_note text NULL;\n")
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 2}", 0)
    # the later version first: its transaction committed before the file outside it ran
    with migrated_db.admin() as admin:
        order = admin.execute(
            "SELECT name FROM hub.schema_version WHERE version >= %s ORDER BY applied_at, version", (ID,)
        ).fetchall()
    assert order == [("inside",), ("outside",)]
    assert _index(migrated_db, "principal_created_outside") == (
        True,
        "CREATE INDEX principal_created_outside ON hub.principal USING btree (created_at)",
    )
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"unchanged {COUNT + 2}", 0)


def test_a_failed_statement_outside_a_transaction_leaves_its_migration_pending(
    migrated_db: HubDatabase, tmp_path: Path
) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_outside.sql").write_text(OUTSIDE_FILE + BROKEN)
    (directory / f"{ID + 1}_inside.sql").write_text("SELECT 1;\n")
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == ("failed migrate", 1)
    # the transaction of the others committed; the file outside it stays pending, its index as far as it got
    assert [row[1] for row in _versions(migrated_db)[-1:]] == ["inside"]
    assert _index(migrated_db, "principal_created_outside") is not None
    assert run_plan(migrated_db.migrate_env(), directory=directory, listing=True) == (
        [f"plan {COUNT + 1} 1", f"{ID} late"],
        0,
    )
    (directory / f"{ID}_outside.sql").write_text(OUTSIDE_FILE)
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 2}", 0)
    assert _index(migrated_db, "principal_created_outside") is not None
    assert [row[1] for row in _versions(migrated_db)[-2:]] == ["outside", "inside"]


def test_the_lock_of_the_migrations_outside_a_transaction(migrated_db: HubDatabase, tmp_path: Path) -> None:
    """OUTSIDE_LOCK is asked for again and again: held by another session for the whole lock timeout the run fails
    `lock` and leaves the file pending; released while the run asks, the run goes on."""
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_outside.sql").write_text(OUTSIDE_FILE)
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (migrate.OUTSIDE_LOCK,))
        assert run_migrate(migrated_db.migrate_env(), directory=directory, lock_timeout_ms=300) == ("failed lock", 1)
        assert _versions(migrated_db)[-1][1] != "outside"
        unlock = "SELECT pg_advisory_unlock(%s)"
        release = threading.Timer(0.5, lambda: holder.execute(unlock, (migrate.OUTSIDE_LOCK,)))
        release.start()
        assert run_migrate(migrated_db.migrate_env(), directory=directory, lock_timeout_ms=5000) == (
            f"applied {COUNT + 1}",
            0,
        )
        release.join()
    assert _index(migrated_db, "principal_created_outside") is not None


def test_a_run_waits_for_another_runs_outside_lock_before_its_transaction(
    migrated_db: HubDatabase, tmp_path: Path
) -> None:
    """Every run takes OUTSIDE_LOCK before its transaction, also with only files inside a transaction pending or
    nothing pending: while another session holds it, the run ends `failed lock` at its timeout and applies nothing, so
    it can never commit its transaction and then find a file outside a transaction that another run is building."""
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_inside.sql").write_text("ALTER TABLE hub.principal ADD COLUMN waiting_note text NULL;\n")
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (migrate.OUTSIDE_LOCK,))
        # a file inside a transaction pending
        assert run_migrate(migrated_db.migrate_env(), directory=directory, lock_timeout_ms=300) == ("failed lock", 1)
        assert ID not in [row[0] for row in _versions(migrated_db)]
        # nothing pending
        assert run_migrate(migrated_db.migrate_env(), lock_timeout_ms=300) == ("failed lock", 1)
        holder.execute("SELECT pg_advisory_unlock(%s)", (migrate.OUTSIDE_LOCK,))
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)


def test_a_run_that_waits_for_the_outside_lock_holds_no_snapshot(migrated_db: HubDatabase) -> None:
    """The waiting run asks with `pg_try_advisory_lock` on its autocommit connection: between two asks it is idle,
    outside a transaction and without a snapshot, so it holds back no index build of the run it waits for."""
    samples: list[tuple[str, object]] = []
    results: list[tuple[str, int]] = []
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (migrate.OUTSIDE_LOCK,))
        run = threading.Thread(
            target=lambda: results.append(run_migrate(migrated_db.migrate_env(), lock_timeout_ms=3000))
        )
        run.start()
        waiting = (
            "SELECT state, backend_xmin FROM pg_stat_activity"
            " WHERE query LIKE '%pg_try_advisory_lock%' AND pid <> pg_backend_pid()"
        )
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not any(state == "idle" for state, _xmin in samples):
            row = holder.execute(waiting).fetchone()
            if row is not None:
                samples.append((str(row[0]), row[1]))
            time.sleep(0.01)
        holder.execute("SELECT pg_advisory_unlock(%s)", (migrate.OUTSIDE_LOCK,))
        run.join()
    assert results == [(f"unchanged {COUNT}", 0)]
    assert {state for state, _xmin in samples} <= {"idle", "active"}  # never `idle in transaction`
    assert [xmin for state, xmin in samples if state == "idle"][:1] == [None]


def test_a_recorded_only_file_outside_a_transaction_is_recorded_without_running(
    migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`RECORDED_ONLY` holds in the phase outside a transaction as in the transaction: the file's row is written with
    its version, name and checksum, and none of its statements runs."""
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_outside.sql").write_text(OUTSIDE_FILE + BROKEN)
    outside = next(item for item in load_migrations(directory) if item.version == ID)
    monkeypatch.setattr(migrate, "RECORDED_ONLY", ((outside.stem, outside.checksum, "0001_hub"),))
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)
    assert _versions(migrated_db)[-1] == (ID, "outside", outside.checksum)
    assert _index(migrated_db, "principal_created_outside") is None  # its statements never ran (nor the broken one)


def _renumbered(db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Migration, str]:
    """A database that applied `<ID>_first`, and the files of today: the same text under ID + 5, and another migration
    that has the ID now."""
    directory = _copy_migrations(tmp_path / "m")
    old = directory / f"{ID}_first.sql"
    old.write_text("-- old\nCREATE TABLE hub.renumbered_first (id int);\n", encoding="utf-8")
    assert run_migrate(db.migrate_env(), directory=directory) == (f"applied {COUNT + 1}", 0)
    checksum = hashlib.sha256(old.read_bytes()).hexdigest()
    old.unlink()
    (directory / f"{ID + 5}_first.sql").write_text(
        "-- new\nCREATE TABLE hub.renumbered_first (id int);\n", encoding="utf-8"
    )
    (directory / f"{ID}_second.sql").write_text("CREATE TABLE hub.renumbered_second (id int);\n", encoding="utf-8")
    monkeypatch.setattr(migrate, "RENUMBERED", ((f"{ID}_first", checksum, f"{ID + 5}_first"),))
    today = next(item for item in load_migrations(directory) if item.version == ID + 5)
    return directory, today, checksum


def test_a_migration_that_got_another_id_keeps_its_row_and_does_not_run_again(
    migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory, today, _ = _renumbered(migrated_db, tmp_path, monkeypatch)
    env = migrated_db.migrate_env()
    before = _versions(migrated_db)
    assert run_plan(env, directory=directory, listing=True) == ([f"plan {COUNT + 1} 1", f"{ID} late"], 0)
    assert _versions(migrated_db) == before  # the plan writes nothing
    # the text of the first would fail a second time: its table exists
    assert run_migrate(env, directory=directory) == (f"applied {COUNT + 2}", 0)
    assert [row[:2] for row in _versions(migrated_db)[-2:]] == [(ID, "second"), (ID + 5, "first")]
    assert _versions(migrated_db)[-1][2] == today.checksum
    assert run_migrate(env, directory=directory) == (f"unchanged {COUNT + 2}", 0)
    assert run_plan(env, directory=directory) == ([f"plan {COUNT + 2} 0"], 0)


@pytest.mark.parametrize("other", ["bytes", "no file", "both applied"])
def test_only_the_named_row_gets_the_id_of_today(
    migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: str
) -> None:
    directory, today, checksum = _renumbered(migrated_db, tmp_path, monkeypatch)
    if other == "bytes":
        monkeypatch.setattr(migrate, "RENUMBERED", ((f"{ID}_first", "0" * 64, today.stem),))
    elif other == "no file":
        (directory / f"{today.stem}.sql").unlink()
    else:
        applied = [(ID, "first", checksum), (today.version, today.name, today.checksum)]
        assert migrate.renumbered(load_migrations(directory), applied) == {}
        return
    before = _versions(migrated_db)
    assert run_plan(migrated_db.migrate_env(), directory=directory) == (["failed checksum"], 1)
    assert run_migrate(migrated_db.migrate_env(), directory=directory) == ("failed checksum", 1)
    assert _versions(migrated_db) == before


def test_every_renumbered_migration_names_a_file_of_the_package() -> None:
    """The checksum is that of the file of today with its old stem in the first line: the text itself did not change."""
    stems = {migration.stem for migration in load_migrations()}
    files = Path(migrate.__file__).parent / "migrations"
    for old, checksum, today in migrate.RENUMBERED:
        assert today in stems
        assert old not in stems
        assert old.split("_", 1)[1] == today.split("_", 1)[1]
        head, rest = (files / f"{today}.sql").read_text(encoding="utf-8").split("\n", 1)
        applied = "\n".join((head.replace(today, old), rest))
        assert hashlib.sha256(applied.encode()).hexdigest() == checksum


def test_a_file_outside_a_transaction_another_run_applied_meanwhile_is_not_run_again(
    migrated_db: HubDatabase, tmp_path: Path
) -> None:
    """The run takes OUTSIDE_LOCK before it reads the pending files: another run that held it applied them, so this
    run finds nothing pending and changes nothing (`unchanged`)."""
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_outside.sql").write_text(OUTSIDE_FILE + BROKEN)
    outside = next(item for item in load_migrations(directory) if item.version == ID)
    results: list[tuple[str, int]] = []
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": migrated_db.name}, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (migrate.OUTSIDE_LOCK,))
        run = threading.Thread(
            target=lambda: results.append(run_migrate(migrated_db.migrate_env(), directory=directory))
        )
        run.start()
        # the run asks for the lock; meanwhile the holder applies the file (as another run would) and lets go
        asking = (
            "SELECT count(*) > 0 FROM pg_stat_activity"
            " WHERE query LIKE '%pg_try_advisory_lock%' AND pid <> pg_backend_pid()"
        )
        while holder.execute(asking).fetchone() != (True,):
            time.sleep(0.05)
        holder.execute(
            "INSERT INTO hub.schema_version (version, name, checksum, applied_at) VALUES (%s, %s, %s, now())",
            (outside.version, outside.name, outside.checksum),
        )
        holder.execute("SELECT pg_advisory_unlock(%s)", (migrate.OUTSIDE_LOCK,))
        run.join()
    # the failing statement of the file never ran: the run found nothing pending
    assert results == [(f"unchanged {COUNT + 1}", 0)]
    assert _index(migrated_db, "principal_created_outside") is None


# --- configuration and roles -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {OWNER_VARIABLE: None},
        {WRITER_VARIABLE: None},
        {OWNER_VARIABLE: ""},
        {OWNER_VARIABLE: "postgresql://owner@localhost/db"},
        {WRITER_VARIABLE: "host=localhost dbname=db"},
    ],
)
def test_missing_or_malformed_configuration_fails_step_config(
    hub_db: HubDatabase, change: dict[str, str | None]
) -> None:
    environ = {**hub_db.migrate_env(), **change}
    assert run_migrate({k: v for k, v in environ.items() if v is not None}) == ("failed config", 1)


def test_the_writer_role_as_owner_is_refused(hub_db: HubDatabase) -> None:
    same = {OWNER_VARIABLE: hub_db.writer_url, WRITER_VARIABLE: hub_db.writer_url}
    assert run_migrate(same) == ("failed config", 1)
    # The writer's credentials as owner with another role as writer: the writer does not own the database.
    swapped = {OWNER_VARIABLE: hub_db.writer_url, WRITER_VARIABLE: hub_db.owner_url}
    assert run_migrate(swapped) == ("failed owner", 1)
    assert not _schema_exists(hub_db)


def test_owner_and_writer_must_name_the_same_database(hub_db: HubDatabase) -> None:
    other = hub_db.url(hub_db.writer_role, hub_db.writer_password, database="other_db")
    assert run_migrate({OWNER_VARIABLE: hub_db.owner_url, WRITER_VARIABLE: other}) == ("failed config", 1)


def test_an_old_libpq_fails_step_config(hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migrate, "libpq_supported", lambda: False)
    assert run_migrate(hub_db.migrate_env()) == ("failed config", 1)


def test_a_superuser_owner_is_refused(hub_db: HubDatabase) -> None:
    with psycopg.connect(**hub_db.admin_params, autocommit=True) as admin:
        admin.execute(sql.SQL("ALTER ROLE {} SUPERUSER").format(sql.Identifier(hub_db.owner_role)))
    assert run_migrate(hub_db.migrate_env()) == ("failed owner", 1)
    assert not _schema_exists(hub_db)


def test_a_failed_connection_fails_step_owner(hub_db: HubDatabase) -> None:
    # The test server trusts loopback logins, so an unknown role is what makes the connection fail.
    wrong = hub_db.url("t_hub_nobody", "f" * 64)
    assert run_migrate({OWNER_VARIABLE: wrong, WRITER_VARIABLE: hub_db.writer_url}) == ("failed owner", 1)
    assert run_plan({OWNER_VARIABLE: wrong, WRITER_VARIABLE: hub_db.writer_url}) == (["failed owner"], 1)


def test_a_missing_writer_role_fails_step_migrate(hub_db: HubDatabase) -> None:
    with psycopg.connect(**hub_db.admin_params, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(hub_db.writer_role)))
    assert run_migrate(hub_db.migrate_env()) == ("failed migrate", 1)
    assert not _schema_exists(hub_db)


def test_role_and_search_path_settings_of_the_owner_are_ignored(hub_db: HubDatabase) -> None:
    with psycopg.connect(**hub_db.admin_params, autocommit=True) as admin:
        owner = sql.Identifier(hub_db.owner_role)
        writer = sql.Identifier(hub_db.writer_role)
        admin.execute(sql.SQL("GRANT {} TO {}").format(writer, owner))
        admin.execute(sql.SQL("ALTER ROLE {} SET role = {}").format(owner, sql.Literal(hub_db.writer_role)))
        admin.execute(sql.SQL("ALTER ROLE {} SET search_path = public").format(owner))
        admin.execute(
            sql.SQL("ALTER DATABASE {} SET default_transaction_isolation = 'serializable'").format(
                sql.Identifier(hub_db.name)
            )
        )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {COUNT}", 0)
    with hub_db.admin() as admin:
        schema_owner = admin.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'hub'")
        assert schema_owner.fetchone() == (hub_db.owner_role,)


# --- lock --------------------------------------------------------------------------------------------------------


def test_the_lock_timeout_fails_step_lock(hub_db: HubDatabase) -> None:
    with psycopg.connect(**{**hub_db.admin_params, "dbname": hub_db.name}, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (MIGRATE_LOCK,))
        assert run_migrate(hub_db.migrate_env(), lock_timeout_ms=200) == ("failed lock", 1)
    assert not _schema_exists(hub_db)
    assert run_migrate(hub_db.migrate_env(), lock_timeout_ms=200) == (f"applied {COUNT}", 0)


def test_the_plan_takes_no_lock_widens_nothing_and_reads_read_only(
    hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ADR-504 section 9: `--plan` answers while `migrate` holds its lock, leaves an `integer` version column as it is
    and reads the applied migrations in a read-only transaction."""
    env = hub_db.migrate_env()
    # a hub of the release before ADR-504: only numbers applied, so the column can still be an `integer`
    numbered = _copy_migrations(tmp_path / "m", numbered_only=True)
    assert run_migrate(env, directory=numbered) == (f"applied {NUMBERED}", 0)
    read_only: list[str] = []
    applied = migrate._applied

    def spy(connection: Any) -> Any:
        row = connection.execute("SHOW transaction_read_only").fetchone()
        read_only.append(row[0])
        return applied(connection)

    monkeypatch.setattr(migrate, "_applied", spy)
    with psycopg.connect(**{**hub_db.admin_params, "dbname": hub_db.name}, autocommit=True) as holder:
        holder.execute("ALTER TABLE hub.schema_version ALTER COLUMN version TYPE integer")
        holder.execute("SELECT pg_advisory_lock(%s)", (MIGRATE_LOCK,))
        assert run_plan(env, directory=numbered) == ([f"plan {NUMBERED} 0"], 0)
        column = holder.execute(
            "SELECT data_type FROM information_schema.columns"
            " WHERE table_schema = 'hub' AND table_name = 'schema_version' AND column_name = 'version'"
        ).fetchone()
    assert read_only == ["on"]
    assert column == ("integer",)


def test_the_default_lock_timeout_is_sixty_seconds() -> None:
    assert migrate.LOCK_TIMEOUT_MS == 60000
    assert MIGRATE_LOCK == 742180100
    assert migrate.OUTSIDE_LOCK == 742180105


def test_concurrent_runs_apply_once(hub_db: HubDatabase) -> None:
    results: list[tuple[str, int]] = []
    barrier = threading.Barrier(3)

    def run() -> None:
        barrier.wait()
        results.append(run_migrate(hub_db.migrate_env()))

    threads = [threading.Thread(target=run) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == [(f"applied {COUNT}", 0), (f"unchanged {COUNT}", 0), (f"unchanged {COUNT}", 0)]
    assert len(_versions(hub_db)) == COUNT


def test_output_never_contains_secrets(hub_db: HubDatabase, tmp_path: Path) -> None:
    directory = _copy_migrations(tmp_path / "m")
    (directory / f"{ID}_broken.sql").write_text(f"SELECT '{hub_db.owner_password}'::integer;\n")
    lines = [
        run_migrate(hub_db.migrate_env(), directory=directory)[0],
        run_migrate({**hub_db.migrate_env(), WRITER_VARIABLE: hub_db.owner_url})[0],
        run_migrate(hub_db.migrate_env())[0],
    ]
    assert lines == ["failed migrate", "failed config", f"applied {COUNT}"]
    planned = [
        *run_plan(hub_db.migrate_env(), directory=directory, listing=True)[0],
        *run_plan({**hub_db.migrate_env(), WRITER_VARIABLE: hub_db.owner_url})[0],
    ]
    assert planned == [f"plan {COUNT} 1", f"{ID}", "failed config"]  # the broken file is only named
    for line in [*lines, *planned]:
        for secret in hub_db.secret_values():
            assert secret not in line


def test_the_plan_names_applied_pending_and_late_migrations(hub_db: HubDatabase, tmp_path: Path) -> None:
    """ADR-504 section 9 (`agent-hub migrate --plan`): read-only; a pending ID below the newest applied one is late."""
    env = hub_db.migrate_env()
    directory = _copy_migrations(tmp_path / "m")
    assert run_plan(env, directory=directory) == ([f"plan 0 {COUNT}"], 0)
    (directory / f"{ID + 10}_later.sql").write_text("CREATE TABLE hub.plan_later (id int);\n", encoding="utf-8")
    assert run_migrate(env, directory=directory) == (f"applied {COUNT + 1}", 0)
    (directory / f"{ID}_earlier.sql").write_text("CREATE TABLE hub.plan_earlier (id int);\n", encoding="utf-8")
    (directory / f"{ID + 20}_newer.sql").write_text("CREATE TABLE hub.plan_newer (id int);\n", encoding="utf-8")
    before = _versions(hub_db)
    assert run_plan(env, directory=directory, listing=True) == (
        [f"plan {COUNT + 1} 2", f"{ID} late", f"{ID + 20}"],
        0,
    )
    assert _versions(hub_db) == before  # nothing applied
    # an applied migration the files do not have, a broken file, another role, no configuration
    (directory / f"{ID + 10}_later.sql").unlink()
    assert run_plan(env, directory=directory) == (["failed checksum"], 1)
    (directory / "bad.sql").write_text("x", encoding="utf-8")
    assert run_plan(env, directory=directory) == (["failed files: name: bad.sql"], 1)
    writer = {**env, OWNER_VARIABLE: env[WRITER_VARIABLE], WRITER_VARIABLE: env[OWNER_VARIABLE]}
    assert run_plan(writer) == (["failed owner"], 1)
    assert run_plan({}) == (["failed config"], 1)
