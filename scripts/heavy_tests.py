"""Which heavy test runs there are, and which tests the source holds: read from `tests/platform/heavy-suites.json`.

`tests/platform/heavy-suites.json` is the one definition of the heavy test runs. `scripts/last_test_results.py` and
`scripts/heavy_results_check.py` load this module; every other list of the suites is held to the definition by
`tests/platform/test_heavy_results_check.py`.

    python3 scripts/heavy_tests.py            the names of the runs
    python3 scripts/heavy_tests.py <run>      the commands that start the run, from the repository

A run (`runs`) has a fixed name, the paths of its tests and a kind (`kinds`), which holds the start commands and the
suite (`suites`) it belongs to. No workflow runs a suite (ADR-4554): the runs start outside the CI, in the hub's nightly
measuring run and with `due_tests.py run` beside this file. A heavy test belongs to the run with the longest path that
fits, so to exactly one. A path that ends with `/` is a directory, one that ends with `*` the start of a name, any other
one is exactly that file or that test (`<file>::<test>`).

A change touches a run (`touched`) with one of its test files, or with code of its topic. `code` names for a directory
of the source the directories its tests lie in: a source file belongs to the run that would hold a test of the same path
and name there (`src/agent_hub/tasks/query.py` to the one of `tests/platform/hub/tasks/test_query.py`). A single file of
the source may have an entry of its own, for a file whose topic its path does not tell (`src/agent_guest/ogg.py`): it
names one test file of each run whose tests import that file, and the file belongs to these runs.
`tests/platform/test_heavy_results_check.py` holds these entries to the imports. What only the directory itself would
hold, or no entry of `code` names, is a central file and touches no run.

The commands write their reports to `{out}`. `needs` of a kind is what its runs cannot start without: a variable of the
environment (upper case), a path of the checkout (with a `/`) or a program. `alone` says what a run would share with the
others of the same text, so that they never run at once on one machine (`due_tests.py` beside this file). A kind with a
`job` has no tests but a check without a report (the build and the lint, a coverage gate): the result of its run is
whether all of its commands passed; `job` is the name of that check within its suite.

The light tests (`light`: path prefixes, and the tests of `tests/platform/light-consistency.json`) belong to no run. The
tests below the paths of `outside` neither, because no heavy suite runs them (`make platform-e2e` runs those of the
harness of `e2e/platform`).

`tests_of` finds the tests in the source without running or importing anything, so it needs no dependency:

- pytest: the syntax tree. Module functions `test*`, and the methods `test*` of classes `Test*` and of subclasses of
  `TestCase`, with those they inherit from a class of the same file.
- Vitest and Playwright: the calls of `describe`, `it` and `test` with the titles they spell (`scan`). Vitest names a
  title with a placeholder by its spelling, as `vitest list` does; Playwright only knows the finished title.

A title the source does not spell out (`it(check.name, ...)`, a Playwright title with `${...}`) is a pattern: at least
one row must fit it, and every row that fits is judged. So a value that is new in the data of such a title is not
noticed as missing, and neither is a second test of the same name: both are cases of one row. A test that code of
another file registers, or that a module imports through a third one, is not seen; the row its run writes is one without
a test, so the check says so then, but a run that skips it stays unnoticed.

A file with a form of a test this module knows of and does not follow is named as unreadable, never passed over:

- pytest: a test inside of an `if` or `try`, a name `test*` or `Test*` assigned from something else than a plain value,
  a test imported from another file of the tests (also one that stands there below an `if` or `try` or is assigned,
  and a subclass of `TestCase` of any name), and a class with tests that has a base from another file or under another
  name, also a base of its base.
- Vitest and Playwright: `it` or `test` used as a value (in a list, a condition, a bracket, an argument, a
  destructuring), bound with `.bind`, called as a member of another object or under another name, a namespace import or
  an `import()` of the runner, `mergeTests`, `.each` on the next line, a skipped test with a computed title, and a test
  behind an apostrophe in the text of JSX.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import json
import multiprocessing
import re
import shlex
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from fnmatch import fnmatchcase
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
DEFINITION = Path("tests/platform/heavy-suites.json")
SCHEMA = "heavy-suites/v2"
JOB = "job::"
"""What the name of a job starts with, where it stands for the test of its run."""
LIGHT = "light"
"""What `Definition.run_of` answers for a light test."""
OUTSIDE = "outside"
"""What it answers for a test below a path of `outside`."""


class DefinitionError(ValueError):
    """The definition of the heavy suites does not have its form."""


class SourceError(ValueError):
    """A test file whose tests cannot be told for certain."""


class Suite(NamedTuple):
    name: str


class Kind(NamedTuple):
    name: str
    suite: str
    discovery: str | None
    """The kind of `Definition.discovery` that finds its tests, None for a job."""
    job: str | None
    """The name of a check without a report, None for a run of tests."""
    directory: str
    """Where the commands start, below the repository."""
    commands: tuple[str, ...]
    needs: tuple[str, ...]
    alone: str | None


class Run(NamedTuple):
    name: str
    kind: str
    paths: tuple[str, ...]


class Discovery(NamedTuple):
    root: str
    files: tuple[str, ...]


class Definition(NamedTuple):
    max_age_hours: int
    suites: tuple[Suite, ...]
    kinds: Mapping[str, Kind]
    runs: tuple[Run, ...]
    owners: Mapping[str, str]
    """The run of every path."""
    discovery: Mapping[str, Discovery]
    light_rows: tuple[str, ...]
    light_list: str
    """The file `light_tests` comes from."""
    light_tests: frozenset[str]
    """Files and pytest node IDs of `tests/platform/light-consistency.json`, relative to the repository."""
    outside: Mapping[str, str]
    """Directories with tests that no heavy suite runs, each with its reason."""
    skipped: Mapping[str, str]
    """Tests no suite can run, each with its reason."""
    code: Mapping[str, tuple[str, ...]]
    """The directories of the tests of each directory of the source, and the test files of a single source file."""

    def run_of(self, test: str) -> str | None:
        """The run of a test, `LIGHT` or `OUTSIDE` for one in no run, None for a test nothing claims."""
        if test.startswith(JOB):
            return self.job_rows().get(test)
        file, names = file_of(test), list(names_of(test))
        if fitting(file, self.light_rows) or any(name in self.light_tests for name in names):
            return LIGHT
        if claimed := self.claim(names):
            return claimed[1]
        return OUTSIDE if fitting(file, self.outside) else None

    def claim(self, names: Sequence[str]) -> tuple[str, str] | None:
        """The longest path of a run that fits the last of `names` (`names_of`), without its `*`, and that run."""
        full = names[-1]
        for end in range(len(full), 0, -1):
            path = full[:end]
            whole = path[-1] == "/" or path in names
            if claimed := self.owners.get(f"{path}*") or (self.owners.get(path) if whole else None):
                return path, claimed
        return None

    def job_rows(self) -> dict[str, str]:
        """The run of each job that is one, by `job::<suite>/<job>`."""
        kinds = {run.name: self.kinds[run.kind] for run in self.runs}
        return {f"{JOB}{kind.suite}/{kind.job}": name for name, kind in kinds.items() if kind.job}


def file_of(row: str) -> str:
    return re.split(r"::| > ", row, maxsplit=1)[0]


def names_of(row: str) -> Iterator[str]:
    """The file of a row and, for pytest, its class and itself: what a light list may name."""
    parts = [file_of(row)] if " > " in row else row.split("::")
    for count in range(1, len(parts) + 1):
        yield "::".join(parts[:count])


def fitting(file: str, paths: Iterable[str]) -> bool:
    """Whether one of `paths`, a file or a directory with `/` at its end, covers `file`."""
    return any(path == file or (path[-1] == "/" and file.startswith(path)) for path in paths)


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


FORMER = ("workflow", "called_by", "check")
"""Keys of a suite that named what the CI ran of it. Nothing runs a suite there any more (ADR-4554), so each is null;
they stand in the definition because the release gate of a commit from before that reads it with its own copy of this
module, which asks for them."""
KEYS = {
    "the definition": {
        "schema",
        "max_age_hours",
        "suites",
        "kinds",
        "runs",
        "discovery",
        "light",
        "outside",
        "skipped",
        "code",
    },
    "a suite": {"name", *FORMER},
    "a kind": {"name", "suite", "discovery", "job", "directory", "commands", "needs", "alone"},
    "a run": {"name", "kind", "paths"},
    "a discovery": {"root", "files"},
    "light": {"rows", "list"},
    "outside": {"rows", "reason"},
    "skipped": {"tests", "reason"},
}
MAX_AGE_HOURS = 24 * 366
"""More than any use of the check, and few enough hours for every calculation with dates."""


def known_keys(data: Any) -> None:
    """A key nobody reads is a wish that has no effect, for example a misspelled one."""
    parts = [("the definition", data), ("light", data["light"])]
    parts += [(f"a {part}", entry) for part in ("suite", "kind", "run") for entry in data[f"{part}s"]]
    parts += [("a discovery", place) for place in data["discovery"].values()]
    parts += [(name, entry) for name in ("outside", "skipped") for entry in data[name]]
    for what, part in parts:
        if unknown := sorted(part.keys() - KEYS[what]):
            raise DefinitionError(f"{DEFINITION}: {what} has the unknown key {unknown[0]!r}")


def whole(data: Mapping[str, Any], key: str) -> int:
    value = data[key]
    if type(value) is not int:
        raise DefinitionError(f"{DEFINITION}: {key} is no whole number")
    return value


def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """An object of the definition: of a key written twice JSON takes the last one, and a reader sees the first."""
    found = dict(pairs)
    if len(found) != len(pairs):
        names = [name for name, _value in pairs]
        twice = next(name for name in names if names.count(name) > 1)
        raise DefinitionError(f"{DEFINITION}: the key {twice!r} is written twice in one object of it or of its list")
    return found


def load(root: Path) -> Definition:
    """The definition of the repository `root`; `DefinitionError` for one out of its form."""
    try:
        data = json.loads((root / DEFINITION).read_text(encoding="utf-8"), object_pairs_hook=once)
        if data["schema"] != SCHEMA:
            raise DefinitionError(f"{DEFINITION}: schema {data['schema']!r} is not {SCHEMA!r}")
        known_keys(data)
        if named := [suite["name"] for suite in data["suites"] for key in FORMER if suite.get(key) is not None]:
            raise DefinitionError(f"{DEFINITION}: {named[0]}: no workflow and no check of the CI runs a heavy suite")
        light = json.loads((root / data["light"]["list"]).read_text(encoding="utf-8"), object_pairs_hook=once)
        definition = Definition(
            max_age_hours=whole(data, "max_age_hours"),
            suites=tuple(Suite(suite["name"]) for suite in data["suites"]),
            kinds={
                kind["name"]: Kind(
                    name=kind["name"],
                    suite=kind["suite"],
                    discovery=kind["discovery"],
                    job=kind["job"],
                    directory=kind["directory"],
                    commands=texts(kind["commands"], f"commands of {kind['name']}"),
                    needs=texts(kind["needs"], f"needs of {kind['name']}") if kind.get("needs") else (),
                    alone=kind.get("alone"),
                )
                for kind in data["kinds"]
            },
            runs=tuple(
                Run(
                    run["name"],
                    run["kind"],
                    () if run["paths"] == [] else texts(run["paths"], f"paths of {run['name']}"),
                )
                for run in data["runs"]
            ),
            owners={path: run["name"] for run in data["runs"] for path in run["paths"]},
            discovery={
                kind: Discovery(entry["root"], texts(entry["files"], f"files of {kind}"))
                for kind, entry in data["discovery"].items()
            },
            light_rows=texts(data["light"]["rows"], "rows of light"),
            light_list=data["light"]["list"],
            light_tests=frozenset(
                [*texts(light["platform"], "platform"), *(f"web/{test}" for test in texts(light["web"], "web"))]
            ),
            outside=reasons(data["outside"], "rows"),
            skipped=reasons(data["skipped"], "tests"),
            code={source: texts(tests, f"code of {source}") for source, tests in data.get("code", {}).items()},
        )
    except (KeyError, TypeError, AttributeError, RecursionError) as error:
        raise DefinitionError(f"{DEFINITION}: {type(error).__name__}: {error}") from error
    if not 1 <= definition.max_age_hours <= MAX_AGE_HOURS:
        raise DefinitionError(f"{DEFINITION}: max_age_hours is more than {MAX_AGE_HOURS} or less than 1")
    if jobs := [name for name in definition.skipped if name.startswith(JOB)]:
        raise DefinitionError(f"{DEFINITION}: {jobs[0]} is a job, and no job is a listed skip")
    if len(definition.kinds) != len(data["kinds"]):
        raise DefinitionError(f"{DEFINITION}: two kinds have one name")
    agrees(definition)
    return definition


def agrees(definition: Definition) -> None:
    """Refuses a definition whose parts do not fit each other, or that gives a test to two runs."""
    suites = {suite.name for suite in definition.suites}
    if len(suites) != len(definition.suites):
        raise DefinitionError(f"{DEFINITION}: two suites have one name")
    for kind in definition.kinds.values():
        if kind.suite not in suites:
            raise DefinitionError(f"{DEFINITION}: {kind.name}: no suite {kind.suite!r}")
        if kind.job is None and kind.discovery not in {"pytest", *WEB_FINDERS} & definition.discovery.keys():
            raise DefinitionError(f"{DEFINITION}: {kind.name}: no discovery {kind.discovery!r}")
    names = [run.name for run in definition.runs]
    if not names or len(set(names)) != len(names) or {LIGHT, OUTSIDE, ""} & set(names):
        raise DefinitionError(f"{DEFINITION}: the runs have no names of their own")
    for run in definition.runs:
        if run.kind not in definition.kinds:
            raise DefinitionError(f"{DEFINITION}: {run.name}: no kind {run.kind!r}")
        if bool(run.paths) == bool(definition.kinds[run.kind].job):
            raise DefinitionError(f"{DEFINITION}: {run.name}: a run has either paths or a job")
    paths = [path for run in definition.runs for path in run.paths]
    if twice := sorted({path for path in paths if paths.count(path) > 1}):
        raise DefinitionError(f"{DEFINITION}: {twice[0]} is the path of two runs")
    jobs = [(kind.suite, kind.job) for run in definition.runs if (kind := definition.kinds[run.kind]).job]
    if len(set(jobs)) != len(jobs):
        raise DefinitionError(f"{DEFINITION}: a job is two runs")


class Found(NamedTuple):
    """A test of the source: its row, or a pattern where the source does not spell the name out."""

    name: str
    pattern: re.Pattern[str] | None = None
    stand_in: str = ""
    """The row `vitest list` writes for a computed title, the name of its variable: no test, and no run fills it."""

    def fits(self, row: str) -> bool:
        if self.pattern is None:
            return row == self.name
        return row != self.stand_in and self.pattern.fullmatch(row) is not None


class Inventory(NamedTuple):
    root: Path
    tests: list[Found]
    unreadable: dict[str, str]


def sources(root: Path, definition: Definition) -> Iterator[tuple[str, Path]]:
    """Every test file of the definition with its kind."""
    for kind, (top, patterns) in definition.discovery.items():
        for path in sorted({path for pattern in patterns for path in (root / top).rglob(pattern)}):
            yield kind, path


def tests_of(root: Path, definition: Definition, processes: int = 1) -> Inventory:  # noqa: PT028 - no test of pytest
    """Every test of the source and every job that is a run, and why a file is not readable. An `OSError` is no fact
    about a file and goes to the caller; so does a source this module cannot follow to its end. With several
    `processes` each reads its share of the files, and the answer is the same."""
    files = list(sources(root, definition))
    count = processes if len(files) >= MANY else 1
    read: list[tuple[list[Found], str]] = [([], "")] * len(files)
    others: list[tuple[BaseProcess, Connection]] = []
    for number in range(1, count):
        others.append(started(root, files[number::count], [answer for _process, answer in others]))
    read[::count] = tests_in(root, files[::count])
    for number, (process, answer) in enumerate(others, start=1):
        try:
            read[number::count] = [([unpacked(*test) for test in tests], why) for tests, why in answer.recv()]
        except (EOFError, OSError):
            # it broke, before its answer or within it: this process reads the files and meets the same error, or none
            read[number::count] = tests_in(root, files[number::count])
        process.join()
    tests = [Found(row) for row in definition.job_rows()]
    unreadable: dict[str, str] = {}
    for (_kind, path), (found, why) in zip(files, read, strict=True):
        tests.extend(found)
        if why:
            unreadable[path.relative_to(root).as_posix()] = why
    return Inventory(root, tests, unreadable)


MANY = 200
"""From how many files on several processes read them; one process alone reads fewer in about half a second."""


def tests_in(root: Path, files: Iterable[tuple[str, Path]]) -> list[tuple[list[Found], str]]:
    """The tests of each of these files in their order, and why it is not readable, empty for one that is."""
    read: list[tuple[list[Found], str]] = []
    for kind, path in files:
        file = path.relative_to(root).as_posix()
        tests: list[Found] = []
        why = ""
        try:
            source = path.read_text(encoding="utf-8")
            tests.extend(pytest_tests(source, file, root) if kind == "pytest" else WEB_FINDERS[kind](source, file))
        except (SourceError, SyntaxError, UnicodeDecodeError) as error:
            why = f"{type(error).__name__}: {error}"
        except RecursionError as error:
            deep = "a class that inherits one of its own name, or too deep a nesting"
            raise SourceError(f"{file}: {deep}") from error
        read.append((tests, why))
    return read


def started(root: Path, files: list[tuple[str, Path]], answers: Iterable[Connection]) -> tuple[BaseProcess, Connection]:
    """A process that reads these files, and the end of a pipe its answer comes from; the pipe ends without one when
    the process breaks. It is a copy of this one (`fork`), since a new Python would not find this module by its name;
    for the same reason the answer holds plain values alone. The copy closes its ends of the `answers`, its own and
    those of the processes before it, so each ends when the process that reads them is gone."""
    context = multiprocessing.get_context("fork")
    answer, sender = context.Pipe(duplex=False)

    def work() -> None:
        with contextlib.suppress(Exception):
            for inherited in (*answers, answer):
                inherited.close()
            sender.send([([packed(test) for test in tests], why) for tests, why in tests_in(root, files)])

    process = context.Process(target=work, daemon=True)
    process.start()
    sender.close()
    return process, answer


def packed(test: Found) -> tuple[str, str | None, str]:
    return test.name, None if test.pattern is None else test.pattern.pattern, test.stand_in


def unpacked(name: str, pattern: str | None, stand_in: str) -> Found:
    return Found(name, None if pattern is None else re.compile(pattern, re.DOTALL), stand_in)


class Touched(NamedTuple):
    runs: dict[str, list[str]]
    """The files that touch each run."""
    central: list[str]
    """The files that belong to no topic; texts are none of them."""


def mirrored(path: str) -> str:
    """The test file of a source file of the same path: `a/b_c.py` has `a/test_b_c.py`, `a/BoardRow.tsx` has
    `a/board-row.test.ts`."""
    directory, slash, name = path.rpartition("/")
    stem = name.partition(".")[0]
    if name.endswith(".py"):
        return f"{directory}{slash}test_{stem}.py"
    return f"{directory}{slash}{re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '-', stem).lower()}.test.ts"


def runs_of_file(definition: Definition, file: str) -> set[str]:
    """The runs a test file holds tests of; none for a light one and for one no suite runs."""
    parts = {run.name for run in definition.runs for path in run.paths if path.startswith(f"{file}::")}
    owner = definition.run_of(file)
    return parts | ({owner} if owner and owner not in (LIGHT, OUTSIDE) else set())


def touched(definition: Definition, files: Iterable[str]) -> Touched:
    """The runs a change of these files touches, by the files alone: an import across topics does not count."""
    runs: dict[str, list[str]] = {}
    central = []
    for file in files:
        if file.endswith(".md") or file.startswith("docs/"):
            continue
        places = [place for place in definition.discovery.values() if file.startswith(place.root)]
        if any(fnmatchcase(file.rpartition("/")[2], pattern) for place in places for pattern in place.files):
            found = runs_of_file(definition, file)
        elif file in definition.code:
            found = {name for test in definition.code[file] for name in runs_of_file(definition, test)}
        else:
            tops = (source for source in definition.code if source[-1] == "/" and file.startswith(source))
            top = max(tops, key=len, default="")
            paths = [(root, root + mirrored(file.removeprefix(top))) for root in definition.code.get(top, ())]
            claims = [(root, definition.claim([path])) for root, path in paths]
            found = {claim[1] for root, claim in claims if claim and len(claim[0]) > len(root)}
            if not found:
                central.append(file)
        for name in found:
            runs.setdefault(name, []).append(file)
    return Touched(runs, central)


LEAVE_OUT = ("-p", "scripts.leave_out")
"""The pytest plugin beside this file, as `python -m pytest` loads it from the repository."""


def commands(definition: Definition, inventory: Inventory, name: str, out: str = ".") -> list[str]:
    """The commands that start the run `name`, from the repository, with their reports in the directory `out`. They name
    its test files, and of a file it shares with another run the tests its paths name. Where the paths of another run of
    the same kind name the tests, this run starts the whole file and leaves out exactly those (`LEAVE_OUT`): they would
    turn it red as well, and a test the inventory cannot see, such as one made by a call, runs here."""
    [run] = [run for run in definition.runs if run.name == name]
    kind = definition.kinds[run.kind]
    files = {file_of(test.name) for test in inventory.tests if definition.run_of(test.name) == name}
    tests = [path for path in run.paths if "::" in path]
    files -= {file_of(test) for test in tests}
    others = [other for other in definition.runs if other.kind == run.kind and other.name != name]
    theirs = sorted(path for other in others for path in other.paths if "::" in path and file_of(path) in files)
    start = f"{kind.directory}/" if kind.directory else ""
    options = [*LEAVE_OUT, *(f"--leave-out={path.removeprefix(start)}" for path in theirs)] if theirs else []
    named = shlex.join([*options, *sorted(path.removeprefix(start) for path in (*files, *tests))])
    into = f"cd {kind.directory} && " if kind.directory else ""
    return [into + command.replace("{out}", shlex.quote(out)).replace("{paths}", named) for command in kind.commands]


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


PLAIN_VALUES = (
    ast.Constant,
    ast.JoinedStr,
    ast.List,
    ast.Tuple,
    ast.Set,
    ast.Dict,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.BinOp,
    ast.UnaryOp,
    ast.Compare,
)
"""Values that are no function and no class, whatever name they get."""


def assigned(body: Iterable[ast.stmt]) -> Iterator[tuple[str, ast.stmt, bool]]:
    """Every name a module or class assigns, also below an `if` or `try`, and whether its value is a plain one."""
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                plain = isinstance(target, ast.Name) and isinstance(node.value, PLAIN_VALUES)
                yield from ((part.id, node, plain) for part in ast.walk(target) if isinstance(part, ast.Name))
        yield from assigned(blocks(node))


def blocks(node: ast.AST) -> Iterator[ast.stmt]:
    """The statements inside of a statement: of a class, an `if`, a `try`, a `with`, a `match` or a loop."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.stmt):
            yield child
        elif isinstance(child, ast.excepthandler | ast.match_case):
            yield from blocks(child)


UNITTEST = {"TestCase", "IsolatedAsyncioTestCase"}


def certain_bases(body: Sequence[ast.stmt], classes: Mapping[str, ast.ClassDef], renamed: set[str]) -> None:
    """Refuses a class that may inherit tests this file does not show: from another file, or under another name."""
    harmless = {"object", *(f"unittest.{name}" for name in UNITTEST)}
    for node in body:
        if isinstance(node, ast.ImportFrom) and node.module == "unittest":
            harmless.update(alias.name for alias in node.names if alias.name in UNITTEST and alias.asname is None)

    def unseen(node: ast.ClassDef) -> Iterator[str]:
        """The bases of the class, and of its bases in this file, that this file does not show."""
        for base in map(ast.unparse, node.bases):
            if base in classes and base not in renamed:
                yield from unseen(classes[base])
            elif base not in harmless:
                yield base

    for node in classes.values():
        for base in unseen(node):
            if node.name.startswith("Test") or any(functions(node.body)) or re.search("Test|Case", base):
                raise SourceError(f"line {node.lineno}: the class {node.name} may inherit tests of {base}")


def statements(body: Iterable[ast.stmt], classes: bool = True) -> Iterator[ast.stmt]:
    """Every statement that runs when the module is imported, so none inside of a function; without `classes` none
    inside of a class either."""
    for node in body:
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) or (
            classes and isinstance(node, ast.ClassDef)
        ):
            yield from statements(blocks(node), classes)


def module_file(root: Path, file: str, node: ast.ImportFrom) -> Path | None:
    """The file of the module `node` of the test file `file` imports from; None for a package of its own, which the
    tests do not hold: a module of the source or of a dependency."""
    own = (root / file).parent
    parts = node.module.split(".") if node.module else []
    for start in [own.joinpath(*[".."] * (node.level - 1))] if node.level else [root, own]:
        place = start.joinpath(*parts)
        for found in (place.with_name(f"{place.name}.py"), place / "__init__.py"):
            if found.is_file():
                return found
    return None


class Offered(NamedTuple):
    """The names of a module that pytest collects where a test file imports them."""

    named: frozenset[str]
    """Under a name with `test` or `Test` in front: functions, classes with tests, and names assigned from something
    else than a plain value."""
    cases: frozenset[str]
    """Under every name: subclasses of `TestCase` with tests."""

    def collected(self, name: str, shown: str) -> bool:
        """Whether pytest collects what is imported as `name` and called `shown` there; `*` stands for everything."""
        if name == "*":
            return any(item.startswith(("test", "Test")) for item in self.named) or any(
                not item.startswith("_") for item in self.cases
            )
        return name in self.cases or (name in self.named and shown.startswith(("test", "Test")))


def unittest_names(nodes: Iterable[ast.stmt]) -> set[str]:
    """How a module may write the classes of `UNITTEST`, also under a name it imports them as."""
    found = {*UNITTEST, *(f"unittest.{name}" for name in UNITTEST)}
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module == "unittest":
            found.update(alias.asname for alias in node.names if alias.name in UNITTEST and alias.asname)
        elif isinstance(node, ast.Import):
            modules = [alias.asname for alias in node.names if alias.name == "unittest" and alias.asname]
            found.update(f"{module}.{name}" for module in modules for name in UNITTEST)
    return found


@functools.cache
def offered(source: str) -> Offered:
    """What the module `source` offers, whether it stands in its body or below an `if`, a `try`, a `with` or a loop.
    A class with a base from a third file counts as one with tests, and as a `TestCase` when that base is called so."""
    nodes = list(statements(ast.parse(source).body, classes=False))
    classes = {node.name: node for node in nodes if isinstance(node, ast.ClassDef)}
    plain_cases = unittest_names(nodes)
    named = {node.name for node in nodes if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}
    cases: set[str] = set()
    for name in classes:
        family = [name]
        outside: set[str] = set()
        for member in family:  # it grows by the bases of this file
            for base in map(ast.unparse, classes[member].bases):
                if base not in classes:
                    outside.add(base)
                elif base not in family:
                    family.append(base)
        unseen = outside - plain_cases - {"object"}
        if unseen or any(any(functions(classes[member].body)) for member in family):
            named.add(name)
            if outside & plain_cases or any(re.search("Test|Case", base) for base in unseen):
                cases.add(name)
    for node in nodes:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            names = {name for name, _node, plain in assigned([node]) if not plain}
            named |= names
            if isinstance(node.value, ast.Name) and node.value.id in cases:
                cases |= names
    return Offered(frozenset(named), frozenset(cases))


def certain_imports(body: Iterable[ast.stmt], file: str, root: Path) -> None:
    """Refuses a test of another file that pytest collects here as well, because this file imports it. A module, a
    class without tests and a name of the source or of a dependency (`TestClient`) are none."""
    for node in statements(body):
        if not isinstance(node, ast.ImportFrom):
            continue
        module = module_file(root, file, node)
        if module is None:
            continue
        found = offered(module.read_text(encoding="utf-8"))
        for alias in node.names:
            if found.collected(alias.name, alias.asname or alias.name):
                raise SourceError(f"line {node.lineno}: a test imported from another file ({alias.name})")


def pytest_tests(source: str, file: str, root: Path = ROOT) -> Iterator[Found]:
    body = ast.parse(source).body
    certain(body)
    certain_imports(body, file, root)
    classes = {node.name: node for node in body if isinstance(node, ast.ClassDef)}
    names = list(assigned(body))
    for name, node, plain in names:
        if name.startswith(("test", "Test")) and not plain:
            raise SourceError(f"line {node.lineno}: {name} may be a test under another name")
    certain_bases(body, classes, {name for name, _node, _plain in names})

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
    r"|([\w$]+)\s*(?::[^=;(){}]*)?=\s*(?:[\w$.]+\.extend\b|(?:[\w$]+\.)?mergeTests\b"
    r"|(?:[^;=]*\?\s*)?(?:describe|suite|it|test)(?:\.\w+)*\s*(?![\w$.(<`])))"
)
"""Another name for a function that registers tests."""
NAMED_LIKE_ONE = re.compile(r"(?<![\w$.])[\w$]*(?:Test|It|_test|_it)(?![\w$])")
"""A name that says so, such as one of `test.extend` in another file."""
RUNNERS = {"describe", "suite", "it", "test"}
IMPORT = re.compile(r"(?<![\w$.])(?:import|export)\b([^;'\"`()]*?)\bfrom\s*['\"]([^'\"\n]*)['\"]")
NAMESPACE = re.compile(r"\*\s*as\s")
LOADED = re.compile(r"(?<![\w$.])import\s*\(\s*['\"](?:vitest|@playwright/test)['\"]\s*\)(?!\s*\.\s*[A-Z])")
"""The runner loaded with `import()`; `import('@playwright/test').Page` is a type."""
DESTRUCTURED = re.compile(r"\{[^{}]*(?<![\w$.])(describe|suite|it|test)\s*:\s*[\w$]+[^{}]*\}\s*=(?![=>])")
"""`const { it: run } = ...`: a runner's function under another name."""
MEMBER = re.compile(
    r"(?:\.\s*(?:describe|suite|it|test)(?:Only|Skip)?|\[\s*['\"](?:describe|suite|it|test)['\"]\s*\])((?:\.\w+)*)\s*(?=[(`<])"
)
"""A runner's function as a member of another object: `v.it('...', f)`, `base.test('...', f)`."""
BOUND = {".bind", ".call", ".apply"}
MERGED = re.compile(r"(?<![\w$])mergeTests\s*\(")
KEPT_NAME = re.compile(r"(?:const|let|var)\s+(?:describe|suite|it|test)\s*(?::[^=;(){}]*)?=\s*(?:[\w$]+\.)?$")
"""An assignment that gives a runner's function a name this module reads."""
OWN_NAME = re.compile(
    r"(?:const|let|var)\s+(describe|suite|it|test)\s*(?::[^=;(){}]*)?="
    r"\s*(?:(?:[\w$]+\.)?(?:describe|suite|it|test)(?![\w$])|[\w$.]+\.extend\b|mergeTests\b)"
)
"""One of these names a file gives to a runner's function itself, beside those it imports."""
MEMBER_TARGET = re.compile(r"\.(?:describe|suite|it|test)(?:Only|Skip)?\s*=\s*$")
"""`RuleTester.it = it`: the tests it registers come from another file, and `MEMBER` finds a call of it here. Under
another name such a call would stay unseen."""
TAG_END = re.compile(r"</[\w>]")
"""The end of an element of JSX; a string that holds one and a test is no string but text behind an apostrophe."""
BEFORE_REGEX = {"return", "typeof", "case", "of", "in", "do", "else", "await", "yield", "void", "delete", "throw"}
BEFORE_STRING = {"from", "import", "as", "extends", "keyof", "satisfies", "is", "default"}
"""Words with a string right behind them, also without a space (`from'./a'`), next to those of `BEFORE_REGEX`."""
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
        word = re.search(r"[\w$]+$", source[max(0, at - 10) : at])
        if word and before == at - 1 and word.group() not in BEFORE_REGEX | BEFORE_STRING:
            return at + 1  # the apostrophe of a word in the text of JSX (`don't`)
        end = string_end(source, at)
        behind = before < at and (operand(source, before) or source[before] == ">")
        behind = behind and source[before - 1 : before + 1] != "=>"
        if (behind or TAG_END.search(source, at, end)) and CALL.search(source, at, end):
            raise SourceError(f"line {line(source, at)}: a test behind a quote that may be text")
        return end
    if char == "`":
        return template_end(source, at)
    if char != "/":
        return at
    for start, stop in (("//", "\n"), ("/*", "*/")):
        if source.startswith(start, at):
            end = source.find(stop, at + 2)
            return len(source) if end < 0 else end + (len(stop) if stop == "*/" else 0)
    regex = None if operand(source, before) else REGEX.match(source, at)
    return regex.end() if regex else at


def operand(source: str, before: int) -> bool:
    """Whether the code that ends at `before` is a value, behind which no string and no regex starts."""
    code = source[max(0, before - 10) : before + 1]
    word = re.search(r"[\w$]+$", code)
    return word.group() not in BEFORE_REGEX if word else code.endswith((")", "]", "}", "<"))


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


def as_values(source: str, places: set[int], calls: Mapping[int, re.Match[str]]) -> None:
    """Refuses a file that uses `it` or `test` as a value: what is done with it is not followed. A file that imports
    some of the names has the others as names of its own."""
    imports = [found for found in IMPORT.finditer(source) if found.start() in places]
    for found in imports:
        if found.group(2) in ("vitest", "@playwright/test") and NAMESPACE.search(found.group(1)):
            raise SourceError(f"line {line(source, found.start())}: a namespace import of the test runner")
    for form, what in ((LOADED, "the test runner loaded with import()"), (DESTRUCTURED, "a test under another name")):
        for found in form.finditer(source):
            if found.start() in places:
                raise SourceError(f"line {line(source, found.start())}: {what}")
    taken = {name for found in imports for name in re.findall(r"[\w$]+", found.group(1))} & RUNNERS
    if taken:
        taken |= {found.group(1) for found in OWN_NAME.finditer(source) if found.start() in places}
    for word in WORD.finditer(source):
        inside = any(found.start() <= word.start() < found.end() for found in imports)
        if word.start() not in places or word.start() in calls or inside or word.group() not in (taken or RUNNERS):
            continue
        at = word.end()
        steps: set[str] = set()
        while step := STEP.match(source, at):
            at = step.end()
            steps.add(f".{step.group(1)}")
        after = source[skip_space(source, at) :][:1]
        before = source[: word.start()].rstrip()
        name = re.search(r"[\w$]+$", before)
        key = after == ":" and before.endswith(("{", ","))
        declared = name is not None and name.group() not in BEFORE_REGEX - {"typeof"} | {"default"}
        if not steps <= PLAIN | TABLES | {".describe"} or key or declared or after in ("=", "(", "`", "<"):
            continue
        start = source[max(0, word.start() - 200) : word.start()]
        if not (KEPT_NAME.search(start) or MEMBER_TARGET.search(start)):
            raise SourceError(f"line {line(source, word.start())}: {word.group()} used as a value")


def members(source: str, places: set[int], calls: Mapping[int, re.Match[str]], ends: Mapping[int, int]) -> None:
    """Refuses a runner's function called as a member of another object, bound to one or merged under another name."""
    inside = {place for call in calls.values() for place in range(call.start(), call.end())}
    for found in MEMBER.finditer(source):
        steps = set(re.findall(r"\.\w+", found.group(1)))
        if found.start() in places and found.start() not in inside and steps <= PLAIN | TABLES | {".describe"}:
            bracket = found.end()
            # one argument alone is `regex.test(text)`
            if steps & TABLES or bracket not in ends or len(arguments(source, bracket, ends)) > 1:
                raise SourceError(f"line {line(source, found.start())}: a test of another object")
    for at, call in calls.items():
        if BOUND & set(re.findall(r"\.\w+", call.group(2))):
            raise SourceError(f"line {line(source, at)}: {call.group()} is not followed")
    for found in MERGED.finditer(source):
        if found.start() in places and not KEPT_NAME.search(source[max(0, found.start() - 200) : found.start()]):
            raise SourceError(f"line {line(source, found.start())}: mergeTests under another name than test")


def other_forms(source: str, places: set[int], calls: Mapping[int, re.Match[str]], ends: Mapping[int, int]) -> None:
    """Refuses a file that calls `it` or `test` in a form `CALL` does not follow, or under another name."""
    as_values(source, places, calls)
    members(source, places, calls, ends)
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
    names -= RUNNERS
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


def scan(source: str, annotations: bool = True) -> Iterator[tuple[Title, ...]]:
    """The titles of every test of a Vitest or Playwright file, from its outermost `describe` to its own. Only
    Playwright has `annotations`: `test.skip(condition, 'why')` is no test there."""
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
            reasoned = modifiers & ANNOTATIONS and len(given) == 2 and source[given[1]] in "'\"`"
            if modifiers & TABLES or (len(given) > 1 and not reasoned):
                raise SourceError(f"line {line(source, at)}: a test inside of a test")
            continue
        while open_groups and at >= open_groups[-1][0]:
            open_groups.pop()
        name = title(source, bracket)
        if name.computed and not group and modifiers & (ANNOTATIONS | {".only"}):
            given = arguments(source, bracket, ends)
            reasoned = len(given) < 2 or (len(given) == 2 and source[given[1]] in "'\"`")
            if annotations and call.group(1) == "test" and ".only" not in modifiers and reasoned:
                continue  # `test.skip(phone, 'why')` of Playwright
            raise SourceError(f"line {line(source, at)}: a skipped or single test with a computed title")
        if group:
            open_groups.append((ends[bracket], name))
        else:
            test_end = ends[bracket]
            yield (*(outer for _end, outer in open_groups), name)


def vitest_tests(source: str, file: str) -> Iterator[Found]:
    for titles in scan(source, annotations=False):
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


WEB_FINDERS = {"vitest": vitest_tests, "playwright": playwright_tests}


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Name the heavy test runs, or the commands that start one.")
    parser.add_argument("run", nargs="?", help="the name of a run")
    args = parser.parse_args(argv)
    try:
        definition = load(root)
        names = [run.name for run in definition.runs]
        if args.run is not None and args.run not in names:
            raise DefinitionError(f"no run {args.run!r} in {DEFINITION}")
        print(*(names if args.run is None else commands(definition, tests_of(root, definition), args.run)), sep="\n")
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
