"""The histories of ADR-504 section 4 and the catalog snapshot that compares them (used by `test_order.py`).

A fresh database applies every migration of a series in ID order. A long-lived database applied them in batches - one
per release it migrated at - and a runner device that skipped releases applied several releases as one batch. Two
histories differ only where a pair of migrations is *inverted*: `late` has the smaller version but shipped in a later
release than `early` (unreleased counts as after every release). `histories` gives the histories the order test runs:

- (a) release after release, each batch the files of the releases up to it, then every file: every inverted pair runs
  in release order at once. Releases before the first released ID are one batch - before the switch (ADR-504 section 7)
  every database applied the numbers in their order, so those boundaries can invert nothing;
- (b) for every boundary `k` an inverted pair crosses: the releases up to `k`, then every file.

A history is a list of cumulative file sets; the loader of the series is run once per set on the same database
(`apply`), so each batch applies exactly what the database did not have yet, in version order, as in production.

`snapshot` reads a normalized catalog of a schema: the schema's owner and grants, default privileges, tables, views and
sequences (owner, row-security flags, grants, sequence settings), columns (name, type, default, nullability, identity -
not the position, which two late `ADD COLUMN` may swap), types and enum labels in their order, constraints, indexes,
functions, triggers (also whether they are enabled), policies, grants (the test roles of a database replaced by
placeholders) and the rows of every table but `schema_version` (as `jsonb`, by column name, not position), without the
columns of `RUN_TIME_COLUMNS` (values a migration wrote with the time it ran).
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from agent_runner.github.migration_numbers import Released
from agent_runner.store.migration_files import MigrationFile

UNRELEASED = 1 << 62
"""The release rank of a migration no release shipped: after every release."""

History = list[list[str]]
"""Cumulative sets of file names, one per run of the loader; the last one is every file."""


@dataclass(frozen=True)
class Pair:
    """An inverted pair: `late` has the smaller version, but shipped after `early`."""

    early: str
    late: str


def rank(item: MigrationFile, released: Released) -> int:
    """The release that shipped a migration, `UNRELEASED` when none did."""
    return released.stems.get(item.stem, UNRELEASED)


def inverted(files: Sequence[MigrationFile], released: Released) -> list[Pair]:
    """Every inverted pair of a series (module docstring)."""
    ordered = sorted(files, key=lambda item: item.version)
    return [
        Pair(f"{early.stem}.sql", f"{late.stem}.sql")
        for index, late in enumerate(ordered)
        for early in ordered[index + 1 :]
        if rank(late, released) > rank(early, released)
    ]


def _upto(files: Sequence[MigrationFile], released: Released, boundary: int) -> list[str]:
    return sorted(f"{item.stem}.sql" for item in files if rank(item, released) <= boundary)


def histories(files: Sequence[MigrationFile], released: Released) -> list[History]:
    """The histories (a) and (b) of the order test (module docstring)."""
    every = sorted(f"{item.stem}.sql" for item in files)
    releases = sorted({rank(item, released) for item in files} - {UNRELEASED})
    first_id = min((rank(item, released) for item in files if item.is_id), default=UNRELEASED)
    boundaries = [release for release in releases if release >= first_id]
    earlier = [release for release in releases if release < first_id]
    if earlier:
        boundaries.insert(0, earlier[-1])
    found: list[History] = [[*(_upto(files, released, release) for release in boundaries), every]]
    by_name = {f"{item.stem}.sql": item for item in files}
    crossed = sorted(
        {
            release
            for pair in inverted(files, released)
            for release in releases
            if rank(by_name[pair.early], released) <= release < rank(by_name[pair.late], released)
        }
    )
    found.extend([_upto(files, released, release), every] for release in crossed)
    return found


def apply(history: History, source: Path, scratch: Path, migrate: Callable[[Path], None]) -> None:
    """Run the loader (`migrate(directory)`) once per cumulative set of `history` on one database; each set is copied
    from `source` into its own directory below `scratch`."""
    for index, names in enumerate(history):
        batch = scratch / f"batch{index}"
        batch.mkdir(parents=True)
        for name in names:
            shutil.copy(source / name, batch / name)
        migrate(batch)


Snapshot = dict[str, list[tuple[Any, ...]]]

_QUERIES: dict[str, str] = {
    "schema": "SELECT n.nspname, pg_catalog.pg_get_userbyid(n.nspowner), n.nspacl::text[] FROM pg_namespace n"
    " WHERE n.nspname = %(schema)s",
    "default_privileges": "SELECT d.defaclrole::regrole::text, d.defaclobjtype, d.defaclacl::text[]"
    " FROM pg_default_acl d WHERE d.defaclnamespace = %(schema)s::regnamespace",
    "relations": "SELECT c.relname, c.relkind, pg_catalog.pg_get_userbyid(c.relowner), c.relrowsecurity,"
    " c.relforcerowsecurity, c.relacl::text[] FROM pg_class c WHERE c.relnamespace = %(schema)s::regnamespace"
    " AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')",
    "types": "SELECT t.typname, t.typtype, pg_catalog.pg_get_userbyid(t.typowner),"
    " pg_catalog.format_type(t.typbasetype, t.typtypmod), t.typnotnull, t.typdefault FROM pg_type t"
    " LEFT JOIN pg_class r ON r.oid = t.typrelid"
    " WHERE t.typnamespace = %(schema)s::regnamespace AND t.typtype IN ('e', 'd', 'r', 'm', 'c')"
    " AND (t.typtype <> 'c' OR r.relkind = 'c')",
    "enum_labels": "SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder)::text[] FROM pg_enum e"
    " JOIN pg_type t ON t.oid = e.enumtypid WHERE t.typnamespace = %(schema)s::regnamespace GROUP BY t.typname",
    "sequences": "SELECT sequencename, data_type::text, start_value, min_value, max_value, increment_by, cycle,"
    " cache_size FROM pg_sequences WHERE schemaname = %(schema)s",
    "columns": "SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), a.attnotnull,"
    " pg_catalog.pg_get_expr(d.adbin, d.adrelid), a.attidentity, a.attgenerated FROM pg_attribute a"
    " JOIN pg_class c ON c.oid = a.attrelid LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
    " WHERE c.relnamespace = %(schema)s::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND a.attnum > 0"
    " AND NOT a.attisdropped",
    "constraints": "SELECT conrelid::regclass::text, conname, pg_catalog.pg_get_constraintdef(oid) FROM pg_constraint"
    " WHERE connamespace = %(schema)s::regnamespace",
    "indexes": "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = %(schema)s",
    "functions": "SELECT p.proname, pg_catalog.pg_get_function_identity_arguments(p.oid),"
    " pg_catalog.pg_get_functiondef(p.oid) FROM pg_proc p WHERE p.pronamespace = %(schema)s::regnamespace"
    " AND p.prokind IN ('f', 'p')",
    "triggers": "SELECT t.tgrelid::regclass::text, t.tgname, pg_catalog.pg_get_triggerdef(t.oid), t.tgenabled"
    " FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid WHERE c.relnamespace = %(schema)s::regnamespace"
    " AND NOT t.tgisinternal",
    "views": "SELECT c.relname, pg_catalog.pg_get_viewdef(c.oid) FROM pg_class c"
    " WHERE c.relnamespace = %(schema)s::regnamespace AND c.relkind IN ('v', 'm')",
    "policies": "SELECT tablename, policyname, permissive, roles::text[], cmd, qual, with_check FROM pg_policies"
    " WHERE schemaname = %(schema)s",
    "grants": "SELECT table_name, grantee, privilege_type FROM information_schema.role_table_grants"
    " WHERE table_schema = %(schema)s",
    "column_grants": "SELECT table_name, column_name, grantee, privilege_type FROM information_schema.column_privileges"
    " WHERE table_schema = %(schema)s",
    "routine_grants": "SELECT routine_name, grantee, privilege_type FROM information_schema.role_routine_grants"
    " WHERE routine_schema = %(schema)s",
}


RUN_TIME_COLUMNS: dict[tuple[str, str], tuple[str, ...]] = {
    # `0083_prompt_steps_by_time` writes one row with `now()`: since when the time rule of prompt steps applies
    ("hub", "prompt_steps_by_time"): ("since",),
    # `20261219174512_automation_rules` writes the one row of the job's place in the audit chain with `now()`
    ("hub", "automation_cursor"): ("at",),
    # `20261230133000_hub_ci_controller` writes the one row of the CI controller, which begins with its `now()`
    ("hub", "ci_controller"): ("heard_at", "seen_at"),
}
"""Columns of migration-written rows that hold the time the migration ran, by `(schema, table)`; `snapshot` leaves
them out of the rows."""


def _normal(value: Any, roles: Mapping[str, str]) -> Any:
    if isinstance(value, str):
        for name, placeholder in roles.items():
            value = value.replace(name, placeholder)
        return value
    if isinstance(value, list):
        return tuple(_normal(item, roles) for item in value)
    return value


def snapshot(
    connection: psycopg.Connection[Any],
    schema: str,
    *,
    roles: Mapping[str, str] | None = None,
) -> Snapshot:
    """The normalized catalog of `schema` (module docstring); `roles` maps role names to placeholders. The rows of every
    table but `schema_version` (whose rows differ in time) are part of it, without the columns of `RUN_TIME_COLUMNS`
    (values a migration wrote with the time it ran): a database that only ran migrations holds no other rows than those
    the migrations wrote."""
    names = dict(roles or {})
    found: Snapshot = {}
    for key, query in _QUERIES.items():
        rows = connection.execute(query, {"schema": schema}).fetchall()
        found[key] = sorted((tuple(_normal(value, names) for value in row) for row in rows), key=repr)
    tables = connection.execute(
        "SELECT c.relname FROM pg_class c WHERE c.relnamespace = %(schema)s::regnamespace"
        " AND c.relkind IN ('r', 'p') AND c.relname <> 'schema_version'",
        {"schema": schema},
    ).fetchall()
    for table in sorted(str(row[0]) for row in tables):
        # by name (jsonb sorts its keys), not `t::text`, which lists the values in column order; without the columns a
        # migration fills with the time it ran (RUN_TIME_COLUMNS), which differ between any two databases
        select = sql.SQL("SELECT (to_jsonb(t) - %(skip)s::text[])::text FROM {}.{} t ORDER BY 1").format(
            sql.Identifier(schema), sql.Identifier(table)
        )
        skip = list(RUN_TIME_COLUMNS.get((schema, table), ()))
        found[f"rows:{table}"] = [tuple(row) for row in connection.execute(select, {"skip": skip}).fetchall()]
    return found


def differences(reference: Snapshot, other: Snapshot) -> list[str]:
    """What differs between two snapshots, one line per key and row (empty when they are equal)."""
    lines: list[str] = []
    for key in sorted(set(reference) | set(other)):
        left, right = set(reference.get(key, [])), set(other.get(key, []))
        lines.extend(f"{key}: only in the fresh database: {row!r}" for row in sorted(left - right, key=repr))
        lines.extend(f"{key}: only in the history: {row!r}" for row in sorted(right - left, key=repr))
    return lines
