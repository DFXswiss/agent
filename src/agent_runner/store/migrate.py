"""Forward-only migrations of the runner store (docs/platform/spec/02-data-model.md section 6).

Files `migrations/<version>_<name>.sql` follow `agent_runner.store.migration_files` (ADR-504): numbered `0001`...
without gaps, or an ID of 14 digits, with optional `-- requires:` headers; a file that breaks a rule is
`migration_invalid`.
`migrate` takes the session advisory lock 742180200, creates schema `runner` and
`runner.schema_version(version bigint PK, name, checksum text, applied_at)` (an `integer` column of an older store is
widened), checks the SHA-256 checksum of every applied file (`migration_checksum_mismatch`), refuses a database that
knows a version this code does not (`migration_unknown`) and applies each pending file in version order, each in its
own transaction. The result is one line: `applied <n>`, `unchanged <n>` or `failed <step>`; database error text is
never part of it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psycopg
from psycopg import sql

from agent_runner.errors import RunnerError
from agent_runner.store.migration_files import MigrationFileError, load, stem_of, version_text

ADVISORY_LOCK = 742180200
LOCK_TIMEOUT_MS = 60_000
MIGRATIONS_DIR = Path(__file__).with_name("migrations")

# The type of `runner.schema_version.version`; no row while the table does not exist.
_VERSION_TYPE = (
    "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a"
    " WHERE a.attrelid = to_regclass('runner.schema_version') AND a.attname = 'version' AND NOT a.attisdropped"
)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str
    checksum: str


@dataclass(frozen=True)
class MigrationResult:
    status: Literal["applied", "unchanged", "failed"]
    count: int = 0
    step: str | None = None

    @property
    def line(self) -> str:
        if self.status == "failed":
            return f"failed {self.step}"
        return f"{self.status} {self.count}"


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """The migration files in version order; a file that breaks a rule raises `migration_invalid` with its name."""
    try:
        files = load(directory)
    except MigrationFileError as error:
        raise RunnerError("migration_invalid", error.name) from None
    return [Migration(item.version, item.name, item.text, item.checksum) for item in files]


def _step(migration: Migration) -> str:
    return stem_of(migration.version, migration.name)


def migrate(dsn: str, directory: Path = MIGRATIONS_DIR, *, lock_timeout_ms: int = LOCK_TIMEOUT_MS) -> MigrationResult:
    """Bring schema `runner` of the database at `dsn` up to date.

    A checksum mismatch or an unknown applied version raises `RunnerError`, so does an unreachable store
    (`store_unavailable`) or a lock held longer than `lock_timeout_ms` (`migration_locked`). A failing migration
    returns `failed <step>` and leaves the earlier migrations applied (each runs in its own transaction).
    """
    migrations = load_migrations(directory)
    try:
        conn = psycopg.connect(dsn, autocommit=True)
    except psycopg.Error:
        raise RunnerError("store_unavailable") from None
    with conn:
        try:
            conn.execute(sql.SQL("SET lock_timeout = {}").format(sql.Literal(f"{int(lock_timeout_ms)}ms")))
            try:
                conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK,))
            except psycopg.errors.LockNotAvailable:
                raise RunnerError("migration_locked") from None
            try:
                return _migrate_locked(conn, migrations)
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK,))
        except psycopg.Error:
            # Never database error text (02-data-model.md section 6): only the code leaves this module.
            raise RunnerError("store_unavailable") from None


def _migrate_locked(conn: psycopg.Connection[tuple[object, ...]], migrations: list[Migration]) -> MigrationResult:
    with conn.transaction():
        conn.execute("CREATE SCHEMA IF NOT EXISTS runner")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS runner.schema_version ("
            " version bigint PRIMARY KEY,"
            " name text NOT NULL,"
            " checksum text NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        # ADR-504 section 3: a store created before held `integer` versions; IDs need 14 digits.
        row = conn.execute(_VERSION_TYPE).fetchone()
        if row is not None and row[0] == "integer":
            conn.execute("ALTER TABLE runner.schema_version ALTER COLUMN version TYPE bigint")
    applied = {
        int(str(row[0])): str(row[1])
        for row in conn.execute("SELECT version, checksum FROM runner.schema_version ORDER BY version")
    }
    known = {migration.version: migration for migration in migrations}
    for version, checksum in applied.items():
        migration = known.get(version)
        if migration is None:
            raise RunnerError("migration_unknown", version_text(version))
        if migration.checksum != checksum:
            raise RunnerError("migration_checksum_mismatch", _step(migration))
    pending = [migration for migration in migrations if migration.version not in applied]
    for migration in pending:
        try:
            with conn.transaction():
                conn.execute(migration.sql.encode("utf-8"))
                conn.execute(
                    "INSERT INTO runner.schema_version (version, name, checksum) VALUES (%s, %s, %s)",
                    (migration.version, migration.name, migration.checksum),
                )
        except psycopg.Error:
            return MigrationResult("failed", step=_step(migration))
    if pending:
        return MigrationResult("applied", count=len(pending))
    return MigrationResult("unchanged", count=len(applied))
