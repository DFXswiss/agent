"""Name the heavy test runs that are due, and start them one by one.

    python3 scripts/due_tests.py list                       what a release needs: runs and endpoints
    python3 scripts/due_tests.py list --base origin/develop what the change since that commit touches
    python3 scripts/due_tests.py check                      the same, and whether each of them was renewed and passed
    python3 scripts/due_tests.py run "<run>"...             start these runs, one after the other, and enter them
    python3 scripts/due_tests.py enter < <output>           enter the lines a run printed on another machine
    python3 scripts/due_tests.py select --base origin/develop --runs "<run>; <run>"   what due-tests.yml starts

`tests/platform/heavy-suites.json` defines the runs and what touches them (`scripts/heavy_tests.py`); the rule itself is
in `images/harness/topics/tests.md`.

`list` starts nothing. Without `--base` it names every run whose row holds back a release (`reason_of` of
`scripts/heavy_results_check.py`) and every endpoint whose measurement does (`scripts/response_times_check.py`). With
`--base` it compares the checkout, also what is not committed yet, with the commit it left that branch at, and names
each touched run with the files that touch it: `not renewed` until the branch entered a row of it, else the result of
the row. When develop entered a newer row of the same run meanwhile, that one stays and the run still counts as renewed.
But a run of the branch that failed stays a failure then, and an older row in place of the one the branch entered is no
pass. A central file touches no run; it is named as a hint. A row whose `ignored_until` lies ahead, by at most 30 days,
holds nothing back: it is counted in the first line and named with its state and that time. One further ahead or
unreadable is refused, in any row (`scripts/last_test_results.py` sets and takes it back). So is a time the branch set
or moved further ahead, in any row, more than 3 days ahead or without the ID of the task that repairs it, unless its
entry names the overrun of 100 ms the row is red for (`unrepaired`, ADR-3374); a time develop has stays valid until it
comes, but one for an overrun only for the run it was given for and while the row still names an overrun.

`check` is the same comparison with `origin/develop` (`--base` names another commit, `base_of`): it fails while a
touched run is not renewed or did not pass. It starts nothing and does not see whether the branch changed its files
again after the run. On a pull request the check `heavy test rows` asks for the same (`scripts/list_checks.py --rows`,
ADR-3478), which is no light check and has no result until every run has its row; the light checks run `check` on
develop, staging and main alone (`scripts/light_consistency.py`).

`run` starts one run with its own commands, in a directory of its own that is removed at the end, and needs no other
run. It lists the cases of the run first, so a case that did not run is noticed. What the suite's workflow installs has
to be there (`suites`); a run whose `needs` are not here is refused before it starts. Two runs with the same `alone`
wait for each other on one machine. The result comes from the reports alone; a run whose commands failed
although every test passed has failed. A run without a result (a program that is missing, a file that did not load, a
test that was left out) is named and leaves its row as it is.

`select` starts nothing. It prints for `.github/workflows/due-tests.yml` the runs that workflow starts and the suites
whose preparation they need, as two lines `runs=` and `suites=` with a list in JSON: the runs `--runs` names, separated
by `;` because a name may hold a comma, or without a name every run the change since `--base` touches. A name that is no
run is refused.

Every result is entered in the list `docs/platform/test-results.csv` and printed on standard output as one line of JSON;
everything else goes to standard error. A test VM keeps no file, so the checkout that commits the row reads that line
with `enter`. The line holds a hash of the run's commands and test files, and `enter` refuses one that is not of the
files of this checkout.

Exit code: 0 done, 1 a run failed, is not renewed or its line was refused, 2 a run has no result or nothing could be
read.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import functools
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, TextIO

ROOT = Path(__file__).resolve().parents[1]
BASE = "origin/develop"
BUNDLE_BASE = "origin/base"
"""The base in a clone of the platform's bundle, which holds no other branch of the repository."""
SCHEMA = "heavy-run/v1"
FIELDS = ("schema", "test", "last_run", "duration_seconds", "cpu_cores", "result", "sources")
NO_TESTS = 5
"""The exit code of pytest when a command selects no test, such as a run without a `timing` test."""
NOT_STARTED = (126, 127)
"""The exit codes of a shell, and of npm, for a program that is not there."""


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package)."""
    spec = importlib.util.spec_from_file_location(f"due_tests_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = beside("heavy_results_check")
results, heavy = check.results, check.heavy
times = beside("response_times_check")


class NoResult(Exception):
    """A run that gave no result; the message says why."""


class Checkout(NamedTuple):
    root: Path
    definition: Any
    inventory: Any

    @property
    def file(self) -> Path:
        path: Path = self.root / results.RESULTS.relative_to(results.ROOT)
        return path


def opened(root: Path) -> Checkout:
    definition = heavy.load(root)
    return Checkout(root, definition, heavy.tests_of(root, definition))


# What is due.


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def base_of(root: Path, named: str | None) -> str:
    """The commit to compare with: the one `named`, else `BASE`, or `BUNDLE_BASE` in a clone that has only that one."""
    if named is not None:
        return named

    def there(name: str) -> bool:
        call = ["git", "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"]
        return subprocess.run(call, cwd=root, check=False, capture_output=True).returncode == 0

    return BUNDLE_BASE if not there(BASE) and there(BUNDLE_BASE) else BASE


def changed(root: Path, base: str) -> tuple[str, list[str]]:
    """The commit this checkout left `base` at, and every file that differs from it, also an uncommitted one."""
    start = git(root, "merge-base", base, "HEAD").strip()
    differing = git(root, "diff", "--name-only", "--no-renames", "-z", start)
    new = git(root, "ls-files", "--others", "--exclude-standard", "-z")
    return start, sorted({name for name in (differing + new).split("\0") if name})


def table_at(root: Path, commit: str) -> dict[str, Any]:
    """The rows of the result file at `commit`, without its entries; none when it did not have the file in this form. A
    file that is there and cannot be read is an error: without it every row would look renewed."""
    name = results.RESULTS.relative_to(results.ROOT).as_posix()
    if not git(root, "ls-tree", "--name-only", commit, "--", name):
        return {}
    text = git(root, "show", f"{commit}:{name}")
    try:
        found: dict[str, Any] = results.table(text)
    except ValueError:
        return {}
    return found


def rows_at(root: Path, commit: str) -> Mapping[str, Any]:
    """`table_at` without the times of ignored rows."""
    return bare(table_at(root, commit))


def reasons(texts: Mapping[str, str], rows: Mapping[str, Any]) -> dict[str, str]:
    """Why the entries `texts` ignore each of `rows` until its time, empty where none says it."""
    found: dict[str, str] = results.entries.reasons(results.entries.TESTS, texts, rows)
    return found


def covers(old: Any, before: str, new: Any, why: str, now: datetime) -> bool:
    """Whether a commit with the row `old`, ignored for the reason `before`, already has the time of the row `new`,
    which is ignored for `why`. Only a time that is in force there `now` counts: one no check reads, in another form or
    too far ahead, ignored nothing, so the row is ignored anew. A time for an overrun holds that run alone, and only
    while the row still says so: with another reason in its place it would hold every later failure as well."""
    moment, over = results.entries.moment, results.entries.overrun  # a run may be written in two forms
    until, held = (results.times.ignored(row.ignored_until, now)[0] for row in (new, old))
    if until is None or held is None or until > held:
        return False
    return bool(not over(before) or (moment(new.last_run) == moment(old.last_run) and over(why)))


def unrepaired(root: Path, start: str, base: str, held: Mapping[str, Any], now: datetime) -> dict[str, str]:
    """The rows of the list `held` that are ignored longer than at `start`, where the branch left `base`, and at `base`
    now, although nobody may ignore them so (`refused` of `scripts/last_test_results.py`), and why. A time `base` has is
    none of the branch, and neither is a shorter one (`covers`)."""
    file = results.RESULTS.relative_to(results.ROOT)
    longer = {name: row for name, row in held.items() if results.times.ignored(row.ignored_until, now)[0]}
    why = reasons(results.entries.held(root / file), longer) if longer else {}
    for commit in (start, base):
        if not longer:
            return {}
        texts = results.times.entries_at(functools.partial(git, root), root, file, commit, results.with_entries)
        rows = results.with_entries(table_at(root, commit), texts)
        before = {name: rows.get(name, results.EMPTY) for name in longer}
        said = reasons(texts, before)
        longer = {
            name: row for name, row in longer.items() if not covers(before[name], said[name], row, why[name], now)
        }
    found = {name: results.refused(row.ignored_until, why[name], row.result, now) for name, row in longer.items()}
    return {name: why for name, why in found.items() if why}


def bare(rows: Mapping[str, Any]) -> dict[str, Any]:
    """The rows without `ignored_until`: a change of that column is no run."""
    return {name: results.times.bare(row) for name, row in rows.items()}


def known(root: Path, base: str, run: str, row: Any) -> bool:
    """Whether the result file held this row of this run at any time in the history of `base`. No commit from before the
    run holds it (`since`), so only the later ones are read: the light check has the history without the contents of its
    files and fetches each one it reads."""
    name = results.RESULTS.relative_to(results.ROOT).as_posix()
    line = results.text_of({run: row}).splitlines()[1].removesuffix(",")  # whatever its `ignored_until`, or without
    ran = results.entries.moment(row.last_run)
    later = ("--full-history", "-m", *([results.times.since(ran)] if ran else []))
    return bool(git(root, "log", "-1", "--format=%H", *later, f"-S{line}", base, "--", name))


def renewed(root: Path, start: str, base: str) -> dict[str, Any]:
    """The newest row the branch itself entered since `start` of each run, committed or not. A row of a commit is one of
    the branch when none of the commit's parents holds it or a newer one, because a run only ever replaces an older row,
    and when `base` never held it: a row of develop is no run of the branch, however it came here. An entry
    (`scripts/list_entries.py`) is one of the branch when the branch added it."""
    file = results.RESULTS.relative_to(results.ROOT)
    name = file.as_posix()
    listed = git(root, "rev-list", "--full-history", f"{start}..HEAD", "--", name).splitlines()
    here: Mapping[str, Any] = bare(results.file_rows(root / name))
    changes = [(here, [rows_at(root, "HEAD")])]
    for commit in listed:
        parents = git(root, "rev-parse", f"{commit}^@").split()
        changes.append((rows_at(root, commit), [rows_at(root, parent) for parent in parents]))
    own: dict[str, Any] = {}
    for rows, before in changes:
        for run, row in rows.items():
            held = [old.get(run, results.EMPTY) for old in before]
            newer = row not in held and all(row.last_run >= old.last_run for old in held)
            if newer and row > own.get(run, results.EMPTY) and not known(root, base, run, row):
                own[run] = row
    ask = functools.partial(git, root)
    added = results.times.branch_entries(ask, root, file, results.with_entries, start=start, base=base)
    of_base = functools.partial(results.times.held_by, ask, file, results.entries.TESTS, base)
    for run, values in results.times.runs_in(results.entries.TESTS, added, of_base):
        row = results.times.bare(results.Run(*values))
        own[run] = max(row, own.get(run, results.EMPTY))
    return own


FAILED = "fail"
"""The result of a run that failed, as its row and `state_of` say it."""


def state_of(row: Any, own: Any | None) -> str:
    """What the row of a touched run says, `own` being the newest one the branch entered. A run of the branch that did
    not pass stays its result, also when a newer row of develop or an older one took its place."""
    if own is None:
        return "not renewed"
    if own.result != "pass":
        return own.result or "no result"
    return "older than the run of the branch" if row.last_run < own.last_run else row.result or "no result"


class Touched(NamedTuple):
    """What the change since a base says of the runs it touches."""

    text: str
    lacking: list[str]
    """The touched runs that are not renewed or did not pass and are not ignored."""
    failed: list[str]
    """Those of `lacking` whose row says that the run failed; every other one is only due or still runs."""
    wrong: dict[str, str]
    """Each row whose `ignored_until` may not stand there (`unrepaired`), with the reason."""


def touched_text(root: Path, base: str, now: datetime) -> Touched:
    """What the change since `base` touches at the time `now`, as a text and as the names that hold it."""
    definition = heavy.load(root)
    start, files = changed(root, base)
    touched = heavy.touched(definition, files)
    held = results.held(root / results.RESULTS.relative_to(results.ROOT))
    own = renewed(root, start, base)
    states = {name: state_of(held.get(name, results.EMPTY), own.get(name)) for name in sorted(touched.runs)}
    marks = {name: results.times.ignored(row.ignored_until, now) for name, row in held.items()}
    ignored = {name: held[name].ignored_until for name in states if name in held and marks[name][0]}
    wrong = {name: check.REASONS[reason][0] for name, (_until, reason) in marks.items() if reason}
    wrong |= unrepaired(root, start, base, held, now)
    lines = [f"{len(states)} heavy test runs touched since {start[:12]}, {len(ignored)} ignored"]
    for name, state in states.items():
        by = touched.runs[name]
        more = f" and {len(by) - 1} more" if len(by) > 1 else ""
        until = f", ignored until {ignored[name]}" if name in ignored else ""
        lines.append(f"- {name}: {state}{until} ({by[0]}{more})")
    lines += [f"- {name}: {why}" for name, why in wrong.items()]
    if touched.central:
        lines += ["", f"{len(touched.central)} central files touch no run by themselves"]
        lines += [f"- {file}" for file in touched.central]
    lacking = [name for name, state in states.items() if state != "pass" and name not in ignored]
    return Touched("\n".join(lines), lacking, [name for name in lacking if states[name] == FAILED], wrong)


def touched_check(root: Path, base: str, now: datetime) -> int:
    text, lacking, _failed, wrong = touched_text(root, base, now)
    print(text)
    if lacking:
        print("\nStart each one alone, enter the line it prints, commit the row (a red run needs its repair first):")
        print("\n".join(f"  python3 scripts/due_tests.py run {shlex.quote(name)}" for name in lacking))
    return int(bool(lacking or wrong))


def due_text(root: Path, now: datetime) -> str:
    definition = heavy.load(root)
    rows = results.held(root / results.RESULTS.relative_to(results.ROOT))
    limit = timedelta(hours=definition.max_age_hours)
    due: dict[str, str] = {}
    ignored: dict[str, str] = {}
    for name in (run.name for run in definition.runs):
        until, wrong = results.times.ignored(rows[name].ignored_until, now) if name in rows else (None, "")
        reason = wrong or (check.reason_of(rows[name], now, limit) if name in rows else "no_row")
        if until:
            ignored[name] = f"{check.REASONS[reason][0] if reason else 'passed'}, ignored until {until:{results.TIME}}"
        elif reason:
            due[name] = check.REASONS[reason][0]
    lines = [f"{len(due)} of {len(definition.runs)} heavy test runs are due, {len(ignored)} ignored"]
    lines += [f"- {name}: {why}" for name, why in (due | ignored).items()]
    text = times.times.list_text(root / times.times.FILE.relative_to(times.times.ROOT))
    verdict = times.judge(times.rows_of(text), times.times.endpoints(root), now)
    endpoints = [(name, reason) for reason, names in verdict.problems.items() for name in names]
    lines += ["", f"{len(endpoints)} of {verdict.routes} endpoints are due, {len(verdict.ignored)} ignored"]
    lines += [f"- {name}: {times.REASONS[reason][0]}" for name, reason in endpoints]
    lines += [
        f"- {name}: {why}, ignored until {until:{results.TIME}}" for name, (why, until) in verdict.ignored.items()
    ]
    return "\n".join(lines)


def selected(root: Path, base: str, named: str) -> str:
    """The runs `named` holds, or without one those the change since `base` touches, and the suites that prepare them,
    in the form of a step's output on GitHub."""
    definition = heavy.load(root)
    suites = {run.name: definition.kinds[run.kind].suite for run in definition.runs}
    names = list(dict.fromkeys(name.strip() for name in named.split(";") if name.strip()))
    if unknown := [name for name in names if name not in suites]:
        raise ValueError(f"no such run in {heavy.DEFINITION}: {'; '.join(unknown)}")
    names = names or sorted(heavy.touched(definition, changed(root, base)[1]).runs)
    return f"runs={json.dumps(names)}\nsuites={json.dumps(sorted({suites[name] for name in names}))}"


# One run.


def sources(checkout: Checkout, name: str) -> str:
    """The hash of the run's commands and of its test files, which a line of its result has to agree with."""
    definition, inventory = checkout.definition, checkout.inventory
    tests = [test.name for test in inventory.tests if definition.run_of(test.name) == name]
    files = sorted({heavy.file_of(test) for test in tests if not test.startswith(heavy.JOB)})
    digest = hashlib.sha256(json.dumps(heavy.commands(definition, inventory, name)).encode())
    for file in files:
        digest.update(f"\0{file}\0".encode() + hashlib.sha256((checkout.root / file).read_bytes()).digest())
    return digest.hexdigest()


def listing(discovery: str, command: str, out: Path) -> tuple[str, Path]:
    """The command that lists the cases a command of a run selects, and the file it writes them to."""
    if discovery == "pytest":
        file = out / "list.txt"
        return f"{command} --collect-only -q > {shlex.quote(str(file))}", file
    if discovery == "vitest":
        file = out / "list.json"
        return command.replace("vitest run", f"vitest list --json={shlex.quote(str(file))}"), file
    return f"{command} --list > {os.devnull}", out / "results.json"


def shell(command: str, root: Path) -> int:
    """The exit code of a command of the definition, its output on standard error."""
    print(f"+ {command}", file=sys.stderr, flush=True)
    # a cache in the checkout would be shared with the other runs, and options of the caller could leave tests out
    env = {**os.environ, "PYTEST_ADDOPTS": "-p no:cacheprovider"}
    code = subprocess.run(["bash", "-c", command], cwd=root, env=env, check=False, stdout=sys.stderr).returncode
    if code in NOT_STARTED:
        raise NoResult(f"a program is missing here (exit code {code}): {command}")
    return code


@contextlib.contextmanager
def alone(kind: Any) -> Iterator[None]:
    """Wait for the runs on this machine that share the same thing by the definition."""
    if not kind.alone:
        yield
        return
    name = hashlib.sha256(kind.alone.encode()).hexdigest()[:16]
    with open(Path(tempfile.gettempdir(), f"heavy-run-{name}.lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def of_job(checkout: Checkout, name: str, cores: str) -> Any:
    """A check without a report: it passed when every one of its commands did."""
    began = datetime.now(UTC)
    with tempfile.TemporaryDirectory(prefix="heavy-run-") as directory:
        commands = heavy.commands(checkout.definition, checkout.inventory, name, directory)
        passed = all(shell(command, checkout.root) == 0 for command in commands)
    seconds = (datetime.now(UTC) - began).total_seconds()
    return results.ran(began.isoformat(), seconds, cores, "pass" if passed else "fail")


def of_tests(checkout: Checkout, name: str, discovery: str, cores: str) -> Any:
    """The run of tests, from the reports and lists its own commands wrote."""
    files: list[Path] = []
    codes: list[int] = []
    with tempfile.TemporaryDirectory(prefix="heavy-run-") as directory:
        count = len(heavy.commands(checkout.definition, checkout.inventory, name))
        for number in range(count):
            out, listed = Path(directory, f"{number}"), Path(directory, f"{number}-list")
            out.mkdir()
            listed.mkdir()
            command, file = listing(discovery, commands_in(checkout, name, listed)[number], listed)
            code = shell(command, checkout.root)
            if code == NO_TESTS and discovery == "pytest":
                continue
            if code:
                raise NoResult(f"its tests cannot be listed (exit code {code})")
            codes.append(shell(commands_in(checkout, name, out)[number], checkout.root))
            files += [file, *sorted(out.iterdir())]
        try:
            cases = [results.read(file.read_text(encoding="utf-8"), cores, checkout.root) for file in files]
            rows = results.rows_of(cases)
        except (OSError, ValueError) as error:
            raise NoResult(str(error)) from error
    found, held_back = results.runs_of(rows, checkout.definition, checkout.inventory)
    if name not in found:
        raise NoResult(f"{held_back[name]} is missing or skipped" if name in held_back else "no test of it ran")
    return found[name]._replace(result="fail") if any(codes) else found[name]


def commands_in(checkout: Checkout, name: str, out: Path) -> list[str]:
    commands: list[str] = heavy.commands(checkout.definition, checkout.inventory, name, str(out))
    return commands


def missing(kind: Any, root: Path) -> str | None:
    """Why a run of this kind cannot start here: the first of its `needs` that is not there."""
    for need in kind.needs:
        if "/" in need:
            if not (root / need).exists():
                return f"{need} is not installed"
        elif need.isupper():
            if not os.environ.get(need):
                return f"{need} is not set"
        elif shutil.which(need) is None:
            return f"the program {need} is missing"
    return None


def started(checkout: Checkout, name: str) -> Any:
    """Start the run and give its row."""
    kinds = {run.name: checkout.definition.kinds[run.kind] for run in checkout.definition.runs}
    if name not in kinds:
        raise NoResult(f"no such run in {heavy.DEFINITION}")
    kind = kinds[name]
    if why := missing(kind, checkout.root):
        raise NoResult(f"{why}; .github/workflows/ has the preparation of the suite {kind.suite}")
    cores = str(len(os.sched_getaffinity(0)))
    with alone(kind):
        return of_job(checkout, name, cores) if kind.job else of_tests(checkout, name, kind.discovery, cores)


def line_of(checkout: Checkout, name: str, run: Any) -> str:
    values = (SCHEMA, name, *run[: len(FIELDS) - 3], sources(checkout, name))  # `ignored_until` is no value of a run
    return json.dumps(dict(zip(FIELDS, values, strict=True)))


def row_of(checkout: Checkout, line: str) -> tuple[str, Any]:
    """The run a line of `line_of` names, when it is one of the files of this checkout."""
    try:
        data = json.loads(line)
        if tuple(data) != FIELDS or not all(isinstance(value, str) for value in data.values()):
            raise ValueError
    except ValueError as error:
        raise ValueError(f"no line of a run: {line[:80]}") from error
    name = data["test"]
    run = results.Run(data["last_run"], data["duration_seconds"], data["cpu_cores"], data["result"])
    if name not in {run.name for run in checkout.definition.runs}:
        raise ValueError(f"{name}: no run of {heavy.DEFINITION}")
    formed = re.fullmatch(r"\d+\.\d{3}", run.seconds, re.ASCII) and re.fullmatch(r"[1-9]\d*", run.cores, re.ASCII)
    if check.time_of(run.last_run) is None or not formed or run.result not in ("pass", "fail"):
        raise ValueError(f"{name}: a value of the line is out of its form")
    if data["sources"] != sources(checkout, name):
        raise ValueError(f"{name}: the line is of other test files or commands than the ones here; start the run again")
    return name, run


def main(
    argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None, stdin: TextIO | None = None
) -> int:
    parser = argparse.ArgumentParser(description="Name the heavy test runs that are due, and start them one by one.")
    parts = parser.add_subparsers(dest="part", required=True)
    named = parts.add_parser("list", help="name what is due; nothing is started")
    named.add_argument("--base", help="name what the change since this commit touches, for example origin/develop")
    judged = parts.add_parser("check", help="fail while a touched run is not renewed or did not pass")
    judged.add_argument("--base", help=f"the commit to compare with, else {BASE}, or {BUNDLE_BASE} without it")
    parts.add_parser("run", help="start runs and enter them").add_argument("runs", nargs="+", metavar="run")
    chosen = parts.add_parser("select", help="print the runs due-tests.yml starts and their suites; nothing is started")
    chosen.add_argument("--base", help=f"the commit to compare with, else {BASE}, or {BUNDLE_BASE} without it")
    chosen.add_argument("--runs", default="", help="names of runs, separated by `;`; empty: every touched run")
    parts.add_parser("enter", help="enter the lines of runs, read from standard input")
    args = parser.parse_args(argv)
    try:
        if args.part in ("list", "select"):
            now = now or datetime.now(UTC)
            if args.part == "select":
                print(selected(root, base_of(root, args.base), args.runs))
            else:
                print(touched_text(root, args.base, now).text if args.base else due_text(root, now))
            return 0
        if args.part == "check":
            return touched_check(root, base_of(root, args.base), now or datetime.now(UTC))
        checkout = opened(root)
        if args.part == "run":
            return run_all(checkout, args.runs, now)
        text = (stdin or sys.stdin).read()
        found = [row_of(checkout, line) for line in text.splitlines() if line.startswith('{"schema": "heavy-run/')]
        if not found:
            raise ValueError("standard input holds no line of a run")
    except subprocess.CalledProcessError as error:
        print(f"git: {error.stderr.strip()}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1 if args.part == "enter" else 2
    return entered(checkout, found, now)


def entered(checkout: Checkout, found: Iterable[tuple[str, Any]], now: datetime | None) -> int:
    """Enter these runs; 1 when one of them failed, cannot be entered or is older than the row that is there."""
    code = 0
    for name, run in found:
        try:
            results.enter(checkout.file, {name: run}, checkout.definition, now or datetime.now(UTC))
        except (OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
        row = results.held(checkout.file)[name]
        kept = (
            "" if results.times.bare(row) == run else f", not entered: the row of {row.last_run} ({row.result}) stays"
        )
        print(f"{name}: {run.result}{kept}", file=sys.stderr)
        code = max(code, int(bool(kept) or run.result != "pass"))
    return code


def run_all(checkout: Checkout, names: Iterable[str], now: datetime | None) -> int:
    code = 0
    for name in names:
        try:
            run = started(checkout, name)
        except NoResult as why:
            print(f"{name}: no result, {why}", file=sys.stderr)
            code = 2
            continue
        print(line_of(checkout, name, run), flush=True)
        code = max(code, entered(checkout, [(name, run)], now))
    return code


if __name__ == "__main__":
    sys.exit(main())
