"""No code of the hub or the runner depends on the position of a column (ADR-504 section 4).

Two databases with the same migrations can hold the columns of a table in another order (two late `ADD COLUMN`
applied in another order), so the SQL of `src/agent_hub` and `src/agent_runner` - the string literals of the Python
sources, f-strings with `{}` for their values, and the migration files - has no `INSERT INTO <table>` or `COPY
<table>` without a column list (`DEFAULT VALUES` names no column), no `TABLE <name>`, no `RETURNING *` and no star in
a list of columns (`SELECT *`, `SELECT f(a), <alias>.*`; the list is split at its commas outside parentheses and
quoted text) whose
columns a caller would read by position. A `SELECT *` in parentheses is a subquery whose outer query names its columns
- unless the parentheses follow the column list of an `INSERT`, which takes its values by position - and `SELECT *
FROM unnest(` yields the arrays the statement passes, in their order; any other one is listed in `ALLOWED` with its
reason. A string is SQL when it holds an upper-case statement keyword or the shape of a statement in any case
(`KEYWORD_RE`, `SQL_RE`); prose is not.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SOURCES = (ROOT / "src" / "agent_hub", ROOT / "src" / "agent_runner")
NAME = r"(?:[\w\"{}]+\.)?[\w\"{}]+(?![\w\"{}.])"
TABLE_END = r"\s*(?:$|[;)]|\b(?:ORDER|LIMIT|OFFSET|FETCH|UNION|EXCEPT|INTERSECT)\b)"
"""What may follow `TABLE <name>` in the statement."""
TABLE_STATEMENT = rf"(?:^|[;(]|\b(?:UNION|EXCEPT|INTERSECT)(?:\s+ALL)?)\s*TABLE\s+{NAME}{TABLE_END}"
KEYWORD_RE = re.compile(r"\b(?:SELECT|INSERT|UPDATE|DELETE|COPY|WITH|TABLE|RETURNING)\b")
SQL_RE = re.compile(
    rf"\bSELECT\b[\s\S]*?\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+{NAME}\s+SET\b|\bDELETE\s+FROM\b|\bRETURNING\b"
    rf"|\bCOPY\s+[\s\S]*?\b(?:FROM|TO)\s+(?:STDIN|STDOUT|'|\")|{TABLE_STATEMENT}",
    re.IGNORECASE,
)
"""A string is SQL when it holds an upper-case statement keyword (also a piece of a statement the code joins from
several strings) or the shape of a statement in any case anywhere in it (`select ... from`, `insert into`, `update
<name> set`, `delete from`, `returning`, `copy ... from stdin`, `table <name>`); prose is no SQL."""
INSERT_RE = re.compile(
    rf"\bINSERT\s+INTO\s+{NAME}(?:\s+AS\s+\w+(?!\w))?\s*"
    rf"(?=(?:VALUES|SELECT|WITH|OVERRIDING)\b|TABLE\s+{NAME}{TABLE_END}|\(\s*(?:SELECT|WITH|VALUES|TABLE)\b|$|\{{\}}|--)",
    re.IGNORECASE,
)
"""An `INSERT INTO <table> [AS <alias>]` whose values follow the table directly (`VALUES`, a query, also in
parentheses, `OVERRIDING`, the statement `TABLE <name>`), may follow it (a `{}` value of an f-string, a `--` comment)
or come in another string (the string ends after the table) instead of a column list; `DEFAULT VALUES` names no column,
and prose ("insert into the list", "insert into the table are signed") has no values after the name."""
LIST_RE = re.compile(r"\b(?:SELECT(?:\s+DISTINCT(?:\s+ON\s*\([^)]*\))?)?|RETURNING)\s+", re.IGNORECASE)
"""Where a list of columns starts."""
STAR_RE = re.compile(r"(?:(?:\w+|\"[^\"]+\")\.)?\*")
"""An item of such a list that is a star: `*`, `<alias>.*` or `"<alias>".*`."""
FROM_RE = re.compile(r"\bFROM\b", re.IGNORECASE)
COPY_RE = re.compile(rf"\bCOPY\s+{NAME}\s+(?:FROM|TO)\b", re.IGNORECASE)
"""A `COPY <table>` without a column list (its values follow the table's column order)."""
TABLE_RE = re.compile(TABLE_STATEMENT, re.IGNORECASE)
"""The statement `TABLE <name>`, a `SELECT *`."""
UNNEST_RE = re.compile(r"\s*FROM\s+unnest\(", re.IGNORECASE)
INSERT_COLUMNS_RE = re.compile(r"\bINSERT\s+INTO\b[^;]*\)\s*$", re.IGNORECASE)
"""Text that ends with the column list of an `INSERT`: a parenthesized `SELECT *` after it gives values by position."""
ALLOWED = {
    ("src/agent_hub/backup/restore.py", "SELECT *, 0::integer AS"): (
        "creates each staging table with the target table's columns (`WITH NO DATA`); the `COPY` into it names its"
        " columns"
    ),
}


def _strings(path: Path) -> Iterator[tuple[int, str]]:
    """The string literals of a Python source, an f-string with `{}` for each value."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
        elif isinstance(node, ast.JoinedStr):
            parts = (part.value if isinstance(part, ast.Constant) else "{}" for part in node.values)
            yield node.lineno, "".join(str(part) for part in parts)


def _sql(only: set[str] | None = None) -> Iterator[tuple[str, int, str]]:
    """The rule checks every source. Rechecking its exceptions only needs to parse their named sources."""
    for source in SOURCES:
        for path in sorted(source.rglob("*.py")):
            name = str(path.relative_to(ROOT))
            if only is not None and name not in only:
                continue
            for line, text in _strings(path):
                yield name, line, text
        for path in sorted(source.rglob("migrations/*.sql")):
            name = str(path.relative_to(ROOT))
            if only is not None and name not in only:
                continue
            # without its `--` comments, which are prose
            yield name, 1, re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))


def _is_sql(name: str, text: str) -> bool:
    """A migration file, or a string that `KEYWORD_RE` or `SQL_RE` takes for SQL."""
    return name.endswith(".sql") or KEYWORD_RE.search(text) is not None or SQL_RE.search(text) is not None


def _items(text: str, start: int) -> tuple[list[str], int]:
    """The items of the list of columns that starts at `start` (split at the commas outside parentheses and quoted
    text) and where it ends: at a `FROM`, a `;` or a `)` outside parentheses, or at the end."""
    items, depth, begin, index = [], 0, start, start
    while index < len(text):
        char = text[index]
        if char == "'":  # a quoted literal, `''` inside it included
            close = text.find("'", index + 1)
            while close != -1 and text.startswith("''", close):
                close = text.find("'", close + 2)
            index = len(text) if close == -1 else close + 1
            continue
        if depth == 0 and (char == ";" or FROM_RE.match(text, index)):
            break
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                break
            depth -= 1
        elif char == "," and depth == 0:
            items.append(text[begin:index].strip())
            begin = index + 1
        index += 1
    items.append(text[begin:index].strip())
    return items, index


def _stars(name: str, text: str, allowed_by: Mapping[tuple[str, str], str] = ALLOWED) -> Iterator[str]:
    """The lists of columns with a star item that a caller would read by position (module docstring)."""
    for match in LIST_RE.finditer(text):
        items, end = _items(text, match.end())
        if not any(STAR_RE.fullmatch(item) for item in items):
            continue
        if match.group().upper().startswith("RETURNING"):
            yield "RETURNING *"
            continue
        before = text[: match.start()].rstrip()
        opened = before.endswith("(") and INSERT_COLUMNS_RE.search(before[:-1].rstrip()) is None
        allowed = any(name == file and snippet in text for file, snippet in allowed_by)
        if not (opened or UNNEST_RE.match(text, end) or allowed):
            yield f"SELECT * outside a subquery ({text[match.start() : match.start() + 40]!r})"


def _findings(items: Iterator[tuple[str, int, str]]) -> list[str]:
    found: list[str] = []
    for name, line, text in items:
        if not _is_sql(name, text):
            continue
        found.extend(f"{name}:{line}: INSERT without a column list" for _ in INSERT_RE.finditer(text))
        found.extend(f"{name}:{line}: COPY without a column list" for _ in COPY_RE.finditer(text))
        found.extend(f"{name}:{line}: TABLE <name>" for _ in TABLE_RE.finditer(text))
        found.extend(f"{name}:{line}: {star}" for star in _stars(name, text))
    return found


def test_no_code_depends_on_the_position_of_a_column() -> None:
    assert _findings(_sql()) == []


def test_every_allowed_select_star_is_still_there_and_examined() -> None:
    """Each exception names a string the check examines and would report without it."""
    texts = [(name, text) for name, _line, text in _sql({file for file, _ in ALLOWED})]
    for file, snippet in ALLOWED:
        matching = [text for name, text in texts if name == file and snippet in text]
        assert matching, (file, snippet)
        assert all(_is_sql(file, text) and list(_stars(file, text, {})) for text in matching), (file, snippet)


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("INSERT INTO hub.t VALUES (1, 2)", True),
        ("INSERT INTO {} SELECT a, b FROM x", True),
        ("INSERT INTO hub.t (a, b) VALUES (1, 2)", False),
        ("INSERT INTO hub.t\n (a) VALUES (1)", False),
        ("INSERT INTO hub.t DEFAULT VALUES", False),
        ("INSERT INTO hub.t AS o (a) VALUES (1) ON CONFLICT (a) DO NOTHING", False),
        ("INSERT INTO hub.t AS o VALUES (1)", True),
        ("SELECT t.* FROM hub.t t", True),
        ("SELECT a FROM (SELECT t.* FROM hub.t t) AS x", False),
        ("UPDATE hub.t SET a = 1 RETURNING *", True),
        ("UPDATE hub.t SET a = 1 RETURNING a, b", False),
        ("INSERT INTO hub.t (a, b) (SELECT * FROM hub.s)", True),
        ("INSERT INTO hub.t (SELECT a, b FROM hub.s)", True),
        ("INSERT INTO hub.t ( WITH x AS (SELECT 1) SELECT * FROM x)", True),
        ("SELECT DISTINCT * FROM hub.t", True),
        ("SELECT a, t.* FROM hub.t t", True),
        ('SELECT "t".* FROM hub.t "t"', True),
        ("SELECT a, count(*) FROM hub.t", False),
        ("select * from hub.t", True),
        ("insert into hub.t values (1)", True),
        ("COPY hub.t FROM STDIN", True),
        ("COPY hub.t (a, b) FROM STDIN", False),
        ("COPY (SELECT a FROM hub.t) TO STDOUT", False),
        ("TABLE hub.t", True),
        ("SELECT a FROM hub.s UNION ALL TABLE hub.t", True),
        ("CREATE TABLE hub.t (a int)", False),
        ("UPDATE hub.t SET a = 1 RETURNING a, t.*", True),
        ("we copy the table and add it to the list", False),  # prose: no SQL
        ("we copy the table and insert into the list", False),  # prose with the shape of an INSERT, no values
        ("could not insert into the outbox", False),
        ("rows we insert into the table are signed", False),
        ("INSERT INTO hub.t", True),  # its values come in another string
        ("INSERT INTO hub.t AS o ", True),
        ("INSERT INTO {} {}", True),  # the second value may be the values
        ("INSERT INTO hub.t TABLE hub.s ORDER BY a", True),
        ("INSERT INTO hub.t\n  -- the rows\n  VALUES (1)", True),
        ("INSERT INTO hub.t OVERRIDING SYSTEM VALUE VALUES (1)", True),
        ("INSERT INTO hub.t TABLE hub.s", True),
        ("Table rules: the rows a report selects from the table", False),
        ("SELECT now(), * FROM hub.t", True),
        ("SELECT coalesce(x, 0), t.* FROM hub.t t", True),
        ("UPDATE hub.t SET a = 1 RETURNING f(a), *", True),
        ("explain select * from hub.t", True),
        ("{} select * from hub.t", True),
        ("Select * From hub.t", True),
        ("SELECT DISTINCT ON (a) * FROM hub.t", True),
        ("SELECT a * 2 FROM hub.t", False),
        ("UPDATE hub.t SET a = 1 RETURNING a; SELECT b FROM hub.s", False),
        ("SELECT t.*, ", True),  # a piece of a statement the code joins: an upper-case keyword makes it SQL
        ("SELECT ')', * FROM hub.t", True),
        ("SELECT 'it''s', a FROM hub.t", False),
        ("TABLE hub.t INTERSECT TABLE hub.s", True),
        ("TABLE hub.t OFFSET 1", True),
        ("WITH w AS (UPDATE hub.t SET a = 1 RETURNING a) SELECT count(*) FROM w", False),
        ("x IN (SELECT * FROM hub.s) AND INSERT INTO hub.t (a) VALUES (1)", False),
        ("SELECT * FROM hub.t", True),
        ("SELECT a FROM (SELECT * FROM hub.t) AS x", False),
        ("INSERT INTO runner.o (a, b) SELECT * FROM unnest(%s::int[], %s::text[])", False),
        ("x IN (SELECT * FROM unnest(%s::text[], %s::text[]))", False),
        ("no `INSERT` without a column list and no `SELECT *` into a tuple", False),
    ],
)
def test_the_patterns(text: str, found: bool) -> None:
    assert bool(_findings(iter([("x.py", 1, text)]))) is found


def test_the_strings_of_a_source_with_their_values(tmp_path: Path) -> None:
    source = tmp_path / "s.py"
    source.write_text('table = "t"\nquery = f"INSERT INTO {table} VALUES (1)"\nother = 1\n', encoding="utf-8")
    assert ("INSERT INTO {} VALUES (1)") in [text for _line, text in _strings(source)]
