"""Which tests are heavy, and which tests the source holds: read from `tests/platform/heavy-suites.json`.

`tests/platform/heavy-suites.json` is the one definition of the heavy suites. `scripts/last_test_results.py` and
`scripts/heavy_results_check.py` load this module; every other list of the suites is held to the definition by
`tests/platform/test_heavy_results_check.py`.

A row of `docs/platform/test-results.csv` belongs to the light tests (`light`: path prefixes, and the tests of
`tests/platform/light-consistency.json`) or to the heavy suite with the longest path of `rows` that fits. A path that
ends with `/` is a directory, any other one is exactly that file. The tests below the paths of `outside` are in no
suite, because no workflow runs them: a person may enter their results, and only a failure of them counts.

`tests_of` finds the tests in the source without running or importing anything, so it needs no dependency:

- pytest: the syntax tree. Module functions `test*`, and the methods `test*` of classes `Test*` and of subclasses of
  `TestCase`, with those they inherit from a class of the same file. A test imported from another file is not seen.
- Vitest and Playwright: the calls of `describe`, `it` and `test` with the titles they spell (`scan`). Vitest names a
  title with a placeholder by its spelling, as `vitest list` does; Playwright only knows the finished title.

A title the source does not spell out (`it(check.name, ...)`, a Playwright title with `${...}`) is a pattern: at least
one row must fit it, and every row that fits is judged. So a value that is new in the data of such a title is not
noticed as missing, and neither is a second test of the same name: both are cases of one row. A test that code of
another file registers is not seen; the row its run writes is one without a test, so the check says so. A file this
module cannot read for certain is named as unreadable, never passed over.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

DEFINITION = Path("tests/platform/heavy-suites.json")
SCHEMA = "heavy-suites/v1"
LIGHT = "light"
"""What `Definition.suite_of` answers for a light test."""
OUTSIDE = "outside"
"""What it answers for a test that no workflow runs."""


class DefinitionError(ValueError):
    """The definition of the heavy suites does not have its form."""


class SourceError(ValueError):
    """A test file whose tests cannot be told for certain."""


class Suite(NamedTuple):
    name: str
    workflow: str
    """The file below `.github/workflows/` that runs the suite."""
    called_by: str | None
    """The suite whose workflow runs this one as well."""
    check: str | None
    """The heavy check of `.agent/ci.json` for the same tests."""
    discovery: str
    """The kind of `Definition.discovery` that finds its tests."""
    rows: tuple[str, ...]


class Discovery(NamedTuple):
    root: str
    files: tuple[str, ...]


class Definition(NamedTuple):
    max_age_hours: int
    margin_minutes: int
    suites: tuple[Suite, ...]
    discovery: Mapping[str, Discovery]
    light_rows: tuple[str, ...]
    light_tests: frozenset[str]
    """Files and pytest node IDs of `tests/platform/light-consistency.json`, relative to the repository."""
    outside: Mapping[str, str]
    """Directories with tests that no workflow runs, each with its reason."""
    skipped: Mapping[str, str]
    """Tests no suite can run, each with its reason."""

    def suite_of(self, row: str) -> str | None:
        """The heavy suite of a row, `LIGHT` or `OUTSIDE` for one in no suite, None for a row nothing claims."""
        file = file_of(row)
        if fitting(file, self.light_rows) or any(name in self.light_tests for name in names_of(row)):
            return LIGHT
        claims = [(length, suite.name) for suite in self.suites if (length := fitting(file, suite.rows))]
        if claims:
            return max(claims)[1]
        return OUTSIDE if fitting(file, self.outside) else None


def file_of(row: str) -> str:
    return re.split(r"::| > ", row, maxsplit=1)[0]


def names_of(row: str) -> Iterator[str]:
    """The file of a row and, for pytest, its class and itself: what a light list may name."""
    parts = [file_of(row)] if " > " in row else row.split("::")
    for count in range(1, len(parts) + 1):
        yield "::".join(parts[:count])


def fitting(file: str, paths: Iterable[str]) -> int:
    """The length of the longest of `paths` that covers `file`, 0 for none."""
    return max((len(path) for path in paths if path == file or (path[-1] == "/" and file.startswith(path))), default=0)


def texts(value: Any, what: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(text, str) and text for text in value):
        raise DefinitionError(f"{DEFINITION}: {what} is no non-empty list of texts")
    return tuple(value)


def reasons(entries: Any, key: str) -> dict[str, str]:
    """`[{<key>: [...], "reason": "..."}]` as the reason of each name; no name twice, none without a reason."""
    found: dict[str, str] = {}
    for entry in entries:
        reason = entry["reason"]
        if not isinstance(reason, str) or not reason.strip():
            raise DefinitionError(f"{DEFINITION}: an entry of {key} has no reason")
        for name in texts(entry[key], key):
            if name in found:
                raise DefinitionError(f"{DEFINITION}: {name} is named twice")
            found[name] = reason
    return found


def load(root: Path) -> Definition:
    """The definition of the repository `root`; `DefinitionError` for one out of its form."""
    try:
        data = json.loads((root / DEFINITION).read_text(encoding="utf-8"))
        if data["schema"] != SCHEMA:
            raise DefinitionError(f"{DEFINITION}: schema {data['schema']!r} is not {SCHEMA!r}")
        light = json.loads((root / data["light"]["list"]).read_text(encoding="utf-8"))
        definition = Definition(
            max_age_hours=int(data["max_age_hours"]),
            margin_minutes=int(data["margin_minutes"]),
            suites=tuple(
                Suite(
                    name=suite["name"],
                    workflow=suite["workflow"],
                    called_by=suite["called_by"],
                    check=suite["check"],
                    discovery=suite["discovery"],
                    rows=texts(suite["rows"], f"rows of {suite['name']}"),
                )
                for suite in data["suites"]
            ),
            discovery={
                kind: Discovery(entry["root"], texts(entry["files"], f"files of {kind}"))
                for kind, entry in data["discovery"].items()
            },
            light_rows=texts(data["light"]["rows"], "rows of light"),
            light_tests=frozenset(
                [*texts(light["platform"], "platform"), *(f"web/{test}" for test in texts(light["web"], "web"))]
            ),
            outside=reasons(data["outside"], "rows"),
            skipped=reasons(data["skipped"], "tests"),
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise DefinitionError(f"{DEFINITION}: {type(error).__name__}: {error}") from error
    if not 0 <= definition.margin_minutes < definition.max_age_hours * 60:
        raise DefinitionError(f"{DEFINITION}: margin_minutes does not lie within max_age_hours")
    names = {suite.name for suite in definition.suites}
    if not names or len(names) != len(definition.suites) or names & {LIGHT, OUTSIDE}:
        raise DefinitionError(f"{DEFINITION}: the suites have no names of their own")
    for suite in definition.suites:
        if suite.discovery not in FINDERS.keys() & definition.discovery.keys():
            raise DefinitionError(f"{DEFINITION}: {suite.name}: no discovery {suite.discovery!r}")
    return definition


class Found(NamedTuple):
    """A test of the source: its row, or a pattern where the source does not spell the name out."""

    name: str
    pattern: re.Pattern[str] | None = None
    stand_in: str = ""
    """The row `vitest list` writes for a computed title, the name of its variable: no test, and no run fills it."""


class Inventory(NamedTuple):
    tests: list[Found]
    unreadable: dict[str, str]


def tests_of(root: Path, definition: Definition) -> Inventory:
    """Every test of the source, and why a file could not be read."""
    tests: list[Found] = []
    unreadable: dict[str, str] = {}
    for kind, (top, patterns) in definition.discovery.items():
        for path in sorted({path for pattern in patterns for path in (root / top).rglob(pattern)}):
            file = path.relative_to(root).as_posix()
            try:
                tests.extend(FINDERS[kind](path.read_text(encoding="utf-8"), file))
            except (SourceError, SyntaxError, UnicodeDecodeError) as error:
                unreadable[file] = f"{type(error).__name__}: {error}"
    return Inventory(tests, unreadable)


def pytest_tests(source: str, file: str) -> Iterator[Found]:
    body = ast.parse(source).body
    classes = {node.name: node for node in body if isinstance(node, ast.ClassDef)}

    def functions(nodes: Iterable[ast.stmt]) -> Iterator[str]:
        for node in nodes:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test"):
                yield node.name

    def lineage(node: ast.ClassDef) -> Iterator[ast.ClassDef]:
        yield node
        for base in node.bases:
            if isinstance(base, ast.Name) and base.id in classes:
                yield from lineage(classes[base.id])

    for name in dict.fromkeys(functions(body)):
        yield Found(f"{file}::{name}")
    for node in classes.values():
        family = list(lineage(node))
        bases = [ast.unparse(base) for member in family for base in member.bases]
        if node.name.startswith("Test") or any(base.endswith("TestCase") for base in bases):
            for name in dict.fromkeys(name for member in family for name in functions(member.body)):
                yield Found(f"{file}::{node.name}::{name}")


CALL = re.compile(r"(?<![\w$.])(describe|suite|it|test)((?:\.\w+)*)\s*(?=[(`<])")
LINE_CALL = re.compile(r"^[ \t]*(?=(?:it|test)(?:\.\w+)*\()", re.MULTILINE)
PLAIN = {".only", ".skip", ".fixme", ".fail", ".fails", ".concurrent", ".sequential", ".serial", ".parallel", ".todo"}
TABLES = {".each", ".for", ".runIf", ".skipIf"}
"""Modifiers that are called themselves before the call with the title."""
ANNOTATIONS = {".skip", ".fail", ".fixme", ".only"}
"""Playwright calls these inside a test as well, with a condition in place of a title."""
BEFORE_REGEX = {"return", "typeof", "case", "of", "in", "do", "else", "await", "yield", "void", "delete", "throw"}
REGEX = re.compile(r"/(?![*/>])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
SPACE = re.compile(r"(?:\s|//[^\n]*\n|/\*.*?\*/)*", re.DOTALL)
IDENTIFIER = re.compile(r"[\w$]*")
VALUE = re.compile(r"\$\{[^}]*\}")


class Title(NamedTuple):
    text: str
    """As the source spells it; the first identifier of the expression for a computed title."""
    computed: bool = False


def string_end(source: str, at: int) -> int:
    """The end of the string at `at`; a quote without a partner in its line is text of JSX or of a regex."""
    end = at + 1
    while end < len(source) and source[end] != "\n":
        if source[end] == source[at]:
            return end + 1
        end += 2 if source[end] == "\\" else 1
    return at + 1


def template_end(source: str, at: int) -> int:
    end = at + 1
    while end < len(source):
        if source[end] == "`":
            return end + 1
        if source.startswith("${", end):
            end = bracket_end(source, end + 1)
        else:
            end += 2 if source[end] == "\\" else 1
    raise SourceError(f"line {line(source, at)}: a template without an end")


def line(source: str, at: int) -> int:
    return source.count("\n", 0, at) + 1


def token_end(source: str, at: int, before: int) -> int:
    """The end of the string, template, comment or regex at `at`, `at` itself for anything else. `before` is the last
    character of the code before it, which tells a regex from a division."""
    char = source[at]
    if char in "'\"":
        return string_end(source, at)
    if char == "`":
        return template_end(source, at)
    if char != "/":
        return at
    for start, stop in (("//", "\n"), ("/*", "*/")):
        if source.startswith(start, at):
            end = source.find(stop, at + 2)
            return len(source) if end < 0 else end + (len(stop) if stop == "*/" else 0)
    code = source[max(0, before - 10) : before + 1]
    word = re.search(r"[\w$]+$", code)
    operand = word.group() not in BEFORE_REGEX if word else code.endswith((")", "]", "}", "<"))
    regex = None if operand else REGEX.match(source, at)
    return regex.end() if regex else at


def code(source: str, at: int = 0) -> Iterator[int]:
    """The positions of the characters of code from `at` on, without strings, templates, comments and regexes."""
    before = at
    while at < len(source):
        end = token_end(source, at, before)
        if end > at:
            if not source.startswith(("//", "/*"), at):
                before = end - 1
            at = end
            continue
        if not source[at].isspace():
            before = at
        yield at
        at += 1


def bracket_end(source: str, at: int) -> int:
    """The end of the bracket that opens at `at`."""
    depth = 0
    for place in code(source, at):
        depth += (source[place] in "([{") - (source[place] in ")]}")
        if depth == 0:
            return place + 1
    raise SourceError(f"line {line(source, at)}: a bracket without an end")


def skip_space(source: str, at: int) -> int:
    found = SPACE.match(source, at)
    assert found is not None  # it matches the empty text as well
    return found.end()


def title(source: str, at: int) -> Title:
    """The title of the call whose bracket opens at `at`: strings and templates, also added up."""
    start = at = skip_space(source, at + 1)
    text = ""
    while source[at : at + 1] in ("'", '"', "`"):
        end = token_end(source, at, at)
        text += re.sub(r"\\(.)", r"\1", source[at + 1 : end - 1])
        at = skip_space(source, end)
        if source[at : at + 1] in (",", ")"):
            return Title(text)
        if source[at : at + 1] != "+":
            break
        at = skip_space(source, at + 1)
    name = IDENTIFIER.match(source, start)
    return Title(name.group() if name else "", computed=True)


def outline(source: str) -> tuple[dict[int, re.Match[str]], dict[int, int]]:
    """The calls of `CALL` in the code by their place, and the end of every bracket by its start."""
    places: set[int] = set()
    ends: dict[int, int] = {}
    opened: list[int] = []
    for place in code(source):
        places.add(place)
        if source[place] in "([{":
            opened.append(place)
        elif source[place] in ")]}" and opened:
            ends[opened.pop()] = place + 1
    if opened:
        raise SourceError(f"line {line(source, opened[-1])}: a bracket without an end")
    calls = {call.start(): call for call in CALL.finditer(source) if call.start() in places}
    for found in LINE_CALL.finditer(source):
        if found.end() not in calls:
            raise SourceError(f"line {line(source, found.end())}: a test inside of a string or comment")
    return calls, ends


def title_bracket(source: str, call: re.Match[str], table: bool, ends: Mapping[int, int]) -> int | None:
    """The bracket before the title of `call`, behind its type and its table; None for a call without one."""
    bracket = call.end()
    if source[bracket] == "<":
        bracket = source.find("(", bracket)
    if table:
        bracket = template_end(source, bracket) if source[bracket] == "`" else ends[bracket]
        bracket = skip_space(source, bracket)
    return bracket if source[bracket : bracket + 1] == "(" else None


def scan(source: str) -> Iterator[tuple[Title, ...]]:
    """The titles of every test of a Vitest or Playwright file, from its outermost `describe` to its own."""
    calls, ends = outline(source)
    open_groups: list[tuple[int, Title]] = []
    test_end = 0
    for at, call in sorted(calls.items()):
        if at < test_end:
            continue  # a test holds no other one: a function of its own with such a name, or an annotation
        while open_groups and at >= open_groups[-1][0]:
            open_groups.pop()
        modifiers = set(re.findall(r"\.\w+", call.group(2)))
        group = call.group(1) in ("describe", "suite") or ".describe" in modifiers
        modifiers.discard(".describe")
        if not modifiers <= PLAIN | TABLES:
            continue  # `test.step`, `test.use`, `test.beforeEach` and the like
        bracket = title_bracket(source, call, bool(modifiers & TABLES), ends)
        if bracket is None:
            continue
        name = title(source, bracket)
        if name.computed and modifiers & ANNOTATIONS:
            continue
        if group:
            open_groups.append((ends[bracket], name))
        else:
            test_end = ends[bracket]
            yield (*(outer for _end, outer in open_groups), name)


def vitest_tests(source: str, file: str) -> Iterator[Found]:
    for titles in scan(source):
        yield found_of(file, titles, any(name.computed for name in titles))


def playwright_tests(source: str, file: str) -> Iterator[Found]:
    for titles in scan(source):
        yield found_of(file, titles, any(name.computed or VALUE.search(name.text) for name in titles))


def found_of(file: str, titles: Sequence[Title], pattern: bool) -> Found:
    spelled = " > ".join([file, *(name.text for name in titles)])
    if not pattern:
        return Found(spelled)
    parts = [".+" if name.computed else ".*".join(map(re.escape, VALUE.split(name.text))) for name in titles]
    shown = " > ".join([file, *(f"<{name.text}>" if name.computed else name.text for name in titles)])
    stand_in = spelled if any(name.computed for name in titles) else ""
    return Found(shown, re.compile(" > ".join([re.escape(file), *parts]), re.DOTALL), stand_in)


FINDERS = {"pytest": pytest_tests, "vitest": vitest_tests, "playwright": playwright_tests}
