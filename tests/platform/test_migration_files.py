"""The migration file rules of hub and runner (ADR-504 sections 1 and 3, `agent_hub.db.migration_files`).

The runner may not import the hub, so it carries the same module as a byte-for-byte copy; the first test keeps both
equal, and every other test runs on both modules.
"""

from __future__ import annotations

import hashlib
from importlib import resources
from pathlib import Path
from types import ModuleType

import pytest

from agent_hub.db import migration_files as hub_module
from agent_runner.store import migration_files as runner_module

REPO_ROOT = Path(__file__).resolve().parents[2]
ID = 20261203101530


def test_the_runner_carries_a_byte_for_byte_copy() -> None:
    assert Path(runner_module.__file__).read_bytes() == Path(hub_module.__file__).read_bytes()


@pytest.fixture(params=[hub_module, runner_module], ids=["hub", "runner"])
def mf(request: pytest.FixtureRequest) -> ModuleType:
    module: ModuleType = request.param
    return module


def _write(directory: Path, files: dict[str, str | bytes]) -> Path:
    directory.mkdir(exist_ok=True)
    for name, text in files.items():
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        (directory / name).write_bytes(data)
    return directory


def _refused(mf: ModuleType, directory: Path) -> tuple[str, str]:
    with pytest.raises(mf.MigrationFileError) as caught:
        mf.load(directory)
    return caught.value.rule, caught.value.name


def test_numbers_and_ids_load_in_version_order(mf: ModuleType, tmp_path: Path) -> None:
    directory = _write(
        tmp_path / "m",
        {
            f"{ID}_late.sql": "-- requires: 0002_b\nSELECT 1;\n",
            "0002_b.sql": "SELECT 2;\n",
            "0001_a.sql": "SELECT 1;\n",
            "README.md": "not a migration",
            f"{ID - 1}_early.sql": "SELECT 3;\n",
        },
    )
    files = mf.load(directory)
    assert [item.stem for item in files] == ["0001_a", "0002_b", f"{ID - 1}_early", f"{ID}_late"]
    assert [item.is_id for item in files] == [False, False, True, True]
    assert files[-1].requires == ("0002_b",)
    assert files[0].checksum == hashlib.sha256(b"SELECT 1;\n").hexdigest()
    assert files[0].text == "SELECT 1;\n"


def test_an_empty_directory_is_an_empty_series(mf: ModuleType, tmp_path: Path) -> None:
    assert mf.load(_write(tmp_path / "m", {})) == []


@pytest.mark.parametrize(
    "name",
    [
        "1_a.sql",
        "0002-a.sql",
        "0002_A.sql",
        "0002_.sql",
        "0000_zero.sql",
        "00000000000001_a.sql",
        "02026120310153_a.sql",
        "202612031015300_a.sql",
        f"0001_{'a' * 65}.sql",
    ],
)
def test_a_bad_name_is_refused(mf: ModuleType, tmp_path: Path, name: str) -> None:
    assert _refused(mf, _write(tmp_path / "m", {name: "SELECT 1;"})) == (mf.RULE_NAME, name)


def test_text_that_is_not_utf8_is_refused(mf: ModuleType, tmp_path: Path) -> None:
    directory = _write(tmp_path / "m", {"0001_a.sql": b"-- caf\xe9\n"})
    assert _refused(mf, directory) == (mf.RULE_ENCODING, "0001_a.sql")


@pytest.mark.parametrize(
    ("files", "rule", "name"),
    [
        (["0001_a.sql", "0001_b.sql"], "duplicate", "0001_b"),
        (["0001_a.sql", f"{ID}_x.sql", f"{ID}_y.sql"], "duplicate", f"{ID}_y"),
        (["0001_a.sql", "0003_c.sql"], "gap", "0003_c"),
        (["0002_b.sql"], "gap", "0002_b"),
        ([f"{ID}_x.sql", "0002_b.sql"], "gap", "0002_b"),
    ],
)
def test_the_series_rules(mf: ModuleType, tmp_path: Path, files: list[str], rule: str, name: str) -> None:
    assert _refused(mf, _write(tmp_path / "m", dict.fromkeys(files, "SELECT 1;"))) == (rule, name)
    assert {mf.RULE_DUPLICATE, mf.RULE_GAP} == {"duplicate", "gap"}


@pytest.mark.parametrize(
    ("files", "names"),
    [
        (
            ["0001_a.sql", "0002_production_logs.sql", "0002_central_executor.sql"],
            ("0002_central_executor", "0002_production_logs"),
        ),
        (["0001_a.sql", f"{ID}_y.sql", f"{ID}_x.sql", f"{ID}_z.sql"], (f"{ID}_x", f"{ID}_y", f"{ID}_z")),
    ],
)
def test_a_duplicate_names_every_file_of_its_version(
    mf: ModuleType, tmp_path: Path, files: list[str], names: tuple[str, ...]
) -> None:
    """The hub release of 2026-12-10 stopped on two migrations numbered 0106 and named neither: the error names all."""
    with pytest.raises(mf.MigrationFileError) as caught:
        mf.load(_write(tmp_path / "m", dict.fromkeys(files, "SELECT 1;")))
    error = caught.value
    assert (error.rule, error.name, error.names) == ("duplicate", names[1], names)
    assert error.files == tuple(f"{name}.sql" for name in names)
    assert str(error) == f"duplicate: {' '.join(names)}"


def test_a_single_file_error_names_that_file(mf: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(mf.MigrationFileError) as caught:
        mf.load(_write(tmp_path / "m", {"0001_a.sql": "SELECT 1;", "0002-b.sql": "SELECT 1;"}))
    assert (caught.value.names, caught.value.files) == (("0002-b.sql",), ("0002-b.sql",))
    gap = mf.MigrationFileError("gap", "0003_c")
    assert (gap.names, gap.files) == (("0003_c",), ("0003_c.sql",))


def test_ids_alone_are_a_series(mf: ModuleType, tmp_path: Path) -> None:
    files = mf.load(_write(tmp_path / "m", {f"{ID}_x.sql": "SELECT 1;", f"{ID + 7}_y.sql": "SELECT 1;"}))
    assert [item.version for item in files] == [ID, ID + 7]


@pytest.mark.parametrize("required", ["0009_missing", f"{ID + 1}_newer", f"{ID}_self"])
def test_a_requirement_must_exist_and_be_older(mf: ModuleType, tmp_path: Path, required: str) -> None:
    directory = _write(
        tmp_path / "m",
        {
            "0001_a.sql": "SELECT 1;",
            f"{ID}_self.sql": f"-- requires: {required}\nSELECT 1;",
            f"{ID + 1}_newer.sql": "SELECT 1;",
        },
    )
    assert _refused(mf, directory) == (mf.RULE_REQUIRES, f"{ID}_self")


def test_requirements_are_read_from_the_header_only(mf: ModuleType) -> None:
    text = (
        "\n-- 20261203101530_x: what it does\n"
        "--requires: 0001_a\n"
        "  -- requires:   0002_b  \n"
        "-- requires the column of 0001_a (prose, not a requirement)\n"
        "-- a comment\n\n"
        "SELECT 1;\n"
        "-- requires: 0003_c\n"
        "-- requires: not a stem\n"
    )
    assert mf.requirements(text) == ("0001_a", "0002_b")
    assert mf.requirements("") == ()


@pytest.mark.parametrize(
    "line",
    [
        "-- requires:",
        "-- requires: 0001_a, 0002_b",
        "-- requires: 0001_a 0002_b",
        "-- Requires: 0001_a",
        "-- REQUIRES : 0001_a",
        "-- requires: 1_a",
        "-- requires: 0001_A",
    ],
)
def test_a_malformed_requirement_is_refused(mf: ModuleType, tmp_path: Path, line: str) -> None:
    directory = _write(tmp_path / "m", {"0001_a.sql": "SELECT 1;", f"{ID}_x.sql": f"{line}\nSELECT 2;"})
    assert _refused(mf, directory) == (mf.RULE_REQUIRES, f"{ID}_x.sql")
    with pytest.raises(ValueError, match="malformed requirement"):
        mf.requirements(line)


def test_only_the_exact_header_line_marks_a_migration_outside_a_transaction(mf: ModuleType) -> None:
    assert mf.outside_transaction("-- x: y\n  -- transaction: none  \nCREATE INDEX CONCURRENTLY a ON b (c);\n")
    assert not mf.outside_transaction("-- x: y\n\nSELECT 1;\n-- transaction: none\n")
    assert not mf.outside_transaction("-- x: y\n-- transaction: none please\n")
    assert not mf.outside_transaction("")
    mf.check_outside_header("-- x: y\n-- transaction: none\n-- a transaction block, no header\nSELECT 1;\n")


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("-- Transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="case"),
        pytest.param("--transaction:none\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="spacing"),
        pytest.param("-- transaction: None\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="value case"),
        pytest.param("-- transaction:  none\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="double space"),
        pytest.param("-- transaction: none please\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="more text"),
        pytest.param("SELECT 1;\n-- transaction: none\n", id="not in the header block"),
    ],
)
def test_a_near_miss_of_the_header_is_refused(mf: ModuleType, tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match="near-miss header"):
        mf.check_outside_header(text)
    directory = _write(tmp_path / "m", {"0001_a.sql": "SELECT 1;", f"{ID}_x.sql": text})
    assert _refused(mf, directory) == (mf.RULE_TRANSACTION_HEADER, f"{ID}_x.sql")


SEPARATORS = ["\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
"""Where `str.splitlines()` breaks a line but a PostgreSQL `--` comment does not end (`\r` ends it, and is refused)."""
UNICODE_SPACES = [
    "\xa0",
    "\u1680",
    *(chr(code) for code in range(0x2000, 0x200B)),
    "\u202f",
    "\u205f",
    "\u3000",
    "\ufeff",
]


@pytest.mark.parametrize("separator", SEPARATORS, ids=[f"U+{ord(item):04X}" for item in SEPARATORS])
def test_a_statement_hidden_behind_a_line_separator_in_a_comment_is_refused(
    mf: ModuleType, tmp_path: Path, separator: str
) -> None:
    """The review's input: PostgreSQL reads one comment line, `str.splitlines()` would have read a DROP after it."""
    text = f"-- transaction: none\n-- an innocent note{separator}DROP INDEX CONCURRENTLY IF EXISTS keep;\n"
    with pytest.raises(ValueError, match="character outside the allow-list"):
        mf.split_statements(text)
    directory = _write(tmp_path / "m", {"0001_a.sql": "SELECT 1;", f"{ID}_x.sql": text})
    assert _refused(mf, directory) == (mf.RULE_OUTSIDE, f"{ID}_x.sql")


def test_every_character_outside_the_allowed_set_is_refused(mf: ModuleType) -> None:
    r"""Every code point from U+0000 to U+00FF, the Unicode line and paragraph separators and the Unicode spaces, in a
    comment line and in a statement: refused unless it is `\n`, the tab or printable ASCII; in a comment line those
    are taken."""
    statement = "CREATE INDEX CONCURRENTLY a ON b (c{});"
    for char in [*(chr(code) for code in range(0x100)), "\u2028", "\u2029", *UNICODE_SPACES]:
        if char == "\n":
            continue
        comment = f"-- transaction: none\n-- a note {char} here\nCREATE INDEX CONCURRENTLY a ON b (c);\n"
        inside = f"-- transaction: none\n{statement.format(char)}\n"
        if char in mf.FILE_CHARS:
            assert len(mf.split_statements(comment)) == 1, repr(char)
            continue
        for text in (comment, inside):
            with pytest.raises(ValueError, match="character outside the allow-list"):
                mf.split_statements(text)
    assert set(mf.FILE_CHARS) == {"\n", "\t", *(chr(code) for code in range(0x20, 0x7F))}


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("-- note\u2028-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="U+2028"),
        pytest.param("\f-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="form feed"),
        pytest.param("\xa0-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n", id="no-break space"),
    ],
)
def test_the_header_is_read_in_the_lines_postgresql_sees(mf: ModuleType, text: str) -> None:
    """A header after a Unicode separator or before a character PostgreSQL or Python strip differently is no header and
    is refused as a near miss, never silently taken as a migration inside a transaction."""
    assert not mf.outside_transaction(text)
    with pytest.raises(ValueError, match="near-miss header"):
        mf.check_outside_header(text)


ROUTING_INDEXES = REPO_ROOT / "src" / "agent_hub" / "db" / "migrations" / "20261214164819_routing_indexes.sql"


def test_the_statements_of_a_migration_outside_a_transaction(mf: ModuleType) -> None:
    text = (
        "-- head\n-- transaction: none\n\n"
        "DROP INDEX CONCURRENTLY IF EXISTS hub.x;\n\n-- a whole-line comment between statements\n"
        "create   unique index\n  concurrently if not exists x ON hub.t (a, lower(b))\n\n"
        "  INCLUDE (c) WHERE d IN ('a.b', 'c-d_e f', '') AND e >= 1 AND f <> 2 AND g != 3\n"
        "  AND (h + 1) * 2 / 3 < 4 AND i::text = 'x' AND j[1] IS NULL;\n"
        "-- tail\n"
    )
    assert mf.split_statements(text) == [
        "DROP INDEX CONCURRENTLY IF EXISTS hub.x;",
        "create   unique index\n  concurrently if not exists x ON hub.t (a, lower(b))\n\n"
        "  INCLUDE (c) WHERE d IN ('a.b', 'c-d_e f', '') AND e >= 1 AND f <> 2 AND g != 3\n"
        "  AND (h + 1) * 2 / 3 < 4 AND i::text = 'x' AND j[1] IS NULL;",
    ]
    assert mf.split_statements("-- only a comment\n\n") == []
    # the migration of this pull request passes as it is
    parts = mf.split_statements(ROUTING_INDEXES.read_text(encoding="utf-8"))
    assert [part.split()[0] for part in parts] == ["DROP", "CREATE"] * 5


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("CREATE INDEX CONCURRENTLY i1 ON t (x) /* a /*/ ; */ */;\nSELECT 2;", id="review: nested comment"),
        pytest.param(
            "CREATE RULE r1 AS ON INSERT TO t DO ALSO (INSERT INTO u VALUES (1); INSERT INTO u VALUES (2));",
            id="review: rule",
        ),
        pytest.param(
            "CREATE FUNCTION f1() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT 1; SELECT 2; END;", id="review: atomic"
        ),
        pytest.param("SELECT 1;", id="other form"),
        pytest.param("CREATE INDEX a ON t (x);", id="index without concurrently"),
        pytest.param("REINDEX INDEX CONCURRENTLY a;", id="reindex"),
        pytest.param("DO $$ BEGIN PERFORM 1; END $$;", id="dollar quote"),
        pytest.param("CREATE INDEX CONCURRENTLY a$b ON t (x);", id="dollar"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) /* c */;", id="block comment"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x); -- c", id="comment after code"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x)\n-- c\n;", id="comment inside a statement"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x--1\n);", id="two minus signs"),
        pytest.param('CREATE INDEX CONCURRENTLY "a" ON t (x);', id="double quote"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = E'a';", id="escape string"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 'a\\b';", id="backslash"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 'a''b';", id="doubled quote"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 'a;b';", id="semicolon in a string"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 'a,b';", id="comma in a string"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 'a\nb';", id="line break in a string"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 'open;", id="unterminated string"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x); DROP INDEX CONCURRENTLY a;", id="two on a line"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t ((x);", id="open parenthesis"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t x) (;", id="closed parenthesis first"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = 1 % 2;", id="other character"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x) WHERE y = '\xe4';", id="letter outside ASCII"),
        pytest.param("CREATE INDEX CONCURRENTLY a ON t (x)", id="no semicolon"),
    ],
)
def test_a_migration_outside_a_transaction_outside_the_allow_list_is_refused(
    mf: ModuleType, tmp_path: Path, body: str
) -> None:
    with pytest.raises(ValueError, match=r"index statement|quote|character|parentheses|semicolon"):
        mf.split_statements(body)
    directory = _write(tmp_path / "m", {"0001_a.sql": "SELECT 1;", f"{ID}_x.sql": f"-- transaction: none\n{body}\n"})
    assert _refused(mf, directory) == (mf.RULE_OUTSIDE, f"{ID}_x.sql")
    # inside a transaction the same text is no concern of the loader
    _write(tmp_path / "m", {f"{ID}_x.sql": f"{body}\n"})
    assert [item.stem for item in mf.load(tmp_path / "m")] == ["0001_a", f"{ID}_x"]


def test_only_a_series_that_applies_them_takes_migrations_outside_a_transaction(mf: ModuleType, tmp_path: Path) -> None:
    outside = "-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n"
    directory = _write(tmp_path / "m", {"0001_a.sql": "SELECT 1;", f"{ID}_x.sql": outside, f"{ID + 1}_y.sql": outside})
    with pytest.raises(mf.MigrationFileError) as caught:
        mf.load(directory)
    assert (caught.value.rule, caught.value.names) == (mf.RULE_TRANSACTION, (f"{ID}_x", f"{ID + 1}_y"))
    assert [item.stem for item in mf.load(directory, outside=True)] == ["0001_a", f"{ID}_x", f"{ID + 1}_y"]


def test_a_migration_inside_a_transaction_must_not_require_one_outside(mf: ModuleType, tmp_path: Path) -> None:
    """The hub applies a migration outside a transaction after the transaction of every other pending file, so one
    inside a transaction that builds on it would run first."""
    outside = "-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n"
    files = {"0001_a.sql": "SELECT 1;", f"{ID}_x.sql": outside}
    later = _write(tmp_path / "m", {**files, f"{ID + 1}_y.sql": f"-- requires: {ID}_x\nSELECT 1;\n"})
    assert _refused(mf, later) == (mf.RULE_REQUIRES_OUTSIDE, f"{ID + 1}_y")
    # one outside a transaction may build on either kind
    allowed = {f"{ID + 1}_y.sql": f"-- requires: {ID}_x\n-- requires: 0001_a\n{outside}"}
    assert len(mf.load(_write(tmp_path / "n", {**files, **allowed}), outside=True)) == 3


def test_read_file_and_check_series(mf: ModuleType) -> None:
    item = mf.read_file(f"{ID}_x.sql", b"SELECT 1;")
    assert item == mf.MigrationFile(ID, "x", "SELECT 1;", hashlib.sha256(b"SELECT 1;").hexdigest())
    first = mf.read_file("0001_a.sql", b"")
    assert mf.check_series([item, first]) == [first, item]


def test_stems_versions_and_errors(mf: ModuleType) -> None:
    assert mf.FIRST_ID == 10**13
    assert mf.version_text(7) == "0007"
    assert mf.version_text(ID) == str(ID)
    assert mf.stem_of(70, "task_consumption") == "0070_task_consumption"
    assert mf.stem_of(ID, "x") == f"{ID}_x"
    assert mf.MigrationFile(ID, "x", "", "").stem == f"{ID}_x"
    assert str(mf.MigrationFileError("gap", "0002_b")) == "gap: 0002_b"


def test_the_packaged_series_load_from_their_resources(mf: ModuleType) -> None:
    hub = mf.load(resources.files("agent_hub.db").joinpath("migrations"), outside=True)
    runner = mf.load(REPO_ROOT / "src" / "agent_runner" / "store" / "migrations")
    assert hub[0].stem == "0001_hub"
    assert runner[0].stem == "0001_runner"
