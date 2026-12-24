"""The heavy results check: does every heavy test have a fresh pass?

    python3 -I scripts/heavy_results_check.py [--commit <sha>] [--json <file>] [--list <file>]

It reads `docs/platform/test-results.csv`, the definition `tests/platform/heavy-suites.json` and the source of the tests
(`scripts/heavy_tests.py`), and starts no test. It needs no dependency of the project. The release
`staging` -> `main` requires it (ADR-2559), and the release gate runs it there; for `develop` -> `staging` a person may
start it, and it holds nothing.

With `--commit` it judges the files of that commit of the repository instead of its own directory. It fetches them as
data: nothing of the commit is run, and a symbolic link in it stays a plain file.

It passes only when every heavy test of the source has a row with the result `pass` and a last run younger than
`max_age_hours`, and when no row is left over. Anything it cannot tell for certain does not pass (`REASONS`). A job the
definition names under `jobs` (a build, a lint, a coverage gate) counts like a test. A test the definition lists under
`skipped` with a reason passes only without a result, because one that ran is no skip any more, and every report names
it. The row of a test under `outside`, which no heavy suite runs, may stay without a fresh pass: it counts only when it
failed, when its result has another form or when the source does not hold its test any more.

The limit holds at the moment of judging, without a reserve: a run is too old once it is `max_age_hours` old.
`valid_until` is the time at which the oldest run of a green verdict gets too old. Whoever uses a green verdict later
compares that time with the clock.

Output: the first line is a message of at most 140 characters, for a commit status; then a summary in Markdown. `--json`
writes the verdict for programs. `--list` writes the tests of the source in the format of the result file, so that

    python3 scripts/last_test_results.py --prune <list>

drops the rows without a test and adds the missing ones. While a test file is not readable, `--list` writes nothing,
since the rows of its tests would be dropped. The two files of an earlier run are deleted first in every case, when they
are regular files or links to such. An option is refused and its file stays as it is when it names a file the check
reads or any other file that exists in the repository, and so are both when they name the same file; the file of an
option that is not refused is deleted all the same. Exit code: 0 passed, 1 not passed, 2 not judged, because the
definition, the result file, a test file or the commit cannot be read or has another form, an option was refused or one
of the two files was not written.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/DFXswiss/agent.git"
SCHEMA = "heavy-results-check/v1"
MESSAGE = 140
"""The longest description GitHub takes for a commit status."""
NAMED = 20
"""How many tests of a reason the reports name."""
COMMIT = re.compile(r"[0-9a-f]{40}")
GIT_SECONDS = 40
"""How long all calls of Git for one commit may take together."""

RUN = (
    "run its suite on develop, for a row `job::` by the workflow `heavy-results`, "
    "and enter the reports with `scripts/last_test_results.py`"
)
PRUNE = "write the tests with `--list <file>`, then run `scripts/last_test_results.py --prune <file>`"
REASONS = {
    "failed": ("failed", f"fix it, then {RUN}"),
    "too_old": ("too old", RUN),
    "no_result": ("without a result", f"it was skipped or cut short: {RUN} where it does not skip"),
    "never_ran": ("never ran", RUN),
    "no_row": ("not in the file", RUN),
    "future": ("run in the future", f"the clock of the test machine was wrong: {RUN}"),
    "unreadable": ("unreadable", f"the time or the result of the row has another form: {RUN}"),
    "no_test": ("rows without a test", PRUNE),
    "unclaimed": ("in no suite", "name its path in `tests/platform/heavy-suites.json`"),
    "source": ("files not readable", "write the tests of the file in a form `scripts/heavy_tests.py` follows"),
    "skip_ran": ("listed skips with a pass", "remove the entry from `tests/platform/heavy-suites.json`: the test runs"),
    "no_skip": ("listed skips without a test", "remove the entry from `tests/platform/heavy-suites.json`"),
    "empty_suite": ("suites without a test", "correct its paths in `tests/platform/heavy-suites.json`"),
}
"""Why the check does not pass, in the order of the message: the words of the message and what to do."""


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location(f"heavy_results_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


results = beside("last_test_results")
heavy = results.heavy_tests
TIME: str = results.TIME


class Verdict(NamedTuple):
    now: datetime
    problems: dict[str, list[str]]
    """The tests, rows, files or suites of each reason of `REASONS` that holds, sorted."""
    heavy: dict[str, int]
    """The number of judged heavy tests and jobs of each suite, so without the listed skips."""
    to_run: list[str]
    """The suites whose tests need a run, in the order of the definition."""
    valid_until: datetime | None
    skipped: dict[str, str]
    max_age_hours: int

    @property
    def passed(self) -> bool:
        return not self.problems


def reason_of(run: Any, now: datetime, max_age: timedelta) -> str | None:
    """Why the row of a heavy test does not pass, None when it does."""
    if run.result == "fail":
        return "failed"
    if run == results.NEVER:
        return "never_ran"
    last = time_of(run.last_run)
    if last is None or run.result not in ("pass", ""):
        return "unreadable"
    if last > now:
        return "future"
    if run.result == "":
        return "no_result"
    return "too_old" if last + max_age <= now else None


def reason_of_skip(run: Any) -> str | None:
    """Why the row of a listed skip does not pass: it has a result."""
    if run.result == "":
        return None
    return {"fail": "failed", "pass": "skip_ran"}.get(run.result, "unreadable")


def reason_of_leftover(suite: str | None, run: Any, stands: bool) -> str | None:
    """Why a row without a test of a suite does not pass, None when it may stay. `stands`: its test is one under
    `outside` the source still holds."""
    if stands:
        return {"fail": "failed", "pass": None, "": None}.get(run.result, "unreadable")
    return {None: "unclaimed", heavy.LIGHT: None}.get(suite, "no_test")


def time_of(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, TIME).replace(tzinfo=UTC) if results.TIME_FORM.fullmatch(text) else None
    except ValueError:
        return None


def rows_by_test(rows: Sequence[str], inventory: Any) -> tuple[dict[str, list[str]], list[str]]:
    """The rows of every test of the source, and the rows no test has."""
    exact = {test.name for test in inventory.tests if test.pattern is None}
    held = set(rows)
    owned = {name: [name] if name in held else [] for name in exact}
    by_file: dict[str, list[Any]] = {}
    for test in (test for test in inventory.tests if test.pattern is not None):
        owned[test.name] = []
        by_file.setdefault(heavy.file_of(test.name), []).append(test)
    left = []
    for row in rows:
        if row in exact:
            continue
        candidates = by_file.get(heavy.file_of(row), ())
        fitting = [test for test in candidates if row != test.stand_in and test.pattern.fullmatch(row)]
        for test in fitting:
            owned[test.name].append(row)
        if not fitting:
            left.append(row)
    return owned, left


def standing_outside(left: Sequence[str], definition: Any, inventory: Any) -> set[str]:
    """The rows under `outside` whose test the source still holds."""
    rows = [row for row in left if definition.suite_of(row) == heavy.OUTSIDE]
    standing: set[str] = heavy.standing(inventory.root, definition, rows)
    return standing


def judge(rows: Mapping[str, Any], definition: Any, inventory: Any, now: datetime) -> Verdict:
    """The verdict over the rows of the result file, at the time `now`."""
    problems: dict[str, set[str]] = {reason: set() for reason in REASONS}
    counts = {suite.name: 0 for suite in definition.suites}
    tested: set[str] = set()
    to_run: set[str] = set()
    last_runs: list[datetime] = []
    max_age = timedelta(hours=definition.max_age_hours)
    owned, left = rows_by_test(list(rows), inventory)
    for name, own in owned.items():
        suite = definition.suite_of(name)
        if suite in (None, heavy.OUTSIDE):
            problems["unclaimed"].add(name)
        elif suite != heavy.LIGHT:
            listed = name in definition.skipped
            if listed:
                for row in own:
                    if reason := reason_of_skip(rows[row]):
                        problems[reason].add(row)
                continue
            counts[suite] += 1
            if not name.startswith(heavy.JOB):
                tested.add(suite)
            for row in own or [name]:
                reason = reason_of(rows[row], now, max_age) if own else "no_row"
                if reason:
                    problems[reason].add(row)
                    to_run.add(suite)
                elif last := time_of(rows[row].last_run):
                    last_runs.append(last)
    standing = standing_outside(left, definition, inventory)
    for row in left:
        if reason := reason_of_leftover(definition.suite_of(row), rows[row], row in standing):
            problems[reason].add(row)
    problems["source"].update(inventory.unreadable)
    problems["no_skip"].update(definition.skipped.keys() - owned.keys())
    problems["empty_suite"].update(counts.keys() - tested)
    found = {reason: sorted(names) for reason, names in problems.items() if names}
    return Verdict(
        now=now,
        problems=found,
        heavy=counts,
        to_run=[suite.name for suite in definition.suites if suite.name in to_run],
        valid_until=None if found else min(last_runs) + max_age,
        skipped=dict(definition.skipped),
        max_age_hours=definition.max_age_hours,
    )


def short(name: str) -> str:
    """The last part of a test's name."""
    return re.split(r"::| > ", name)[-1]


def message(verdict: Verdict) -> str:
    """The verdict in one line of at most `MESSAGE` characters: the counts, then as many tests as fit."""
    if verdict.passed:
        total = sum(verdict.heavy.values())
        return (
            f"All {total} heavy tests passed within {verdict.max_age_hours} h; valid until {verdict.valid_until:{TIME}}"
        )
    counts = [f"{len(names)} {REASONS[reason][0]}" for reason, names in verdict.problems.items()]
    text = "Heavy tests: " + ", ".join(counts)
    if len(text) > MESSAGE:
        text = f"Heavy tests: {sum(map(len, verdict.problems.values()))} problems, {counts[0]}"
    mark = ": "
    for name in (short(name) for names in verdict.problems.values() for name in names):
        if len(text) + len(mark) + len(name) > MESSAGE:
            break
        text += mark + name
        mark = ", "
    return text


def summary(verdict: Verdict, definition: Any, inventory: Any) -> str:
    """The verdict for a person, in Markdown: what is wrong, which tests, and what to do."""
    lines = [
        f"# Heavy results check: {'passed' if verdict.passed else 'not passed'}",
        "",
        f"Judged at {verdict.now:{TIME}}: every heavy test needs a pass younger than {verdict.max_age_hours} hours.",
    ]
    if verdict.valid_until:
        lines.append(f"The verdict is valid until {verdict.valid_until:{TIME}}.")
    for reason, names in verdict.problems.items():
        words, remedy = REASONS[reason]
        lines += ["", f"## {len(names)} {words}", "", f"What to do: {remedy}.", ""]
        for name in names[:NAMED]:
            why = f" ({inventory.unreadable[name]})" if reason == "source" else ""
            lines.append(f"- `{name}`{why}")
        if len(names) > NAMED:
            lines.append(f"- and {len(names) - NAMED} more")
    if verdict.to_run:
        lines += ["", "## Suites to run", ""]
        for suite in definition.suites:
            if suite.name in verdict.to_run:
                with_it = f", also part of `{suite.called_by}`" if suite.called_by else ""
                lines.append(f"- `{suite.name}` (`{suite.workflow}`{with_it})")
    lines += ["", f"## {len(verdict.skipped)} listed skips, no result expected", ""]
    lines += [f"- `{name}`: {reason}" for name, reason in verdict.skipped.items()]
    lines += ["", "## Tests no heavy suite runs, no pass needed", ""]
    lines += [f"- `{path}`: {reason}" for path, reason in definition.outside.items()]
    return "\n".join(lines) + "\n"


def document(verdict: Verdict) -> dict[str, Any]:
    """The verdict for a program."""
    return {
        "schema": SCHEMA,
        "verdict": "passed" if verdict.passed else "failed",
        "message": message(verdict),
        "now": f"{verdict.now:{TIME}}",
        "valid_until": f"{verdict.valid_until:{TIME}}" if verdict.valid_until else None,
        "heavy_tests": verdict.heavy,
        "reasons": {
            reason: {
                "count": len(names),
                "text": REASONS[reason][0],
                "remedy": REASONS[reason][1],
                "first": names[:NAMED],
            }
            for reason, names in verdict.problems.items()
        },
        "suites_to_run": verdict.to_run,
        "skipped": verdict.skipped,
    }


def current(rows: Mapping[str, Any], definition: Any, inventory: Any) -> dict[str, Any]:
    """The tests of the source as rows without a run: `last_test_results.py --prune` keeps exactly these. The rows of a
    computed title stay as they are; so does a light row, because the source of the light Go tests is not read, and one
    under `outside` whose test still exists."""
    owned, left = rows_by_test(list(rows), inventory)
    names = {test.name for test in inventory.tests if test.pattern is None}
    names.update(row for own in owned.values() for row in own)
    names.update(row for row in left if definition.suite_of(row) == heavy.LIGHT)
    names |= standing_outside(left, definition, inventory)
    return dict.fromkeys(names, results.NEVER)


def fetched(commit: str, url: str, into: Path) -> Path:
    """The files the check reads, of the commit `commit` of the repository `url`, in the empty directory `into`."""
    if not COMMIT.fullmatch(commit):
        raise ValueError("the commit is no full lower-case SHA")
    deadline = time.monotonic() + GIT_SECONDS

    def git(*args: str) -> None:
        command = ["git", "-C", str(into), *args]
        quiet = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        left = deadline - time.monotonic()
        subprocess.run(command, check=True, capture_output=True, timeout=left, env=quiet)

    results_file = results.RESULTS.relative_to(results.ROOT).as_posix()
    try:
        git("init", "--quiet")
        git("config", "core.symlinks", "false")
        git("remote", "add", "origin", url)
        git("fetch", "--quiet", "--depth=1", "--no-tags", "--filter=blob:none", "origin", commit)
        git("sparse-checkout", "set", "--no-cone", "/tests/", f"/{results_file}")
        git("checkout", "--quiet", "FETCH_HEAD")
        definition = heavy.load(into)
        places = {place.root for place in definition.discovery.values()}
        # whether the source still holds the test of a row under `outside` shows only in its file
        places.update(definition.outside)
        git("sparse-checkout", "add", *(f"/{place}" for place in sorted(places)))
    except subprocess.SubprocessError as error:
        raise ValueError(f"commit {commit[:8]} could not be fetched ({type(error).__name__})") from error
    return into


def main(argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that every heavy test has a fresh pass.")
    parser.add_argument("--commit", help="judge the files of this commit (full SHA) instead of this directory")
    parser.add_argument("--url", default=REPOSITORY, help="the repository that holds the commit")
    parser.add_argument("--json", type=Path, help="write the verdict for programs to this file")
    parser.add_argument("--list", type=Path, help="write the tests of the source to this file")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as empty:
        return run(args, root, Path(empty), now)


def run(args: argparse.Namespace, root: Path, empty: Path, now: datetime | None) -> int:
    """The check itself. `empty` takes the files of `--commit`; the files of the options are held against the
    repository `root`, whatever commit is judged."""
    targets = {option: target for option, target in (("--json", args.json), ("--list", args.list)) if target}
    refused = refusals(targets, root, root / results.RESULTS.relative_to(results.ROOT))
    try:
        clear(target for option, target in targets.items() if option not in refused)
        if refused:
            raise results.ReportError(next(iter(refused.values())))
        if args.commit is not None:
            root = fetched(args.commit, args.url, empty)
        definition = heavy.load(root)
        # the bytes: reading as text would turn other line ends into the ones of the script
        text = (root / results.RESULTS.relative_to(results.ROOT)).read_bytes().decode("utf-8")
        rows = results.table(text)
        if results.text_of(rows) != text:
            why = "a row twice, the order or the line ends"
            raise results.ReportError(f"not as `scripts/last_test_results.py` writes it ({why})")
        inventory = heavy.tests_of(root, definition)
        verdict = judge(rows, definition, inventory, now or datetime.now(UTC).replace(microsecond=0))
        if args.list and not inventory.unreadable:
            args.list.write_text(results.text_of(current(rows, definition, inventory)), encoding="utf-8")
        if args.json:
            write(args.json, document(verdict))
    except (OSError, ValueError, TypeError, csv.Error) as error:
        # the directory of a commit is a random name that says nothing
        return not_judged(str(error).replace(f"{empty}/", ""), None if "--json" in refused else args.json)
    print(message(verdict), summary(verdict, definition, inventory), sep="\n\n", end="")
    if args.list and inventory.unreadable:
        print(f"{args.list} not written: {len(inventory.unreadable)} files not readable", file=sys.stderr)
        return 2
    return 0 if verdict.passed else 1


def refusals(targets: Mapping[str, Path], root: Path, held: Path) -> dict[str, str]:
    """Why an option is refused, by its name. `targets` are the files the options name, `held` is the result file."""
    if len({os.path.realpath(target) for target in targets.values()}) < len(targets):
        return dict.fromkeys(targets, f"--json and --list name the same file: {targets['--json']}")
    read = {os.path.realpath(path) for path in files_read(root)} if targets else set()
    top = os.path.realpath(root)
    found: dict[str, str] = {}
    for option, target in targets.items():
        # a link counts as itself and as the file it leads to
        places = {os.path.realpath(target), os.path.join(os.path.realpath(target.parent), target.name)}
        what = ""
        if os.path.realpath(held) in places:
            what = "the result file itself"
        elif places & read:
            what = "a file the check reads"
        elif any(Path(place).is_relative_to(top) and os.path.lexists(place) for place in places if not isdir(place)):
            what = "a file of the repository"
        if what:
            found[option] = f"--json and --list never write {what}: {target}"
    return found


def isdir(place: str) -> bool:
    """A directory, no link to one: writing to it fails anyway, and the message of the system says so."""
    return os.path.isdir(place) and not os.path.islink(place)


def files_read(root: Path) -> list[Path]:
    """The definition and, when it can be read, its light list and every test file."""
    found = [root / heavy.DEFINITION]
    try:
        definition = heavy.load(root)
        return [*found, root / definition.light_list, *(path for _kind, path in heavy.sources(root, definition))]
    except (OSError, ValueError, TypeError):
        return found  # `run` says why


def clear(targets: Iterable[Path]) -> None:
    """Deletes the files of an earlier run: its verdict must not stay, and its list would drop rows. Anything but a
    regular file or a link to one stays, and so does an open file of a process, such as `/dev/stdout`."""
    refused: OSError | None = None
    for target in targets:
        try:
            opened = os.path.realpath(target.parent).startswith("/proc/") or (
                target.is_symlink() and os.readlink(target).startswith("/proc/")
            )
            if target.is_file() and not opened:
                target.unlink()
        except OSError as error:
            refused = error
    if refused:
        raise refused


def not_judged(why: str, target: Path | None) -> int:
    """The exit code for no verdict, after saying why, also in the file `target` for programs."""
    line = f"Not judged: {why}".replace("\n", " ")[:MESSAGE]
    print(line)
    if target:
        try:
            write(target, {"schema": SCHEMA, "verdict": "error", "message": line, "valid_until": None})
        except OSError as error:
            print(f"{target} not written: {error}", file=sys.stderr)
    return 2


def write(path: Path, data: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
