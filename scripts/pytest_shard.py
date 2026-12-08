"""One shard of a pytest suite per CI job (ADR-552): GitHub Actions runs the suites of this public repository, every
job under 10 minutes, so a suite runs as a matrix of shards.

Load it with `-p pytest_shard` (`scripts/` on `PYTHONPATH`) and set `PYTEST_SHARD=<index>/<count>` (1-based): every
test file goes whole to one shard (module fixtures stay in one job), and the run keeps the tests of the files on its
shard. The other tests are reported as deselected. Without the variable every test runs; an invalid value stops the
run.

The files are dealt out by their measured seconds, not by their number: the shards of a matrix would otherwise hold
about as many files each but very different amounts of work (on 8 December the twelve shards of a push to `develop`,
dealt by a hash of the path, held between 674 and 1,701 measured worker-seconds of `tests/platform`, and six of them
ran out of time on GitHub's runners). `assign` sorts the collected test files by their seconds in `SECONDS_FILE`
(`DEFAULT_SECONDS` for a file it does not name, for example a new one), the longest first and ties by path, and gives
each to the shard with the fewest seconds so far (ties: the lowest index). It reads nothing but the collected paths
and the committed table, so every runner and every xdist worker of a matrix computes the same assignment: the shards
are disjoint and together the whole suite. A pull request that runs only some targets deals those files out over its
own shard count.

`SECONDS_FILE` (`tests/platform/shard_seconds.json`) holds `{"files": {<test file>: <seconds>}}`: the seconds a whole
run of `tests/platform` measured per file under coverage, as the shards run it (the paths as pytest names them under
`-c tests/platform/pytest.ini`), in the format of the report below, so a new measurement replaces it as it is. Only the
proportions matter for the assignment.
A suite whose files it does not name (the legacy suite of `test.yml`) gets the default for every file and so the same
number of files per shard, give or take one.

With `PYTEST_SHARD_REPORT=<file>`, the controlling process (not an xdist worker) writes the seconds each test file of
the run took (setup, call and teardown of its tests, summed over the workers) as `{"shard": "<index>/<count>",
"files": {...}}` to that file, rewritten whenever the next report belongs to another test file (and at the end), so a
job that runs out of time still leaves what it measured: the measurement the table is renewed from. The report is a
run artifact (`.gitignore`), never part of the change under test.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

VARIABLE = "PYTEST_SHARD"
REPORT_VARIABLE = "PYTEST_SHARD_REPORT"
SECONDS_FILE = Path(__file__).resolve().parents[1] / "tests" / "platform" / "shard_seconds.json"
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


def load_seconds(path: Path = SECONDS_FILE) -> dict[str, float]:
    """The measured seconds per test file of `path`; a missing or malformed table stops the run."""
    try:
        files = json.loads(path.read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ShardError(f"{path}: no table of seconds per test file ({error})") from error
    if not isinstance(files, dict) or not all(
        isinstance(name, str) and isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= 0
        for name, seconds in files.items()
    ):
        raise ShardError(f"{path}: files must map test files to seconds >= 0")
    return {name: float(seconds) for name, seconds in files.items()}


def assign(paths: Iterable[str], count: int, seconds: Mapping[str, float]) -> dict[str, int]:
    """{test file: its 1-based shard among `count`}: the longest first, each to the shard with the fewest seconds."""
    loads = [0.0] * count
    shards: dict[str, int] = {}
    for path in sorted(set(paths), key=lambda name: (-seconds.get(name, DEFAULT_SECONDS), name)):
        index = min(range(count), key=lambda shard: (loads[shard], shard))
        shards[path] = index + 1
        loads[index] += seconds.get(path, DEFAULT_SECONDS)
    return shards


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    value = os.environ.get(VARIABLE, "")
    if not value:
        return
    index, count = parse(value)
    shards = assign((item.nodeid.split("::", 1)[0] for item in items), count, load_seconds(SECONDS_FILE))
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
    path = os.environ.get(REPORT_VARIABLE, "")
    # an xdist worker sends its reports to the controller, which counts every test once
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Report(path, os.environ.get(VARIABLE, "")), "pytest_shard_report")
