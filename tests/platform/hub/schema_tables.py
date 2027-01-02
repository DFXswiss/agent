"""The expected hub schema, one file per table (U-HUB-schema, `tests/platform/hub/test_schema.py`).

Every table of 02-data-model.md section 2 has its own file `schema/<table>.json` beside this module: its columns with
their types in order, and every expectation keyed by the table - its composite primary key, unique constraints, named
indexes and checks, closed value lists, defaults, the columns whose names may look like plaintext, the foreign keys of
handed rows that never go with a device or session, the writer role's rights, and its flags (append-only, kept by its
triggers, written by the owner only, unlogged, archived on removal, archive not copied). An [AO] table also holds the
one valid row `tests/platform/hub/db/test_append_only.py` inserts and then fails to change (`append_only_sample`), and
a table with a trigger of its own the triggers `test_every_append_only_table_has_both_triggers_enabled_always` expects
beside those its flags and the row history derive (`triggers`). `notes` keeps, per aspect, the words that explained an
entry. A pull request that adds a table adds one file, and one that changes a table
changes that table's file, so two pull requests never write the same line unless they change the same table.

A table also declares what its columns that can hold large data hold (KONZEPT E-111, ADR-5855,
`tests/platform/column_sizes.py`): `sizes` names the largest value of a column in bytes with what enforces it,
`unsized` the columns nobody examined yet, and `rows` the fixed number of rows of a table that has one. An archive
`<table>_removed` holds the rows of its table, so it declares what its table declares.

The file name is the table's name, so no table can be listed twice. A file is read strictly (`read_table`): an unknown
key, a value of another form or a flag written as `false` fails at import, before any test runs. The archives
`<table>_removed` of the archived tables are derived, not listed: their columns are the order and time of removal and
the archived table's columns, and only their triggers write them. Whether the files name exactly the tables of the
migrated schema - no file for a table that does not exist, no table without a file - is
`test_tables_and_columns_equal_the_specification`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.platform import column_sizes

DIRECTORY = Path(__file__).resolve().parent / "schema"
NAME = re.compile(r"^[a-z][a-z0-9_]*$")
"""The form of a table's name, which is its file's name."""
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
"""The table privileges the writer role may hold, in the order `has_table_privilege` is asked."""
FLAGS = ("append_only", "keep", "owner_written", "unlogged", "archived", "not_copied")
"""The flags a table file may set (`true`; absent is false)."""
LISTS = ("primary_key", "unique", "indexes", "plaintext_allowed", "handed", "archive_indexes")
"""The keys holding a list of texts."""
PAIRS = ("checks", "defaults")
"""The keys holding a list of `[text, text]`."""
SIZES = ("sizes", "unsized", "rows")
"""The keys of what the columns that can hold large data declare (`tests/platform/column_sizes.py`)."""
KEYS = frozenset(
    {"columns", "writer", "closed", "notes", "append_only_sample", "triggers", *FLAGS, *LISTS, *PAIRS, *SIZES}
)
SAMPLE_FORMS = ("uuid", "time", "date", "bytes", "jsonb")
"""The values of `append_only_sample` JSON has no literal for, each an object of one key (`SampleForm`): `{"uuid":
"new"}` a fresh UUID, `{"time": "now"}` the test's fixed time, `{"date": "today"}` its day, `{"bytes": "<hex>"}` those
bytes, `{"jsonb": <value>}` the value as `jsonb`. Every other value is the JSON value itself."""
TRIGGER_ENABLED = ("O", "A", "R", "D")
"""`pg_trigger.tgenabled`: origin and local, always, replica only, disabled."""
TRIGGER_BITS = {"row": 1, "before": 2, "insert": 4, "delete": 8, "update": 16, "truncate": 32}
"""The words of a trigger's `tgtype`, in the order a file names them: per row (else per statement), before (else after),
and the events."""
TRIGGER_EVENTS = ("insert", "delete", "update", "truncate")
REMOVED_COLUMNS = [("removed_seq", "bigint"), ("removed_at", "timestamp with time zone")]
"""The first columns of an archive `<table>_removed` (rule E-66, migration 20261210092541_removed_archives)."""


class TableFileError(ValueError):
    """A table file that does not have the form of this module."""


@dataclass(frozen=True)
class Table:
    """The expectations of one table (module docstring)."""

    name: str
    columns: list[tuple[str, str]]
    writer: frozenset[str]
    primary_key: tuple[str, ...] = ()
    unique: tuple[str, ...] = ()
    indexes: tuple[str, ...] = ()
    checks: tuple[tuple[str, str], ...] = ()
    closed: tuple[tuple[str, tuple[str, ...]], ...] = ()
    defaults: tuple[tuple[str, str], ...] = ()
    plaintext_allowed: tuple[str, ...] = ()
    handed: tuple[str, ...] = ()
    archive_indexes: tuple[str, ...] = ()
    """The named indexes of its derived archive `<table>_removed` (an archived table only)."""
    flags: frozenset[str] = frozenset()
    notes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    sample: Mapping[str, Any] = field(default_factory=dict)
    """The [AO] table's one valid row, column by column in the order of the file, in the forms of `SAMPLE_FORMS`."""
    triggers: tuple[Trigger, ...] = ()
    """Its triggers beside those its flags and the row history derive."""
    sizes: tuple[tuple[str, int | None, str], ...] = ()
    """The largest value in bytes of its columns that can hold large data, each with what enforces it."""
    unsized: tuple[str, ...] = ()
    """Its columns that can hold large data and that nobody examined yet."""
    rows: int | None = None
    """The fixed number of rows it holds at most, where it has one."""


@dataclass(frozen=True)
class Trigger:
    """A trigger as `pg_trigger` and `pg_proc` name it: its name, `tgenabled`, the words of `tgtype`, its function."""

    name: str
    enabled: str
    kind: tuple[str, ...]
    function: str

    @property
    def tgtype(self) -> int:
        return sum(TRIGGER_BITS[word] for word in self.kind)


def _sample_form(item: dict[str, Any]) -> bool:
    """Whether an object of a sample row is one of `SAMPLE_FORMS` with its one allowed value form."""
    if len(item) != 1:
        return False
    form, value = next(iter(item.items()))
    if form == "bytes":
        return isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{2})*", value) is not None
    return form == "jsonb" or {"uuid": "new", "time": "now", "date": "today"}.get(form, object()) == value


def _sample(value: Any, where: str, columns: list[tuple[str, str]]) -> dict[str, Any]:
    """The sample row of a file: an object of the table's columns, each value JSON or one of `SAMPLE_FORMS`."""
    if not isinstance(value, dict) or not value:
        raise TableFileError(f"{where}: an object of the table's columns")
    unknown = sorted(set(value) - {name for name, _type in columns})
    if unknown:
        raise TableFileError(f"{where}: columns the table does not have {unknown}")
    for column, item in value.items():
        if isinstance(item, dict) and not _sample_form(item):
            raise TableFileError(
                f'{where} {column}: an object is one of {{"uuid": "new"}}, {{"time": "now"}}, {{"date": "today"}},'
                ' {"bytes": "<hex>"} or {"jsonb": <value>}'
            )
    return value


def _triggers(value: Any, where: str, table: str) -> tuple[Trigger, ...]:
    """The triggers of a file: `[name, enabled, [words of tgtype], function]`, the name starting with the table's."""
    form = f"{where}: a list of [<table>_<name>, one of {'/'.join(TRIGGER_ENABLED)}, [words of tgtype], function]"
    if not isinstance(value, list) or not value:
        raise TableFileError(form)
    found: list[Trigger] = []
    for item in value:
        if not (
            isinstance(item, list)
            and len(item) == 4
            and isinstance(item[0], str)
            and item[0].startswith(f"{table}_")
            and item[1] in TRIGGER_ENABLED
            and isinstance(item[2], list)
            and all(isinstance(word, str) for word in item[2])
            and isinstance(item[3], str)
            and item[3]
        ):
            raise TableFileError(form)
        words = item[2]
        if words != [word for word in TRIGGER_BITS if word in words] or not set(words) & set(TRIGGER_EVENTS):
            raise TableFileError(f"{where} {item[0]}: words of {list(TRIGGER_BITS)} in that order, an event among them")
        found.append(Trigger(item[0], item[1], tuple(words), item[3]))
    names = [trigger.name for trigger in found]
    if len(set(names)) != len(names):
        raise TableFileError(f"{where}: a trigger twice")
    return tuple(found)


def _texts(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise TableFileError(f"{where}: a list of texts")
    return tuple(value)


def _pairs(value: Any, where: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, list) and len(item) == 2 and all(isinstance(part, str) and part for part in item)
        for item in value
    ):
        raise TableFileError(f"{where}: a list of [text, text]")
    return tuple((item[0], item[1]) for item in value)


def _check_form(file: str, data: Mapping[str, Any]) -> None:
    """One form per fact: no empty list (a key is left out instead), a flag only as `true`, an archive's indexes only
    on an archived table, and the writer's rights the flags fix (section 1.4): a table kept by its triggers or written
    by the owner only is read by the writer and nothing else; an [AO] table the writer writes is read and appended to,
    nothing else."""
    empty = sorted(
        key
        for key in (*LISTS, *PAIRS, *SIZES, "closed", "notes", "append_only_sample", "triggers")
        if key in data and not data[key]
    )
    if empty:
        raise TableFileError(f"{file}: {empty} empty (leave such a key out)")
    for flag in FLAGS:
        if flag in data and data[flag] is not True:
            raise TableFileError(f"{file} {flag}: only true (absent is false)")
    if "archive_indexes" in data and "archived" not in data:
        raise TableFileError(f"{file} archive_indexes: only for an archived table")
    writer = set(data["writer"])
    if ("keep" in data or "owner_written" in data) and writer != {"SELECT"}:
        raise TableFileError(f'{file} writer: a kept or owner-written table is only read by the writer, ["SELECT"]')
    if "append_only" in data and "owner_written" not in data and writer != {"SELECT", "INSERT"}:
        raise TableFileError(f'{file} writer: the writer only reads and appends to an [AO] table, ["SELECT", "INSERT"]')
    if ("append_only" in data) != ("append_only_sample" in data):
        raise TableFileError(f"{file} append_only_sample: exactly an [AO] table holds one (its row the guard refuses)")


def read_table(path: Path) -> Table:
    """The table of one file; `TableFileError` naming the file and the key for anything out of form."""
    name = path.name.removesuffix(".json")
    if not path.name.endswith(".json") or NAME.fullmatch(name) is None:
        raise TableFileError(f"{path.name}: not <table>.json")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # a key twice - two lists of a clean merge of two pull requests - is refused, never one of them kept
        found: dict[str, Any] = {}
        for key, value in pairs:
            if key in found:
                raise TableFileError(f"{path.name}: key {key!r} twice")
            found[key] = value
        return found

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except json.JSONDecodeError as error:
        raise TableFileError(f"{path.name}: {error}") from None
    if not isinstance(data, dict):
        raise TableFileError(f"{path.name}: not an object")
    unknown = sorted(set(data) - KEYS)
    if unknown:
        raise TableFileError(f"{path.name}: unknown keys {unknown}")
    for required in ("columns", "writer"):
        if required not in data:
            raise TableFileError(f"{path.name}: no {required}")
    columns = list(_pairs(data["columns"], f"{path.name} columns"))
    if not columns:
        raise TableFileError(f"{path.name} columns: none")
    writer = _texts(data["writer"], f"{path.name} writer")
    if not set(writer) <= set(PRIVILEGES) or "SELECT" not in writer:
        raise TableFileError(f"{path.name} writer: privileges of {PRIVILEGES}, SELECT among them")
    closed = data.get("closed", [])
    if not isinstance(closed, list) or not all(
        isinstance(item, list)
        and len(item) == 2
        and isinstance(item[0], str)
        and item[0]
        and _texts(item[1], f"{path.name} closed {item[0]}")
        for item in closed
    ):
        raise TableFileError(f"{path.name} closed: a list of [column, [values]]")
    _check_form(path.name, data)
    notes = data.get("notes", {})
    if not isinstance(notes, dict) or not all(
        key in KEYS - {"notes"} and _texts(value, f"{path.name} notes {key}") for key, value in notes.items()
    ):
        raise TableFileError(f"{path.name} notes: per key of this file, a list of texts")
    lists = {key: _texts(data[key], f"{path.name} {key}") if key in data else () for key in LISTS}
    try:
        sizes = column_sizes.sizes(data["sizes"], f"{path.name} sizes") if "sizes" in data else ()
        unsized = column_sizes.unsized(data["unsized"], f"{path.name} unsized") if "unsized" in data else ()
        rows = column_sizes.rows(data["rows"], f"{path.name} rows") if "rows" in data else None
    except column_sizes.FormError as error:
        raise TableFileError(str(error)) from None
    pairs = {key: _pairs(data[key], f"{path.name} {key}") if key in data else () for key in PAIRS}
    return Table(
        name,
        columns,
        frozenset(writer),
        primary_key=lists["primary_key"],
        unique=lists["unique"],
        indexes=lists["indexes"],
        checks=pairs["checks"],
        closed=tuple((item[0], tuple(item[1])) for item in closed),
        defaults=pairs["defaults"],
        plaintext_allowed=lists["plaintext_allowed"],
        handed=lists["handed"],
        archive_indexes=lists["archive_indexes"],
        flags=frozenset(flag for flag in FLAGS if flag in data),
        notes={key: tuple(value) for key, value in notes.items()},
        sample=_sample(data["append_only_sample"], f"{path.name} append_only_sample", columns)
        if "append_only_sample" in data
        else {},
        triggers=_triggers(data["triggers"], f"{path.name} triggers", name) if "triggers" in data else (),
        sizes=sizes,
        unsized=unsized,
        rows=rows,
    )


def read_tables(directory: Path = DIRECTORY) -> dict[str, Table]:
    """Every table file of `directory` by name; an archive `<table>_removed` of an archived table has no file of its
    own (it is derived)."""
    found = {table.name: table for table in map(read_table, sorted(directory.glob("*.json")))}
    derived = sorted(f"{name}_removed" for name, table in found.items() if "archived" in table.flags)
    listed = sorted(set(derived) & set(found))
    if listed:
        raise TableFileError(f"derived archives have no file of their own: {listed}")
    stray = sorted(path.name for path in directory.iterdir() if path.suffix != ".json")
    if stray:
        raise TableFileError(f"{directory.name}: only <table>.json files, not {stray}")
    return found


TABLES = read_tables()
"""The table files, read once."""
ARCHIVED = tuple(sorted(name for name, table in TABLES.items() if "archived" in table.flags))
"""The bulk tables whose removed rows move to `<table>_removed` (rule E-66, migration 20261210092541_removed_archives):
the live columns with their names and types after the order of removal and its time."""
NOT_COPIED = tuple(sorted(name for name, table in TABLES.items() if "not_copied" in table.flags))
"""The tables of `ARCHIVED` whose copy trigger and function decision B dropped (migration
20261214164822_narrow_archives); their archives stay with the rows copied before."""
REMOVED = {f"{name}_removed": [*REMOVED_COLUMNS, *TABLES[name].columns] for name in ARCHIVED}
"""The derived archives with their columns."""
EXPECTED: dict[str, list[tuple[str, str]]] = {
    **{name: table.columns for name, table in TABLES.items()},
    **REMOVED,
}
"""Every table of schema `hub` with its columns and their types in order."""
KEEP_TABLES = tuple(sorted([*(name for name, table in TABLES.items() if "keep" in table.flags), *REMOVED]))
"""Append-only like the [AO] tables, but only their triggers write: the writer may read them, nothing else."""
OWNER_WRITTEN = tuple(sorted(name for name, table in TABLES.items() if "owner_written" in table.flags))
"""[AO] tables only the owner role writes: the writer may read them, nothing else."""
UNLOGGED = tuple(sorted(name for name, table in TABLES.items() if "unlogged" in table.flags))
"""Live state only, in no write-ahead log and no backup."""
APPEND_ONLY = tuple(sorted(name for name, table in TABLES.items() if "append_only" in table.flags))
"""The [AO] tables: a guard refuses every change of a row and every TRUNCATE."""
PRIMARY_KEYS = {name: table.primary_key for name, table in TABLES.items() if table.primary_key}
"""The composite primary keys; every other table has a single-column one."""
PLAINTEXT_ALLOWED = {(name, column) for name, table in TABLES.items() for column in table.plaintext_allowed}
"""The columns whose names look like confidential plaintext but hold none."""
UNIQUE = [(name, columns) for name, table in TABLES.items() for columns in table.unique]
INDEXES = [
    *((name, definition) for name, table in TABLES.items() for definition in table.indexes),
    *((f"{name}_removed", definition) for name, table in TABLES.items() for definition in table.archive_indexes),
]
CHECKS = [(name, check, definition) for name, table in TABLES.items() for check, definition in table.checks]
CLOSED = [(name, column, list(values)) for name, table in TABLES.items() for column, values in table.closed]
DEFAULTS = [(name, column, default) for name, table in TABLES.items() for column, default in table.defaults]
HANDED = [(name, column) for name, table in TABLES.items() for column in table.handed]
SAMPLES = {name: table.sample for name, table in TABLES.items() if table.sample}
"""The one valid row of every [AO] table (`APPEND_ONLY`), in the file's forms (`SAMPLE_FORMS`)."""
TRIGGERS = [(name, trigger) for name, table in TABLES.items() for trigger in table.triggers]
"""The triggers of the tables beside those their flags and the row history derive."""
WRITER: dict[str, frozenset[str]] = {
    **{name: table.writer for name, table in TABLES.items()},
    **{name: frozenset({"SELECT"}) for name in REMOVED},
}
"""The rights of the writer role per table (section 1.4); an archive is written by its trigger only."""
