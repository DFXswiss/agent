"""One shard of a pytest suite per CI job (ADR-552): GitHub Actions runs the suites of this public repository, every
job under 10 minutes, so a suite runs as a matrix of shards.

Load it with `-p pytest_shard` (`scripts/` on `PYTHONPATH`) and set `PYTEST_SHARD=<index>/<count>` (1-based): every
test file goes whole to one shard (module fixtures stay in one job), and the run keeps the tests of the files on its
shard. The other tests are not collected (a listed file, below) or are reported as deselected. Without the variable
every test runs; an invalid value stops the run.

The files are dealt out by their measured seconds, not by their number: the shards of a matrix would otherwise hold
about as many files each but very different amounts of work, and the heaviest of them would run out of time on GitHub's
runners. `assign` sorts the listed or collected test files by their seconds in `SECONDS_FILE` (`DEFAULT_SECONDS` for a
file it does not name, for example a new one), the longest first and ties by path, and gives each to the shard with
the fewest seconds so far (ties: the lowest index). It reads nothing but those paths and the committed table, so every
runner and every xdist worker of a matrix computes the same assignment: the shards are disjoint and together the whole
suite. A pull request that runs only some targets deals those files out over its own shard count.

`SECONDS_FILE` (the directory `tests/platform/shard_seconds/`) holds the seconds a whole run of `tests/platform`
measured per file under coverage, as the shards run it (the paths as pytest names them under
`-c tests/platform/pytest.ini`), one file per test file: `<test file without .py>.json` at the test file's path below
the directory, holding its seconds as one JSON number (`hub/test_schema.py` -> `shard_seconds/hub/test_schema.json`).
A pull request that adds, renames or removes a test file adds, renames or removes that one file, so two of them never
change the same line. `python3 scripts/pytest_shard.py <table> <report>...` renews the table from the reports below
(`write_seconds`). Only the proportions matter for the assignment. `load_seconds` reads such a directory and a report
or a table of the report's format `{"files": {<test file>: <seconds>}}`.
A suite whose files it does not name (the legacy suite of `test.yml`) gets the default for every file and so the same
number of files per shard, give or take one.

A shard collects only its own test files where it can know them before collection: in the suite of the table
(`SECONDS_FILE` lies in the rootdir, `tests/platform`), `pytest_configure` lists the test files below the arguments of
the run (`python_files`, the list `scripts/affected_tests.py` counts the shards of) and deals them out with `assign`,
and `pytest_ignore_collect` skips every listed file of another shard below a directory argument. Collecting a file
imports it with pytest's assertion rewriting, under the tracer of `coverage run`, in each of the four xdist workers:
without the listing the workers of a shard would collect the whole suite for its own files before the first test, and
pytest prints nothing until then (its header waits for the collection). The listing depends only on the checkout, the
arguments and the table, so every runner and every worker computes the same assignment. A collected file the listing
lacks (outside the rootdir, or another suite) is collected by every shard and dealt out among those files alone; in a
suite whose table is elsewhere (`test.yml`) every file is. A file named as an argument itself is collected by every
shard (pytest does not ask `pytest_ignore_collect` about it) and kept by its listed shard only.

With `PYTEST_SHARD_REPORT=<file>`, the controlling process (not an xdist worker) writes the seconds each test file of
the run took (setup, call and teardown of its tests, summed over the workers) as `{"shard": "<index>/<count>",
"files": {...}}` to that file, rewritten whenever the next report belongs to another test file (and at the end), so a
job that runs out of time still leaves what it measured: the measurement the table is renewed from. The report is a
run artifact (`.gitignore`), never part of the change under test.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

REALHUB = "tool/realhub/"
"""The test files of `tests/platform/tool/realhub` (as pytest names them): they serve a hub, the agent tool and device
doubles in one test process and run in the parts of the job `realhub` of `platform-runner.yml`, never in a shard (the
shards `--ignore` the directory). `listed_files` leaves them out, so the shards deal out only what they run, as the
plan counts them (`scripts/affected_tests.py`)."""
VARIABLE = "PYTEST_SHARD"
REPORT_VARIABLE = "PYTEST_SHARD_REPORT"
SECONDS_FILE = Path(__file__).resolve().parents[1] / "tests" / "platform" / "shard_seconds"
"""The committed table: a directory of one file per test file (module docstring)."""
SUFFIX = ".json"
"""The suffix that takes the place of `.py` in the name of a test file's file in a table directory."""
DEFAULT_SECONDS = 12.0
"""The seconds of a test file `SECONDS_FILE` does not name: above the mean of the measured files (11.2 s; median 4.1 s),
so a few new files do not crowd one shard before the table is renewed."""
_SPEC_RE = re.compile(r"^([1-9][0-9]{0,2})/([1-9][0-9]{0,2})$")


class ShardError(ValueError):
    """`PYTEST_SHARD` is not `<index>/<count>` with 1 <= index <= count <= 999, or `SECONDS_FILE` is not a table of
    seconds per test file."""


def parse(value: str) -> tuple[int, int]:
    """`(index, count)` of `<index>/<count>`."""
    found = _SPEC_RE.fullmatch(value.strip())
    if found is None:
        raise ShardError(f"{VARIABLE} must be <index>/<count>, not {value!r}")
    index, count = int(found.group(1)), int(found.group(2))
    if index > count:
        raise ShardError(f"{VARIABLE} index {index} is above the count {count}")
    return index, count


def _is_seconds(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _load_directory(path: Path) -> dict[str, float]:
    """The table directory `path`: every file `<test file without .py>.json` holding one JSON number >= 0."""
    found: dict[str, float] = {}
    for file in sorted(path.rglob("*")):
        if file.is_dir():
            continue
        name = file.relative_to(path).as_posix()
        if not name.endswith(SUFFIX) or name.startswith(".") or "/." in name:
            raise ShardError(f"{path}: {name} is no file of seconds (<test file without .py>{SUFFIX})")
        try:
            seconds = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ShardError(f"{path}: {name} holds no seconds ({error})") from error
        if not _is_seconds(seconds):
            raise ShardError(f"{path}: {name} must hold its seconds >= 0 as one number")
        found[name.removesuffix(SUFFIX) + ".py"] = float(seconds)
    return found


def load_seconds(path: Path = SECONDS_FILE) -> dict[str, float]:
    """The measured seconds per test file of `path`, a table directory (module docstring) or a file of the report's
    format; a missing or malformed table stops the run."""
    if path.is_dir():
        return _load_directory(path)
    try:
        files = json.loads(path.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ShardError(f"{path}: no table of seconds per test file ({error})") from error
    if not isinstance(files, dict) or not all(
        isinstance(name, str) and _is_seconds(seconds) for name, seconds in files.items()
    ):
        raise ShardError(f"{path}: files must map test files to seconds >= 0")
    return {name: float(seconds) for name, seconds in files.items()}


def write_seconds(path: Path, files: Mapping[str, float]) -> None:
    """Write `files` into the table directory `path`, one file per test file (module docstring), each replaced if it
    is there; the files of other test files stay. A name that is no test file `*.py` below the directory is refused."""
    for name, seconds in files.items():
        if not name.endswith(".py") or name.startswith("/") or ".." in name.split("/") or not _is_seconds(seconds):
            raise ShardError(f"{path}: {name!r}: no test file with seconds >= 0")
        file = path / (name.removesuffix(".py") + SUFFIX)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(seconds) + "\n", encoding="utf-8")


def assign(paths: Iterable[str], count: int, seconds: Mapping[str, float]) -> dict[str, int]:
    """{test file: its 1-based shard among `count`}: the longest first, each to the shard with the fewest seconds."""
    loads = [0.0] * count
    shards: dict[str, int] = {}
    for path in sorted(set(paths), key=lambda name: (-seconds.get(name, DEFAULT_SECONDS), name)):
        index = min(range(count), key=lambda shard: (loads[shard], shard))
        shards[path] = index + 1
        loads[index] += seconds.get(path, DEFAULT_SECONDS)
    return shards


LISTED = "_pytest_shard_listed"
"""The attribute of the pytest config that holds `{listed test file: its shard}` (`pytest_configure`)."""


def listed_files(config: Any) -> list[str] | None:
    """The test files below the arguments of the run, as pytest names them (relative to the rootdir): every file whose
    name matches `python_files` below a directory argument, and a file argument that does, except the files of
    `REALHUB`, which no shard runs. None when the table is not the one of this suite (`SECONDS_FILE` outside the
    rootdir): then nothing is known before collection."""
    root = Path(config.rootpath).resolve()
    if SECONDS_FILE.parent != root:
        return None
    patterns = list(config.getini("python_files"))
    base = Path(config.invocation_params.dir)
    found: set[str] = set()
    for argument in config.args:
        path = (base / str(argument).split("::", 1)[0]).resolve()
        if not path.is_relative_to(root):
            continue
        candidates = sorted(path.rglob("*.py")) if path.is_dir() else [path] if path.is_file() else []
        for candidate in candidates:
            name = candidate.relative_to(root).as_posix()
            if any(fnmatch.fnmatch(candidate.name, pattern) for pattern in patterns) and not name.startswith(REALHUB):
                found.add(name)
    return sorted(found)


def pytest_ignore_collect(collection_path: Path, config: Any) -> bool | None:
    """Skip a listed test file of another shard before pytest imports it; leave everything else to pytest."""
    listed = getattr(config, LISTED, None)
    if listed is None:
        return None
    index, shards = listed
    path = Path(collection_path).resolve()
    root = Path(config.rootpath).resolve()
    if not path.is_relative_to(root):
        return None
    shard = shards.get(path.relative_to(root).as_posix())
    return True if shard is not None and shard != index else None


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    value = os.environ.get(VARIABLE, "")
    if not value:
        return
    index, count = parse(value)
    listed: dict[str, int] = getattr(config, LISTED, (index, {}))[1]
    # the collected files the listing lacks: every shard collects all of them, and deals out just those
    rest = assign(
        (name for name in (item.nodeid.split("::", 1)[0] for item in items) if name not in listed),
        count,
        load_seconds(SECONDS_FILE),
    )
    shards = {**rest, **listed}
    kept: list[Any] = []
    dropped: list[Any] = []
    for item in items:
        (kept if shards[item.nodeid.split("::", 1)[0]] == index else dropped).append(item)
    items[:] = kept
    if dropped:
        config.hook.pytest_deselected(items=dropped)


class Report:
    """The seconds per test file of this run, written to `path` whenever the reported test file changes."""

    def __init__(self, path: str, shard: str) -> None:
        self.path = Path(path)
        self.shard = shard
        self.files: dict[str, float] = {}
        self.current = ""

    def pytest_runtest_logreport(self, report: Any) -> None:
        name = report.nodeid.split("::", 1)[0]
        if self.current and name != self.current:
            self.write()
        self.current = name
        self.files[name] = self.files.get(name, 0.0) + float(report.duration)

    def pytest_sessionfinish(self) -> None:
        self.write()

    def write(self) -> None:
        payload = {"shard": self.shard, "files": {name: round(self.files[name], 1) for name in sorted(self.files)}}
        self.path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")


def pytest_configure(config: Any) -> None:
    value = os.environ.get(VARIABLE, "")
    if value:
        index, count = parse(value)
        files = listed_files(config)
        if files is not None:
            setattr(config, LISTED, (index, assign(files, count, load_seconds(SECONDS_FILE))))
    path = os.environ.get(REPORT_VARIABLE, "")
    # an xdist worker sends its reports to the controller, which counts every test once
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Report(path, os.environ.get(VARIABLE, "")), "pytest_shard_report")


def main(argv: list[str]) -> int:
    """`pytest_shard.py <table directory> <report>...`: renew the table from the reports of the shards of a run (each
    test file runs in one shard, so a file two reports name is refused); a test file no report names keeps its file."""
    if len(argv) < 2:
        print("usage: pytest_shard.py <table directory> <report>...", file=sys.stderr)
        return 2
    table, reports = Path(argv[0]), [Path(name) for name in argv[1:]]
    if not table.is_dir():
        print(f"{table}: no table directory", file=sys.stderr)
        return 2
    files: dict[str, float] = {}
    try:
        for report in reports:
            measured = load_seconds(report)
            twice = sorted(set(files) & set(measured))
            if twice:
                raise ShardError(f"{report}: test files another report names too: {twice}")
            files.update(measured)
        write_seconds(table, files)
    except ShardError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{len(files)} test files written to {table}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
