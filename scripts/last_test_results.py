"""The last result of every heavy test run, one row per run, in `docs/platform/test-results.csv`.

    python3 scripts/last_test_results.py --cores <n> <list> <report>...
    python3 scripts/last_test_results.py

`tests/platform/heavy-suites.json` names the runs and their tests (`scripts/heavy_tests.py`). Each call writes exactly
one row per run of it: a run that is new gets an empty row, and the row of a run that is gone is dropped. A row holds
the name of the run, the start of its last run in UTC, the seconds of all of its tests together, the cores of the
machine (`--cores`), the result and until when the row is ignored (`ignored_until`). A run that never ran has the start
0, the duration 0 and no result. One blank line stands between two rows, so git merges changes of two neighbouring rows
without a conflict; a file without these lines is read as well and stays without them, and a row without the last
column is read as one that is not ignored.

    python3 scripts/last_test_results.py --ignore "<run>" <time> <task>
    python3 scripts/last_test_results.py --ignore "<run>" <time> "506.2 ms: <statement or call>"
    python3 scripts/last_test_results.py --unignore "<run>"

set and take back `ignored_until`. Until that time (`2027-01-10T00:00:00Z`) the row holds nothing back, whatever it
says. The entry of a time that is set says why (`refused`, ADR-3374), so a list without a folder of entries takes none:
it names the agent.dfx.swiss task that repairs the row, at most `IGNORE_DAYS` days ahead, or, for a run that is red only
because something took over the default maximum, the measured value with its statement or call, at most 30 days ahead. A
time from before that rule stays until it comes, at most 30 days ahead at every moment a check reads it (`ignored` of
`scripts/response_times.py`). When it may be used says `images/harness/topics/tests.md`. A pass that is entered takes
the time back by itself. A failure leaves it, but takes back one with an overrun: nobody has said yet that the new run
is red for that alone (`renewed`). Nothing here changes a result.

A file whose header has no `ignored_until` yet keeps that form: only a row that is ignored gets the column, so a change
of one row changes no other line. `--column` gives the header and every row the column.

    python3 scripts/last_test_results.py --resolve

resolves the conflict markers a merge left in the file: each run gets the row of the side that changed it, and of its
newer run when both sides did (`ours_stays`), and `ignored_until` as `kept_until` of `scripts/response_times.py` says.
Markers that do not show the common ancestor do not tell who changed a row: then the newer run stays. A row outside of
the markers was merged by git and stays as it is, also with a time in the future.

While the file has a folder of its name beside it (`test-results/`), nobody changes the file: every call that enters
something adds one entry to that folder, and the list is the file with its entries (`scripts/list_entries.py`,
ADR-3245). Only a file without a row is still written as a whole, with this call's runs alone, as the workflow
`heavy-results` does.

    python3 scripts/last_test_results.py --show
    python3 scripts/last_test_results.py --fold <before>
    python3 scripts/last_test_results.py --new

print the list as it stands, write each row into the file that is another one than in `<before>`, an earlier output of
`--show`, and give the file a row without a run for each one only its entries have. The hub's measuring run of develop
alone changes the file, with the last two (`.agent/measuring.json`): it takes over the rows it entered itself, never one
that only another entry renewed.

A `<report>` is what a runner wrote about its tests; the format is read from the content:

- pytest: `--junitxml=<file>`
- Vitest: `--reporter=json --outputFile.json=<file>` (its JUnit report names no start, only when it was written)
- Playwright: `--reporter=json` with `PLAYWRIGHT_JSON_OUTPUT_FILE=<file>`
- GitHub Actions: the jobs of a run with every page in one `jobs`:
  `gh api --paginate --slurp 'repos/<owner>/<name>/actions/runs/<id>/jobs?per_page=30' > <pages>`, then
  `jq '{total_count: .[0].total_count, jobs: [.[].jobs[]]}' <pages> > <file>`

A `<list>` names the cases of the tests: `pytest --collect-only -q`, `vitest list --json=<file>` or
`playwright test --list --reporter=json`, each written to a file.

A run is entered from the reports of one call, so the reports of all of its parts belong into one call. It says `fail`
when one of its tests failed, and `pass` only when every test the source holds for it ran with every case and passed; a
test the definition lists under `skipped` need not run. A pytest test that failed as its `xfail` expects passed: the
platform suite's marks are strict (`xfail_strict`), so one that passes against its mark has failed. A run of which a
test is missing or skipped, and none failed, is no result: its row stays as it is, and the call names it. A test marked
`timing`, which every test run skips (ADR-3753), holds no run up, but it is no pass either: a run that skipped all of
its tests for that reason tested nothing and is no result. The start is the one of its first test, so the row is as old
as its oldest part.

A test passes only when the given reports hold every case the list names, so a report with cases needs its list. A case
that failed in any report of a call has failed, whatever the others say; else its last run counts. A run that starts in
the future is refused, and a row of the file with such a start or with a start in another form loses its values, so the
next real run fills it. The clocks of two machines may lie five minutes apart; a row of the file that lies ahead by less
gives way to every real run, also an earlier one, unless it failed. A Vitest file that failed without a failed test, or
with an error of its own (a hook, an import), has no passed test: they are entered as failed. A report that names no
test, or a Vitest file without one, is refused. With `--leave-out` a refused report is named and left out in place of
refusing the call, also one with a run of the future, and a test whose list is missing passes nothing. `vitest list`
reads the source, so it names the cases of `it.each` by their template (`reads %s`): a name of a report that only a
template of the same file fits is a case of that test. No value is guessed.

Some runs are a job of a workflow (`job` of their kind). GitHub names the job of a called workflow `<caller> / <job>`,
and the calling job has the name of the suite it calls. What binds such a result to its run: the jobs come from one run
(`run_id`) of this repository (`run_url` and `html_url`; `--repository` names another one) at one commit (`head_sha`),
on the branch develop (`head_branch`), of the workflow `heavy-results` (`workflow_name`), so a run of one suite by
itself gives no result; with `--commit <sha>` the run stood on that commit; no job of the definition is missing and
`total_count`, where given, is the number of jobs, so no page is; and of a job in several attempts within one list the
last one counts (`run_attempt`). A list that breaks one of these is refused. A job names neither the event, the file of
its workflow nor the repository of its branch, so nothing here checks them: only `--commit` tells a run of develop from
one of a branch `develop` of a fork whose workflow took the name `heavy-results`.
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
HEADER = ("test", "last_run", "duration_seconds", "cpu_cores", "result", "ignored_until")
"""Its columns; a file or a row from before the last one is read as well."""
PYTEST_ROOTS = ("", "tests/platform/")
"""Where the paths of a pytest report start: the repository (legacy suite) or the rootdir of the platform suite."""
EXPECTED_FAILURE = "pytest.xfail"
"""The type of the `<skipped>` pytest writes for a test that failed as expected."""
NEVER_STARTED = "[NOTRUN]"
"""How the message of such a `<skipped>` begins when the mark says `run=False`: pytest did not start the test."""
PLAYWRIGHT_ROOTS = ("web/e2e", "e2e/platform")
"""The test directories of the Playwright configurations of the repository."""
TIME = "%Y-%m-%dT%H:%M:%SZ"
TIME_FORM = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
CLOCKS = timedelta(minutes=5)
"""How far the clocks of two machines may lie apart before a run counts as one of the future."""
IGNORE_DAYS = 3
"""How far ahead a time with a repair task may lie for a row of this list (ADR-3374). The hub has the same number
(`agent_hub.automerge.ignores.AHEAD`); an overrun and the list of response times have the one of
`scripts/response_times.py`."""
CALLER = "heavy-results"
"""The workflow that calls the heavy suites, so the `workflow_name` of their jobs."""
BRANCH = "develop"
REPOSITORY = "DFXswiss/agent"
JOBS = re.compile(r'\{\s*("total_count"\s*:\s*\d+\s*,\s*)?"jobs"\s*:')
PLACEHOLDER = re.compile(r"%[a-zA-Z#$]|\$\{[^}]*\}|\$[A-Za-z_][\w.]*")
"""What stands for a value in the title of a Vitest test: of `it.each`, or of a template literal in the source."""


def beside(name: str) -> ModuleType:
    """Another script of this directory (`scripts/` is no package, and `python3 -I` leaves it out of the path)."""
    spec = importlib.util.spec_from_file_location(f"last_test_results_{name}", Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


heavy_tests = beside("heavy_tests")
times = beside("response_times")
entries = times.entries


class Run(NamedTuple):
    """The last run of a test or of a heavy run; every field is empty for a test that did not run. `ignored_until` is a
    value of the row, never of a run."""

    last_run: str = ""
    seconds: str = ""
    cores: str = ""
    result: str = ""
    ignored_until: str = ""


NEVER = Run()
EMPTY = Run("0", "0")
"""The row of a heavy run that never ran."""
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


TIME_BOUND_SKIP = (
    "a time bound is judged by the measurement of the response times, never by a test run (docs/a38.md, ADR-3753)"
)
"""The reason a test marked `timing` is skipped in every test run (`tests/platform/timing_guard.py` `SKIPPED`, the same
text): the run judges no time, so such a case is no missing result of its run, and no pass either (`skip_result`)."""
UNJUDGED = "unjudged"
"""The result of such a case. It never stands in the list: a run of nothing else has no result (`runs_of`)."""


def skip_result(skipped: ET.Element | None) -> str | None:
    """The result of a skipped JUnit case: `UNJUDGED` for a test marked `timing` that its run skipped because a test run
    judges no time (its message is exactly `TIME_BOUND_SKIP`); `""` (no result) for every other skip; None for a case
    that was not skipped."""
    if skipped is None:
        return None
    return UNJUDGED if skipped.get("message", "") == TIME_BOUND_SKIP else ""


def junit(text: str, cores: str, root: Path) -> Cases:
    cases: Cases = {}
    for suite in ET.fromstring(text).iter("testsuite"):
        for case in suite.findall("testcase"):
            bad = case.find("failure") is not None or case.find("error") is not None
            left_out = case.find("skipped")
            # a test that failed as its `xfail` says ran, and pytest writes it as a skip of this type
            did_run = left_out is None or (
                left_out.get("type") == EXPECTED_FAILURE and not left_out.get("message", "").startswith(NEVER_STARTED)
            )
            result = "fail" if bad else "pass" if did_run else skip_result(left_out) or ""
            seconds = float(case.get("time", "0"))
            classname, name = case.get("classname", ""), case.get("name", "")
            if not classname:
                raise ReportError(f"{name}: not collected, so the report names no test")
            key = pytest_junit(classname, name, root)
            # a failed test with an error in its teardown has two test cases, the second with the teardown's time alone
            if earlier := cases.get(key):
                seconds += float(earlier.seconds)
                result = "fail" if result == "fail" else earlier.result
            cases[key] = ran(suite.get("timestamp", ""), seconds, cores, result)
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
    required = list(heavy_tests.load(root).job_rows())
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
    """The rows of the file's text, with or without blank lines between them."""
    rows = csv.reader(io.StringIO(text))
    if tuple(next(rows, ())) not in (HEADER, HEADER[:-1]):
        raise ReportError(f"the first line is not {','.join(HEADER)}")
    found: Rows = {}
    for values in rows:
        if not values:
            continue
        if len(values) not in (len(HEADER), len(HEADER) - 1):
            raise ReportError(f"line {rows.line_num}: {len(values)} columns instead of {len(HEADER)}")
        found[values[0]] = Run(*values[1:])
    return found


def completed(text: str) -> str:
    """The file's text with the last column in every line, also in one from before that column."""
    lines = text.split("\n")
    for number, line in enumerate(lines):
        if len(next(csv.reader([line]), ())) == len(HEADER) - 1:
            lines[number] = f"{line},{'' if number else HEADER[-1]}"
    return "\n".join(lines)


def file_rows(file: Path) -> Rows:
    """The rows of the result file alone; a refusal names the file."""
    try:
        return table(file.read_text(encoding="utf-8"))
    except (ValueError, csv.Error) as error:
        raise ReportError(f"{file}: {error}") from error


def with_entries(base: Rows, texts: Mapping[str, str]) -> Rows:
    """The rows of the list whose file has the rows `base` and whose entries have these `texts`."""
    if not texts:
        return base
    return {name: Run(*values) for name, values in entries.merged(entries.TESTS, base, texts).rows.items()}


def held(file: Path) -> Rows:
    """The rows of the list, the entries beside its file included."""
    base = file_rows(file)
    try:
        return with_entries(base, entries.held(file))
    except ValueError as error:
        raise ReportError(f"{entries.folder(file)}: {error}") from error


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


def rows_of(reports: Sequence[Cases], leave_out: bool = False) -> Rows:
    """The row of every test the reports and lists name; it passes only when every case ran (module docstring). A test
    with cases and no list is refused; with `leave_out` it is named, and only its failure counts."""
    tests: dict[str, dict[str, Run]] = {}
    listed = {row for report in reports for (row, _), run in report.items() if run == NEVER}
    for row, case, run in placed(reports, listed):
        cases = tests.setdefault(row, {})
        cases[case] = of_both(cases[case], run) if case in cases else run
    rows: Rows = {}
    for row, cases in tests.items():
        # Vitest runs a file as a whole, so its report holds every test of one name (`#2`)
        if row not in listed and any(case and not case.startswith("#") for case in cases):
            why = f"{row}: has cases, so the report needs the list that names all of them"
            if not leave_out:
                raise ReportError(why)
            print(f"left out {why}")
            cases[""] = NEVER  # a case that did not run, so the row is no pass
        rows[row] = folded(list(cases.values()))
    return rows


def of_both(first: Run, second: Run) -> Run:
    """The run of a case that two reports hold: the later one, as a failure when either is one. It keeps the later
    start, so that no older pass of the file is newer than the failure."""
    last = second if second.last_run >= first.last_run else first
    return last._replace(result="fail") if "fail" in (first.result, second.result) else last


def folded(cases: Sequence[Run]) -> Run:
    """The row of these cases, as old as its oldest one; a case that did not run is `NEVER`, whose result is no pass.
    One that is `UNJUDGED` changes nothing beside another one, and a test of nothing else is `UNJUDGED` itself."""
    runs = [run for run in cases if run != NEVER]
    if not runs:
        return NEVER
    results = {run.result for run in cases}
    judged = results - {UNJUDGED} or {UNJUDGED}
    result = "fail" if "fail" in judged else judged.pop() if len(judged) == 1 else ""
    seconds = sum(float(run.seconds) for run in runs)
    return Run(min(run.last_run for run in runs), f"{seconds:.3f}", max(runs).cores, result)


def future(run: Run, now: datetime) -> bool:
    return run.last_run > (now + CLOCKS).strftime(TIME)


def refillable(rows: Rows, now: datetime) -> Rows:
    """`rows`, without the values of one whose start no real run could ever be newer than."""
    lost = {name for name, run in rows.items() if run.last_run != "0" and not TIME_FORM.fullmatch(run.last_run)}
    empty = {name for name, run in rows.items() if name in lost or future(run, now)}
    return {
        name: EMPTY._replace(ignored_until=run.ignored_until) if name in empty else run for name, run in rows.items()
    }


def by_test(rows: Iterable[str], inventory: Any) -> tuple[dict[str, list[str]], list[str]]:
    """The rows of every test of the source, and the rows no test has."""
    exact = {test.name for test in inventory.tests if test.pattern is None}
    owned: dict[str, list[str]] = {test.name: [] for test in inventory.tests}
    by_file: dict[str, list[Any]] = {}
    for test in (test for test in inventory.tests if test.pattern is not None):
        by_file.setdefault(heavy_tests.file_of(test.name), []).append(test)
    left = []
    for row in rows:
        fitting = [test.name for test in by_file.get(heavy_tests.file_of(row), ()) if test.fits(row)]
        for name in [row] if row in exact else fitting:
            owned[name].append(row)
        if row not in exact and not fitting:
            left.append(row)
    return owned, left


def runs_of(rows: Rows, definition: Any, inventory: Any) -> tuple[Rows, dict[str, str]]:
    """The heavy runs the rows of the tests give, and of each run that is no result a test that is missing or
    skipped. A run whose every test is `UNJUDGED` executed none, so it is no result."""
    owned, left = by_test(rows, inventory)
    ran_tests: dict[str, list[Run]] = {}
    missing: dict[str, str] = {}
    unjudged: dict[str, str] = {}
    for test, own in [*owned.items(), *((row, [row]) for row in left)]:
        name = definition.run_of(test)
        if name in (None, heavy_tests.LIGHT, heavy_tests.OUTSIDE):
            continue
        runs = [rows[row] for row in own if rows[row] != NEVER]
        ran_tests.setdefault(name, []).extend(runs)
        if test not in definition.skipped and (not own or any(rows[row].result == "" for row in own)):
            missing.setdefault(name, test)
        if any(run.result == UNJUDGED for run in runs):
            unjudged.setdefault(name, test)
    unread = {definition.run_of(file): file for file in inventory.unreadable}
    for run in definition.runs:  # a run may have a part of the file
        for file in map(heavy_tests.file_of, run.paths):
            if file in inventory.unreadable:
                unread[run.name] = file
    found: Rows = {}
    held_back: dict[str, str] = {}
    for name, runs in ran_tests.items():
        results = {run.result for run in runs} - {"", UNJUDGED}
        why = missing.get(name) or unread.get(name) or (None if results else unjudged.get(name))
        if runs and why and "fail" not in results:
            held_back[name] = why
        elif results:
            result = "fail" if "fail" in results else "pass"
            seconds = sum(float(run.seconds) for run in runs)
            found[name] = Run(min(run.last_run for run in runs), f"{seconds:.3f}", max(runs).cores, result)
    return found, held_back


def merged(old: Rows, found: Rows, names: Iterable[str], now: datetime) -> Rows:
    """The row of each run of `names`: a run replaces an older one, and one of the same start unless only the held one
    failed. It also replaces one that lies ahead of `now` and did not fail: no real run could be newer, so that one
    would hide a failure. A pass takes the `ignored_until` of its row back, any other run keeps it."""
    rows = {name: old.get(name, EMPTY) for name in names}
    for name, run in found.items():
        held = rows[name]
        stays = run.last_run == held.last_run and held.result == "fail" and run.result != "fail"
        ahead = held.last_run > now.strftime(TIME) and held.result != "fail"
        if (ahead or run.last_run >= held.last_run) and not stays:
            rows[name] = run._replace(ignored_until="" if run.result == "pass" else held.ignored_until)
    return rows


def ours_stays(ours: Run, old: Run | None, theirs: Run, now: datetime) -> bool:
    """Whether a merge keeps the run `ours` instead of `theirs`; `old` is the row of their common ancestor, None when
    it is not known. A run that lies ahead of `now` and did not fail gives way to a real one of the other side, so it
    never hides a failure. Else the side that changed the run stays, also with an older one; when both did, the newer
    one, and of one start the failed one (`_test_wins` in `src/agent_runner/github/merge_lists.py`)."""
    ahead = [run.last_run > now.strftime(TIME) and run.result != "fail" for run in (ours, theirs)]
    if ahead[0] != ahead[1] and EMPTY.last_run not in (ours.last_run, theirs.last_run):
        return ahead[1]
    mine, base = times.bare(ours), times.bare(theirs)
    before = None if old is None else times.bare(old)
    if base in (mine, before):
        return True
    if mine == before:
        return False
    if ours.last_run == theirs.last_run and theirs.result == "fail" and ours.result != "fail":
        return False
    return ours.last_run >= theirs.last_run


def resolved(text: str, names: Iterable[str], now: datetime) -> Rows:
    """The rows of a file with the conflict markers of a merge, one for each run of `names` (module docstring)."""
    mine, old, base = (table(side) if side.strip() else {} for side in times.sides(text))
    rows: Rows = {}
    for name in names:
        ours, theirs = mine.get(name), base.get(name)
        if ours is None or theirs is None:
            rows[name] = ours or theirs or EMPTY
            continue
        won = ours if ours_stays(ours, old.get(name), theirs, now) else theirs
        until = times.kept_until(ours, old.get(name, EMPTY), theirs, won, won.result == "pass")
        rows[name] = won._replace(ignored_until=until)
    return rows


def in_time(cases: Cases, now: datetime) -> Cases:
    """`cases`, when none of them starts in the future."""
    for (name, _case), run in cases.items():
        if future(run, now):
            raise ReportError(f"{name}: ran at {run.last_run}, in the future: the clock of the test machine was wrong")
    return cases


def readable(files: Iterable[Path], args: argparse.Namespace, root: Path, now: datetime) -> list[Cases]:
    """The cases of every list and report; a refused one ends the call, or is left out with `--leave-out`."""
    found: list[Cases] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
            found.append(in_time(read(text, args.cores, root, args.commit, args.repository), now))
        except (OSError, ValueError) as error:
            if not args.leave_out:
                raise ReportError(f"{path}: {error}") from error
            print(f"left out {path}: {error}")
    return found


def apart(text: str) -> bool:
    """Whether the file has a blank line between its rows. One of fewer than two rows does not show it and gets them."""
    return "\n\n" in text or len(text.splitlines()) < 3


def text_of(rows: Rows, blank: bool = True, every: bool = True) -> str:
    """The file's text of `rows`, with a blank line between two of them unless `blank` is false, and with the last
    column in the header and in every row unless `every` is false: then only in a row that is ignored."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER if every else HEADER[:-1])
    for number, name in enumerate(sorted(rows)):
        if number and blank:
            out.write("\n")
        writer.writerow(times.line_of((name, *rows[name]), every))
    return out.getvalue()


def store(file: Path, rows: Rows, every: bool = False) -> None:
    """Write the file in the form it has (`apart`, `full` of `scripts/response_times.py`); with `every` each row gets
    the last column."""
    text = file.read_text(encoding="utf-8") if file.exists() else ""
    file.write_text(text_of(rows, apart(text), every or times.full(text, HEADER)), encoding="utf-8")


def save(file: Path, rows: Rows, now: datetime, tasks: Mapping[str, str] | None = None) -> None:
    """Make `rows` the list: with an entry where it has a folder for them, else in the file. `tasks` says why a row
    whose `ignored_until` is set now is ignored, which only an entry can hold."""
    if entries.folder(file).is_dir():
        entries.write(entries.TESTS, file, file_rows(file), rows, now, tasks=tasks)
    else:
        store(file, rows)


def renewed(file: Path, old: Rows, rows: Rows) -> Rows:
    """`rows` in which a new run that failed takes the time back its row in `old` has for an overrun: the reason was
    given for the run before, and another failure would hide behind it. `old` are the rows as the list holds them, not
    those `refillable` gives: without the time of its run an overrun is not found."""
    named = entries.reasons(entries.TESTS, entries.held(file), old)
    return {
        name: run._replace(ignored_until="")
        if run.result == "fail"
        and times.bare(run) != times.bare(old.get(name, EMPTY))
        and entries.overrun(named.get(name, ""))
        else run
        for name, run in rows.items()
    }


def enter(file: Path, found: Rows, definition: Any, now: datetime) -> None:
    """Enter these runs, one row per run of the definition (`save`). A file without a row takes these runs alone, in the
    form it has (`apart`). The lock is held from reading to writing, so of two calls at the same time neither loses the
    row of the other."""
    in_time({(name, ""): run for name, run in found.items()}, now)
    with times.alone(file):
        names = [run.name for run in definition.runs]
        if file.exists() and file_rows(file):
            old = held(file)
            save(file, renewed(file, old, merged(refillable(old, now), found, names, now)), now)
        else:
            store(file, merged({}, found, names, now))


def refused(until: str, why: str, result: str, now: datetime) -> str:
    """Why no row with this result may be ignored until this time in the future from `now` on for the reason `why`, a
    task that repairs it or an overrun; empty when it may (ADR-3374). Whether the task exists and is open only the hub
    knows (`agent_hub.automerge.ignores`), and whether a run is red for an overrun alone only who read its output."""
    over = entries.overrun(why)
    days = times.IGNORE_DAYS if over else IGNORE_DAYS
    if times.ignored(until, now)[0] is None or until > f"{now + timedelta(days=days):{TIME}}":
        return f"{until or 'no time'} is not a time in the future, at most {days} days ahead"
    if over and result != "fail":
        return f"ignored until {until} for an overrun, but its last run is not red"
    if not over and not entries.TASK.fullmatch(why):
        return f"ignored until {until} without the ID of the task that repairs it or an overrun"
    if over and not entries.over_maximum(why):
        return f"ignored until {until} for a value within the default maximum of {entries.DEFAULT_MAX_MS:g} ms"
    return ""


def ignore(file: Path, name: str, until: str, now: datetime, task: str = "") -> None:
    """Give the row of the run `name` this `ignored_until` with the task that repairs it or its overrun, empty to take
    it back; a refusal without such a row. The caller judges the time and the reason (`refused`)."""
    with times.alone(file):
        rows = held(file)
        if name not in rows:
            raise ReportError(f"{file}: no row {name}")
        if task and rows[name].ignored_until == until:
            named = entries.reasons(entries.TESTS, entries.held(file), {name: rows[name]})[name]
            if named != task:  # the row itself stays, so only a time taken back first gets a line with the new reason
                save(file, rows | {name: rows[name]._replace(ignored_until="")}, now)
        rows[name] = rows[name]._replace(ignored_until=until)
        save(file, rows, now, {name: task})


def as_file(args: argparse.Namespace) -> None:
    """Do what the options about the file as a whole say (module docstring)."""
    with times.alone(args.file):
        rows = file_rows(args.file) if args.column else held(args.file)
        if args.new:
            rows = dict.fromkeys(rows, EMPTY) | file_rows(args.file)
        if args.fold:
            before = file_rows(args.fold)
            rows = file_rows(args.file) | {name: run for name, run in rows.items() if run != before.get(name)}
        if args.show:
            print(text_of(rows), end="")
        else:
            store(args.file, rows, every=args.column)


def main(argv: Sequence[str] | None = None, root: Path = ROOT, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description="Enter test reports in the file with the last result of every run.")
    parser.add_argument("--cores", default="", help="the CPU cores of the machine the reports come from")
    parser.add_argument("--commit", default="", help="refuse the jobs of a run that did not stand on this full SHA")
    parser.add_argument("--repository", default=REPOSITORY, help="refuse the jobs of a run of another repository")
    parser.add_argument("--leave-out", action="store_true", help="name a refused report and go on without it")
    parser.add_argument("--file", type=Path, default=RESULTS, help="the file to update")
    parts = parser.add_mutually_exclusive_group()
    named = ("RUN", "TIME", "WHY")
    why_help = "ignore this row until TIME (UTC); WHY is the task that repairs it, or `106.2 ms: <statement>`"
    parts.add_argument("--ignore", nargs=3, metavar=named, help=why_help)
    parts.add_argument("--unignore", metavar="RUN", help="count the row of this run again")
    parts.add_argument("--resolve", action="store_true", help="resolve the conflict markers of a merge in the file")
    parts.add_argument("--column", action="store_true", help="give every row the column ignored_until")
    parts.add_argument("--show", action="store_true", help="print the list with its entries")
    parts.add_argument("--fold", type=Path, metavar="BEFORE", help="write the rows changed since into the file")
    parts.add_argument("--new", action="store_true", help="give the file a row for each one only its entries have")
    parser.add_argument("reports", nargs="*", type=Path, help="reports and lists of tests")
    args = parser.parse_args(argv)
    options = (args.ignore, args.unignore, args.resolve, args.column, args.show, args.fold, args.new)
    if args.reports and any(options):
        parser.error("a report is entered by a call of its own")
    now = now or datetime.now(UTC)
    try:
        if args.ignore or args.unignore:
            name, until, why = args.ignore or (args.unignore, "", "")
            result = held(args.file).get(name, EMPTY).result
            if args.ignore and (wrong := refused(until, why, result, now)):
                raise ReportError(f"{name}: {wrong}")
            if args.ignore and not entries.folder(args.file).is_dir():
                raise ReportError(f"{args.file}: has no folder of entries, so nothing can say why")
            ignore(args.file, name, until, now, why)
            by = why if entries.overrun(why) else f"repaired by {why}"
            print(f"{name}: ignored until {until}, {by}" if until else f"{name}: counts again")
            return 0
        if args.column or args.show or args.fold or args.new:
            as_file(args)
            return 0
        definition = heavy_tests.load(root)
        if args.resolve:
            with times.alone(args.file):
                rows = resolved(args.file.read_text(encoding="utf-8"), [run.name for run in definition.runs], now)
                store(args.file, rows)
            return 0
        rows = rows_of(readable(args.reports, args, root, now), args.leave_out)
        inventory = heavy_tests.tests_of(root, definition) if rows else None
        found, held_back = runs_of(rows, definition, inventory) if rows else ({}, {})
        enter(args.file, found, definition, now)
    except (OSError, ValueError, TypeError, csv.Error) as error:
        print(error, file=sys.stderr)
        return 1
    for name, run in sorted(found.items()):
        print(f"{name}: {run.result}")
    for name, test in sorted(held_back.items()):
        print(f"{name}: no result, {test} is missing or skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
