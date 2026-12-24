"""The last result of every test, one row per test function, in `docs/platform/test-results.csv`.

    python3 scripts/last_test_results.py --cores <n> <list> <report>...
    python3 scripts/last_test_results.py --prune <list>...

A `<report>` is what a runner wrote about its tests; the format is read from the content:

- pytest: `--junitxml=<file>`
- Vitest: `--reporter=json --outputFile.json=<file>` (its JUnit report names no start, only when it was written)
- Playwright: `--reporter=json` with `PLAYWRIGHT_JSON_OUTPUT_FILE=<file>`
- Go: `go test -json ./... > <file>`
- GitHub Actions: the jobs of a run with every page in one `jobs`:
  `gh api --paginate --slurp 'repos/<owner>/<name>/actions/runs/<id>/jobs?per_page=30' > <pages>`, then
  `jq '{total_count: .[0].total_count, jobs: [.[].jobs[]]}' <pages> > <file>`

A `<list>` names tests that need not have run: `pytest --collect-only -q`, `vitest list --json=<file>`,
`playwright test --list --reporter=json` or `go test -json -list . ./...`, each written to a file. It adds an empty row
for a test the file does not hold yet. `--prune` also drops every row that no given file names, so it is for a call with
the lists of all suites. A given file of this script's own format is merged row by row, the newer run first.

A row is a test function of pytest without its parameters, a named test of Vitest and of Playwright (its projects are
its cases) or a test function of Go. It holds the start of the last run in UTC, the seconds of all cases together, the
cores of the machine (`--cores`) and the result: `fail` when a case failed, `pass` when every case ran and passed,
nothing when a case was skipped or cut off. A test passes only when the given reports hold every case the list names, so
a report with cases needs its list; with a case missing the row says `fail` when another case failed and nothing
otherwise, and an older pass does not stay. So the reports of all parts of a run belong into one call. A case that
failed in any report of a call has failed, whatever the others say; else its last run counts. A run that starts in the
future is refused, and a row of the file with such a start or with a start in another form loses its values, so the next
real run fills it. The clocks of two machines may lie five minutes apart; a row of the file that lies ahead by less
gives way to every real run, also an earlier one, unless it failed. A Vitest file that failed without a failed test, or
with an error of its own (a hook, an import), has no passed test: they are entered as failed. A report that names no
test, or a Vitest file without one, is refused, because the older passes would stay. `vitest list` reads the source, so
it names the cases of `it.each` by their template (`reads %s`): a name of a report that only a template of the same file
fits is a case of that row. No value is guessed.

Of the jobs of a run only those get a row,
`job::<suite>/<job>`, that the definition of the heavy suites names; GitHub names the job of a called workflow
`<caller> / <job>`, and the calling job has the name of the suite it calls. What binds such a row to its run: the jobs
come from one run (`run_id`) of this repository (`run_url` and `html_url`; `--repository` names another one) at one
commit (`head_sha`), on the branch develop (`head_branch`), of the workflow `heavy-results` (`workflow_name`), so a run
of one suite by itself gives no row; with `--commit <sha>` the run stood on that commit; no job of the definition is
missing and `total_count`, where given, is the number of jobs, so no page is; and of a job in several attempts within
one list the last one counts (`run_attempt`). A list that breaks one of these is refused. A job names neither the event,
the file of its workflow nor the repository of its branch, so nothing here checks them: only `--commit` tells a run of
develop from one of a branch `develop` of a fork whose workflow took the name `heavy-results`.

`tests/platform/heavy-suites.json` says which rows are light, which heavy suite the others belong to and which tests no
heavy suite runs. A test it does not place is refused, so no row is unknown to the heavy results check
(`scripts/heavy_results_check.py`), whose `--list` writes the tests of the source as a file for `--prune`.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs" / "platform" / "test-results.csv"
HEADER = ("test", "last_run", "duration_seconds", "cpu_cores", "result")
PYTEST_ROOTS = ("", "tests/platform/")
"""Where the paths of a pytest report start: the repository (legacy suite) or the rootdir of the platform suite."""
PLAYWRIGHT_ROOTS = ("web/e2e", "e2e/platform")
"""The test directories of the Playwright configurations of the repository."""
TIME = "%Y-%m-%dT%H:%M:%SZ"
TIME_FORM = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
CLOCKS = timedelta(minutes=5)
"""How far the clocks of two machines may lie apart before a run counts as one of the future."""
CALLER = "heavy-results"
"""The workflow that calls the heavy suites, so the `workflow_name` of their jobs."""
BRANCH = "develop"
REPOSITORY = "DFXswiss/agent"
GO_TEST = re.compile(r"(?:Test|Fuzz|Example)\w*")
JOBS = re.compile(r'\{\s*("total_count"\s*:\s*\d+\s*,\s*)?"jobs"\s*:')
PLACEHOLDER = re.compile(r"%[a-zA-Z#$]|\$\{[^}]*\}|\$[A-Za-z_][\w.]*")
"""What stands for a value in the title of a Vitest test: of `it.each`, or of a template literal in the source."""


def _heavy_tests() -> ModuleType:
    """`scripts/heavy_tests.py` (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location("last_test_results_heavy", Path(__file__).with_name("heavy_tests.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


heavy_tests = _heavy_tests()


class Run(NamedTuple):
    """The last run of a test; every field is empty for a test that never ran."""

    last_run: str = ""
    seconds: str = ""
    cores: str = ""
    result: str = ""


NEVER = Run()
Rows = dict[str, Run]
Cases = dict[tuple[str, str], Run]
"""The run of every case: `(row, case)`, the case empty for a test without cases."""


class ReportError(ValueError):
    """A file that is no report this script knows, or that names a test it cannot place in the repository."""


def utc(value: str) -> str:
    """An ISO 8601 time as UTC to the second; a time without an offset is UTC (the test machines run in UTC)."""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime(TIME)


def ran(start: str, seconds: float, cores: str, result: str) -> Run:
    if not cores:
        raise ReportError("--cores is missing: the report holds tests that ran")
    return Run(utc(start), f"{seconds:.3f}", cores, result)


def numbered(found: Iterable[tuple[str, str, Run]]) -> Cases:
    """Vitest and Playwright allow two tests of one name in a file: they are cases of one row, in the file's order."""
    cases: Cases = {}
    for row, case, run in found:
        unique, count = case, 1
        while (row, unique) in cases:
            count += 1
            unique = f"{case}#{count}"
        cases[row, unique] = run
    return cases


def pytest_file(path: str, root: Path) -> str:
    """The test file `path` of a pytest name, relative to the repository."""
    for start in PYTEST_ROOTS:
        if (root / start / path).is_file():
            return start + path
    raise ReportError(f"{path}: no such test file in the repository")


def pytest_case(file: str, name: str) -> tuple[str, str]:
    """`<class>::<function>[<parameters>]` in `file` as row and case."""
    function, bracket, parameters = name.partition("[")
    return f"{file}::{function}", bracket + parameters


def pytest_junit(classname: str, name: str, root: Path) -> tuple[str, str]:
    """Row and case of a JUnit test case of pytest, whose `classname` is the dotted path of the file and its classes."""
    parts = classname.split(".")
    for count in range(len(parts), 0, -1):
        try:
            file = pytest_file("/".join(parts[:count]) + ".py", root)
        except ReportError:
            continue
        return pytest_case(file, "::".join([*parts[count:], name]))
    raise ReportError(f"{classname}: no such test file in the repository")


def junit(text: str, cores: str, root: Path) -> Cases:
    cases: Cases = {}
    for suite in ET.fromstring(text).iter("testsuite"):
        for case in suite.findall("testcase"):
            bad = case.find("failure") is not None or case.find("error") is not None
            result = "fail" if bad else "" if case.find("skipped") is not None else "pass"
            run = ran(suite.get("timestamp", ""), float(case.get("time", "0")), cores, result)
            classname, name = case.get("classname", ""), case.get("name", "")
            if not classname:
                raise ReportError(f"{name}: not collected, so the report names no test")
            key = pytest_junit(classname, name, root)
            # a failed test with an error in its teardown has two test cases
            if key not in cases or result == "fail":
                cases[key] = run
    return some(cases)


def some(cases: Cases) -> Cases:
    """`cases`, unless there are none: a run without a test measured nothing."""
    if not cases:
        raise ReportError("the report names no test, so older passes would stay")
    return cases


def playwright(report: Mapping[str, Any], cores: str) -> Cases:
    """The files of a report are relative to the test directory of its configuration."""
    tests_of = report["config"]["rootDir"]
    top = next((start for start in PLAYWRIGHT_ROOTS if tests_of.endswith(f"/{start}")), None)
    if top is None:
        raise ReportError(f"{tests_of}: no Playwright suite of the repository")

    def walk(suite: Mapping[str, Any], titles: tuple[str, ...]) -> Iterator[tuple[str, str, Run]]:
        for spec in suite.get("specs", ()):
            row = " > ".join((f"{top}/{spec['file']}", *titles, spec["title"]))
            for test in spec["tests"]:
                attempts = test.get("results") or ()
                if not attempts:
                    yield row, test["projectName"], NEVER
                    continue
                last = attempts[-1]
                result = {"expected": "pass", "unexpected": "fail", "flaky": "fail"}.get(test["status"], "")
                if last["status"] == "interrupted":
                    result = ""
                yield row, test["projectName"], ran(last["startTime"], last["duration"] / 1000, cores, result)
        for child in suite.get("suites", ()):
            yield from walk(child, (*titles, child["title"]))

    # the suite of a file has the file as its title, which the name holds already
    return some(numbered(entry for file in report["suites"] for entry in walk(file, ())))


def vitest(report: Mapping[str, Any], cores: str, root: Path) -> Cases:
    """The start of a test is the one of its file. The status of a file and `success` of the report also hold what
    failed outside of a test."""
    found: list[tuple[str, str, Run]] = []
    unexplained = report.get("success") is False and all(file["status"] == "passed" for file in report["testResults"])
    for entry in report["testResults"]:
        file = f"web/{Path(entry['name']).relative_to(root / 'web').as_posix()}"
        if not entry["assertionResults"]:
            raise ReportError(f"{file}: did not run, so the report names no test")
        in_a_test = any(test["status"] == "failed" for test in entry["assertionResults"])
        broken = unexplained or (entry["status"] != "passed" and (not in_a_test or bool(entry.get("message"))))
        start = datetime.fromtimestamp(entry["startTime"] / 1000, UTC).isoformat()
        for test in entry["assertionResults"]:
            row = " > ".join((file, *filter(None, test["ancestorTitles"]), test["title"]))
            result = {"passed": "fail" if broken else "pass", "failed": "fail"}.get(test["status"], "")
            found.append((row, "", ran(start, (test.get("duration") or 0) / 1000, cores, result)))
    return some(numbered(found))


def vitest_list(tests: Sequence[Mapping[str, Any]], root: Path) -> Cases:
    """The titles come as the source spells them, with the backslashes of its strings."""
    if any("jobs" in test for test in tests):
        raise ReportError("the pages of a run are not merged into one `jobs` (see the head of this script)")
    web = root / "web"
    names = ((Path(test["file"]).relative_to(web).as_posix(), test["name"]) for test in tests)
    return some(numbered((f"web/{file} > " + re.sub(r"\\(.)", r"\1", name), "", NEVER) for file, name in names))


def go(lines: Iterable[str], cores: str, root: Path) -> Cases:
    """The test functions: the seconds and the result of one hold those of its subtests.

    A report with a package that did not build, failed outside of its tests or was cut off is refused: its tests would
    keep their old results. A package that a panic of a test ended is not: that test is entered as failed, and the tests
    that never started because of it keep their last result."""
    module = (root / "launcher" / "go.mod").read_text(encoding="utf-8").split(maxsplit=2)[1]
    cases: Cases = {}
    started: dict[str, str] = {}
    failed: set[str] = set()
    broken: set[str] = set()
    for line in lines:
        event = json.loads(line)
        package = "launcher" + event.get("Package", "").removeprefix(module)
        test, action = event.get("Test"), event["Action"]
        if test is None:
            listed = event.get("Output", "").strip()
            if action == "output" and GO_TEST.fullmatch(listed):
                cases.setdefault((f"{package}::{listed}", ""), NEVER)
            if action == "start" or (action == "fail" and package not in failed):
                broken.add(package)
            elif action in ("pass", "fail", "skip"):
                broken.discard(package)
        elif "/" in test:
            continue
        elif action == "run":
            started[f"{package}::{test}"] = event["Time"]
        elif action in ("pass", "fail", "skip"):
            name = f"{package}::{test}"
            cases[name, ""] = ran(started[name], event["Elapsed"], cores, "" if action == "skip" else action)
            if action == "fail":
                failed.add(package)
    broken |= started.keys() - {row for row, _ in cases}
    if broken:
        raise ReportError(f"{min(broken)}: did not run to its end, so the report is incomplete")
    return cases


def one_run(report: Mapping[str, Any], commit: str, repository: str) -> list[Mapping[str, Any]]:
    """The jobs of the report, when they are all jobs of one run of `heavy-results` on develop (module docstring)."""
    jobs: list[Mapping[str, Any]] = report["jobs"]
    total = report.get("total_count", len(jobs))
    if total != len(jobs):
        raise ReportError(f"{len(jobs)} of the {total} jobs of the run: every page belongs into one `jobs`")
    for key in ("run_id", "head_sha", "head_branch", "workflow_name"):
        values = {job.get(key) for job in jobs}
        if len(values) > 1 or None in values:
            raise ReportError(f"the jobs do not name one {key}, so they are not the jobs of one run")
    if not all(type(job.get("run_attempt")) is int for job in jobs):
        raise ReportError("a job does not name its run_attempt, so an earlier attempt could count")
    if jobs and jobs[0]["head_branch"] != BRANCH:
        raise ReportError(f"the run is one of the branch {jobs[0]['head_branch']}, not of {BRANCH}")
    if jobs and commit and jobs[0]["head_sha"] != commit:
        raise ReportError(f"the run is one of the commit {jobs[0]['head_sha']}, not of {commit}")
    if jobs and jobs[0]["workflow_name"] != CALLER:
        raise ReportError(f"the run is one of the workflow {jobs[0]['workflow_name']}, not of {CALLER}")
    for job in jobs:
        run = f"{repository}/actions/runs/{job['run_id']}"
        api, page = f"https://api.github.com/repos/{run}", f"https://github.com/{run}/job/"
        if job.get("run_url") != api or not str(job.get("html_url")).startswith(page):
            raise ReportError(f"{job['name']}: its run_url or html_url is not one of {run}")
    return jobs


def last_attempts(jobs: Iterable[Mapping[str, Any]], required: Sequence[str]) -> list[tuple[str, Mapping[str, Any]]]:
    """The jobs the definition names with their rows, of several attempts of a job the last one."""
    found: list[tuple[str, Mapping[str, Any]]] = []
    for job in jobs:
        *callers, name = job["name"].split(" / ")
        row = f"{heavy_tests.JOB}{callers[-1]}/{name}" if callers else ""
        if row in required:
            found.append((row, job))
    last: dict[str, int] = {}
    for row, job in found:
        last[row] = max(last.get(row, 0), job["run_attempt"])
    return [(row, job) for row, job in found if job["run_attempt"] == last[row]]


def workflow_jobs(report: Mapping[str, Any], cores: str, root: Path, commit: str, repository: str) -> Cases:
    """A cancelled or skipped job has no result, also one that a job before it held back. One without an end or a start
    has the time of the run all the same, so that an older pass does not stay."""
    required = heavy_tests.load(root).job_rows()
    named = last_attempts(one_run(report, commit, repository), required)
    if not named:
        raise ReportError("no job of the heavy suites among the jobs of the run")
    if missing := sorted(set(required) - {row for row, _job in named}):
        raise ReportError(f"{missing[0]} is not among the jobs of the run, so the list is cut")
    found: list[tuple[str, str, Run]] = []
    for row, job in named:
        if not job["started_at"] or not job["completed_at"]:
            began = job["started_at"] or job.get("created_at")
            if not began:
                raise ReportError(f"{job['name']}: names no time, so an older pass could stay")
            found.append((row, "", ran(began, 0.0, cores, "")))
            continue
        start, end = (datetime.fromisoformat(job[key]) for key in ("started_at", "completed_at"))
        result = {"success": "pass", "failure": "fail", "timed_out": "fail"}.get(job["conclusion"], "")
        seconds = max(0.0, (end - start).total_seconds())  # a skipped job has times as well, in any order
        found.append((row, "", ran(job["started_at"], seconds, cores, result)))
    return numbered(found)


def table(text: str) -> Rows:
    rows = csv.reader(io.StringIO(text))
    if tuple(next(rows, ())) != HEADER:
        raise ReportError(f"the first line is not {','.join(HEADER)}")
    found: Rows = {}
    for values in rows:
        if len(values) != len(HEADER):
            why = f"{len(values)} columns instead of {len(HEADER)}" if values else "a blank line"
            raise ReportError(f"line {rows.line_num}: {why}")
        found[values[0]] = Run(*values[1:])
    return found


def parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ReportError(f"no JSON of one report, such as several pages one behind the other ({error})") from error


def read(text: str, cores: str = "", root: Path = ROOT, commit: str = "", repository: str = REPOSITORY) -> Cases:
    """The cases of one report or list; one that is cut off or lacks a part is refused with a message."""
    try:
        return cases_of(text, cores, root, commit, repository)
    except (ReportError, heavy_tests.DefinitionError):
        raise
    except (ET.ParseError, LookupError, TypeError, ValueError, AttributeError, RecursionError) as error:
        raise ReportError(f"cut off or not a whole report ({type(error).__name__}: {error})") from error


def cases_of(text: str, cores: str, root: Path, commit: str, repository: str) -> Cases:
    """The content tells the format."""
    if text.lstrip().startswith("<"):
        return junit(text, cores, root)
    if text.lstrip().startswith("["):
        return vitest_list(parsed(text), root)
    if JOBS.match(text):
        return workflow_jobs(parsed(text), cores, root, commit, repository)
    if text.startswith("{"):
        first = text.splitlines()[0]
        if '"Action"' in first:
            return go(text.splitlines(), cores, root)
        report = parsed(text)
        if not report.keys() & {"testResults", "config"}:
            raise ReportError("no report or list of tests this script knows")
        return vitest(report, cores, root) if "testResults" in report else playwright(report, cores)
    cases: Cases = {}
    for line in text.splitlines():
        file, colons, rest = line.partition("::")
        # the message of a file that failed to collect names it within a sentence
        if colons and file.endswith(".py") and " " not in file:
            cases[pytest_case(pytest_file(file, root), rest)] = NEVER
    if not cases:
        raise ReportError("no report or list of tests this script knows")
    return cases


def template_of(name: str, templates: Mapping[str, Sequence[str]]) -> str | None:
    """The template of the same file that `name` was made from, the one with the most text of its own if several fit."""
    fitting = []
    for template in templates.get(name.partition(" > ")[0], ()):
        texts = PLACEHOLDER.split(template)
        if re.fullmatch(".*".join(map(re.escape, texts)), name, re.DOTALL):
            fitting.append((len("".join(texts)), template))
    return max(fitting)[1] if fitting else None


def placed(reports: Sequence[Cases], listed: set[str]) -> Iterator[tuple[str, str, Run]]:
    """Every case of the reports, the cases of a Vitest template in the row of the template instead of its entry."""
    templates: dict[str, list[str]] = {}
    for row in sorted(listed):
        if row.startswith("web/") and PLACEHOLDER.search(row):
            templates.setdefault(row.partition(" > ")[0], []).append(row)
    filled: set[str] = set()
    empty: list[tuple[str, str, Run]] = []
    for report in reports:
        for (row, case), run in report.items():
            template = None if row in listed else template_of(row, templates)
            if template:
                filled.add(template)
                yield template, f"{row}{case}", run
            elif run == NEVER:
                empty.append((row, case, run))
            else:
                yield row, case, run
    yield from (entry for entry in empty if entry[0] not in filled)


def rows_of(reports: Sequence[Cases]) -> Rows:
    """The row of every test the reports and lists name; it passes only when every case ran (module docstring)."""
    tests: dict[str, dict[str, Run]] = {}
    listed = {row for report in reports for (row, _), run in report.items() if run == NEVER}
    for row, case, run in placed(reports, listed):
        cases = tests.setdefault(row, {})
        cases[case] = of_both(cases[case], run) if case in cases else run
    rows: Rows = {}
    for row, cases in tests.items():
        # Vitest runs a file as a whole, so its report holds every test of one name (`#2`)
        if row not in listed and any(case and not case.startswith("#") for case in cases):
            raise ReportError(f"{row}: has cases, so the report needs the list that names all of them")
        rows[row] = folded(list(cases.values()))
    return rows


def of_both(first: Run, second: Run) -> Run:
    """The run of a case that two reports hold: the later one, as a failure when either is one. It keeps the later
    start, so that no older pass of the file is newer than the failure."""
    last = second if second.last_run >= first.last_run else first
    return last._replace(result="fail") if "fail" in (first.result, second.result) else last


def folded(cases: Sequence[Run]) -> Run:
    """The row of these cases; one that did not run is `NEVER`, whose result is no pass."""
    runs = [run for run in cases if run != NEVER]
    if not runs:
        return NEVER
    last = max(runs)
    results = {run.result for run in cases}
    result = "fail" if "fail" in results else "pass" if results == {"pass"} else ""
    return Run(last.last_run, f"{sum(float(run.seconds) for run in runs):.3f}", last.cores, result)


def future(run: Run, now: datetime) -> bool:
    return run.last_run > (now + CLOCKS).strftime(TIME)


def refillable(rows: Rows, now: datetime) -> Rows:
    """`rows`, without the values of one whose start no real run could ever be newer than."""
    lost = {name for name, run in rows.items() if run.last_run and not TIME_FORM.fullmatch(run.last_run)}
    return {name: NEVER if name in lost or future(run, now) else run for name, run in rows.items()}


def merged(old: Rows, found: Iterable[Rows], prune: bool = False, now: datetime | None = None) -> Rows:
    """`old` with every row of `found`: a run replaces an older one, and one of the same start unless only the held one
    failed. It also replaces one that lies ahead of `now` and did not fail: no real run could be newer, so that one
    would hide a failure. `prune` drops the tests `found` does not name."""
    rows = dict(old)
    named: set[str] = set()
    for update in found:
        named |= update.keys()
        for name, run in update.items():
            held = rows.get(name, NEVER)
            stays = run.last_run == held.last_run and held.result == "fail" and run.result != "fail"
            ahead = now is not None and held.last_run > now.strftime(TIME) and held.result != "fail"
            if name not in rows or (run != NEVER and (ahead or run.last_run >= held.last_run) and not stays):
                rows[name] = run
    return {name: run for name, run in rows.items() if name in named or not prune}


def claimed(rows: Rows, root: Path, now: datetime) -> Rows:
    """`rows`, when the definition of the repository `root` places every one of them (`Definition.suite_of`) and none
    starts in the future."""
    definition = heavy_tests.load(root)
    for name, run in rows.items():
        if future(run, now):
            raise ReportError(f"{name}: ran at {run.last_run}, in the future: the clock of the test machine was wrong")
        if definition.suite_of(name) is None:
            raise ReportError(f"{name}: neither light nor in a heavy suite nor `outside` in {heavy_tests.DEFINITION}")
    return rows


def text_of(rows: Rows) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    writer.writerows((name, *rows[name]) for name in sorted(rows))
    return out.getvalue()


def main(argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge test reports into the file with the last result of every test.")
    parser.add_argument("--cores", default="", help="the CPU cores of the machine the reports come from")
    parser.add_argument("--commit", default="", help="refuse the jobs of a run that did not stand on this full SHA")
    parser.add_argument("--repository", default=REPOSITORY, help="refuse the jobs of a run of another repository")
    parser.add_argument("--prune", action="store_true", help="drop the tests that no given file names")
    parser.add_argument("--file", type=Path, default=RESULTS, help="the file to update")
    parser.add_argument("reports", nargs="+", type=Path, help="reports, lists and files of this script's format")
    args = parser.parse_args(argv)
    now = now or datetime.now(UTC)
    cases: list[Cases] = []
    tables: list[Rows] = []
    where = ""
    try:
        for path in args.reports:
            where = f"{path}: "
            text = path.read_text(encoding="utf-8")
            if text.startswith(",".join(HEADER)):
                tables.append(table(text))
            else:
                cases.append(read(text, args.cores, root, args.commit, args.repository))
        where = ""
        found = [claimed(rows, root, now) for rows in (*tables, rows_of(cases))]
        where = f"{args.file}: "
        old = refillable(table(args.file.read_text(encoding="utf-8")), now) if args.file.exists() else {}
        args.file.write_text(text_of(merged(old, found, args.prune, now)), encoding="utf-8")
    except (OSError, ValueError, TypeError, csv.Error) as error:
        print(f"{where}{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
