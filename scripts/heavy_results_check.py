"""The heavy results check: does every heavy test run have a fresh pass?

    python3 -I scripts/heavy_results_check.py [--commit <sha>] [--json <file>]

It reads `docs/platform/test-results.csv` with its entries (`scripts/list_entries.py`), the definition
`tests/platform/heavy-suites.json` and the source of the tests (`scripts/heavy_tests.py`), and starts no test. It needs
no dependency of the project. The release `staging` -> `main` requires it (ADR-2559), and the release gate runs it
there. The light check of `develop` judges the same rows earlier (`platform-pr-check`, step "The two lists of the
release gate"); on a pull request into `develop` that step posts them as the check `heavy test rows`, which is no light
check (ADR-3478).

With `--commit` it judges the files of that commit of the repository instead of its own directory. It fetches them as
data: nothing of the commit is run, and a symbolic link in it stays a plain file.

It passes only when every run of the definition has a row with the result `pass` and a start younger than
`max_age_hours`, when no row is left over and when every heavy test of the source belongs to a run. Anything it cannot
tell for certain does not pass (`REASONS`). A row with the start 0 stands for a run that never ran, so it does not pass.
Every report names the tests the definition lists under `skipped`, which no run needs.

A row whose `ignored_until` lies ahead, by at most 30 days, holds nothing back, whatever its run says
(`scripts/response_times.py`, `ignored`). The first line has the count of these rows, and the report names each one with
its result and its end. A time further ahead or one that cannot be read does not pass.

The limit holds at the moment of judging: a run is too old once it is `max_age_hours` old. A green verdict names no time
until which it holds, so whoever needs one later runs the check again.

Output: the first line is a message of at most 140 characters, for a commit status; then a summary in Markdown. `--json`
writes the verdict for programs. The file of an earlier run is deleted first, when it is a regular file or a link to
one. The option is refused and its file stays as it is when it names a file the check reads or any other file that
exists in the repository, except the verdict of an earlier run (`earlier_verdict`): that one would outlive its run.
Exit code: 0 passed, 1 not passed, 2 not judged, because the definition, the result file, a test file or the commit
cannot be read or has another form, the option was refused or its file was not written.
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
from collections.abc import Mapping, Sequence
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
"""How many runs or tests of a reason the reports name."""
COMMIT = re.compile(r"[0-9a-f]{40}")
GIT_SECONDS = 40
"""How long all calls of Git for one commit may take together."""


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

RUN = "start it (`python3 scripts/heavy_tests.py <run>`) and enter its reports with `scripts/last_test_results.py`"
ROWS = "run `python3 scripts/last_test_results.py`, which writes one row per run of the definition"
REASONS = {
    "failed": ("failed", f"fix it, then {RUN}"),
    "too_old": ("too old", RUN),
    "never_ran": ("never ran", RUN),
    "no_row": ("not in the file", ROWS),
    "future": ("run in the future", f"the clock of the test machine was wrong: {RUN}"),
    "unreadable": ("unreadable", f"the time or the result of the row has another form: {RUN}"),
    "no_run": ("rows without a run", ROWS),
    "unclaimed": ("tests in no run", "name their path in a run of `tests/platform/heavy-suites.json`"),
    "source": ("files not readable", "write the tests of the file in a form `scripts/heavy_tests.py` follows"),
    "no_skip": ("listed skips without a test", "remove the entry from `tests/platform/heavy-suites.json`"),
    "empty_run": ("runs without a test", "correct their paths in `tests/platform/heavy-suites.json`"),
    **results.times.IGNORE_REASONS,
}
"""Why the check does not pass, in the order of the message: the words of the message and what to do."""


class Verdict(NamedTuple):
    now: datetime
    problems: dict[str, list[str]]
    """The runs, rows, files or tests of each reason of `REASONS` that holds, sorted."""
    runs: int
    """The number of runs of the definition."""
    to_run: list[str]
    """The runs that need a run, in the order of the definition."""
    skipped: dict[str, str]
    max_age_hours: int
    ignored: dict[str, tuple[str, datetime]]
    """The ignored runs in the order of the definition, each with its result and the time it counts again."""

    @property
    def passed(self) -> bool:
        return not self.problems


def reason_of(run: Any, now: datetime, max_age: timedelta) -> str | None:
    """Why the row of a run does not pass, None when it does."""
    if run.result == "fail":
        return "failed"
    if results.times.bare(run) == results.EMPTY:
        return "never_ran"
    last = time_of(run.last_run)
    if last is None or run.result != "pass":
        return "unreadable"
    if last > now:
        return "future"
    return "too_old" if last + max_age <= now else None


def time_of(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, TIME).replace(tzinfo=UTC) if results.TIME_FORM.fullmatch(text) else None
    except ValueError:
        return None


def judge(rows: Mapping[str, Any], definition: Any, inventory: Any, now: datetime) -> Verdict:
    """The verdict over the rows of the result file, at the time `now`."""
    problems: dict[str, set[str]] = {reason: set() for reason in REASONS}
    names = [run.name for run in definition.runs]
    max_age = timedelta(hours=definition.max_age_hours)
    to_run: list[str] = []
    ignored: dict[str, tuple[str, datetime]] = {}
    for name in names:
        reason = reason_of(rows[name], now, max_age) if name in rows else "no_row"
        until, wrong = results.times.ignored(rows[name].ignored_until, now) if name in rows else (None, "")
        if wrong:
            problems[wrong].add(name)
        if until:
            ignored[name] = (REASONS[reason][0] if reason else "passed", until)
        elif reason:
            problems[reason].add(name)
            to_run.append(name)
    problems["no_run"].update(rows.keys() - names)
    tests = {test.name for test in inventory.tests}
    claims = {test: definition.run_of(test) for test in tests}
    problems["unclaimed"].update(test for test, run in claims.items() if run in (None, heavy.OUTSIDE))
    problems["source"].update(inventory.unreadable)
    problems["no_skip"].update(definition.skipped.keys() - tests)
    problems["empty_run"].update(set(names) - {run for test, run in claims.items() if test not in definition.skipped})
    found = {reason: sorted(texts) for reason, texts in problems.items() if texts}
    return Verdict(
        now=now,
        problems=found,
        runs=len(names),
        to_run=to_run,
        skipped=dict(definition.skipped),
        max_age_hours=definition.max_age_hours,
        ignored=ignored,
    )


def message(verdict: Verdict) -> str:
    """The verdict in one line of at most `MESSAGE` characters: the counts, then as many names as fit."""
    ignored = f"{len(verdict.ignored)} ignored"
    if verdict.passed:
        count = f"{verdict.runs - len(verdict.ignored)} of" if verdict.ignored else "All"
        return f"{count} {verdict.runs} heavy test runs passed within {verdict.max_age_hours} h, {ignored}"
    counts = [f"{len(names)} {REASONS[reason][0]}" for reason, names in verdict.problems.items()]
    text = f"Heavy test runs: {ignored}, " + ", ".join(counts)
    if len(text) > MESSAGE:
        text = f"Heavy test runs: {ignored}, {sum(map(len, verdict.problems.values()))} problems, {counts[0]}"
    mark = ": "
    for name in (name for names in verdict.problems.values() for name in names):
        if len(text) + len(mark) + len(name) > MESSAGE:
            break
        text += mark + name
        mark = ", "
    return text


def summary(verdict: Verdict, definition: Any, inventory: Any) -> str:
    """The verdict for a person, in Markdown: what is wrong, with which runs, and what to do."""
    lines = [
        f"# Heavy results check: {'passed' if verdict.passed else 'not passed'}",
        "",
        f"Judged at {verdict.now:{TIME}}: every run needs a pass younger than {verdict.max_age_hours} hours.",
    ]
    for reason, names in verdict.problems.items():
        words, remedy = REASONS[reason]
        lines += ["", f"## {len(names)} {words}", "", f"What to do: {remedy}.", ""]
        for name in names[:NAMED]:
            why = f" ({inventory.unreadable[name]})" if reason == "source" else ""
            lines.append(f"- `{name}`{why}")
        if len(names) > NAMED:
            lines.append(f"- and {len(names) - NAMED} more")
    lines += ["", f"## {len(verdict.ignored)} ignored", ""]
    lines += [
        f"- `{name}`: {result}, ignored until {until:{TIME}}" for name, (result, until) in verdict.ignored.items()
    ]
    lines += ["", f"## {len(verdict.skipped)} tests listed as skipped, no result expected", ""]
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
        "runs": verdict.runs,
        "reasons": {
            reason: {
                "count": len(names),
                "text": REASONS[reason][0],
                "remedy": REASONS[reason][1],
                "first": names[:NAMED],
            }
            for reason, names in verdict.problems.items()
        },
        "to_run": verdict.to_run,
        "ignored": {
            name: {"result": result, "until": f"{until:{TIME}}"} for name, (result, until) in verdict.ignored.items()
        },
        "skipped": verdict.skipped,
    }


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

    results_file = results.RESULTS.relative_to(results.ROOT)
    kept = (f"/{results_file.as_posix()}", f"/{results.entries.folder(results_file).as_posix()}/")
    # every root the definition names today, so that one request brings all files; a root it names besides comes after
    try:
        git("init", "--quiet")
        git("config", "core.symlinks", "false")
        git("remote", "add", "origin", url)
        git("fetch", "--quiet", "--depth=1", "--no-tags", "--filter=blob:none", "origin", commit)
        git("sparse-checkout", "set", "--no-cone", "/tests/", "/web/tests/", "/web/e2e/", *kept)
        git("checkout", "--quiet", "FETCH_HEAD")
        roots = {place.root for place in heavy.load(into).discovery.values()}
        git("sparse-checkout", "add", *(f"/{root}" for root in sorted(roots)))
    except subprocess.SubprocessError as error:
        raise ValueError(f"commit {commit[:8]} could not be fetched ({type(error).__name__})") from error
    return into


def read(root: Path, processes: int = 1) -> tuple[Mapping[str, Any], Any, Any]:
    """The rows of the result file of the repository `root`, its definition and its tests, which so many `processes`
    read; an error of `run` for a file that cannot be read or has another form."""
    definition = heavy.load(root)
    file = root / results.RESULTS.relative_to(results.ROOT)
    # the bytes: reading as text would turn other line ends into the ones of the script
    text = file.read_bytes().decode("utf-8")
    if results.text_of(results.table(text), results.apart(text)) != results.completed(text):
        why = "a row twice, the order, the blank lines or the line ends"
        raise results.ReportError(f"not as `scripts/last_test_results.py` writes it ({why})")
    return results.held(file), definition, heavy.tests_of(root, definition, processes)


def main(argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None, processes: int = 1) -> int:
    """`processes` read the tests; only the script itself asks for several, since a copy of a process with threads may
    hang."""
    parser = argparse.ArgumentParser(description="Check that every heavy test run has a fresh pass.")
    parser.add_argument("--commit", help="judge the files of this commit (full SHA) instead of this directory")
    parser.add_argument("--url", default=REPOSITORY, help="the repository that holds the commit")
    parser.add_argument("--json", type=Path, help="write the verdict for programs to this file")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as empty:
        return run(args, root, Path(empty), now, processes)


def run(args: argparse.Namespace, root: Path, empty: Path, now: datetime | None, processes: int) -> int:
    """The check itself. `empty` takes the files of `--commit`; the file of `--json` is held against the
    repository `root`, whatever commit is judged."""
    refused = refusal(args.json, root, root / results.RESULTS.relative_to(results.ROOT)) if args.json else ""
    try:
        if refused:
            raise results.ReportError(refused)
        if args.json:
            clear(args.json)
        if args.commit is not None:
            root = fetched(args.commit, args.url, empty)
        rows, definition, inventory = read(root, processes)
        verdict = judge(rows, definition, inventory, now or datetime.now(UTC).replace(microsecond=0))
        if args.json:
            write(args.json, document(verdict))
    except (OSError, ValueError, TypeError, csv.Error) as error:
        # the directory of a commit is a random name that says nothing
        return not_judged(str(error).replace(f"{empty}/", ""), None if refused else args.json)
    print(message(verdict), summary(verdict, definition, inventory), sep="\n\n", end="")
    return 0 if verdict.passed else 1


def refusal(target: Path, root: Path, held: Path) -> str:
    """Why the file `target` of `--json` is refused, empty when it is not. `held` is the result file."""
    read = {os.path.realpath(path) for path in files_read(root)}
    top = os.path.realpath(root)
    # a link counts as itself and as the file it leads to
    places = {os.path.realpath(target), os.path.join(os.path.realpath(target.parent), target.name)}
    what = ""
    if os.path.realpath(held) in places:
        what = "the result file itself"
    elif places & read:
        what = "a file the check reads"
    elif any(
        Path(place).is_relative_to(top) and os.path.lexists(place) and not earlier_verdict(Path(place))
        for place in places
        if not isdir(place)
    ):
        what = "a file of the repository"
    return f"--json never writes {what}: {target}" if what else ""


def earlier_verdict(place: Path) -> bool:
    """Whether the file holds a whole verdict of this check (`write`)."""
    try:
        held = json.loads(place.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(held, dict) and held.get("schema") == SCHEMA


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


def clear(target: Path) -> None:
    """Deletes the file of an earlier run, whose verdict must not stay. Anything but a regular file or a link to one
    stays, and so does an open file of a process, such as `/dev/stdout`."""
    opened = os.path.realpath(target.parent).startswith("/proc/") or (
        target.is_symlink() and os.readlink(target).startswith("/proc/")
    )
    if target.is_file() and not opened:
        target.unlink()


def not_judged(why: str, target: Path | None) -> int:
    """The exit code for no verdict, after saying why, also in the file `target` for programs."""
    line = f"Not judged: {why}".replace("\n", " ")[:MESSAGE]
    print(line)
    if target:
        try:
            write(target, {"schema": SCHEMA, "verdict": "error", "message": line})
        except OSError as error:
            print(f"{target} not written: {error}", file=sys.stderr)
    return 2


def write(path: Path, data: Mapping[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main(processes=os.cpu_count() or 1))
