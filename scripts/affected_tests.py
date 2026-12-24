"""The platform tests a change touches (HOT-43; `make platform-test-affected`, docs/platform/spec/07-testing.md
section 3).

After the base was merged into a pull request's branch, the merge lane runs these tests first and the full suite
(`make platform-ci`) only before the merge into the base: on 2026-12-01 every develop merge into #320 was followed by
the full suite (about 20 minutes), and the base moved again meanwhile.

`affected(paths)` maps changed paths to pytest targets:

- a test file or a file of a test directory (kit, `conftest.py`) -> that directory, or the nearest directory above it
  with tests for a helper directory without tests (`fakes/`, `data/`); a top-level test (`tests/platform/test_*.py`)
  -> itself (a deleted one -> nothing); any other file at the top of `tests/platform` (`conftest.py`, `pytest.ini`,
  `threadcheck.py`, data) -> the whole of `tests/platform`, since every test uses it;
- any file of `src/<package>/` -> the tests of the package (`PACKAGES`): its registries load its areas at run time, so
  an area reaches the others without an import; and the tests that read every source file of the package
  (`PACKAGE_READERS`: the migration tests for the hub and the runner, the image tests); a legacy module (`agent_cli`,
  `agent_core`) -> those readers only;
- `contracts/` -> the contract tests (`CONTRACT_TESTS`); the scripts that decide the run (`RUN_SCRIPTS`: the shard
  plugin and this selection) -> the whole of `tests/platform`; any other `scripts/<name>.py` -> the tests that name it;
- documentation, ADRs, the web client and the E2E suite need no platform test of their own here (the top-level
  tests below cover the documents; `make platform-web` covers the web client, and `make platform-test-affected` runs
  the release checks of its build, `make platform-web-check`, whenever `web/` changed);
- anything else (build files, configuration, workflows, an unknown package) -> the whole of `tests/platform`.

Beyond that, every changed path also selects:

- every test that uses a changed Python module, directly or through other modules (`dependents`, read from the
  `import` statements of `src/` and `tests/`; a source module selects its package's tests): a change to
  `agent_guest.attach` also selects the runner tests and the hub tests that import it;
- every test that names the changed file or a directory above it in a string of its code (`references`: a test reads a
  price list, the web screens or the contracts by their path, without an import; docstrings are citations, not
  reads), and the package of a source data file that names it (`ORIGIN.json` names the hub files the runner copies).

A file git reports as renamed counts with its old path too (`changed`): the tests that import the old module break.

The top-level tests (`tests/platform/test_*.py`: hygiene, documents, coverage configuration, import boundaries) always
belong to the selection: they are fast and check the repository as a whole. Without a `git` checkout or with an
unknown revision the selection is the whole of `tests/platform`.

`python scripts/affected_tests.py [SINCE]` prints the targets, one per line, for the files that differ between `SINCE`
(default `HEAD^1`, the branch before the merge commit at `HEAD`) and `HEAD`.

`plan(paths)` is what the platform suite of a pull request that changes code runs (`scripts/ci_plan.py` writes it as
the outputs of the job `plan` of `platform-runner.yml`): the platform targets and how many shards they need, the
changed platform modules whose coverage is gated and whether the Linux guest tests run. The shards are the fewest among
which the shard plugin's assignment by measured seconds (`tests/platform/shard_seconds/`, a file it lacks at the
plugin's default) keeps each within `SHARD_SECONDS`, a file above it dealt out in pieces by its tests (`split`, the
plugin's `PYTEST_SHARD_SPLIT`), at most `MAX_SHARDS`; also for the whole suite, whose count
`whole_suite_shards` computes on every run instead of a constant. The test files of `tests/platform/tool/realhub` are
no shard's: they run in the parts of the job `realhub` (`realhub_parts`, two workers each within `REALHUB_SECONDS`),
and the shards' count leaves them out. A manual run (`workflow_dispatch`, ADR-854) does
not select: there every suite runs in full. The legacy suite (`test.yml`) and the web client (`platform-web.yml`)
choose by the file list and the path filter of their own workflows.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import math
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from types import ModuleType
from typing import cast

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS = "tests/platform"
PACKAGES = {
    "agent_hub": "tests/platform/hub",
    "agent_runner": "tests/platform/runner",
    "agent_guest": "tests/platform/guest",
    "agent_doubles": "tests/platform/doubles",
    "agent_platform": "tests/platform/tool",
}
CONTRACT_TESTS = (
    "tests/platform/contracts",
    "tests/platform/guest/test_contract_version.py",
)
QUIET = ("docs/", "web/", "e2e/", "README.md", "KONZEPT.md", "CHANGELOG.md")
"""Prefixes whose changes need no target of their own (module docstring)."""
MODULE_ROOTS = ("scripts/probes/", "deploy/monitoring/", "scripts/", "src/")
"""The directories whose Python files are importable by their path below them (`sys.path` roots, mypy's
`mypy_path`), the longest first: `scripts/probes/probelib/stats.py` is `probelib.stats`."""
REGISTRIES = {
    "agent_hub": ("src/agent_hub/registry.py", "src/agent_hub/app.py"),
    "agent_runner": ("src/agent_runner/registry.py",),
    "agent_guest": ("src/agent_guest/registry.py",),
    "agent_platform": ("src/agent_platform/registry.py",),
}
"""The modules that load a package's areas by their names (`registry.discover`) or build the whole of it (`create_app`):
whatever uses them uses every area, without an import of the area (the agent tool's real-hub tests)."""
PACKAGE_READERS = {
    "tests/platform/migrations": ("agent_hub", "agent_runner"),
    "tests/platform/images": ("agent_platform", "agent_runner", "agent_guest", "agent_cli"),
}
"""Tests that read every source file of some packages (`test_positions.py`: no `SELECT *` in the hub's or runner's
code, ADR-504 section 4; `test_provisioning.py`: the third-party imports of the agent tool's import closure)."""
WHOLE_READ = ("contracts", "images")
"""Top-level directories that tests read as a whole by their bare name (module docstring, `references`)."""
DATA_SUFFIXES = (".json", ".md", ".txt", ".toml", ".yaml", ".yml", ".sql", ".sh", ".in")
"""Source files besides modules that can name other files (`ORIGIN.json` names the hub files the runner copies)."""
DATA_LIMIT = 1_000_000
SHARD_SECONDS = 180.0
"""The measured worker-seconds of `tests/platform/shard_seconds/` (under coverage, `scripts/pytest_shard.py`) one
platform shard may hold: 90 per worker of `SHARD_WORKERS`, as many as each of the four workers of a shard held when the
figures below were measured (360 per shard of four), so a shard of two workers takes no longer than one of four did on
the same runner. GitHub's runners differ in speed by up to 1.6 times: in the pull request run of 9 December
(48185335087, nineteen shards dealt by the table of 8 December) a shard of 627 worker-seconds (by the table renewed that
day) took 467 s of tests and ran out of its 9 minutes, one of 586 took 305 s, and one of 811 passed. On 14 December the
runners were slower still: in the manual run 49291998056 on staging, thirty-nine shards of 484 worker-seconds each (490
held 0.745 s per worker-second within the 390 s the job leaves after its setup) took 419 to 441 s of tests where they
finished, 0.87 to 0.91 s per worker-second, and thirty-three ran out of their 9 minutes, most of them past 95 % of their
tests (465 s for 96 %: about 1.0 s per worker-second), after 87 to 144 s of setup. 360 took at most 360 s at that rate,
504 s with the longest setup seen, 7 % below the 9 minutes; on the 8 December fit (112 s + 0.313 s per worker-second)
they took about 225 s. Those figures are of four workers; two workers with half the worker-seconds each hold the same
90 per worker, so the same bounds hold for them at most."""
SHARD_WORKERS = 2
"""The xdist workers of a shard (`-n 2` in the job `runner` of `platform-runner.yml`), whose worker-seconds
`SHARD_SECONDS` bounds. Four workers beside the PostgreSQL service on a runner's four CPUs made the hub's statements
wait for a CPU and the disk, as in the job `realhub` (`REALHUB_WORKERS`): in the release suites of staging 43e2a805
(run 51277376431) `COMMIT`, the pool's reset (`RESET ALL; SET ROLE NONE`) and an `INSERT INTO hub.audit` took 100 to
600 ms in the shards at a load of up to 6.1, a CPU stall of up to 32 % and an I/O stall of up to 44 %, and four shards
ran out of their 9 minutes. The 100 ms statement budget stays as it is; the shards run half the workers each
instead."""
REALHUB_WORKERS = 2
"""The xdist workers of a part of the job `realhub` (`-n 2`): the tests of `tests/platform/tool/realhub` serve a hub,
the agent tool and device doubles in one test process each, and four of them beside the PostgreSQL service on a
runner's four CPUs made their hub statements wait for a CPU (the release suites of staging 15b1ccc3, run
51161075853)."""
REALHUB_SECONDS = SHARD_SECONDS * REALHUB_WORKERS / SHARD_WORKERS
"""The measured worker-seconds of `tests/platform/shard_seconds/` one part of the job `realhub` may hold: a shard's
`SHARD_SECONDS` per worker times the part's `REALHUB_WORKERS`, so a part takes no longer than a shard (180)."""
TIMING_SECONDS = 180.0
"""The measured seconds of `tests/platform/timing_seconds/` one part of the job `timing` of `platform-runner.yml`
may hold: its tests marked `timing`, one at a time (`-n 0`), under `coverage run` with their calls untraced. The table
holds the seconds of a serial run on a 4-CPU machine times 1.9, the ratio of the runner's seconds to that machine's in
the parts of run 49736944530 that named theirs (develop f2d1c1e4: 2136 s in 43 files, the longest file 159 s). A part
of 180 seconds plus the longest setup seen for the same steps (144 s) stays below 6 minutes (`TIMING_PART_MINUTES`),
three minutes short of the job's limit of 9. No constant names the count of parts: `timing_parts` computes it from the
committed table on every run (the table of develop f25cb661, 69 files of 3,519 s, took 21 parts of 165 to 174 s). The
route tests of the second program's login measured 409 s in one file on 16 December; each now stands in a file of its
own
(`tests/platform/hub/credentials/login_timing.py`). In run 49664884862
three parts dealt by the shard table (seconds of whole files, not of their timing tests) each collected a third of the
suite and two ran out of their 9 minutes before their last test; in run 49736944530 two of seven parts dealt by a table
measured without that ratio, and lacking ten new files, ran out of theirs."""
TIMING_PART_MINUTES = 6
"""The minutes one part of the job `timing` may take with its setup (`TIMING_SECONDS`), of the job's 9."""
TIMING_SETUP_SECONDS = 144
"""The longest setup seen for the steps of a part (a shard of `platform-runner.yml`, 87 to 144 s)."""
SHARD_TABLE = "shard_seconds"
"""The table of measured worker-seconds per test file (`tests/platform/`, a directory of one file per test file,
`scripts/pytest_shard.py`)."""
TIMING_TABLE = "timing_seconds"
"""The table of measured seconds of the tests marked `timing` per test file (`tests/platform/`, the form of
`SHARD_TABLE`, renewed from the summaries of the job `timing` with `python3 scripts/pytest_shard.py`)."""
TIMING_MARK = re.compile(r"^[ \t]*@?pytest\.mark\.timing\b|^pytestmark\b.*\btiming\b", re.MULTILINE)
"""A test file with a test marked `timing`: a line that starts with the decorator `@pytest.mark.timing`, with the mark
as an item of a `pytestmark` list, or is a one-line `pytestmark` that names it (a mention inside a string or a comment
is none)."""
MAX_SHARDS = 192
"""The most shards a run gets, also the whole suite (`.github/workflows/platform-runner.yml`, a manual run): three
quarters of the 256 jobs GitHub allows in one matrix, and about ten rounds of the organization's 20 concurrent GitHub
jobs; the rest wait for a runner, which no job's time limit counts (ADR-552). It was 128 while a shard ran four workers;
with two (`SHARD_WORKERS`) the whole suite needs about twice as many (develop 5d985088: 133 instead of 67). No
constant names the count of the whole suite: `plan` computes it from the committed table on every run
(`shard_count`), so a new test file raises it by itself. A pinned count goes stale as test files are added: on 14
December the table renewed from 10 December lacked 388 test files, which put each of twenty-eight shards at up to 672
worker-seconds, and every shard of the manual run 49248094058 on develop ran out of its 9 minutes."""
SPLIT_TOLERANCE = 1e-9
"""The relative rounding a shard of pieces may exceed its limit by (`fits` with `split`): the pieces of a file are its
seconds divided, and their sums may land a few units of the last place above the limit. `shard_count` starts at the
bound of the same tolerated limit, so it never skips a count `fits` accepts (Review 2 of #2201 at 16fd001e)."""
LEGACY_PACKAGES = ("agent_cli", "agent_core")
"""Packages of the legacy suite (`test.yml`): a platform test runs for them only when it uses them (`dependents`)."""
PLATFORM_SOURCES = (
    "src/agent_hub/",
    "src/agent_runner/",
    "src/agent_guest/",
    "src/agent_doubles/",
    "src/agent_platform/",
)
"""The platform packages below `src/`."""
COVERED = (*PLATFORM_SOURCES, "scripts/probes/probelib/", "deploy/monitoring/agent_monitoring/")
"""The sources of `.coveragerc-platform`: a partial run gates the coverage of the ones it changed (`plan`)."""
GUEST_LINUX = (
    "src/agent_guest/",
    "contracts/",
    "images/",
    "tests/platform/guest_linux/",
    ".github/workflows/platform-guest-linux.yml",
)
"""What the Linux guest tests (`platform-guest-linux.yml`) exercise."""


RUN_SCRIPTS = ("scripts/pytest_shard.py", "scripts/affected_tests.py", "scripts/ci_plan.py")
"""Scripts that decide what the run tests (the shard plugin every shard loads, and this selection with the outputs of
the job `plan`, which a pull request runs from its own change): a change of one runs everything, since the tests that
name it cannot show what it does to the run's real selection."""


def _has_tests(root: Path, directory: str) -> bool:
    found = root / directory
    return found.is_dir() and any(found.rglob("test_*.py"))


def _script_tests(root: Path, name: str) -> list[str]:
    found = sorted(
        str(path.relative_to(root)) for path in (root / TESTS).rglob("test_*.py") if name in path.read_text("utf-8")
    )
    return found or [TESTS]


def _test_targets(root: Path, path: str) -> list[str]:
    directory, _, name = path.rpartition("/")
    if directory == TESTS:
        if name.startswith("test_") and name.endswith(".py"):  # a top-level test: itself, never the whole suite
            return [path] if (root / path).is_file() else []
        return [TESTS]  # the shared setup of every platform test (conftest.py, pytest.ini, threadcheck.py, data)
    # a helper directory without tests of its own (fakes/, data/): the nearest directory above it with tests
    while directory != TESTS and not _has_tests(root, directory):
        directory = directory.rpartition("/")[0]
    return [directory]


def target(root: Path, path: str) -> list[str]:
    """The targets of one changed path (module docstring); `[]` for a path that needs none of its own."""
    parts = path.split("/")
    if path.startswith(TESTS + "/"):
        return _test_targets(root, path)
    if parts[0] == "src" and len(parts) > 2 and parts[1] in (*PACKAGES, *LEGACY_PACKAGES):
        # the package's tests (its registries load its areas at run time, so one area reaches the others; a legacy
        # module has none of its own) and the tests that read a whole package's sources (`PACKAGE_READERS`)
        own = [PACKAGES[parts[1]]] if parts[1] in PACKAGES else []
        return [*own, *(reader for reader, packages in PACKAGE_READERS.items() if parts[1] in packages)]
    if path in RUN_SCRIPTS:
        return [TESTS]
    if parts[0] == "scripts" and len(parts) == 2 and path.endswith(".py"):
        return _script_tests(root, parts[1])
    # the contract tests for a contract; nothing of its own for a document; everything for anything else
    return list(CONTRACT_TESTS) if parts[0] == "contracts" else [] if path.startswith(QUIET) else [TESTS]


def _strings(source: str) -> str:
    """The string literals a module's code uses, one per line, without its docstrings (a citation is no read); a path
    joined from parts (`ROOT / "web" / "src"`) as one (`web/src`)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    # one walk: `ast.walk` yields a node before its children, so a docstring is marked before it is reached (two
    # walks of every test and source module were most of the minutes `affected` took under coverage)
    documented: set[int] = set()
    found: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        ):
            documented.add(id(node.body[0].value))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts: list[str] = []
            current: ast.expr = node
            while isinstance(current, ast.BinOp) and isinstance(current.op, ast.Div):
                if isinstance(current.right, ast.Constant) and isinstance(current.right.value, str):
                    parts.insert(0, current.right.value)
                current = current.left
            if isinstance(current, ast.Constant) and isinstance(current.value, str):
                parts.insert(0, current.value)
            found.append("/".join(parts))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in documented:
            found.append(node.value)
    return "\n".join(f'"{text}"' for text in found)


@functools.cache
def _readers(root: Path) -> tuple[tuple[str, str], ...]:
    """`(path, text)` of every platform test module (its string literals, `_strings`) and every data file below `src/`
    that can name another file."""
    found: list[tuple[str, str]] = []
    for file in sorted((root / TESTS).rglob("*.py")):
        found.append((str(file.relative_to(root)), _strings(file.read_text("utf-8", "replace"))))
    for file in sorted((root / "src").rglob("*")):
        if not file.is_file() or file.stat().st_size > DATA_LIMIT:
            continue
        if file.suffix == ".py":
            found.append((str(file.relative_to(root)), _strings(file.read_text("utf-8", "replace"))))
        elif file.suffix in DATA_SUFFIXES:
            found.append((str(file.relative_to(root)), file.read_text("utf-8", "replace")))
    return tuple(found)


def _depth(path: str) -> int:
    """How many leading parts of `path` are too general to name it (`tests/platform`, `docs/platform`, `src/<pkg>`)."""
    return 2 if path.startswith(("tests/platform/", "docs/platform/", "src/", "web/src/")) else 1


def references(paths: Iterable[str], root: Path = REPO_ROOT) -> set[str]:
    """The test modules and source data files that name a changed path or a directory above it (module docstring):
    a test reads a file by its path (a price list, the web screens, the contracts) without importing it."""
    needles: set[str] = set()
    for path in paths:
        parts = path.split("/")
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            if count > _depth(path):
                needles.add(prefix)
            elif count == 1 and prefix in WHOLE_READ:  # a directory tests read as a whole (`ROOT / "contracts"`)
                needles.add(f'"{prefix}"')
        if path.startswith(TESTS + "/") and len(parts) > 3:
            # a helper builds the path from its own place (`parents[2] / "guest" / "metrics" / "fixtures"`)
            needles |= {"/".join(parts[2:count]) for count in range(4, len(parts) + 1)}
        module = module_of(path) if path.startswith("src/") else None
        if module is not None and module.count(".") >= 1:  # loaded by its name (`import_module("pkg.area.mod")`)
            names = module.split(".")
            needles |= {f'"{".".join(names[:count])}' for count in range(2, len(names) + 1)}
    if not needles:
        return set()  # nothing to look for: no reason to read every test and source file (`_readers`)
    return {path for path, text in _readers(root) if any(needle in text for needle in needles)}


def _reader_targets(root: Path, path: str) -> list[str]:
    if path.startswith(TESTS + "/"):
        return _test_targets(root, path)
    parts = path.split("/")
    if parts[0] == "src" and len(parts) > 2 and parts[1] in PACKAGES:
        return [PACKAGES[parts[1]]]  # a data file of a package (ORIGIN.json): the package's tests
    return []


def module_of(path: str) -> str | None:
    """The dotted module of a Python file below a module root (`MODULE_ROOTS`, the longest first) or `tests/`; None for
    anything else."""
    if not path.endswith(".py"):
        return None
    root = next((root for root in MODULE_ROOTS if path.startswith(root)), None)
    if root is not None:
        parts = path[len(root) : -3].split("/")
    elif path.startswith("tests/"):
        parts = path[:-3].split("/")
    else:
        return None
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) or None


def _with_parents(name: str) -> set[str]:
    parts = name.split(".")
    return {".".join(parts[: index + 1]) for index in range(len(parts))}


_BLOCKS = (ast.stmt, ast.excepthandler, ast.match_case)
"""The nodes that hold statements: an `import` is a statement, so no expression below them can hold one."""


def _statements(tree: ast.AST) -> Iterable[ast.AST]:
    """Every statement of `tree`, also inside functions, classes, branches, handlers and match cases, without walking
    any expression: `ast.walk` over every node of every file (eleven million in this repository) made `importers` take
    minutes under coverage, where the statements are a small part of them."""
    todo: list[ast.AST] = [tree]
    while todo:
        node = todo.pop()
        yield node
        for _, value in ast.iter_fields(node):
            if isinstance(value, list):
                todo.extend(item for item in value if isinstance(item, _BLOCKS))


def _import_groups(source: str, module: str, package: bool) -> list[list[str]]:
    """What each imported name of a file names, the module it most likely is first: `import a.b` names `a.b`;
    `from a import b` names `a.b` (a module) or else `a` (a name defined in `a`); relative imports resolved against
    `module`; a file that does not parse imports nothing."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    anchor = module if package else module.rpartition(".")[0]
    groups: list[list[str]] = []
    for node in _statements(tree):
        if isinstance(node, ast.Import):
            groups += [[alias.name] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = anchor.split(".")[: len(anchor.split(".")) - (node.level - 1)] if anchor else []
                name = ".".join([*base, *([node.module] if node.module else [])])
            else:
                name = node.module or ""
            if not name:
                continue
            names = [alias.name for alias in node.names if alias.name != "*"]
            groups += [[f"{name}.{alias}", name] for alias in names] or [[name]]
    return groups


def imports_of(source: str, module: str, package: bool) -> set[str]:
    """The modules a file imports (with their parent packages, which an import runs too); relative imports resolved
    against `module`; a file that does not parse imports nothing."""
    groups = _import_groups(source, module, package)
    return {parent for group in groups for name in group for parent in _with_parents(name)}


@functools.cache
def importers(root: Path) -> dict[str, set[str]]:
    """`module -> the files that import it` over every Python file below a module root and `tests/`."""
    found: dict[str, set[str]] = {}
    for top in (*(base.rstrip("/") for base in MODULE_ROOTS), "tests"):
        for file in sorted((root / top).rglob("*.py")):
            if "node_modules" in file.parts:
                continue
            path = str(file.relative_to(root))
            module = module_of(path)
            if module is None:
                continue
            for name in imports_of(file.read_text("utf-8", "replace"), module, file.name == "__init__.py"):
                found.setdefault(name, set()).add(path)
    return found


def dependents(paths: Iterable[str], root: Path = REPO_ROOT) -> set[str]:
    """Every file below `src/` and `tests/` that imports one of the changed modules of `paths`, directly or through
    other modules (module docstring)."""
    queue = [module for module in (module_of(path) for path in paths) if module is not None]
    if not queue:
        return set()  # no changed module: no reason to read the imports of every file (`importers`)
    graph = importers(root)
    seen = set(queue)
    found: set[str] = set()
    while queue:
        for path in graph.get(queue.pop(), set()):
            if path in found:
                continue
            found.add(path)
            module = module_of(path)
            if module is not None and module not in seen:
                seen.add(module)
                queue.append(module)
    return found


def _dependent_targets(root: Path, path: str) -> list[str]:
    if path.startswith(TESTS + "/"):
        return _test_targets(root, path)
    parts = path.split("/")
    if parts[0] == "src" and len(parts) > 2 and parts[1] in PACKAGES:
        return [PACKAGES[parts[1]]]
    return []


def _source_of(root: Path, name: str) -> str | None:
    """The file of the dotted module `name` below a module root; None when there is none."""
    relative = name.replace(".", "/")
    for base in MODULE_ROOTS:
        for candidate in (f"{base}{relative}.py", f"{base}{relative}/__init__.py"):
            if (root / candidate).is_file():
                return candidate
    return None


def _tested(paths: list[str], root: Path) -> list[str]:
    """The platform modules a changed test names in its imports (`_cover` gates them, so their tests must run too):
    `from agent_runner.github import keeper` names `agent_runner/github/keeper.py`, not the packages above it, whose
    `__init__.py` every test of the package runs and whose dependents would be the whole suite."""
    found: list[str] = []
    for path in paths:
        if not (path.startswith(TESTS + "/") and path.endswith(".py") and (root / path).is_file()):
            continue
        source = (root / path).read_text("utf-8", "replace")
        for group in _import_groups(source, module_of(path) or "", path.endswith("__init__.py")):
            named = next((file for file in (_source_of(root, name) for name in group) if file is not None), None)
            if named is not None and named.startswith(COVERED):
                found.append(named)
    return sorted(set(found))


def _registries(paths: list[str], root: Path) -> list[str]:
    """The registries and apps of the packages `paths` change: they load every area by its name (`REGISTRIES`)."""
    packages = {path.split("/")[1] for path in paths if path.startswith("src/") and path.count("/") >= 2}
    modules = [module for package in sorted(packages) for module in REGISTRIES.get(package, ())]
    return [module for module in modules if (root / module).is_file()]


def _neighbours(paths: list[str], root: Path) -> list[str]:
    """For a changed file that is not a module: the modules that can load it, whose importers read it through them. A
    data file of a package is loaded by a resource name (`resources.files("agent_doubles.model")`), so every module of
    the package; test data (fixtures) through a harness, so the modules of the nearest directory above it with any."""
    found: list[str] = []
    for path in paths:
        parts = path.split("/")
        if path.endswith(".py"):
            continue
        if parts[0] == "src" and len(parts) > 2 and (root / "src" / parts[1]).is_dir():
            found += sorted(str(file.relative_to(root)) for file in (root / "src" / parts[1]).rglob("*.py"))
            continue
        if not path.startswith(TESTS + "/"):
            continue
        directory = path.rpartition("/")[0]
        while directory.startswith(TESTS + "/"):
            modules = sorted(str(file.relative_to(root)) for file in (root / directory).glob("*.py"))
            if modules:
                found += modules
                break
            directory = directory.rpartition("/")[0]
    return found


def affected(paths: Iterable[str], root: Path = REPO_ROOT) -> list[str]:
    """The pytest targets of `paths`, without a target inside another, the top-level tests included."""
    paths = list(paths)
    wanted: set[str] = {str(path.relative_to(root)) for path in sorted((root / TESTS).glob("test_*.py"))}
    # a module a changed test gates (`_cover`) is measured by the same tests as a change of that module would select
    tested = _tested(paths, root)
    gated = [*paths, *tested]
    for path in gated:
        wanted.update(target(root, path))
    readers = references(gated, root)
    for path in readers:
        wanted.update(_reader_targets(root, path))
    # everything that uses a changed or gated module, a registry that loads its area by its name, a module that names
    # a changed file, or a module next to changed test data - and so the tests of those
    reached = [*gated, *_registries(gated, root), *readers, *_neighbours(paths, root)]
    for path in dependents([path for path in reached if path.endswith(".py")], root):
        wanted.update(_dependent_targets(root, path))
    if TESTS in wanted:
        return [TESTS]
    kept = sorted(wanted)
    return [item for item in kept if not any(item != other and item.startswith(other + "/") for other in kept)]


def changed(since: str, root: Path = REPO_ROOT) -> list[str] | None:
    """The paths that differ between `since` and `HEAD`; None without `git` or with an unknown revision."""
    try:
        done = subprocess.run(
            # without rename detection: a moved module counts with its old path too, whose importers it breaks
            ["git", "diff", "--name-only", "--no-renames", since, "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if done.returncode != 0:
        return None
    return [line for line in done.stdout.splitlines() if line]


def _shard_plugin() -> ModuleType:
    """`scripts/pytest_shard.py`, whose assignment the shards use (`scripts/` is no package and not on mypy's path)."""
    path = Path(__file__).with_name("pytest_shard.py")
    spec = importlib.util.spec_from_file_location("affected_tests_pytest_shard", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SHARD_PLUGIN = _shard_plugin()


def _test_files(root: Path, targets: list[str]) -> list[str]:
    """The test files of `targets` as pytest names them under `tests/platform/pytest.ini` (the keys of the table)."""
    files: list[str] = []
    for item in targets:
        found = root / item
        paths = [found] if found.is_file() else sorted(found.rglob("test_*.py"))
        files += [path.relative_to(root / TESTS).as_posix() for path in paths]
    return files


def _realhub(name: str) -> bool:
    """A test file of `tests/platform/tool/realhub` (`pytest_shard.REALHUB`), which runs in the job `realhub`."""
    return name.startswith(cast(str, SHARD_PLUGIN.REALHUB))


def _shard_files(root: Path, targets: list[str]) -> list[str]:
    """The test files of `targets` the shards run: every one but those of the job `realhub` (`_realhub`), which the
    shards `--ignore` and the shard plugin does not deal out."""
    return [name for name in _test_files(root, targets) if not _realhub(name)]


def realhub_parts(root: Path, targets: list[str]) -> list[list[str]]:
    """The parts of the job `realhub` for `targets`: their test files of `tests/platform/tool/realhub` dealt out by
    their measured seconds in `shard_seconds/` as the shards deal theirs (`pytest_shard.assign`), in the fewest
    parts that keep each within `REALHUB_SECONDS` (`shard_count`; no file of the directory may hold more, which
    `budget_notes` names and the repository's test refuses),
    each part's files as paths below the repository root; none without such a file."""
    files = sorted({name for name in _test_files(root, targets) if _realhub(name)})
    if not files:
        return []
    seconds = _seconds(root)
    count = shard_count(files, seconds, REALHUB_SECONDS)
    dealt = SHARD_PLUGIN.assign(files, count, seconds)
    parts = [
        sorted(f"{TESTS}/{name}" for name, part in dealt.items() if part == index) for index in range(1, count + 1)
    ]
    return [part for part in parts if part]


def _measured(name: str, seconds: dict[str, float]) -> float:
    """The worker-seconds of a test file: its entry of the table, else the shard plugin's default (a new file)."""
    return seconds.get(name, cast(float, SHARD_PLUGIN.DEFAULT_SECONDS))


def oversized(files: list[str], seconds: dict[str, float], limit: float = SHARD_SECONDS) -> list[str]:
    """The test files that alone hold more than `limit` (`SHARD_SECONDS`; `REALHUB_SECONDS` or `TIMING_SECONDS` for
    the parts of the jobs `realhub` and `timing`). The shards deal such a file out in pieces of its tests (`fits` with
    `split`, `pytest_shard.deal`), so no shard holds more than `SHARD_SECONDS`; a part of the jobs `realhub` and
    `timing` names its files as whole paths and cannot split one, so there such a file runs in a part of its own.
    `ci_plan.py` names every such file in the log of `plan`."""
    return sorted(name for name in set(files) if _measured(name, seconds) > limit)


def fits(
    files: list[str], count: int, seconds: dict[str, float], limit: float = SHARD_SECONDS, split: bool = False
) -> bool:
    """Whether the shard plugin's assignment among `count` shards keeps every shard within `limit` (`SHARD_SECONDS`).
    With `split` (the shards, `PYTEST_SHARD_SPLIT` set to `limit`) a file above `limit` is dealt out in pieces of at
    most `limit` (`pytest_shard.deal`) and every shard must keep the limit; without (the parts of the jobs `realhub` and
    `timing`) files stay whole (`pytest_shard.assign`), and a part that holds one file above it alone is excepted
    (`oversized`)."""
    loads = [0.0] * count
    held = [0] * count
    if split:
        for name, shards in SHARD_PLUGIN.deal(files, count, seconds, limit).items():
            for shard in shards:
                loads[shard - 1] += _measured(name, seconds) / len(shards)
        return all(load <= limit * (1 + SPLIT_TOLERANCE) for load in loads)
    for name, shard in SHARD_PLUGIN.assign(files, count, seconds).items():
        loads[shard - 1] += _measured(name, seconds)
        held[shard - 1] += 1
    return all(load <= limit or files_held == 1 for load, files_held in zip(loads, held, strict=True))


def shard_count(files: list[str], seconds: dict[str, float], limit: float = SHARD_SECONDS, split: bool = False) -> int:
    """The fewest shards, at most `MAX_SHARDS`, that `fits` within `limit` (`SHARD_SECONDS`; a file the table lacks
    counts the plugin's default), with `split` as `fits` takes it; `MAX_SHARDS` when none up to it does, which
    `budget_notes` names. It starts at the bound no count below can meet: with `split` the seconds of all files over
    `limit` as `fits` tolerates it (`SPLIT_TOLERANCE`), else one shard per oversized file and the seconds of the other
    files over `limit`. The bound is capped at `MAX_SHARDS` before it is rounded, so seconds of any size count without
    an overflow."""
    alone = [] if split else oversized(files, seconds, limit)
    rest = sum(_measured(name, seconds) for name in set(files) - set(alone))
    bound = rest / (limit * (1 + SPLIT_TOLERANCE) if split else limit)
    for count in range(max(1, min(MAX_SHARDS, len(alone) + math.ceil(min(bound, MAX_SHARDS)))), MAX_SHARDS + 1):
        if fits(files, count, seconds, limit, split):
            return count
    return MAX_SHARDS


def budget_notes(targets: list[str], root: Path = REPO_ROOT) -> list[str]:
    """What the log of `plan` says about the shards of `targets` (`ci_plan.py platform`, on stderr): every test file
    the shards deal out in pieces because it alone holds more than `SHARD_SECONDS`, every file of the job `realhub`
    above `REALHUB_SECONDS`, and a suite that needs more than `MAX_SHARDS`; nothing while every file fits whole."""
    files, seconds = _shard_files(root, targets), _seconds(root)
    notes = [
        f"{TESTS}/{name} holds {_measured(name, seconds):g} measured worker-seconds, more than the {SHARD_SECONDS:g} "
        f"one shard may hold: its tests run in {SHARD_PLUGIN.pieces(_measured(name, seconds), SHARD_SECONDS)} pieces "
        "in separate shards (PYTEST_SHARD_SPLIT), each paying its module fixtures; split it where they are costly"
        for name in oversized(files, seconds)
    ]
    realhub = [name for name in _test_files(root, targets) if _realhub(name)]
    notes += [
        f"{TESTS}/{name} holds {_measured(name, seconds):g} measured worker-seconds, more than the "
        f"{REALHUB_SECONDS:g} one part of the job realhub may hold: its part exceeds the bound and may run out of its 9"
        " minutes; split it (test_affected_tests.py fails for such a file of this repository)"
        for name in oversized(realhub, seconds, REALHUB_SECONDS)
    ]
    if not fits(files, shard_count(files, seconds, split=True), seconds, split=True):
        notes.append(
            f"the selected tests need more than {MAX_SHARDS} shards of at most {SHARD_SECONDS:g} worker-seconds: "
            f"they run in {MAX_SHARDS}, some above the limit; raise MAX_SHARDS or make the tests faster"
        )
    return notes


def _seconds(root: Path) -> dict[str, float]:
    """The committed table of `root`; none (the default for every file) in a tree without it."""
    table = root / TESTS / SHARD_TABLE
    return cast(dict[str, float], SHARD_PLUGIN.load_seconds(table)) if table.is_dir() else {}


def whole_suite_shards(root: Path = REPO_ROOT) -> int:
    """The shards of the whole platform suite (a manual run of `platform-runner.yml`, and a change the selection cannot
    narrow): `shard_count` of every test file of `tests/platform` in the committed table of `root`, computed on every
    run, so it grows with the suite (`MAX_SHARDS`); the files of the job `realhub` are not the shards'
    (`_shard_files`)."""
    return shard_count(_shard_files(root, [TESTS]), _seconds(root), split=True)


def timing_files(root: Path, targets: list[str]) -> list[str]:
    """The test files of `targets` that hold a test marked `timing` (`TIMING_MARK`), as pytest names them under
    `tests/platform/pytest.ini`: the only files a part of the job `timing` collects, so no part imports the rest of the
    suite to deselect it."""
    found = []
    for name in _test_files(root, targets):
        text = (root / TESTS / name).read_text(encoding="utf-8", errors="replace")
        if TIMING_MARK.search(text):
            found.append(name)
    return sorted(set(found))


def _timing_seconds(root: Path) -> dict[str, float] | None:
    """The committed table `TIMING_TABLE` of `root`; None in a tree without it."""
    table = root / TESTS / TIMING_TABLE
    return cast(dict[str, float], SHARD_PLUGIN.load_seconds(table)) if table.is_dir() else None


def unmeasured(root: Path, targets: list[str]) -> list[str]:
    """The test files of `targets` the plan would deal out on a guessed figure, as paths below the repository root,
    each with the table it lacks: a test file `SHARD_TABLE` does not name, and a file with a test marked `timing`
    (`timing_files`) `TIMING_TABLE` does not name. The plan refuses such a file (`ci_plan.py`): counted at the shard
    plugin's default of 12 s, the files of the second program's credentials (#1248, 4 tests with seeds of 500,000 rows
    each) put part 2 of the job `timing` of run 49758868584 past its 9 minutes, and 229 files without an entry put shard
    7 past its own. A tree without a table (a test's temporary tree) checks nothing against it."""
    found: list[str] = []
    shards = root / TESTS / SHARD_TABLE
    if shards.is_dir():
        seconds = _seconds(root)
        found += [
            f"{TESTS}/{name} ({SHARD_TABLE})" for name in sorted(set(_test_files(root, targets))) if name not in seconds
        ]
    timing = _timing_seconds(root)
    if timing is not None:
        found += [f"{TESTS}/{name} ({TIMING_TABLE})" for name in timing_files(root, targets) if name not in timing]
    return found


def timing_parts(root: Path, targets: list[str]) -> list[list[str]]:
    """The parts of the job `timing` for `targets`: the files of `timing_files` dealt out by their measured seconds in
    `TIMING_TABLE` as the shards deal theirs (`pytest_shard.assign`), in the fewest parts that keep each within
    `TIMING_SECONDS` (`shard_count`; a file the table lacks counts the shard plugin's default), each part's files as
    paths below the repository root; none without such a file."""
    files = timing_files(root, targets)
    if not files:
        return []
    seconds = _timing_seconds(root) or {}
    count = shard_count(files, seconds, TIMING_SECONDS)
    dealt = SHARD_PLUGIN.assign(files, count, seconds)
    parts = [
        sorted(f"{TESTS}/{name}" for name, part in dealt.items() if part == index) for index in range(1, count + 1)
    ]
    return [part for part in parts if part]


def _cover(paths: list[str], root: Path) -> list[str]:
    """The modules whose coverage a partial run gates: the changed platform modules, and the platform modules an
    existing changed test imports directly. No package reaches 100 % with its own tests alone (measured 2026-12-04:
    the guest 98 %, the agent tool 99 %), so a narrower gate cannot be whole: coverage a test change lowers elsewhere
    (a deleted test, a module reached only indirectly) shows on the next manual run of the whole suite, where the
    whole gate runs (the owner's decision of 2026-12-04, "Nur Auswahl, Prüfung auf develop"; since ADR-854 a push to
    develop starts no suite)."""
    found = {path for path in paths if path.startswith(COVERED) and path.endswith(".py")}
    return sorted(found | set(_tested(paths, root)))


def plan(paths: list[str] | None, root: Path = REPO_ROOT) -> dict[str, object]:
    """What a pull request's CI runs (module docstring); everything when the changed paths are unknown."""
    if paths is None:
        return {"targets": [TESTS], "shards": whole_suite_shards(root), "cover": [], "guest_linux": True}
    targets = affected(paths, root)
    shards = shard_count(_shard_files(root, targets), _seconds(root), split=True)
    cover = [] if targets == [TESTS] else _cover(paths, root)
    used = dependents(paths, root)
    linux = "tests/platform/guest_linux"
    guest_linux = any(path.startswith(GUEST_LINUX) for path in [*paths, *used]) or any(
        item == linux or item.startswith(linux + "/") or linux.startswith(item + "/") for item in targets
    )
    return {"targets": targets, "shards": shards, "cover": cover, "guest_linux": guest_linux}


def main(argv: Sequence[str] | None = None, root: Path = REPO_ROOT) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    since = args[0] if args else "HEAD^1"
    paths = changed(since, root)
    print("\n".join([TESTS] if paths is None else affected(paths, root)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
