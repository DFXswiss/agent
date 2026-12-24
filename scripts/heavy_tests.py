"""Which tests are heavy, and which tests the source holds: read from `tests/platform/heavy-suites.json`.

`tests/platform/heavy-suites.json` is the one definition of the heavy suites. `scripts/last_test_results.py` and
`scripts/heavy_results_check.py` load this module; every other list of the suites is held to the definition by
`tests/platform/test_heavy_results_check.py`.

A row of `docs/platform/test-results.csv` belongs to the light tests (`light`: path prefixes, and the tests of
`tests/platform/light-consistency.json`) or to the heavy suite with the longest path of `rows` that fits. A path that
ends with `/` is a directory, any other one is exactly that file. The tests below the paths of `outside` are in no
suite, because no heavy suite runs them (`make platform-e2e` runs those of the harness of `e2e/platform`): a person may
enter their results, and no fresh pass of them is needed.

`tests_of` finds the tests in the source without running or importing anything, so it needs no dependency:

- pytest: the syntax tree. Module functions `test*`, and the methods `test*` of classes `Test*` and of subclasses of
  `TestCase`, with those they inherit from a class of the same file. A test imported from another file is not seen.
- Vitest and Playwright: the calls of `describe`, `it` and `test` with the titles they spell (`scan`). Vitest names a
  title with a placeholder by its spelling, as `vitest list` does; Playwright only knows the finished title.

A check of a heavy suite that is no test (the build, the lint, a coverage gate) has a row as well, one per job the
definition names under `jobs` of its suite: `job::<suite>/<job>`, the job with the name GitHub shows.

A title the source does not spell out (`it(check.name, ...)`, a Playwright title with `${...}`) is a pattern: at least
one row must fit it, and every row that fits is judged. So a value that is new in the data of such a title is not
noticed as missing, and neither is a second test of the same name: both are cases of one row. A test that code of
another file registers is not seen; the row its run writes is one without a test, so the check says so. A file this
module cannot read for certain is named as unreadable, never passed over: so is one with a form of a test it does not
follow, such as a test inside of an `if` or `try` of a pytest file, `it` with `.each` on the next line, a skipped test
with a computed title, or a test under another name than `it` or `test`.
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
JOB = "job::"
"""What the row of a job starts with."""
LIGHT = "light"
"""What `Definition.suite_of` answers for a light test."""
OUTSIDE = "outside"
"""What it answers for a test below a path of `outside`."""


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
    jobs: tuple[str, ...]
    """The jobs of the workflow whose result no test row holds, by the names GitHub shows."""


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
    """Directories with tests that no heavy suite runs, each with its reason."""
    skipped: Mapping[str, str]
    """Tests no suite can run, each with its reason."""

    def suite_of(self, row: str) -> str | None:
        """The heavy suite of a row, `LIGHT` or `OUTSIDE` for one in no suite, None for a row nothing claims."""
        if row.startswith(JOB):
            name = row.removeprefix(JOB).partition("/")[0]
            return name if name in {suite.name for suite in self.suites} else None
        file = file_of(row)
        if fitting(file, self.light_rows) or any(name in self.light_tests for name in names_of(row)):
            return LIGHT
        claims = [(length, suite.name) for suite in self.suites if (length := fitting(file, suite.rows))]
        if claims:
            return max(claims)[1]
        return OUTSIDE if fitting(file, self.outside) else None

    def job_rows(self) -> list[str]:
        return [f"{JOB}{suite.name}/{job}" for suite in self.suites for job in suite.jobs]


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
                    jobs=() if suite["jobs"] == [] else texts(suite["jobs"], f"jobs of {suite['name']}"),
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
    root: Path
    tests: list[Found]
    unreadable: dict[str, str]

    def has_file(self, row: str) -> bool:
        """Whether the test file of a row still exists."""
        return (self.root / file_of(row)).is_file()


def tests_of(root: Path, definition: Definition) -> Inventory:
    """Every test of the source and every job with a row, and why a file is not readable. An `OSError` is no fact about
    a file and goes to the caller; so does a source this module cannot follow to its end."""
    tests = [Found(row) for row in definition.job_rows()]
    unreadable: dict[str, str] = {}
    for kind, (top, patterns) in definition.discovery.items():
        for path in sorted({path for pattern in patterns for path in (root / top).rglob(pattern)}):
            file = path.relative_to(root).as_posix()
            try:
                tests.extend(FINDERS[kind](path.read_text(encoding="utf-8"), file))
            except (SourceError, SyntaxError, UnicodeDecodeError) as error:
                unreadable[file] = f"{type(error).__name__}: {error}"
            except RecursionError as error:
                why = "a class that inherits one of its own name, or too deep a nesting"
                raise SourceError(f"{file}: {why}") from error
    return Inventory(root, tests, unreadable)


def functions(nodes: Iterable[ast.AST]) -> Iterator[str]:
    for node in nodes:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test"):
            yield node.name


def conditional(node: ast.AST) -> Iterator[ast.stmt]:
    """The functions and classes a statement defines when it runs: those of an `if`, a `try`, a `with` or a loop."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield child
        elif isinstance(child, ast.stmt | ast.excepthandler | ast.match_case):
            yield from conditional(child)


def certain(body: Iterable[ast.stmt], nested: bool = False) -> None:
    """Refuses a test that pytest collects from another place than the body of the module or of a class of it."""
    for node in body:
        if isinstance(node, ast.ClassDef) and not nested:
            certain(node.body, nested=True)
        elif not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for inner in [node] if isinstance(node, ast.ClassDef) else conditional(node):
                members = inner.body if isinstance(inner, ast.ClassDef) else [inner]
                if any(functions(members)) or (isinstance(inner, ast.ClassDef) and inner.name.startswith("Test")):
                    raise SourceError(f"line {inner.lineno}: a test inside of another statement or class")


def pytest_tests(source: str, file: str) -> Iterator[Found]:
    body = ast.parse(source).body
    certain(body)
    classes = {node.name: node for node in body if isinstance(node, ast.ClassDef)}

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
WORD = re.compile(r"(?<![\w$.])(?:describe|suite|it|test)(?![\w$])")
STEP = re.compile(r"(?:\s|//[^\n]*\n|/\*.*?\*/)*\??\.(?:\s|//[^\n]*\n|/\*.*?\*/)*(\w+)", re.DOTALL)
"""One `.name` behind a word, also on the next line or behind a comment."""
PLAIN = {".only", ".skip", ".fixme", ".fail", ".fails", ".concurrent", ".sequential", ".serial", ".parallel", ".todo"}
TABLES = {".each", ".for", ".runIf", ".skipIf"}
"""Modifiers that are called themselves before the call with the title."""
HOOKS = {".beforeAll", ".beforeEach", ".afterAll", ".afterEach", ".step", ".use", ".configure", ".info", ".setTimeout"}
"""What `test` and `describe` offer besides tests, some of it with a title."""
ANNOTATIONS = {".skip", ".fail", ".fixme"}
"""Playwright calls these with a condition and a reason in place of a title and a body as well."""
ALIAS = re.compile(
    r"(?<![\w$.])(?:(?:describe|suite|it|test)\s+as\s+([\w$]+)"
    r"|([\w$]+)\s*(?::[^=;(){}]*)?=\s*(?:[\w$.]+\.extend\b"
    r"|(?:[^;=]*\?\s*)?(?:describe|suite|it|test)(?:\.\w+)*\s*(?![\w$.(<`])))"
)
"""Another name for a function that registers tests."""
NAMED_LIKE_ONE = re.compile(r"(?<![\w$.])[\w$]*(?:Test|It|_test|_it)(?![\w$])")
"""A name that says so, such as one of `test.extend` in another file."""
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
            if source[opened[-1]] + source[place] not in ("()", "[]", "{}"):
                raise SourceError(f"line {line(source, place)}: a bracket that closes another one")
            ends[opened.pop()] = place + 1
    if opened:
        raise SourceError(f"line {line(source, opened[-1])}: a bracket without an end")
    calls = {call.start(): call for call in CALL.finditer(source) if call.start() in places}
    other_forms(source, places, calls, ends)
    for found in LINE_CALL.finditer(source):
        if found.end() not in calls:
            raise SourceError(f"line {line(source, found.end())}: a test inside of a string or comment")
    return calls, ends


def other_forms(source: str, places: set[int], calls: Mapping[int, re.Match[str]], ends: Mapping[int, int]) -> None:
    """Refuses a file that calls `it` or `test` in a form `CALL` does not follow, or under another name."""
    for word in WORD.finditer(source):
        if word.start() not in places or word.start() in calls:
            continue
        at = word.end()
        steps: set[str] = set()
        while step := STEP.match(source, at):
            at = step.end()
            steps.add(f".{step.group(1)}")
        at = skip_space(source, at)
        if source[at : at + 1] == ")":  # `(slow ? it.skip : it)('title', ...)`
            at = skip_space(source, at + 1)
        called = source[at : at + 1] in ("(", "<", "`") or re.match(r"\?\.\(|\[\s*['\"]", source[at:])
        if called and steps <= PLAIN | TABLES | {".describe"}:
            raise SourceError(f"line {line(source, word.start())}: a call of {word.group()} in a form not followed")
    names = {name for found in ALIAS.finditer(source) if found.start() in places for name in found.groups() if name}
    names -= {"describe", "suite", "it", "test"}
    for name in sorted(names):
        for used in re.finditer(rf"(?<![\w$.]){re.escape(name)}((?:\.\w+)*)\s*[(<`]", source):
            modifiers = set(re.findall(r"\.\w+", used.group(1)))
            if used.start() in places and modifiers <= PLAIN | TABLES | {".describe"}:
                raise SourceError(f"line {line(source, used.start())}: a test under the name {name}")
    for used in NAMED_LIKE_ONE.finditer(source):
        bracket = skip_space(source, used.end())
        if used.start() in places and bracket in ends and like_a_test(source, bracket, ends):
            raise SourceError(f"line {line(source, used.start())}: a test under the name {used.group()}")


def arguments(source: str, bracket: int, ends: Mapping[int, int]) -> list[int]:
    """The start of every argument of the call whose bracket opens at `bracket`."""
    starts, inner = [skip_space(source, bracket + 1)], bracket
    for place in code(source, bracket + 1):
        if place >= ends[bracket] - 1:
            break
        if place >= inner and source[place] in "([{":
            inner = ends[place]
        elif place >= inner and source[place] == ",":
            starts.append(skip_space(source, place + 1))
    return [start for start in starts if start < ends[bracket] - 1]


def like_a_test(source: str, bracket: int, ends: Mapping[int, int]) -> bool:
    """A call with a spelled title and something to run."""
    given = arguments(source, bracket, ends)
    return source[bracket] == "(" and len(given) > 1 and source[given[0]] in "'\"`"


def title_bracket(source: str, call: re.Match[str], table: bool, ends: Mapping[int, int]) -> int:
    """The bracket before the title of `call`, behind its type and its table."""
    bracket = call.end()
    if source[bracket] == "<":
        end = source.find("(", bracket)
        kind = source[bracket:end].rstrip()
        if end < 0 or kind.count("<") != kind.count(">") or not kind.endswith(">"):
            raise SourceError(f"line {line(source, call.start())}: a test with a type not followed")
        bracket = end
    if table:
        bracket = template_end(source, bracket) if source[bracket] == "`" else ends[bracket]
        bracket = skip_space(source, bracket)
    if source[bracket : bracket + 1] != "(":
        raise SourceError(f"line {line(source, call.start())}: a test without a title")
    return bracket


def scan(source: str) -> Iterator[tuple[Title, ...]]:
    """The titles of every test of a Vitest or Playwright file, from its outermost `describe` to its own."""
    calls, ends = outline(source)
    open_groups: list[tuple[int, Title]] = []
    test_end = 0
    for at, call in sorted(calls.items()):
        modifiers = set(re.findall(r"\.\w+", call.group(2)))
        group = call.group(1) in ("describe", "suite") or ".describe" in modifiers
        modifiers.discard(".describe")
        if modifiers & HOOKS:
            continue
        if not modifiers <= PLAIN | TABLES:
            bracket = call.end()
            chained = bracket in ends and source[skip_space(source, ends[bracket]) :].startswith("(")
            if chained or (bracket in ends and like_a_test(source, bracket, ends)):
                raise SourceError(f"line {line(source, at)}: a test in a form not followed")
            continue  # a value of its own with such a name
        bracket = title_bracket(source, call, bool(modifiers & TABLES), ends)
        if at < test_end:
            # a test holds no other one: this is a function of its own with such a name, or an annotation; a real test
            # stands here only when brackets in a text of JSX made the one before it too long
            given = arguments(source, bracket, ends)
            reasoned = modifiers & ANNOTATIONS and len(given) > 1 and source[given[1]] in "'\"`"
            if modifiers & TABLES or (len(given) > 1 and not reasoned):
                raise SourceError(f"line {line(source, at)}: a test inside of a test")
            continue
        while open_groups and at >= open_groups[-1][0]:
            open_groups.pop()
        name = title(source, bracket)
        if name.computed and not group and modifiers & (ANNOTATIONS | {".only"}):
            given = arguments(source, bracket, ends)
            reasoned = len(given) < 2 or source[given[1]] in "'\"`"
            if call.group(1) == "test" and ".only" not in modifiers and reasoned:
                continue  # `test.skip(phone, 'why')` of Playwright
            raise SourceError(f"line {line(source, at)}: a skipped or single test with a computed title")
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
