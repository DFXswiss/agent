"""One shard of a pytest suite per CI job (ADR-552): GitHub Actions runs the suites of this public repository, every
job under 10 minutes, so a suite runs as a matrix of shards.

Load it with `-p pytest_shard` (`scripts/` on `PYTHONPATH`) and set `PYTEST_SHARD=<index>/<count>` (1-based): every
test file goes whole to one shard (module fixtures stay in one job), except a listed file above `PYTEST_SHARD_SPLIT`,
which goes in pieces of its tests to several shards (below), and the run keeps the tests of the files and pieces on its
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
imports it with pytest's assertion rewriting, under the tracer of `coverage run`, in each xdist worker of a shard:
without the listing the workers of a shard would collect the whole suite for its own files before the first test, and
pytest prints nothing until then (its header waits for the collection). The listing depends only on the checkout, the
arguments and the table, so every runner and every worker computes the same assignment. A collected file the listing
lacks (outside the rootdir, or another suite) is collected by every shard and dealt out among those files alone; in a
suite whose table is elsewhere (`test.yml`) every file is. A file named as an argument itself is collected by every
shard (pytest does not ask `pytest_ignore_collect` about it) and kept by its listed shard only.

With `PYTEST_SHARD_SPLIT=<seconds>` (the job `runner` of `platform-runner.yml` sets `SHARD_SECONDS` of
`scripts/affected_tests.py`), a listed test file whose measured seconds exceed that limit is no longer kept whole: it
becomes `ceil(seconds / limit)` pieces of equal seconds (`pieces`, at most `MAX_PIECES`), which `deal` places like
files, and each shard of a piece collects the file and keeps the tests of its piece: the file's tests in collection
order, dealt out in turn (the i-th test to piece i mod the count), so the parameters of one heavy test spread over the
pieces. Its module fixtures run once per piece. A file at or below the limit, every unlisted file and every run
without the variable keep their files whole, as before. With two workers per shard a file above the limit would
otherwise give each worker more than the shard's limit per worker (release suites of staging 43e2a805: five files of
201 to 302 worker-seconds).

With `PYTEST_SHARD_REPORT=<file>`, the controlling process (not an xdist worker) writes the seconds each test file of
the run took (setup, call and teardown of its tests, summed over the workers) as `{"shard": "<index>/<count>",
"files": {...}}` to that file, rewritten whenever the next report belongs to another test file (and at the end), so a
job that runs out of time still leaves what it measured: the measurement the table is renewed from. A shard that holds
a piece of a split file adds `"split": {<file>: [<shard of each piece>]}` for those files and `"plan"`, the identity of
its plan (`plan_id`), and a run that finished its tests adds `"complete": true` at its end, so the renewal (`main`)
adds up only the finished pieces of one file of one plan. A report without `complete` (a run cut off by the job's time
limit) holds the seconds of the tests that finished, also of a file still running on another worker: for a whole file
they are a lower bound and only raise its entry of the table (a file the table lacks takes them), so a cut-off run
never lowers an entry and still records a file that got slower. The report is a run artifact (`.gitignore`), never
part of the change under test.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, cast

REALHUB = "tool/realhub/"
"""The test files of `tests/platform/tool/realhub` (as pytest names them): they serve a hub, the agent tool and device
doubles in one test process and run in the parts of the job `realhub` of `platform-runner.yml`, never in a shard (the
shards `--ignore` the directory). `listed_files` leaves them out, so the shards deal out only what they run, as the
plan counts them (`scripts/affected_tests.py`)."""
VARIABLE = "PYTEST_SHARD"
REPORT_VARIABLE = "PYTEST_SHARD_REPORT"
SPLIT_VARIABLE = "PYTEST_SHARD_SPLIT"
"""The measured seconds above which a listed test file is dealt out in pieces (module docstring); unset: none is."""
SECONDS_FILE = Path(__file__).resolve().parents[1] / "tests" / "platform" / "shard_seconds"
"""The committed table: a directory of one file per test file (module docstring)."""
SUFFIX = ".json"
"""The suffix that takes the place of `.py` in the name of a test file's file in a table directory."""
DEFAULT_SECONDS = 12.0
"""The seconds of a test file `SECONDS_FILE` does not name: above the mean of the measured files (11.2 s; median 4.1 s),
so a few new files do not crowd one shard before the table is renewed."""
MAX_SECONDS = 86400.0
"""The most seconds a test file may hold in a table or a report (`_is_seconds`): one day of worker-seconds, far above
any file (the heaviest measured 302.3) and any job of a few minutes, yet small enough that the plan counts with every
accepted value (Review 2 of #2201 at 16fd001e: a report of `1e308` renewed the table and made the planner overflow)."""
MIN_SPLIT = 1.0
"""The smallest `SPLIT_VARIABLE` (`split_limit`): a limit of a second or more, so `MAX_SECONDS` makes at most 86,400
pieces of a file before `MAX_PIECES` caps them (a denormal `1e-309` overflowed `deal`)."""
MAX_PIECES = 999
"""The most pieces a file is dealt out in (`pieces`): the most shards `PYTEST_SHARD` can name, so more pieces could
only share shards."""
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
    """A number of seconds: an int or float (no bool), from 0 to `MAX_SECONDS`. JSON `1e400` or `Infinity` decodes to
    infinity and an integer of hundreds of digits has no float (`OverflowError`): the table could not hold them as JSON;
    a finite value above `MAX_SECONDS` (`1e308`) the plan could not count with (`shard_count` of
    `scripts/affected_tests.py` overflowed)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        number = float(value)
    except OverflowError:
        return False
    return 0 <= number <= MAX_SECONDS


def _is_test_file(name: str) -> bool:
    """`name` is a test file as pytest names it below the rootdir, in its one canonical form (`hub/test_a.py`): a
    relative POSIX path of segments that are neither empty nor start with a dot (no `//`, `./`, `..`, leading or
    trailing slash, no hidden directory, which the table directory refuses), without a backslash or NUL, ending in a
    name with `.py`. `_renewed` compares the names of the reports with the table and with each other as text, while
    `write_seconds` writes them as paths: two spellings of one file would escape its refusals. No directory segment
    ends in `SUFFIX` (no test directory of `tests/platform` does): the table holds `x.py` as the file `x.json`, so a
    directory `x.json/` of `x.json/test_y.py` could not stand beside it (Review 1 of #2201 at 6e8b886b). The name must
    be valid UTF-8 text, without a surrogate code point: JSON decodes an escaped lone surrogate, and Python writes it as
    the byte it escapes, so `hub/test_\\udcc3\\udca9.py` would be a second spelling of the file `hub/test_é.py`
    (Review 2 of #2201 at 16fd001e)."""
    if "\\" in name or "\0" in name:
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    segments = name.split("/")
    return (
        all(segment and not segment.startswith(".") for segment in segments)
        and not any(segment.endswith(SUFFIX) for segment in segments[:-1])
        and segments[-1].endswith(".py")
    )


def _load_directory(path: Path) -> dict[str, float]:
    """The table directory `path`: every file `<test file without .py>.json` holding one JSON number of seconds
    (`_is_seconds`)."""
    found: dict[str, float] = {}
    for file in sorted(path.rglob("*")):
        if file.is_dir():
            continue
        name = file.relative_to(path).as_posix()
        if not name.endswith(SUFFIX) or not _is_test_file(name.removesuffix(SUFFIX) + ".py"):
            raise ShardError(f"{path}: {name} is no file of seconds (<test file without .py>{SUFFIX})")
        try:
            seconds = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ShardError(f"{path}: {name} holds no seconds ({error})") from error
        if not _is_seconds(seconds):
            raise ShardError(f"{path}: {name} must hold its seconds from 0 to {MAX_SECONDS:g} as one number")
        found[name.removesuffix(SUFFIX) + ".py"] = float(seconds)
    return found


def load_seconds(path: Path = SECONDS_FILE) -> dict[str, float]:
    """The measured seconds per test file of `path`, a table directory (module docstring) or a file of the report's
    format; a missing or malformed table stops the run."""
    if path.is_dir():
        return _load_directory(path)
    return _files(path, _read_report(path))


def _read_report(path: Path) -> dict[str, Any]:
    """The JSON object of a file of the report's format at `path`, read and decoded once; a directory, an unreadable or
    undecodable file and anything but an object with `files` are refused."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ShardError(f"{path}: no table of seconds per test file ({error})") from error
    if not isinstance(payload, dict) or "files" not in payload:
        raise ShardError(f"{path}: no table of seconds per test file (no object with files)")
    return payload


def _files(path: Path, payload: Mapping[str, Any]) -> dict[str, float]:
    """The seconds per test file of a report's `payload` (`_read_report`): every name a test file in its canonical form
    (`_is_test_file`), every value seconds from 0 to `MAX_SECONDS` (`_is_seconds`)."""
    files = payload["files"]
    if not isinstance(files, dict) or not all(
        isinstance(name, str) and _is_test_file(name) and _is_seconds(seconds) for name, seconds in files.items()
    ):
        raise ShardError(
            f"{path}: files must map test files (canonical relative paths) to seconds from 0 to {MAX_SECONDS:g}"
        )
    return {name: float(seconds) for name, seconds in files.items()}


def _fs_limit(path: Path, name: str, fallback: int) -> int:
    """The limit `name` of `os.pathconf` at `path`, `fallback` where the system names none (no `pathconf`, an error,
    or no limit)."""
    try:
        value = os.pathconf(path, name)
    except (AttributeError, OSError, ValueError):
        return fallback
    return value if value > 0 else fallback


def write_seconds(path: Path, files: Mapping[str, float]) -> None:
    """Write `files` into the table directory `path`, one file per test file (module docstring), each replaced if it
    is there; the files of other test files stay. A name that is no test file in its canonical form (`_is_test_file`)
    or a value that is no seconds from 0 to `MAX_SECONDS` (`_is_seconds`) is refused before the first file is
    written, and so is a name whose file clashes with the table on disk (a directory where its file goes, or a file
    where one of its directories goes, such as an empty directory `x.json/` for `x.py`) or whose file the file system
    cannot name (a segment above its
    `PC_NAME_MAX`, the path above its `PC_PATH_MAX`: `zznew/` and 252 `z` with `.py` is a test file of 255 bytes whose
    table file needs 257, Review 2 of #2201 at 16fd001e), so the table stays as it was."""
    for name, seconds in files.items():
        if not _is_test_file(name) or not _is_seconds(seconds):
            raise ShardError(f"{path}: {name!r}: no test file with seconds from 0 to {MAX_SECONDS:g}")
    # the limits of the file system of the table, or of the nearest directory above it that exists
    place = next(directory for directory in (path, *path.parents) if directory.exists())
    name_max, path_max = _fs_limit(place, "PC_NAME_MAX", 255), _fs_limit(place, "PC_PATH_MAX", 4096)
    for name in files:
        file = Path(name.removesuffix(".py") + SUFFIX)
        # a path with its terminating NUL must fit PC_PATH_MAX
        if any(len(os.fsencode(part)) > name_max for part in file.parts) or len(os.fsencode(path / file)) >= path_max:
            raise ShardError(f"{path}: {name!r}: its file's name is longer than the file system allows")
    for name in files:
        parts = Path(name.removesuffix(".py") + SUFFIX).parts
        blocked = [path.joinpath(*parts[:depth]) for depth in range(len(parts))]
        if path.joinpath(*parts).is_dir() or any(place.exists() and not place.is_dir() for place in blocked):
            raise ShardError(f"{path}: {name!r}: its file clashes with a file or directory of the table")
    for name, seconds in files.items():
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


def pieces(seconds: float, limit: float | None) -> int:
    """The pieces a test file of `seconds` is dealt out in: `ceil(seconds / limit)` above `limit`, at most `MAX_PIECES`,
    else one (also without a limit). The cap comes before the rounding, so a quotient beyond every integer (`1e308`
    over `180`, or over a denormal limit: infinity) costs nothing."""
    if limit is None or seconds <= limit:
        return 1
    return math.ceil(min(seconds / limit, MAX_PIECES))


def deal(paths: Iterable[str], count: int, seconds: Mapping[str, float], limit: float | None) -> dict[str, list[int]]:
    """{test file: the 1-based shard of each of its pieces among `count`}: every file in `pieces` of equal seconds,
    the longest piece first (ties by path, then by piece), each to the shard with the fewest seconds so far, as
    `assign` deals whole files; without a file above `limit` the same shards as `assign`."""
    loads = [0.0] * count
    found: list[tuple[float, str, int]] = []
    for path in set(paths):
        total = seconds.get(path, DEFAULT_SECONDS)
        parts = pieces(total, limit)
        found += [(total / parts, path, piece) for piece in range(parts)]
    shards: dict[str, list[int]] = {}
    for weight, path, _piece in sorted(found, key=lambda entry: (-entry[0], entry[1], entry[2])):
        index = min(range(count), key=lambda shard: (loads[shard], shard))
        shards.setdefault(path, []).append(index + 1)
        loads[index] += weight
    return shards


def split_limit() -> float | None:
    """The limit of `SPLIT_VARIABLE`, None when it is unset or empty; a value that is no finite number of at least
    `MIN_SPLIT` seconds stops the run."""
    value = os.environ.get(SPLIT_VARIABLE, "").strip()
    if not value:
        return None
    try:
        limit = float(value)
    except ValueError:
        limit = 0.0
    if not math.isfinite(limit) or limit < MIN_SPLIT:
        raise ShardError(f"{SPLIT_VARIABLE} must be a finite number of at least {MIN_SPLIT:g} seconds, not {value!r}")
    return limit


LISTED = "_pytest_shard_listed"
"""The attribute of the pytest config that holds `{listed test file: its shard}` (`pytest_configure`)."""
SPLIT = "_pytest_shard_split"
"""The attribute of the pytest config that holds `{listed test file dealt out in pieces: the shard of each piece}`
(`pytest_configure`, `SPLIT_VARIABLE`)."""
PLAN = "_pytest_shard_plan"
"""The attribute of the pytest config that holds the identity of the shards' plan (`plan_id`) while files are split."""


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
    name = path.relative_to(root).as_posix()
    split: dict[str, list[int]] = getattr(config, SPLIT, {})
    if name in split:
        return None if index in split[name] else True
    shard = shards.get(name)
    return True if shard is not None and shard != index else None


def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    value = os.environ.get(VARIABLE, "")
    if not value:
        return
    index, count = parse(value)
    listed: dict[str, int] = getattr(config, LISTED, (index, {}))[1]
    split: dict[str, list[int]] = getattr(config, SPLIT, {})
    # the collected files the listing lacks: every shard collects all of them, and deals out just those
    rest = assign(
        (
            name
            for name in (item.nodeid.split("::", 1)[0] for item in items)
            if name not in listed and name not in split
        ),
        count,
        load_seconds(SECONDS_FILE),
    )
    shards = {**rest, **listed}
    kept: list[Any] = []
    dropped: list[Any] = []
    # a file dealt out in pieces: its tests in collection order, the i-th to piece i mod the count of its pieces
    position: dict[str, int] = {}
    for item in items:
        name = item.nodeid.split("::", 1)[0]
        if name in split:
            order = position.get(name, 0)
            position[name] = order + 1
            mine = split[name][order % len(split[name])] == index
        else:
            mine = shards[name] == index
        (kept if mine else dropped).append(item)
    items[:] = kept
    if dropped:
        config.hook.pytest_deselected(items=dropped)


class Report:
    """The seconds per test file of this run, written to `path` whenever the reported test file changes; with the
    pieces of every split file it names (`split`: {file: the shard of each piece}, `SPLIT`), the plan they belong to
    (`plan`, `plan_id`) and, once the session ran every collected test to its end, `complete` (`pytest_sessionfinish`).
    """

    def __init__(self, path: str, shard: str, split: Mapping[str, list[int]] | None = None, plan: str = "") -> None:
        self.path = Path(path)
        self.shard = shard
        self.split = dict(split or {})
        self.plan = plan
        self.files: dict[str, float] = {}
        self.current = ""
        self.complete = False
        self.collected: int | None = None
        self.finished: set[str] = set()
        self.crashed = False

    def pytest_collection_finish(self, session: Any) -> None:
        """The tests of a run without xdist workers (`-n 0`), after the shard's deselection."""
        self.collected = len(session.items)

    def pytest_xdist_node_collection_finished(self, node: Any, ids: list[str]) -> None:
        """The tests of a run with xdist workers, as each worker collected them (every worker collects the same)."""
        self.collected = len(ids)

    def pytest_testnodedown(self, node: Any, error: object) -> None:
        """An xdist worker that went down with an error (it crashed): its running test never finished, and when the
        restarts run out (`--max-worker-restart`) xdist ends the run with tests unrun, still with exit status 1."""
        if error:
            self.crashed = True

    def pytest_runtest_logreport(self, report: Any) -> None:
        name = report.nodeid.split("::", 1)[0]
        if self.current and name != self.current:
            self.write()
        self.current = name
        self.files[name] = self.files.get(name, 0.0) + float(report.duration)
        # a test is finished with its teardown; xdist reports the test of a crashed worker as `???`, without one
        if report.when == "teardown":
            self.finished.add(report.nodeid)

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        """The last write; `complete` only when every collected test ran to its end: the session ended with its tests
        passed or failed (not interrupted, as by the job's time limit, nor stopped early by `--maxfail` or `-x`), no
        xdist worker crashed, and every collected test finished its teardown. A shard that ran out of time or lost a
        worker leaves its report without it: the renewal counts none of its pieces and lets it only raise the entry of
        a whole file (`_renewed`)."""
        self.complete = (
            int(exitstatus) in (0, 1)
            and not session.shouldfail
            and not session.shouldstop
            and not self.crashed
            and self.collected is not None
            and len(self.finished) >= self.collected
        )
        self.write()

    def write(self) -> None:
        payload: dict[str, Any] = {
            "shard": self.shard,
            "files": {name: round(self.files[name], 1) for name in sorted(self.files)},
        }
        split = {name: list(self.split[name]) for name in sorted(self.files) if name in self.split}
        if split:
            payload["split"] = split
            payload["plan"] = self.plan
        if self.complete:
            payload["complete"] = True
        self.path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")


def _optional_xdist_hooks() -> None:
    """Mark the hooks of xdist that `Report` implements as optional, so a run without xdist does not refuse them as
    unknown hooks. pytest is imported here, in a run, not at the top: the job `plan` imports this module without it."""
    import pytest  # noqa: PLC0415

    for name in ("pytest_xdist_node_collection_finished", "pytest_testnodedown"):
        pytest.hookimpl(optionalhook=True)(getattr(Report, name))


def plan_id(dealt: Mapping[str, list[int]], count: int) -> str:
    """The identity of a plan of `count` shards (`deal`): a hash of every listed file with the shards of its pieces, so
    the reports of two plans that deal one split file alike but differ elsewhere never add up (`_renewed`)."""
    text = json.dumps({"count": count, "files": {name: list(dealt[name]) for name in sorted(dealt)}}, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def pytest_configure(config: Any) -> None:
    value = os.environ.get(VARIABLE, "")
    if value:
        index, count = parse(value)
        files = listed_files(config)
        if files is not None:
            limit = split_limit()
            seconds = load_seconds(SECONDS_FILE)
            if limit is None:
                setattr(config, LISTED, (index, assign(files, count, seconds)))
            else:
                dealt = deal(files, count, seconds, limit)
                whole = {name: shards[0] for name, shards in dealt.items() if len(shards) == 1}
                setattr(config, LISTED, (index, whole))
                setattr(config, SPLIT, {name: shards for name, shards in dealt.items() if len(shards) > 1})
                setattr(config, PLAN, plan_id(dealt, count))
    path = os.environ.get(REPORT_VARIABLE, "")
    # an xdist worker sends its reports to the controller, which counts every test once
    if path and not hasattr(config, "workerinput"):
        _optional_xdist_hooks()
        report = Report(path, os.environ.get(VARIABLE, ""), getattr(config, SPLIT, {}), getattr(config, PLAN, ""))
        config.pluginmanager.register(report, "pytest_shard_report")


class _Meta:
    """What a report says besides its seconds (`_report_meta`)."""

    def __init__(self, shard: tuple[int, int] | None, split: dict[str, list[int]], plan: str, complete: bool) -> None:
        self.shard = shard
        self.split = split
        self.plan = plan
        self.complete = complete


def _report_meta(path: Path, payload: Mapping[str, Any]) -> _Meta:
    """The shard (`(index, count)`, None for a report of a run without `PYTEST_SHARD`), the pieces of the split files
    (`{file: [shard of each piece]}`, each among the shards of its count and each file among the measured `files`),
    their plan (`plan_id`) and whether the run finished (`complete`) of the report at `path` (`payload`, `_read_report`,
    its `files` checked by `_files`); anything malformed stops the renewal."""
    value = payload.get("shard", "")
    if not isinstance(value, str):
        raise ShardError(f"{path}: the shard must be <index>/<count> or empty")
    shard = parse(value) if value.strip() else None
    split = payload.get("split", {})
    if not isinstance(split, dict) or not all(
        isinstance(name, str)
        and isinstance(shards, list)
        and len(shards) > 1
        and all(isinstance(number, int) and not isinstance(number, bool) and number >= 1 for number in shards)
        for name, shards in split.items()
    ):
        raise ShardError(f"{path}: split must map test files to the shards of their pieces")
    # `Report.write` names the pieces only of files it measured: a piece list of another file would leave a measured
    # piece to be renewed as a whole file
    unmeasured = sorted(set(split) - set(payload["files"]))
    if unmeasured:
        raise ShardError(f"{path}: split names test files the report does not measure: {unmeasured}")
    if split and shard is None:
        raise ShardError(f"{path}: pieces of split files without a shard")
    if shard is not None and any(number > shard[1] for shards in split.values() for number in shards):
        raise ShardError(f"{path}: pieces on shards beyond the count {shard[1]}")
    plan = payload.get("plan", "")
    if not isinstance(plan, str) or bool(split) != bool(plan):
        raise ShardError(f"{path}: the plan must name the split files' plan, and only beside them")
    complete = payload.get("complete", False)
    if not isinstance(complete, bool):
        raise ShardError(f"{path}: complete must be true or false")
    return _Meta(shard, {name: list(shards) for name, shards in split.items()}, plan, complete)


PIECES_MISSING = "not every shard of its pieces reported it complete"
"""Why `_renewed` leaves a split file out: a piece's report is missing or its run did not finish."""
UNFINISHED_LOWER = "a run that did not finish measured it below its entry"
"""Why `_renewed` leaves a whole file out: its report lacks `complete` and its seconds are below the table's entry."""


def _renewed(reports: list[Path], table: Mapping[str, float]) -> tuple[dict[str, float], dict[str, str]]:
    """The seconds per test file of `reports` (`main`) against the current `table`, and the files left out with the
    reason (`PIECES_MISSING`, `UNFINISHED_LOWER`). A whole file one report names takes its seconds; from a report
    without `complete` (a shard or part cut off by the job's time limit, whose report keeps the seconds of the tests
    that finished, also of files still running on another worker) they are a lower bound: they only raise the file's
    entry, so a cut-off run still records a file that got slower, and a file the table lacks takes them. Several
    reports may name a file only as the pieces of one split file of one plan (`_pieces_left`): every report names a
    shard of the same count, each shard once, each of them names the file with the same pieces (`split`) and holds one
    of them; they add up. Every other file several reports name is
    refused, in any order: a whole file of two shards or of two plans (counts that differ), and a file a report without
    a shard (the jobs `timing` and `realhub`) names beside any other report. The pieces of a split file belong to one
    plan only when every report names the same `plan_id` (two plans may deal the file alike and differ elsewhere): other
    pieces are refused. A split file counts only when the reports of exactly the shards of its pieces name it and each
    of them finished its run (`complete`): from fewer (a shard that was cancelled or whose report never uploaded), or
    from a shard cut off by the job's time limit, its sum is a fraction of the file, which would deal it out whole and
    too long in the next plan, so it is left out and keeps its entry of the table, as a file no report names does
    (`main`)."""
    seen: set[tuple[int, int]] = set()
    counts: set[int] = set()
    named: dict[str, list[tuple[Path, _Meta, float]]] = {}
    for report in reports:
        # each report read and decoded once; a table directory or a broken file is refused (`main` prints it)
        payload = _read_report(report)
        measured = _files(report, payload)
        meta = _report_meta(report, payload)
        if meta.shard is not None:
            if meta.shard in seen:
                raise ShardError(f"{report}: shard {meta.shard[0]}/{meta.shard[1]} another report names too")
            seen.add(meta.shard)
            counts.add(meta.shard[1])
            if len(counts) > 1:
                raise ShardError(f"{report}: shards of plans of different counts {sorted(counts)}")
        for name, seconds in measured.items():
            named.setdefault(name, []).append((report, meta, seconds))
    files: dict[str, float] = {}
    left: dict[str, str] = {}
    for name, entries in sorted(named.items()):
        metas = [meta for _path, meta, _seconds in entries]
        total = round(sum(seconds for _path, _meta, seconds in entries), 1)
        reason = _pieces_left(name, [str(path) for path, _meta, _seconds in entries], metas)
        # a whole file: one report (`_pieces_left` refuses several)
        if reason is None and metas[0].split.get(name) is None and not metas[0].complete:
            reason = UNFINISHED_LOWER if name in table and total < table[name] else None
        if reason is None:
            files[name] = total
        else:
            left[name] = reason
    return files, left


def _pieces_left(name: str, paths: list[str], metas: list[_Meta]) -> str | None:
    """`_renewed` for the reports `metas` (at `paths`) of one file: a refusal of a file several reports name other than
    as the pieces of one split file of one plan, `PIECES_MISSING` for a split file whose pieces did not all report
    complete, else None (a whole file of one report, or a split file whose pieces all finished)."""
    if len(metas) > 1 and any(meta.shard is None for meta in metas):
        raise ShardError(f"{name}: a report without a shard and another report name it: {paths}")
    pieces = metas[0].split.get(name)
    if len(metas) > 1 and (pieces is None or any(meta.split.get(name) != pieces for meta in metas)):
        raise ShardError(f"{name}: several reports name it, not as the pieces of one split file: {paths}")
    if pieces is None:
        return None
    if any(meta.plan != metas[0].plan for meta in metas):
        raise ShardError(f"{name}: its pieces belong to different plans: {paths}")
    # a report with pieces names its shard (`_report_meta`)
    reported = {cast(tuple[int, int], meta.shard)[0] for meta in metas}
    if not reported <= set(pieces):
        raise ShardError(f"{name}: a report of a shard that holds no piece of it names it: {paths}")
    if reported != set(pieces) or not all(meta.complete for meta in metas):
        return PIECES_MISSING
    return None


def main(argv: list[str]) -> int:
    """`pytest_shard.py <table directory> <report>...`: renew the table from the reports of the shards of a run; the
    pieces of one split file of one plan add up, and every other file several reports name is refused (`_renewed`); a
    test file no report names keeps its file, and so do a split file the finished report of a piece's shard is missing
    for and a whole file an unfinished run measured below its entry, which the output names. Every name and value of
    every report is checked before the first file of the table is written (`_renewed`, `write_seconds`), so a refused
    report leaves the table as it was."""
    if len(argv) < 2:
        print("usage: pytest_shard.py <table directory> <report>...", file=sys.stderr)
        return 2
    table, reports = Path(argv[0]), [Path(name) for name in argv[1:]]
    if not table.is_dir():
        print(f"{table}: no table directory", file=sys.stderr)
        return 2
    try:
        files, left = _renewed(reports, load_seconds(table))
        write_seconds(table, files)
    except ShardError as error:
        print(error, file=sys.stderr)
        return 1
    for name, reason in left.items():
        print(f"{name}: {reason}; its seconds stay as they were", file=sys.stderr)
    print(f"{len(files)} test files written to {table}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
