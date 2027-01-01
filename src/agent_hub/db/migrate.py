"""Schema migrations of the hub and the command `agent-hub migrate` (02-data-model.md section 6).

Pattern of `agent_core.record.migrate`: only the owner role migrates; the run drops any role and search path a
setting gave at login, refuses a superuser, a role that does not own the database and the writer role, waits at most
LOCK_TIMEOUT_MS for the advisory lock MIGRATE_LOCK and applies every pending file of `migrations/` in one
transaction (except the files outside a transaction, below). It prints exactly one line - `applied <n>`,
`unchanged <n>` (`n` is the number of migration files) or `failed <step>` - and never a value of the configuration
or the text of a database error (the connection strings are secrets). A migration file that breaks a rule adds the
rule and every file that breaks it, for example
`failed files: duplicate: 0106_central_executor.sql 0106_production_logs.sql`: file names are no secret, and the
operator must see which files to fix. A migration that refuses the data it finds raises SQLSTATE `REFUSED` with a
message of its own that names only tables and counts, never a value of a row; the run adds that message
(`failed migrate: <message>`), so the operator sees what to settle before the migration can run. The files are
numbered `0001`... or carry an ID (ADR-504,
`agent_hub.db.migration_files`); the applied versions are a set, and `hub.schema_version.version` is widened to
`bigint` by the run itself. `agent-hub migrate --plan` (`run_plan`) only reads: the applied and the pending
migrations, late ones marked (ADR-504 section 9). A migration of `RECORDED_ONLY` is stored as applied without running
its text while the migration that undoes it is loaded too (ADR-111 addendum 2026-12-14). The row of a migration of
`RENUMBERED` gets the ID its file has today.

A migration whose header holds the line `-- transaction: none` (`outside_transaction`) cannot run in a transaction
block, for example `CREATE INDEX CONCURRENTLY`, which builds an index of a large table without blocking its writers.
Every run takes the advisory lock OUTSIDE_LOCK for the session before its transaction and holds it to its end; the
run applies such a file after the transaction of the other pending files has committed, statement by statement on the
autocommit connection (`statements`) with LOCK_TIMEOUT_MS as the lock timeout of every statement, and records its
version after its last statement. Such a build waits for every transaction of the database whose snapshot is older
than its own, also for a statement that waits for a lock; a second run that waited for MIGRATE_LOCK in a statement
while the first one builds would deadlock with it. So the build holds MIGRATE_LOCK not, and OUTSIDE_LOCK is taken by
asking again every POLL_SECONDS (`pg_try_advisory_lock`, which waits for nothing) until LOCK_TIMEOUT_MS has passed
(`failed lock`). Held for the whole run, it also keeps a second run from taking the files outside a transaction
between the first run's commit and its build: a run applies all it found pending, and a concurrent one finds nothing
(`unchanged`). Such a file must be safe to run again after an interruption (an index build that broke leaves an
invalid index behind: the file drops it first); until its version is recorded it stays pending, so the next run
applies it again.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import replace
from importlib import resources
from importlib.resources.abc import Traversable
from typing import Any, LiteralString, cast

import psycopg
from psycopg import sql

from agent_core.record.connection import (
    ConnectionString,
    ConnectionStringError,
    identifier,
    libpq_supported,
    read_connection_string,
)
from agent_hub.db import migration_files
from agent_hub.db.migration_files import MigrationFile, MigrationFileError, load, version_text

__all__ = [
    "RECORDED_ONLY",
    "REFUSED",
    "RENUMBERED",
    "Migration",
    "MigrationChecksumMismatch",
    "MigrationFileError",
    "load_migrations",
    "pending",
    "recorded_only",
    "run_migrate",
    "run_plan",
]

RECORDED_ONLY: tuple[tuple[str, str, str], ...] = (
    (
        "20261214104832_drop_unneeded_archives",
        "0a120e49f47b8dee70c9eb9215d3998fc353982e069ce2aa96eba8710dd4969e",
        "20261214151831_restore_archives",
    ),
)
"""Migrations that a run records in `hub.schema_version` without running their text: (stem, checksum, the migration
that undoes it). `20261214104832_drop_unneeded_archives` (#1133) drops the six archives of
`20261210092541_removed_archives` with all their rows, and `20261214151831_restore_archives` creates them again,
empty; in one run the drop would only lose the rows (ADR-111 addendum 2026-12-14, the owner's decision R2: production
never runs the full drop). So when both files are loaded and the drop is pending, the run stores its row with its
version, name and checksum like any applied migration and runs nothing of it; the restore then changes nothing where
the archives exist. DEV and STG ran the drop before this rule. A file of the drop with other bytes is not matched and
runs."""

RENUMBERED: tuple[tuple[str, str, str], ...] = (
    (
        "20261229023000_auto_merge_no_change_yet",
        "661993faf5b4ae6eec690b836ca5936c143ce9636dede434afd244fda852bbb3",
        "20261229034628_auto_merge_no_change_yet",
    ),
)
"""Migrations that got another ID after a database had applied them: (the stem and the checksum it was applied with, the
stem of the file today). Two pull requests had brought one ID; the file that got a new one (#4239) differs from the
applied one only in the ID its first line names. A run gives the row of `hub.schema_version` the version and the
checksum of today's file (`renumbered`), so the text never runs a second time and the ID is free for the other
migration. DEV applied this one between the two merges; STG and production never did, and a row with other bytes is not
matched."""

OWNER_VARIABLE = "AGENT_HUB_OWNER_DATABASE"
WRITER_VARIABLE = "AGENT_HUB_DATABASE"
MIGRATE_LOCK = 742180100
OUTSIDE_LOCK = 742180105
"""The advisory lock of the migrations that run outside a transaction (module docstring; next to the migration, audit,
platform-log, checkpoint and event-batch locks 742180100-742180104)."""
POLL_SECONDS = 0.1
LOCK_TIMEOUT_MS = 60000

STEP_CONFIG = "config"
"""The connection strings are missing or malformed, name the same role or different databases, or libpq < 16."""
STEP_FILES = "files"
"""A migration file breaks a rule of `agent_hub.db.migration_files` (name, encoding, duplicate, gap, requires,
outside)."""
STEP_OWNER = "owner"
"""The login role is a superuser, is not the role of the connection string or does not own the database."""
STEP_LOCK = "lock"
"""The advisory lock or a catalog lock was not granted within the lock timeout."""
STEP_CHECKSUM = "checksum"
"""`migration_checksum_mismatch`: an applied version is unknown to the code or its name or checksum differ."""
STEP_MIGRATE = "migrate"
"""A statement of a pending migration failed, the writer role is missing, or the connection broke."""

ERROR_CHECKSUM_MISMATCH = "migration_checksum_mismatch"

REFUSED = "HM001"
"""The SQLSTATE of a migration's own refusal (`RAISE EXCEPTION ... USING ERRCODE = 'HM001'`): its message names only
tables and counts, and the run prints it after `failed migrate: ` (at most `REFUSED_CHARS` characters, one line)."""
REFUSED_CHARS = 400

# The first statements of every run (see agent_core.record.migrate.SESSION_STATEMENTS): act as the login role
# and resolve names only in pg_catalog, with pg_temp last.
SESSION_STATEMENTS = (
    "SET ROLE NONE",
    "SET search_path = pg_catalog, pg_temp",
)

_OWNER_CHECK = """
SELECT session_user OPERATOR(pg_catalog.=) r.rolname, r.rolsuper, d.datdba OPERATOR(pg_catalog.=) r.oid
FROM pg_catalog.pg_roles r
JOIN pg_catalog.pg_database d ON d.datname OPERATOR(pg_catalog.=) pg_catalog.current_database()
WHERE r.rolname OPERATOR(pg_catalog.=) %s
"""

_WRITER_EXISTS = "SELECT pg_catalog.count(*) FROM pg_catalog.pg_roles WHERE rolname OPERATOR(pg_catalog.=) %s"

# The type of `hub.schema_version.version`; no row while the table does not exist.
_VERSION_TYPE = """
SELECT pg_catalog.format_type(a.atttypid, a.atttypmod)
FROM pg_catalog.pg_attribute a
WHERE a.attrelid OPERATOR(pg_catalog.=) pg_catalog.to_regclass('hub.schema_version')
  AND a.attname OPERATOR(pg_catalog.=) 'version' AND NOT a.attisdropped
"""


class MigrationChecksumMismatch(Exception):
    """`migration_checksum_mismatch`: the database holds a version whose file is missing or differs."""

    code = ERROR_CHECKSUM_MISMATCH


class _MissingWriter(Exception):
    """The writer role does not exist."""


Migration = MigrationFile
"""One migration file (`agent_hub.db.migration_files`): version, name, text, checksum and requirements."""


def default_directory() -> Traversable:
    """The `migrations` directory of this package."""
    return resources.files("agent_hub.db").joinpath("migrations")


def load_migrations(directory: Traversable | None = None) -> list[Migration]:
    """Every `*.sql` file of the directory in version order, after the rules of `agent_hub.db.migration_files`."""
    return load(default_directory() if directory is None else directory, outside=True)


_PLACEHOLDER = re.compile(r"\{\{|\}\}|\{(database|writer)\}")
"""What `compose` replaces in the text of a migration: `{{` and `}}` (one brace each) and the two placeholders."""


def compose(migration: Migration, database: str, writer: str) -> sql.Composed:
    """The text of a migration with `{database}` and `{writer}` bound as identifiers; `{{` and `}}` are one brace each,
    and every other brace stays as written, for example the quantifier of a regular expression (`{0,15}`).

    `sql.SQL(text).format(...)` read such a quantifier as a placeholder and failed before any statement ran (#1085,
    `20261214092727_device_vm_class`). For every migration it accepted this gives the same statement text; a field with
    a format spec or conversion (`{writer:}`, `{writer!r}`), which no migration uses, now stays as written.
    """
    values = {"database": identifier(database), "writer": identifier(writer)}
    text = migration.text
    parts: list[sql.Composable] = []
    start = 0
    for match in _PLACEHOLDER.finditer(text):
        parts.append(sql.SQL(text[start : match.start()]))
        token = match.group(0)
        if token == "{{":
            parts.append(sql.SQL("{"))
        elif token == "}}":
            parts.append(sql.SQL("}"))
        else:
            parts.append(values[match.group(1)])
        start = match.end()
    parts.append(sql.SQL(text[start:]))
    return sql.Composed(parts)


def outside_transaction(migration: Migration) -> bool:
    """The header of the migration holds `-- transaction: none` (`agent_hub.db.migration_files.outside_transaction`)."""
    return migration_files.outside_transaction(migration.text)


def statements(migration: Migration) -> list[Migration]:
    """The statements of a migration that runs outside a transaction, each as a migration of its own text
    (`agent_hub.db.migration_files.split_statements`; several statements sent at once would form one implicit
    transaction). `load` refused a file outside the allow-list of such files (rule `outside`)."""
    return [replace(migration, text=text) for text in migration_files.split_statements(migration.text)]


def pending(migrations: list[Migration], applied: Iterable[tuple[int, str, str]]) -> list[Migration]:
    """The migrations not yet applied, in version order; MigrationChecksumMismatch when the database disagrees.

    `applied` holds (version, name, checksum) rows of `hub.schema_version`. Every row must have a file with the same
    version, name and checksum (ADR-504 section 3: a set of applied versions instead of a prefix). A pending numbered
    migration must be newer than every applied version: the numbered series stays a prefix. A pending ID may be older
    than an applied one (a late migration); it is applied like any other.
    """
    known = {migration.version: migration for migration in migrations}
    done: set[int] = set()
    for version, name, checksum in applied:
        migration = known.get(version)
        if migration is None or (migration.name, migration.checksum) != (name, checksum):
            raise MigrationChecksumMismatch()
        done.add(version)
    todo = [migration for migration in migrations if migration.version not in done]
    newest = max(done, default=0)
    if any(not migration.is_id and migration.version < newest for migration in todo):
        raise MigrationChecksumMismatch()
    return todo


def renumbered(migrations: list[Migration], applied: Iterable[tuple[int, str, str]]) -> dict[int, Migration]:
    """The applied versions of `RENUMBERED`, each with the file of today; none whose file is not loaded or whose new
    version is applied as well."""
    rows = list(applied)
    versions = {version for version, _name, _checksum in rows}
    by_stem = {migration.stem: migration for migration in migrations}
    found: dict[int, Migration] = {}
    for stem, checksum, today in RENUMBERED:
        version, name = int(stem.split("_", 1)[0]), stem.split("_", 1)[1]
        migration = by_stem.get(today)
        if migration is not None and (version, name, checksum) in rows and migration.version not in versions:
            found[version] = migration
    return found


def _with_ids_of_today(
    applied: list[tuple[int, str, str]], moved: Mapping[int, Migration]
) -> list[tuple[int, str, str]]:
    return [
        row if (today := moved.get(row[0])) is None else (today.version, today.name, today.checksum) for row in applied
    ]


def recorded_only(migrations: list[Migration]) -> frozenset[int]:
    """The versions of `RECORDED_ONLY` that a run with these files records without running: the file has the stem and
    checksum named there, and the migration that undoes it is loaded as well."""
    stems = {migration.stem for migration in migrations}
    return frozenset(
        migration.version
        for migration in migrations
        for stem, checksum, undone_by in RECORDED_ONLY
        if (migration.stem, migration.checksum) == (stem, checksum) and undone_by in stems
    )


def _failed(step: str, detail: str = "") -> tuple[str, int]:
    return (f"failed {step}: {detail}" if detail else f"failed {step}"), 1


class _StepFailed(Exception):
    """A step of the run failed; its name is printed, and for the step `files` the rule and the files."""

    def __init__(self, step: str, detail: str = "") -> None:
        super().__init__(step)
        self.step = step
        self.detail = detail


def _config(environ: Mapping[str, str]) -> tuple[ConnectionString, ConnectionString]:
    """The owner's and the writer's connection strings: two roles of one database, and libpq 16 or later."""
    try:
        owner = read_connection_string(environ, OWNER_VARIABLE)
        writer = read_connection_string(environ, WRITER_VARIABLE)
    except ConnectionStringError:
        raise _StepFailed(STEP_CONFIG) from None
    same_database = (owner.host, owner.port, owner.database) == (writer.host, writer.port, writer.database)
    if owner.role == writer.role or not same_database or not libpq_supported():
        raise _StepFailed(STEP_CONFIG)
    return owner, writer


def _files(directory: Traversable | None) -> list[Migration]:
    try:
        return load_migrations(directory)
    except MigrationFileError as error:
        raise _StepFailed(STEP_FILES, f"{error.rule}: {' '.join(error.files)}") from None
    except UnicodeDecodeError:
        raise _StepFailed(STEP_FILES) from None


def run_migrate(
    environ: Mapping[str, str],
    *,
    directory: Traversable | None = None,
    lock_timeout_ms: int = LOCK_TIMEOUT_MS,
) -> tuple[str, int]:
    """Run the migration; the printed line and the exit code (0 or 1)."""
    try:
        owner, writer = _config(environ)
        migrations = _files(directory)
    except _StepFailed as failure:
        return _failed(failure.step, failure.detail)
    return _run(owner, writer.role, migrations, lock_timeout_ms)


def run_plan(
    environ: Mapping[str, str], *, directory: Traversable | None = None, listing: bool = False
) -> tuple[list[str], int]:
    """`agent-hub migrate --plan` (ADR-504 section 9): read-only, as the owner, the applied and the pending migrations,
    without applying one, so a release can compare sets instead of counts. The first line is `plan <applied>
    <pending>`; with `listing` each pending version follows on its own line as the file spells it, a late one (below
    the newest applied version) followed by ` late`. The steps and their refusals are those of `run_migrate` (`config`,
    `files`, `owner`, `checksum`: an applied version the files do not have, or one whose name or checksum differ); the
    run takes no lock and changes nothing, not even the type of `schema_version.version`."""
    try:
        owner, _writer = _config(environ)
        migrations = _files(directory)
    except _StepFailed as failure:
        return [_failed(failure.step, failure.detail)[0]], 1
    step = STEP_OWNER
    try:
        with owner.connect(autocommit=True) as connection:
            for statement in SESSION_STATEMENTS:
                connection.execute(statement)
            check = _one(connection, _OWNER_CHECK, (owner.role,))
            if not check[0] or check[1] or not check[2]:
                return [_failed(STEP_OWNER)[0]], 1
            step = STEP_CHECKSUM
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                applied = _applied(connection)
                applied = _with_ids_of_today(applied, renumbered(migrations, applied))
                todo = pending(migrations, applied)
    except Exception:
        # Never the exception itself: a database message can carry a value.
        return [_failed(step)[0]], 1
    newest = max((version for version, _name, _checksum in applied), default=0)
    lines = [f"plan {len(applied)} {len(todo)}"]
    if listing:
        lines.extend(f"{version_text(item.version)}{' late' if item.version < newest else ''}" for item in todo)
    return lines, 0


def _run(owner: ConnectionString, writer: str, migrations: list[Migration], lock_timeout_ms: int) -> tuple[str, int]:
    step = STEP_OWNER
    try:
        with owner.connect(autocommit=True) as connection:
            for statement in SESSION_STATEMENTS:
                connection.execute(statement)
            check = _one(connection, _OWNER_CHECK, (owner.role,))
            if not check[0] or check[1] or not check[2]:
                return _failed(STEP_OWNER)
            step = STEP_LOCK
            # held to the end of the run (module docstring): no other run takes the files outside a transaction
            # between this run's commit and its build
            _take_outside_lock(connection, lock_timeout_ms)
            with connection.transaction():
                # First statement of the transaction: a default isolation level of the role or database must not
                # hide a schema that a concurrent run committed while this run waited for the lock.
                connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, true)", (f"{lock_timeout_ms}ms",))
                connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (MIGRATE_LOCK,))
                step = STEP_CHECKSUM
                applied = _applied(connection)
                moved = renumbered(migrations, applied)
                todo = pending(migrations, _with_ids_of_today(applied, moved))
                step = STEP_MIGRATE
                # ADR-504 section 3: `version` holds IDs of 14 digits. An existing table is widened first, also when
                # nothing is pending; a fresh one (created by `0001_hub`) before the first ID migration or at the end.
                widen_version_column(connection)
                _renumber(connection, moved)
                if not todo:
                    return f"unchanged {len(migrations)}", 0
                _check_writer_exists(connection, writer)
                skipped = recorded_only(migrations)
                for migration in todo:
                    if outside_transaction(migration):
                        continue
                    if migration.is_id:
                        widen_version_column(connection)
                    if migration.version not in skipped:
                        connection.execute(compose(migration, owner.database, writer))
                    _record(connection, migration)
                widen_version_column(connection)
            outside = [migration for migration in todo if outside_transaction(migration)]
            if outside:
                # also bounds how long an index build waits for older transactions
                connection.execute("SELECT pg_catalog.set_config('lock_timeout', %s, false)", (f"{lock_timeout_ms}ms",))
                for migration in outside:
                    _apply_outside(connection, migration, skipped, owner.database, writer)
            return f"applied {len(migrations)}", 0
    except Exception as error:
        # Never the exception itself: a database message can carry a value.
        if isinstance(error, psycopg.errors.LockNotAvailable):
            return _failed(STEP_LOCK)
        if isinstance(error, psycopg.Error) and error.sqlstate == REFUSED:
            # the migration's own message (`REFUSED`), which it writes without a value of a row
            message = " ".join(str(error.diag.message_primary or "").split())
            return _failed(step, message[:REFUSED_CHARS])
        return _failed(step)


def _apply_outside(
    connection: psycopg.Connection[Any], migration: Migration, skipped: frozenset[int], database: str, writer: str
) -> None:
    """Run a migration outside a transaction statement by statement and record it; one of `RECORDED_ONLY`
    (`skipped`) is recorded without running, as inside the transaction."""
    if migration.version not in skipped:
        for part in statements(migration):
            connection.execute(compose(part, database, writer))
    _record(connection, migration)


def _take_outside_lock(connection: psycopg.Connection[Any], lock_timeout_ms: int) -> None:
    """Take OUTSIDE_LOCK for the session, asking again every POLL_SECONDS; TimeoutError after `lock_timeout_ms`. No
    statement waits for it, so no snapshot of this run holds back an index build of another one (module docstring)."""
    deadline = time.monotonic() + lock_timeout_ms / 1000
    while not _one(connection, "SELECT pg_catalog.pg_try_advisory_lock(%s)", (OUTSIDE_LOCK,))[0]:
        if time.monotonic() >= deadline:
            raise TimeoutError()
        time.sleep(POLL_SECONDS)


def _record(connection: psycopg.Connection[Any], migration: Migration) -> None:
    """The row of `hub.schema_version` that marks the migration applied."""
    connection.execute(
        "INSERT INTO hub.schema_version (version, name, checksum, applied_at) VALUES (%s, %s, %s, pg_catalog.now())",
        (migration.version, migration.name, migration.checksum),
    )


def _renumber(connection: psycopg.Connection[Any], moved: Mapping[int, Migration]) -> None:
    """Give the rows of `renumbered` the version and the checksum of the files of today."""
    for version, migration in moved.items():
        connection.execute(
            "UPDATE hub.schema_version SET version = %s, checksum = %s WHERE version = %s",
            (migration.version, migration.checksum, version),
        )


def _applied(connection: psycopg.Connection[Any]) -> list[tuple[int, str, str]]:
    if not _one(connection, "SELECT pg_catalog.to_regclass('hub.schema_version') IS NOT NULL")[0]:
        return []
    rows = connection.execute("SELECT version, name, checksum FROM hub.schema_version").fetchall()
    return [(int(row[0]), str(row[1]), str(row[2])) for row in rows]


def widen_version_column(connection: psycopg.Connection[Any]) -> bool:
    """Make `hub.schema_version.version` a `bigint` when it is still an `integer`; True when it changed it.

    A step of the loader, not a migration (ADR-504 section 3): an ID migration would sort after IDs created earlier,
    and a numbered one would make release A ship a migration. Nothing happens while the table does not exist.
    """
    row = connection.execute(_VERSION_TYPE).fetchone()
    if row is None or row[0] != "integer":
        return False
    connection.execute("ALTER TABLE hub.schema_version ALTER COLUMN version TYPE pg_catalog.int8")
    return True


def _check_writer_exists(connection: psycopg.Connection[Any], writer: str) -> None:
    if _one(connection, _WRITER_EXISTS, (writer,))[0] != 1:
        raise _MissingWriter()


def _one(connection: psycopg.Connection[Any], query: LiteralString, params: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    """The single row of a query that always returns exactly one row."""
    return cast(tuple[Any, ...], connection.execute(query, params).fetchone())
