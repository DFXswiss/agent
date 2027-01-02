"""No large data in a database (KONZEPT E-111, ADR-5855): what every column that can hold large data declares.

The measure of the rule is the bytes a column holds in total: its largest value, times the rows that arise, times how
long they stay. A static check cannot measure; it reads two declarations and derives from them whether the total of a
column has a bound:

- the largest value of the column in bytes (`sizes`: `[column, bytes, reason]`). The reason starts with `check: ` when
  a CHECK of the schema enforces the bound, with `code: ` when the writing code does (it names the place), and with
  `none: ` when the number is `null`, which says that nothing this file names bounds a value;
- how the rows of its table arise and go (`growth`), in the four words of `agent_hub.storage.bounds.KINDS`:
  `latest` (one row per key, replaced), `entity` (one row per thing, as long as the thing exists), `retention` (one row
  per event, request or run, removed by a named rule) and `record` (one row per event, request or run, never removed).
  A table with a fixed number of rows says so with `rows` (`[number, reason]`).

`verdict` is the derivation. A column nobody examined yet stands under `unsized` and is judged as a value of one byte
until it is examined: endless in a `record` table without a fixed number of rows, bounded in a table of another kind
or of a growth nobody verified, and with a fixed number of rows bounded while that number is at most
`FIXED_TOTAL_BYTES`. The test fixes the number of such columns; which columns they are it does not fix, so a new one
exchanged for an examined one is for the review (ADR-5855 section 7). A table whose
columns all have a fixed width is not judged, also one of kind `record`.
A column whose total has no bound needs its place on the list of deviations
(`tests/platform/column_deviations.json`): by its own name when a value is content (`columns`), by its table's name
when only the rows never go (`tables`). An entry that matches nothing any more fails as well.

The hub's declarations are keys of its table files (`tests/platform/hub/schema/<table>.json`, its growth is the kind of
`agent_hub.storage.bounds.BOUNDS`); the runner's are files of their own, `tests/platform/runner/schema/<table>.json`.
One file per table: two pull requests that add columns to different tables change different files.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

LARGE_TYPES = frozenset({"bytea", "text", "jsonb", "json", "xml", "ARRAY", "character varying", "character"})
"""The types of `information_schema.columns.data_type` whose value has no fixed width."""
VALUE_BYTES = 8192
"""The largest value a row of a growing table may hold in one column: one page of PostgreSQL (ADR-5855 section 2)."""
FIXED_TOTAL_BYTES = 1024 * 1024
"""The most a column of a table with a fixed number of rows may hold in total."""
KINDS = ("retention", "latest", "entity", "record")
"""How the rows of a table arise and go, the words of `agent_hub.storage.bounds.KINDS`."""
SOURCES = ("check: ", "code: ")
"""How the reason of a bounded size starts: what enforces the bound."""
UNBOUNDED = "none: "
"""How the reason of a size without a number starts."""
BOUNDED, CONTENT, ENDLESS = "bounded", "content", "endless"
"""The verdicts: the total has a bound; a value is content; the values are small but the rows never go."""
DEVIATIONS = Path(__file__).resolve().parent / "column_deviations.json"
SCHEMA = "column-deviations/v1"
RUNNER_DIRECTORY = Path(__file__).resolve().parent / "runner" / "schema"
RUNNER_KEYS = frozenset({"columns", "sizes", "unsized", "rows", "growth"})
ADR = "docs/platform/adr/5855-no-large-data-in-a-database.md"


class FormError(ValueError):
    """A declaration that does not have the form of this module."""


@dataclass(frozen=True)
class Table:
    """What one table declares. `file` is where a person changes it."""

    name: str
    file: str
    columns: tuple[tuple[str, str], ...]
    sizes: tuple[tuple[str, int | None, str], ...] = ()
    unsized: tuple[str, ...] = ()
    growth: str | None = None
    """One of `KINDS`; None where nobody verified how the rows of the table arise and go."""
    rows: int | None = None
    """The fixed number of rows the table holds at most, where it has one."""


@dataclass(frozen=True)
class Deviations:
    """The list of deviations of one database: per column what makes it grow and what closes it, and the tables whose
    rows never go."""

    columns: Mapping[str, tuple[str, str]]
    tables: tuple[str, ...]


def sizes(value: Any, where: str) -> tuple[tuple[str, int | None, str], ...]:
    """The `sizes` of a file: `[column, bytes or null, reason]`, the reason starting as `SOURCES` or `UNBOUNDED` say."""
    form = f"{where}: a list of [column, bytes or null, reason]"
    if not isinstance(value, list) or not value:
        raise FormError(form)
    found: list[tuple[str, int | None, str]] = []
    for item in value:
        if not (isinstance(item, list) and len(item) == 3 and isinstance(item[0], str) and isinstance(item[2], str)):
            raise FormError(form)
        column, number, reason = item
        if number is None:
            if not reason.startswith(UNBOUNDED) or not reason[len(UNBOUNDED) :].strip():
                raise FormError(f"{where} {column}: a size of null has a reason that starts with {UNBOUNDED!r}")
        elif isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise FormError(f"{where} {column}: the largest value in bytes, a whole number from 1, or null")
        elif not any(reason.startswith(source) and reason[len(source) :].strip() for source in SOURCES):
            raise FormError(f"{where} {column}: the reason of a bound starts with one of {list(SOURCES)}")
        found.append((column, number, reason))
    return tuple(found)


def unsized(value: Any, where: str) -> tuple[str, ...]:
    """The `unsized` of a file: the names of the columns nobody examined yet."""
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise FormError(f"{where}: a list of column names")
    return tuple(value)


def rows(value: Any, where: str) -> int:
    """The `rows` of a file: `[number, reason]`, the fixed number of rows the table holds at most."""
    if not (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], int)
        and not isinstance(value[0], bool)
        and value[0] >= 1
        and isinstance(value[1], str)
        and value[1].strip()
    ):
        raise FormError(f"{where}: [the fixed number of rows, reason]")
    return int(value[0])


def growth(value: Any, where: str) -> str:
    """The `growth` of a runner file: `[kind, reason]` with a kind of `KINDS`."""
    if not (
        isinstance(value, list)
        and len(value) == 2
        and value[0] in KINDS
        and isinstance(value[1], str)
        and value[1].strip()
    ):
        raise FormError(f"{where}: [one of {list(KINDS)}, reason]")
    return str(value[0])


def verdict(number: int | None, kind: str | None, fixed_rows: int | None) -> str:
    """Whether the total of a column has a bound, from its largest value (`None`: no bound; an unsized column counts
    as small), the growth of its table and its fixed number of rows."""
    if number is None:
        return CONTENT
    if fixed_rows is not None:
        return BOUNDED if number * fixed_rows <= FIXED_TOTAL_BYTES else CONTENT
    if number > VALUE_BYTES:
        return CONTENT
    return ENDLESS if kind == "record" else BOUNDED


def large(table: Table) -> list[str]:
    """The columns of `table` that can hold large data, in its order."""
    return [column for column, kind in table.columns if kind in LARGE_TYPES]


def form_problems(table: Table) -> list[str]:
    """What the declarations of one table lack: a column that can hold large data and declares nothing, and a
    declaration that names no such column or names one twice."""
    can = large(table)
    declared = [*(column for column, _number, _reason in table.sizes), *table.unsized]
    problems = [
        f"{table.file}: {table.name}.{column} can hold large data and declares no size. Add"
        f' ["{column}", <largest value in bytes>, "check: <the CHECK that enforces it>"] (or "code: <where the writer'
        f' enforces it>") to "sizes" of that file. A value above {VALUE_BYTES} bytes, and content without a bound'
        " (a body, a log, a transcript, a file, a picture, an archive), belongs in the object store and leaves only"
        f" its reference, hash, size and state in the row ({ADR})."
        for column in can
        if column not in declared
    ]
    problems += [
        f'{table.file}: "sizes" or "unsized" names {column}, which is no column of {table.name} that can hold large'
        " data (remove the entry)"
        for column in sorted(set(declared) - set(can))
    ]
    problems += [
        f"{table.file}: {column} is declared twice" for column in sorted(set(declared)) if declared.count(column) > 1
    ]
    return problems


def verdicts(table: Table) -> dict[str, str]:
    """`table.column` -> verdict for every declared column of `table` that can hold large data."""
    can = set(large(table))
    found = {column: verdict(number, table.growth, table.rows) for column, number, _reason in table.sizes}
    found.update({column: verdict(1, table.growth, table.rows) for column in table.unsized})
    return {f"{table.name}.{column}": result for column, result in found.items() if column in can}


def deviation_problems(tables: Iterable[Table], deviations: Deviations) -> list[str]:
    """Where the tables and the list of deviations disagree, in both directions: a column or table whose total has no
    bound and that is not listed, and an entry that matches none any more."""
    found: dict[str, str] = {}
    files: dict[str, str] = {}
    for table in tables:
        found.update(verdicts(table))
        files[table.name] = table.file
    content = {name for name, result in found.items() if result == CONTENT}
    endless = {name.split(".", 1)[0] for name, result in found.items() if result == ENDLESS}
    problems = [
        f"{files[name.split('.', 1)[0]]}: the total of {name} has no bound (its largest value is above {VALUE_BYTES}"
        " bytes or has none, or its fixed rows hold too much). Content belongs in the object store, not in a column;"
        ' only a decision of the owner or a pull request that moves it puts a column under "columns" of'
        f" tests/platform/column_deviations.json ({ADR})."
        for name in sorted(content - set(deviations.columns))
    ]
    problems += [
        f"{files[name]}: the rows of {name} never go, so its columns that can hold large data grow without end. Give"
        ' the table a retention, or have the owner decide that it is kept and add it to "tables" of'
        f" tests/platform/column_deviations.json ({ADR})."
        for name in sorted(endless - set(deviations.tables))
    ]
    problems += [
        f"tests/platform/column_deviations.json: {name} is no column whose total lacks a bound any more (remove the"
        " entry)"
        for name in sorted(set(deviations.columns) - content)
    ]
    problems += [
        f"tests/platform/column_deviations.json: {name} is no table whose rows never go any more (remove the entry)"
        for name in sorted(set(deviations.tables) - endless)
    ]
    return problems


def store_problems(tables: Mapping[str, Table], store: Mapping[str, list[str]]) -> list[str]:
    """Where the table files of the runner store differ from the columns of the store (table -> its columns in order),
    each with the file and the line that closes it. A column of a fixed width needs its line as well."""
    kind = "<its data_type in information_schema.columns>"
    problems: list[str] = []
    for name, columns in sorted(store.items()):
        file = f"tests/platform/runner/schema/{name}.json"
        if name not in tables:
            lines = ", ".join(f'["{column}", "{kind}"]' for column in columns)
            problems.append(
                f'{file} is missing: the runner store has the table {name}. Add the file with "columns": [{lines}],'
                f' "growth": [<one of {", ".join(KINDS)}>, <reason>] and "sizes" for each column that can hold large'
                f" data ({ADR})."
            )
            continue
        named = [column for column, _type in tables[name].columns]
        for index, column in enumerate(columns):
            if column not in named:
                place = f'after "{columns[index - 1]}"' if index else "as the first"
                problems.append(
                    f'{file}: the column {name}.{column} is missing. Add the line ["{column}", "{kind}"] to "columns"'
                    f" {place}; a column of a fixed width needs it too."
                )
        problems += [
            f'{file}: {column} is no column of {name} in the store. Remove its line from "columns".'
            for column in named
            if column not in columns
        ]
        if sorted(named) == sorted(columns) and named != columns:
            problems.append(f'{file}: "columns" has another order than the store, which has {", ".join(columns)}.')
    problems += [
        f"{tables[name].file}: the runner store has no table {name}. Remove the file."
        for name in sorted(set(tables) - set(store))
    ]
    return problems


def counts(tables: Iterable[Table]) -> dict[str, int]:
    """How many columns that can hold large data stand where: bounded by a CHECK, by the writing code, without a
    bound, not examined, and how many tables have no verified growth."""
    found = dict.fromkeys(("check", "code", "none", "unsized", "growth unverified"), 0)
    for table in tables:
        can = set(large(table))
        for column, number, reason in table.sizes:
            if column in can:
                found["none" if number is None else reason.split(":", 1)[0]] += 1
        found["unsized"] += len(can & set(table.unsized))
        found["growth unverified"] += table.growth is None
    return found


def _strict(path: Path) -> dict[str, Any]:
    """The object of a JSON file; a key twice (two lists of a clean merge of two pull requests) is refused."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        for key, value in pairs:
            if key in found:
                raise FormError(f"{path.name}: key {key!r} twice")
            found[key] = value
        return found

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except json.JSONDecodeError as error:
        raise FormError(f"{path.name}: {error}") from None
    if not isinstance(data, dict):
        raise FormError(f"{path.name}: not an object")
    return data


def read_deviations(path: Path = DEVIATIONS) -> dict[str, Deviations]:
    """The lists of deviations by database (`hub`, `runner`): `columns` as `table.column -> [what makes it grow, what
    closes it]` and `tables` as sorted names."""
    data = _strict(path)
    if data.get("schema") != SCHEMA or set(data) != {"schema", "hub", "runner"}:
        raise FormError(f"{path.name}: the keys schema ({SCHEMA}), hub and runner")
    found: dict[str, Deviations] = {}
    for database in ("hub", "runner"):
        part = data[database]
        if not isinstance(part, dict) or set(part) != {"columns", "tables"} or not isinstance(part["columns"], dict):
            raise FormError(f"{path.name} {database}: the keys columns and tables")
        columns: dict[str, tuple[str, str]] = {}
        for name, entry in part["columns"].items():
            if not (
                name.count(".") == 1
                and isinstance(entry, list)
                and len(entry) == 2
                and all(isinstance(text, str) and text.strip() for text in entry)
            ):
                raise FormError(f"{path.name} {database} {name}: table.column -> [what makes it grow, what closes it]")
            columns[name] = (entry[0], entry[1])
        tables = part["tables"]
        if not isinstance(tables, list) or not all(isinstance(name, str) and name for name in tables):
            raise FormError(f"{path.name} {database} tables: a list of table names")
        if tables != sorted(set(tables)) or list(columns) != sorted(columns):
            raise FormError(f"{path.name} {database}: the entries are sorted and named once")
        found[database] = Deviations(columns, tuple(tables))
    return found


def read_runner_table(path: Path) -> Table:
    """The table of one file of the runner store: its columns with their types in order and what they declare."""
    data = _strict(path)
    name = path.name.removesuffix(".json")
    unknown = sorted(set(data) - RUNNER_KEYS)
    if unknown or "columns" not in data:
        raise FormError(f"{path.name}: the keys {sorted(RUNNER_KEYS)}, columns among them, not {unknown}")
    columns = data["columns"]
    if not (
        isinstance(columns, list)
        and columns
        and all(
            isinstance(item, list) and len(item) == 2 and all(isinstance(part, str) and part for part in item)
            for item in columns
        )
    ):
        raise FormError(f"{path.name} columns: a list of [name, type]")
    return Table(
        name,
        f"tests/platform/runner/schema/{path.name}",
        tuple((item[0], item[1]) for item in columns),
        sizes=sizes(data["sizes"], f"{path.name} sizes") if "sizes" in data else (),
        unsized=unsized(data["unsized"], f"{path.name} unsized") if "unsized" in data else (),
        growth=growth(data["growth"], f"{path.name} growth") if "growth" in data else None,
        rows=rows(data["rows"], f"{path.name} rows") if "rows" in data else None,
    )


def read_runner_tables(directory: Path = RUNNER_DIRECTORY) -> dict[str, Table]:
    """Every table file of the runner store by name."""
    stray = sorted(path.name for path in directory.iterdir() if path.suffix != ".json")
    if stray:
        raise FormError(f"{directory.name}: only <table>.json files, not {stray}")
    return {table.name: table for table in map(read_runner_table, sorted(directory.glob("*.json")))}
