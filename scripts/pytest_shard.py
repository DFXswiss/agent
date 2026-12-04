"""One shard of a pytest suite per CI job (ADR-552): GitHub Actions runs the suites of this public repository, every
job under 10 minutes, so a suite runs as a matrix of shards.

Load it with `-p pytest_shard` (`scripts/` on `PYTHONPATH`) and set `PYTEST_SHARD=<index>/<count>` (1-based): the run
keeps the tests of the test files that fall on that shard, so the shards of one matrix are disjoint and together the
whole suite, on every runner and every xdist worker alike, and all tests of one file stay on one shard. The other tests
are reported as deselected. Without the variable every test runs; an invalid value stops the run.

Which file falls on which shard:

- With `PYTEST_SHARD_TIMES=<file>`, a JSON object `{"files": {"<test file>": <seconds>}}` of times measured on GitHub's
  runners, the files are balanced by time: the longest file first, each onto the shard with the least time so far
  (ties: the lower shard, then the path). A file without a measurement counts with the median of the measured ones.
  Every runner and every worker collects the same files, so all of them compute the same assignment.
- Without it, a file falls on the shard of its stable hash (CRC-32 of its path).

With `PYTEST_SHARD_REPORT=<file>`, the controlling process (not an xdist worker) writes the time each test file of this
run took (setup, call and teardown of its tests, summed over the workers) as `{"shard": "<index>/<count>", "files":
{...}}` to that file and prints it as one line `pytest-shard-times: {...}` at the end, the measurement of a GitHub run
that `scripts/shard_times.py` turns into the times file.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import zlib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

VARIABLE = "PYTEST_SHARD"
TIMES_VARIABLE = "PYTEST_SHARD_TIMES"
REPORT_VARIABLE = "PYTEST_SHARD_REPORT"
REPORT_PREFIX = "pytest-shard-times: "
_SPEC_RE = re.compile(r"^([1-9][0-9]{0,2})/([1-9][0-9]{0,2})$")


class ShardError(ValueError):
    """`PYTEST_SHARD` is not `<index>/<count>` with 1 <= index <= count <= 999, or the times file is unusable."""


def parse(value: str) -> tuple[int, int]:
    """`(index, count)` of `<index>/<count>`."""
    found = _SPEC_RE.fullmatch(value.strip())
    if found is None:
        raise ShardError(f"{VARIABLE} must be <index>/<count>, not {value!r}")
    index, count = int(found.group(1)), int(found.group(2))
    if index > count:
        raise ShardError(f"{VARIABLE} index {index} is above the count {count}")
    return index, count


def shard_of(path: str, count: int) -> int:
    """The 1-based shard of the test file `path` among `count` shards by its hash."""
    return zlib.crc32(path.encode()) % count + 1


def load_times(path: str) -> dict[str, float]:
    """The measured seconds per test file of a times file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ShardError(f"{TIMES_VARIABLE} {path!r} cannot be read: {error}") from error
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict) or not all(
        isinstance(name, str) and isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds >= 0
        for name, seconds in files.items()
    ):
        raise ShardError(f"{TIMES_VARIABLE} {path!r} is not {{\"files\": {{<test file>: <seconds>}}}}")
    return {name: float(seconds) for name, seconds in files.items()}


def balance(paths: Iterable[str], count: int, times: Mapping[str, float]) -> dict[str, int]:
    """The 1-based shard of every path: longest first, each onto the shard with the least time so far."""
    unique = sorted(set(paths))
    measured = [times[path] for path in unique if path in times]
    default = statistics.median(measured) if measured else 1.0
    loads = [0.0] * count
    assignment: dict[str, int] = {}
    for path in sorted(unique, key=lambda name: (-times.get(name, default), name)):
        target = min(range(count), key=lambda shard: (loads[shard], shard))
        loads[target] += times.get(path, default)
        assignment[path] = target + 1
    return assignment


def _file(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    value = os.environ.get(VARIABLE, "")
    if not value:
        return
    index, count = parse(value)
    paths = {_file(item.nodeid) for item in items}
    times_path = os.environ.get(TIMES_VARIABLE, "")
    if times_path:
        assignment = balance(paths, count, load_times(times_path))
    else:
        assignment = {path: shard_of(path, count) for path in paths}
    kept: list[Any] = []
    dropped: list[Any] = []
    for item in items:
        (kept if assignment[_file(item.nodeid)] == index else dropped).append(item)
    items[:] = kept
    if dropped:
        config.hook.pytest_deselected(items=dropped)


class Report:
    """The seconds per test file of this run, written by the controlling process at the end (also of an interrupted
    run, so a job that hits its time limit still leaves what it measured)."""

    def __init__(self, path: str, shard: str) -> None:
        self.path = path
        self.shard = shard
        self.files: dict[str, float] = {}

    def pytest_runtest_logreport(self, report: Any) -> None:
        name = _file(report.nodeid)
        self.files[name] = self.files.get(name, 0.0) + float(report.duration)

    def payload(self) -> dict[str, Any]:
        return {"shard": self.shard, "files": {name: round(self.files[name], 3) for name in sorted(self.files)}}

    def text(self) -> str:
        return json.dumps(self.payload(), sort_keys=True)

    def pytest_sessionfinish(self) -> None:
        Path(self.path).write_text(self.text() + "\n", encoding="utf-8")

    def pytest_terminal_summary(self, terminalreporter: Any) -> None:
        terminalreporter.write_line(REPORT_PREFIX + self.text())


def pytest_configure(config: Any) -> None:
    path = os.environ.get(REPORT_VARIABLE, "")
    # an xdist worker sends its reports to the controller, which counts every test once
    if path and not hasattr(config, "workerinput"):
        config.pluginmanager.register(Report(path, os.environ.get(VARIABLE, "")), "pytest_shard_report")
