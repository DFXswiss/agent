"""No large data in a database (KONZEPT E-111, ADR-5855): the static guard over the columns of the hub and the runner.

It reads files only, no database: the table files of the hub (`tests/platform/hub/schema/`), the kinds of
`agent_hub.storage.bounds.BOUNDS`, the table files of the runner store (`tests/platform/runner/schema/`) and the list
of deviations (`tests/platform/column_deviations.json`). `tests/platform/column_sizes.py` holds the derivation.

What a pull request does that adds a column of a type that can hold large data: it names the column's largest value
under `sizes` of the table's file, with the CHECK or the place in the writing code that enforces it. A value of at
most `VALUE_BYTES` in a table whose rows go or are one per thing passes. A column that declares nothing, and one
whose total has no bound and that is not on the list of deviations, fails here with what to do.

What the guard does not see is named in ADR-5855 section 7: it trusts a `code:` reason, it measures nothing, it fixes
only the number of the columns nobody examined, and the stores beside these two have no guard yet. That a `check:`
reason of the hub names a column with a CHECK is compared with the migrated schema in
`tests/platform/hub/test_schema.py`, and the types of the runner's files in `tests/platform/runner/test_store.py`.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub.storage import bounds
from tests.platform import column_sizes
from tests.platform.column_sizes import BOUNDED, CONTENT, ENDLESS, Deviations, FormError, Table
from tests.platform.hub import schema_tables

ROOT = Path(__file__).resolve().parents[2]
UNSIZED = {"hub": 446, "runner": 194}
"""The columns that can hold large data and that nobody examined yet, per database (the hub's without its derived
archives). The test fixes the number, so it cannot rise unnoticed: a pull request that examines a column moves it to
`sizes` and lowers the number by one. A new column belongs under `sizes`; that one stands under `unsized` in exchange
for an examined one is not seen here and is for the review."""
GROWTH_UNVERIFIED = {"runner": 119}
"""The tables of the runner store for which nobody verified how their rows arise and go (`growth`). The test fixes
the number; a new table declares its growth, and one exchanged for a verified one is for the review."""


def hub_tables() -> list[Table]:
    """Every table of the hub with what it declares; a derived archive declares what its table declares, and its
    growth is its own."""
    found: list[Table] = []
    for name, table in schema_tables.TABLES.items():
        file = f"tests/platform/hub/schema/{name}.json"
        columns = tuple(table.columns)
        found.append(Table(name, file, columns, table.sizes, table.unsized, bounds.BOUNDS[name][0], table.rows))
        if "archived" in table.flags:
            archive = f"{name}_removed"
            kept = (*schema_tables.REMOVED_COLUMNS, *columns)
            found.append(Table(archive, file, kept, table.sizes, table.unsized, bounds.BOUNDS[archive][0], None))
    return found


def runner_names() -> dict[str, list[str]]:
    """`TABLES` of `tests/platform/runner/test_store.py`, read from its text: the columns of every table of the runner
    store by name, which that file compares with the migrated schema."""
    tree = ast.parse((ROOT / "tests/platform/runner/test_store.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "TABLES":
            assert isinstance(node.value, ast.Dict)
            return {
                ast.literal_eval(key): _names(value)
                for key, value in zip(node.value.keys, node.value.values, strict=True)
                if key is not None
            }
    raise AssertionError("tests/platform/runner/test_store.py has no TABLES")


def _names(node: ast.expr) -> list[str]:
    """The texts of a list of `TABLES`; a starred tuple inside it adds its own."""
    assert isinstance(node, ast.List | ast.Tuple)
    found: list[str] = []
    for item in node.elts:
        found += _names(item.value) if isinstance(item, ast.Starred) else [str(ast.literal_eval(item))]
    return found


def test_every_hub_column_that_can_hold_large_data_declares_its_size() -> None:
    problems = [
        problem
        for table in hub_tables()
        if table.name in schema_tables.TABLES
        for problem in column_sizes.form_problems(table)
    ]
    assert problems == [], "\n".join(problems)


def test_the_hub_columns_without_a_bound_are_exactly_the_listed_deviations() -> None:
    problems = column_sizes.deviation_problems(hub_tables(), column_sizes.read_deviations()["hub"])
    assert problems == [], "\n".join(problems)


def test_the_runner_files_name_every_table_and_column_of_the_store() -> None:
    """A new column of the runner store, also one of a fixed width, is added to `TABLES` of its store test; it fails
    here until the table's file names it. That the named type is the column's is compared in the store test."""
    tables, store = column_sizes.read_runner_tables(), runner_names()
    problems = column_sizes.store_problems(tables, store)
    assert problems == [], "\n".join(problems)
    assert {name: [column for column, _type in table.columns] for name, table in tables.items()} == store


def test_every_runner_column_that_can_hold_large_data_declares_its_size() -> None:
    tables = column_sizes.read_runner_tables().values()
    problems = [problem for table in tables for problem in column_sizes.form_problems(table)]
    assert problems == [], "\n".join(problems)


def test_the_runner_columns_without_a_bound_are_exactly_the_listed_deviations() -> None:
    tables = column_sizes.read_runner_tables().values()
    problems = column_sizes.deviation_problems(tables, column_sizes.read_deviations()["runner"])
    assert problems == [], "\n".join(problems)


def test_the_number_of_what_nobody_examined_is_fixed() -> None:
    hub = column_sizes.counts(table for table in hub_tables() if table.name in schema_tables.TABLES)
    runner = column_sizes.counts(column_sizes.read_runner_tables().values())
    hint = (
        "the number of columns under `unsized` changed. If it rose, declare the size of the new column under `sizes`"
        " of its table's file (tests/platform/hub/schema/<table>.json or tests/platform/runner/schema/<table>.json);"
        " if it fell, lower UNSIZED in tests/platform/test_column_sizes.py"
    )
    assert {"hub": hub["unsized"], "runner": runner["unsized"]} == UNSIZED, hint
    assert {"runner": runner["growth unverified"]} == GROWTH_UNVERIFIED, (
        "the number of runner tables without `growth` changed. If it rose, declare `growth` of the new table in"
        " tests/platform/runner/schema/<table>.json; if it fell, lower GROWTH_UNVERIFIED in"
        " tests/platform/test_column_sizes.py"
    )
    assert hub["growth unverified"] == 0


def test_the_growth_words_are_those_of_the_hub_bounds() -> None:
    assert column_sizes.KINDS == bounds.KINDS


# --- the guard itself ---------------------------------------------------------------------------------------------


def note(**given: Any) -> Table:
    """A fixture table `note` with a key, a state and a body."""
    columns = (("id", "uuid"), ("state", "text"), ("body", "bytea"), ("tags", "ARRAY"))
    values: dict[str, Any] = {"name": "note", "file": "schema/note.json", "columns": columns, "growth": "entity"}
    return Table(**{**values, **given})


DECLARED = (("state", 8, "check: one of 3 values"), ("body", 4096, "code: notes.store caps a body"))
NONE = Deviations({}, ())


def test_a_runner_file_that_differs_from_the_store_fails_with_the_line_to_change() -> None:
    tables = {"note": note(columns=(("id", "uuid"), ("state", "text")), file="schema/note.json")}
    assert column_sizes.store_problems(tables, {"note": ["id", "state"]}) == []
    kind = "<its data_type in information_schema.columns>"
    file = "tests/platform/runner/schema/note.json"
    assert column_sizes.store_problems(tables, {"note": ["seq", "id", "state", "at"]}) == [
        f'{file}: the column note.seq is missing. Add the line ["seq", "{kind}"] to "columns" as the first; a column'
        " of a fixed width needs it too.",
        f'{file}: the column note.at is missing. Add the line ["at", "{kind}"] to "columns" after "state"; a column'
        " of a fixed width needs it too.",
    ]
    assert column_sizes.store_problems(tables, {"note": ["id"]}) == [
        f'{file}: state is no column of note in the store. Remove its line from "columns".'
    ]
    assert column_sizes.store_problems(tables, {"note": ["state", "id"]}) == [
        f'{file}: "columns" has another order than the store, which has state, id.'
    ]
    missing, gone = column_sizes.store_problems(tables, {"log": ["id"]})
    assert missing.startswith("tests/platform/runner/schema/log.json is missing: the runner store has the table log.")
    assert f'"columns": [["id", "{kind}"]]' in missing
    assert gone == "schema/note.json: the runner store has no table note. Remove the file."


def test_a_column_that_declares_nothing_fails_with_what_to_do() -> None:
    problems = column_sizes.form_problems(note(sizes=DECLARED))
    assert len(problems) == 1
    assert problems[0].startswith("schema/note.json: note.tags can hold large data and declares no size. Add")
    assert '["tags", <largest value in bytes>, "check: <the CHECK that enforces it>"]' in problems[0]
    assert "belongs in the object store" in problems[0]
    assert column_sizes.ADR in problems[0]
    assert (ROOT / column_sizes.ADR).is_file()
    assert column_sizes.form_problems(note(sizes=DECLARED, unsized=("tags",))) == []
    # a column of a fixed width declares nothing
    assert column_sizes.form_problems(note(columns=(("id", "uuid"), ("n", "bigint")))) == []


def test_a_declaration_without_its_column_fails() -> None:
    gone = column_sizes.form_problems(note(sizes=(*DECLARED, ("text", 10, "check: x")), unsized=("tags",)))
    assert gone == [
        'schema/note.json: "sizes" or "unsized" names text, which is no column of note that can hold large'
        " data (remove the entry)"
    ]
    fixed = column_sizes.form_problems(note(sizes=DECLARED, unsized=("tags", "id")))
    assert len(fixed) == 1
    assert "names id, which is no column" in fixed[0]
    twice = column_sizes.form_problems(note(sizes=DECLARED, unsized=("tags", "state")))
    assert twice == ["schema/note.json: state is declared twice"]


@pytest.mark.parametrize(
    ("number", "kind", "rows", "expected"),
    [
        (column_sizes.VALUE_BYTES, "entity", None, BOUNDED),
        (column_sizes.VALUE_BYTES + 1, "entity", None, CONTENT),
        (column_sizes.VALUE_BYTES, "latest", None, BOUNDED),
        (column_sizes.VALUE_BYTES, "retention", None, BOUNDED),
        (column_sizes.VALUE_BYTES + 1, "retention", None, CONTENT),
        # rows that never go: small values grow without end, a large one is content first
        (1, "record", None, ENDLESS),
        (column_sizes.VALUE_BYTES + 1, "record", None, CONTENT),
        # no bound on a value is content whatever the rows do
        (None, "latest", None, CONTENT),
        (None, "record", 1, CONTENT),
        # a fixed number of rows: the product counts, so one large value in one row passes
        (column_sizes.FIXED_TOTAL_BYTES, "latest", 1, BOUNDED),
        (column_sizes.FIXED_TOTAL_BYTES + 1, "latest", 1, CONTENT),
        (column_sizes.VALUE_BYTES, "record", 128, BOUNDED),
        (column_sizes.VALUE_BYTES, "record", 129, CONTENT),
        # nobody verified the growth: only the value is judged
        (column_sizes.VALUE_BYTES, None, None, BOUNDED),
        (column_sizes.VALUE_BYTES + 1, None, None, CONTENT),
    ],
)
def test_the_verdict_at_its_edges(number: int | None, kind: str | None, rows: int | None, expected: str) -> None:
    assert column_sizes.verdict(number, kind, rows) == expected


def test_a_column_without_a_bound_needs_its_place_on_the_list() -> None:
    large = note(sizes=(("state", 8, "check: x"), ("body", None, "none: a whole body")), unsized=("tags",))
    problems = column_sizes.deviation_problems([large], NONE)
    assert len(problems) == 1
    assert problems[0].startswith("schema/note.json: the total of note.body has no bound")
    assert "tests/platform/column_deviations.json" in problems[0]
    listed = Deviations({"note.body": ("one row per note", "not yet ordered")}, ())
    assert column_sizes.deviation_problems([large], listed) == []
    above = note(sizes=(("state", 8, "check: x"), ("body", 8193, "check: octet_length <= 8193")), unsized=("tags",))
    assert column_sizes.verdicts(above) == {"note.state": BOUNDED, "note.body": CONTENT, "note.tags": BOUNDED}
    assert column_sizes.deviation_problems([above], listed) == []


def test_an_entry_of_the_list_without_its_column_fails() -> None:
    """Once the column is gone, bounded or moved out, its entry fails until it is removed."""
    small = note(sizes=DECLARED, unsized=("tags",))
    listed = Deviations({"note.body": ("one row per note", "not yet ordered"), "gone.ct": ("x", "y")}, ("note",))
    assert column_sizes.deviation_problems([small], listed) == [
        "tests/platform/column_deviations.json: gone.ct is no column whose total lacks a bound any more (remove the"
        " entry)",
        "tests/platform/column_deviations.json: note.body is no column whose total lacks a bound any more (remove the"
        " entry)",
        "tests/platform/column_deviations.json: note is no table whose rows never go any more (remove the entry)",
    ]
    # a declaration of a column that is no column any more judges nothing
    assert column_sizes.verdicts(note(columns=(("id", "uuid"),), sizes=DECLARED)) == {}


def test_a_table_whose_rows_never_go_needs_its_place_on_the_list() -> None:
    kept = note(sizes=DECLARED, unsized=("tags",), growth="record")
    problems = column_sizes.deviation_problems([kept], NONE)
    assert len(problems) == 1
    assert problems[0].startswith("schema/note.json: the rows of note never go")
    assert column_sizes.deviation_problems([kept], Deviations({}, ("note",))) == []
    # with a fixed number of rows it holds a bounded total
    fixed = note(sizes=DECLARED, unsized=("tags",), growth="record", rows=2)
    assert column_sizes.deviation_problems([fixed], NONE) == []
    # a table without a column that can hold large data is not judged
    assert column_sizes.deviation_problems([note(columns=(("id", "uuid"),), growth="record")], NONE) == []


def test_the_counts() -> None:
    sized = note(sizes=(*DECLARED, ("tags", None, "none: any number of tags")))
    assert column_sizes.counts([sized, note(sizes=DECLARED, unsized=("tags",), growth=None)]) == {
        "check": 2,
        "code": 2,
        "none": 1,
        "unsized": 1,
        "growth unverified": 1,
    }


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ([], "a list of [column, bytes or null, reason]"),
        ("state", "a list of [column, bytes or null, reason]"),
        ([["state", 8]], "a list of [column, bytes or null, reason]"),
        ([[8, 8, "check: x"]], "a list of [column, bytes or null, reason]"),
        ([["state", 8, 8]], "a list of [column, bytes or null, reason]"),
        ([["state", 0, "check: x"]], "state: the largest value in bytes"),
        ([["state", True, "check: x"]], "state: the largest value in bytes"),
        ([["state", "8", "check: x"]], "state: the largest value in bytes"),
        ([["state", 8, "small"]], "state: the reason of a bound starts with one of"),
        ([["state", 8, "check: "]], "state: the reason of a bound starts with one of"),
        ([["state", 8, "none: no bound"]], "state: the reason of a bound starts with one of"),
        ([["state", None, "check: x"]], "state: a size of null has a reason that starts with 'none: '"),
        ([["state", None, "none: "]], "state: a size of null has a reason that starts with 'none: '"),
    ],
)
def test_sizes_out_of_form_are_refused(value: object, message: str) -> None:
    with pytest.raises(FormError) as refused:
        column_sizes.sizes(value, "note.json sizes")
    assert str(refused.value).startswith("note.json sizes"), refused.value
    assert message in str(refused.value), refused.value


def test_the_other_keys_out_of_form_are_refused() -> None:
    assert column_sizes.sizes([["a", 1, "code: x"], ["b", None, "none: y"]], "f") == (
        ("a", 1, "code: x"),
        ("b", None, "none: y"),
    )
    assert column_sizes.unsized(["a"], "f") == ("a",)
    assert column_sizes.rows([3, "one per step length"], "f") == 3
    assert column_sizes.growth(["record", "kept"], "f") == "record"
    value: Any
    for value in ([], "a", [""], [3]):
        with pytest.raises(FormError, match="f unsized: a list of column names"):
            column_sizes.unsized(value, "f unsized")
    for value in ([], [3], [0, "none"], [True, "one"], ["3", "three"], [3, " "], [3, "three", "x"]):
        with pytest.raises(FormError, match=r"f rows: \[the fixed number of rows, reason\]"):
            column_sizes.rows(value, "f rows")
    for value in ([], ["record"], ["kept", "never removed"], ["record", ""], "record"):
        with pytest.raises(FormError, match="f growth: "):
            column_sizes.growth(value, "f growth")


def _write(directory: Path, name: str, data: object) -> Path:
    path = directory / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_a_hub_table_file_carries_the_declarations(tmp_path: Path) -> None:
    good = {"columns": [["id", "uuid"], ["state", "text"], ["body", "bytea"]], "writer": ["SELECT"]}
    data = {**good, "sizes": [["state", 8, "check: x"]], "unsized": ["body"], "rows": [1, "one row"]}
    found = schema_tables.read_table(_write(tmp_path, "note.json", data))
    assert (found.sizes, found.unsized, found.rows) == ((("state", 8, "check: x"),), ("body",), 1)
    plain = schema_tables.read_table(_write(tmp_path, "note.json", good))
    assert (plain.sizes, plain.unsized, plain.rows) == ((), (), None)
    for key, value, message in (
        ("sizes", [["state", 8, "small"]], "note.json sizes state: the reason of a bound"),
        ("sizes", [], "empty"),
        ("unsized", [3], "note.json unsized: a list of column names"),
        ("rows", [0, "none"], "note.json rows: [the fixed number of rows, reason]"),
    ):
        with pytest.raises(schema_tables.TableFileError) as refused:
            schema_tables.read_table(_write(tmp_path, "note.json", {**good, key: value}))
        assert message in str(refused.value), refused.value


def test_a_runner_table_file_is_read_strictly(tmp_path: Path) -> None:
    good = {"columns": [["id", "uuid"], ["state", "text"], ["body", "bytea"]]}
    full = {**good, "sizes": [["state", 8, "check: x"]], "unsized": ["body"], "rows": [1, "one row"]}
    _write(tmp_path, "note.json", {**full, "growth": ["latest", "one row: the newest note"]})
    _write(tmp_path, "plain.json", good)
    found = column_sizes.read_runner_tables(tmp_path)
    assert sorted(found) == ["note", "plain"]
    assert found["note"] == Table(
        "note",
        "tests/platform/runner/schema/note.json",
        (("id", "uuid"), ("state", "text"), ("body", "bytea")),
        (("state", 8, "check: x"),),
        ("body",),
        "latest",
        1,
    )
    plain = found["plain"]
    assert (plain.sizes, plain.unsized, plain.growth, plain.rows) == ((), (), None, None)
    for data, message in (
        ({**good, "writer": ["SELECT"]}, "note.json: the keys"),
        ({"sizes": [["state", 8, "check: x"]]}, "note.json: the keys"),
        ({"columns": []}, "note.json columns: a list of [name, type]"),
        ({"columns": [["id"]]}, "note.json columns: a list of [name, type]"),
        ({**good, "growth": ["kept", "x"]}, "note.json growth: "),
        ("[]", "note.json: not an object"),
        ("{", "note.json: "),
        ('{"columns": [["id", "uuid"]], "columns": [["id", "uuid"]]}', "note.json: key 'columns' twice"),
    ):
        with pytest.raises(FormError) as refused:
            column_sizes.read_runner_table(_write(tmp_path, "note.json", data))
        assert str(refused.value).startswith(message), refused.value
    _write(tmp_path, "notes.txt", "x")
    with pytest.raises(FormError, match=r"only <table>\.json files"):
        column_sizes.read_runner_tables(tmp_path)


def test_the_list_of_deviations_is_read_strictly(tmp_path: Path) -> None:
    part = {"columns": {"note.body": ["one row per note", "not yet ordered"]}, "tables": ["log", "note"]}
    empty: dict[str, Any] = {"columns": {}, "tables": []}
    good = {"schema": column_sizes.SCHEMA, "hub": part, "runner": empty}
    found = column_sizes.read_deviations(_write(tmp_path, "d.json", good))
    assert found["hub"] == Deviations({"note.body": ("one row per note", "not yet ordered")}, ("log", "note"))
    assert found["runner"] == Deviations({}, ())
    for data, message in (
        ({**good, "schema": "v0"}, "d.json: the keys schema"),
        ({"schema": column_sizes.SCHEMA, "hub": part}, "d.json: the keys schema"),
        ({**good, "runner": []}, "d.json runner: the keys columns and tables"),
        ({**good, "runner": {"columns": [], "tables": []}}, "d.json runner: the keys columns and tables"),
        ({**good, "runner": {"columns": {}}}, "d.json runner: the keys columns and tables"),
        ({**good, "hub": {**part, "columns": {"note": ["a", "b"]}}}, "d.json hub note: table.column ->"),
        ({**good, "hub": {**part, "columns": {"note.body": ["a"]}}}, "d.json hub note.body: table.column ->"),
        ({**good, "hub": {**part, "columns": {"note.body": ["a", " "]}}}, "d.json hub note.body: table.column ->"),
        ({**good, "hub": {**part, "tables": "note"}}, "d.json hub tables: a list of table names"),
        ({**good, "hub": {**part, "tables": ["note", "log"]}}, "d.json hub: the entries are sorted and named once"),
        ({**good, "hub": {**part, "tables": ["log", "log"]}}, "d.json hub: the entries are sorted and named once"),
        (
            {**good, "hub": {"columns": {"b.c": ["a", "b"], "a.c": ["a", "b"]}, "tables": []}},
            "d.json hub: the entries are sorted and named once",
        ),
    ):
        with pytest.raises(FormError) as refused:
            column_sizes.read_deviations(_write(tmp_path, "d.json", data))
        assert str(refused.value).startswith(message), refused.value


def test_every_deviation_says_what_closes_it() -> None:
    """Each entry names the pull request that moves the column, the open decision of ADR-5855, or that no move is
    ordered yet."""
    for database, deviations in column_sizes.read_deviations().items():
        for name, (_grows, closes) in deviations.columns.items():
            assert closes.startswith(("#", "undecided: ADR-5855 section 8", "not yet ordered")), (database, name)
