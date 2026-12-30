"""`scripts/last_test_results.py`: the reports of pytest, Vitest, Playwright and GitHub Actions become one row per
heavy test run, the newest run wins, and a run without all of its tests and cases is no result."""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.platform import timing_guard

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    path = ROOT / "scripts" / "last_test_results.py"
    spec = importlib.util.spec_from_file_location("last_test_results_under_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


results = load()
Run = results.Run
NEVER, EMPTY = results.NEVER, results.EMPTY
AT = "2026-12-24T09:00:00Z"
LATER = "2026-12-24T10:00:00Z"
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
COMMIT = "a" * 40
DEFINITION = "tests/platform/heavy-suites.json"

PYTEST = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" timestamp="2026-12-24T10:00:00.5+01:00">
<testcase classname="hub.test_a.TestB" name="test_c[x.y::z[0]]" time="0.1234"/>
<testcase classname="tests.test_old" name="test_fails" time="2"><failure message="no"/></testcase>
<testcase classname="hub.test_a" name="test_skips" time="0"><skipped message="no"/></testcase>
<testcase classname="hub.test_a" name="test_expected" time="1"><skipped type="pytest.xfail" message="why"/></testcase>
<testcase classname="hub.test_a" name="test_never" time="0"><skipped type="pytest.xfail" message="[NOTRUN] a"/>
</testcase>
<testcase classname="hub.test_a" name="test_torn" time="1"><failure message="no"/></testcase>
<testcase classname="hub.test_a" name="test_torn" time="0"><skipped message="no"/></testcase>
<testcase classname="hub.test_a" name="test_late" time="1"/>
<testcase classname="hub.test_a" name="test_late" time="3"><error message="teardown"/></testcase>
</testsuite></testsuites>
"""
VITEST_ROW = "web/tests/core/a.test.ts > group > same"
PAGE_ROW = "web/e2e/a.spec.ts > page > opens"
OLD, HUB, UNITS, PAGES, BUILD = "legacy", "hub", "web units", "web pages", "web build"
FILES = {
    "tests/platform/hub/test_a.py": "def test_c(): ...\n",
    "tests/test_old.py": "def test_c(): ...\n",
    "web/tests/core/a.test.ts": "describe('group', () => { it('same', f); it('same', f); });\n",
    "web/e2e/a.spec.ts": "test.describe('page', () => { test('opens', f); });\n",
    "tests/light.json": '{"platform": ["tests/test_light.py"], "web": ["tests/light.test.ts"]}',
}
KINDS: dict[str, tuple[str, str | None, str | None]] = {
    "legacy": ("test", "pytest", None),
    "vitest": ("platform-web", "vitest", None),
    "playwright": ("platform-web-e2e", "playwright", None),
    "web": ("platform-web", None, "web"),
    "coverage": ("platform-web", None, "vitest"),
    "static": ("platform-web", None, "e2e static"),
}
RUNS = {
    OLD: ("legacy", ["tests/"]),
    HUB: ("legacy", ["tests/platform/hub/"]),
    UNITS: ("vitest", ["web/tests/"]),
    PAGES: ("playwright", ["web/e2e/"]),
    BUILD: ("web", []),
    "web coverage": ("coverage", []),
    "web static": ("static", []),
}


def definition() -> dict[str, Any]:
    suites = ("test", "platform-web", "platform-web-e2e")
    return {
        "schema": "heavy-suites/v2",
        "max_age_hours": 72,
        "suites": [{"name": name, "workflow": f"{name}.yml", "called_by": None, "check": None} for name in suites],
        "kinds": [
            {"name": name, "suite": suite, "discovery": found, "job": job, "directory": "", "commands": ["run {paths}"]}
            for name, (suite, found, job) in KINDS.items()
        ],
        "runs": [{"name": name, "kind": kind, "paths": paths} for name, (kind, paths) in RUNS.items()],
        "discovery": {
            "pytest": {"root": "tests/", "files": ["test_*.py"]},
            "vitest": {"root": "web/tests/", "files": ["*.test.ts"]},
            "playwright": {"root": "web/e2e/", "files": ["*.spec.ts"]},
        },
        "light": {"rows": ["launcher/"], "list": "tests/light.json"},
        "outside": [{"rows": ["e2e/platform/"], "reason": "no heavy suite runs it"}],
        "skipped": [],
    }


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name, text in {**FILES, DEFINITION: json.dumps(definition())}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def case(name: str = "test_c", inside: str = "", *, file: str = "tests.test_old", start: str = AT) -> str:
    """The pytest report of one test."""
    test = f'<testcase classname="{file}" name="{name}" time="1">{inside}</testcase>'
    return f'<testsuite timestamp="{start}">{test}</testsuite>'


def enter(root: Path, *texts: str, cores: str = "4") -> int:
    """Enters these reports and lists in `results.csv` of `root`."""
    files = [root / f"given-{number}" for number in range(len(texts))]
    for file, text in zip(files, texts, strict=True):
        file.write_text(text, encoding="utf-8")
    return int(results.main(["--cores", cores, "--file", str(root / "results.csv"), *map(str, files)], root, NOW))


def held(root: Path, rows: dict[str, Any] | None = None) -> dict[str, Any]:
    """The rows of `results.csv` that are not empty; `rows` are written there first."""
    if rows is not None:
        (root / "results.csv").write_text(results.text_of(rows), encoding="utf-8")
    found = results.table((root / "results.csv").read_text(encoding="utf-8"))
    assert rows is not None or list(found) == sorted(RUNS)
    return {name: run for name, run in found.items() if run != EMPTY}


def playwright(tests_of: str = "web/e2e", /, **projects: dict[str, object]) -> str:
    tests = [{"projectName": name, **test} for name, test in projects.items()]
    page = {"title": "page", "specs": [{"title": "opens", "file": "a.spec.ts", "tests": tests}]}
    file = {"title": "a.spec.ts", "suites": [page]}
    return json.dumps({"config": {"rootDir": f"/repository/{tests_of}"}, "suites": [file]})


def attempt(status: str) -> dict[str, object]:
    return {"status": status, "startTime": "2026-12-24T09:00:00.700Z", "duration": 1500}


def vitest_list(root: Path) -> str:
    return json.dumps([{"name": "group > same", "file": str(root / "web/tests/core/a.test.ts")}] * 2)


def test_pytest_names_are_functions_of_the_repository_and_their_parameters(root: Path) -> None:
    assert results.read(PYTEST, "4", root) == {
        ("tests/platform/hub/test_a.py::TestB::test_c", "[x.y::z[0]]"): Run(AT, "0.123", "4", "pass"),
        ("tests/test_old.py::test_fails", ""): Run(AT, "2.000", "4", "fail"),
        ("tests/platform/hub/test_a.py::test_skips", ""): Run(AT, "0.000", "4", ""),
        ("tests/platform/hub/test_a.py::test_expected", ""): Run(AT, "1.000", "4", "pass"),
        ("tests/platform/hub/test_a.py::test_never", ""): Run(AT, "0.000", "4", ""),
        ("tests/platform/hub/test_a.py::test_torn", ""): Run(AT, "1.000", "4", "fail"),
        ("tests/platform/hub/test_a.py::test_late", ""): Run(AT, "4.000", "4", "fail"),
    }


def vitest(root: Path, *tests: tuple[str, float | None], status: str = "", **more: object) -> str:
    """The report of one file, which has failed when a test of it did or when it has none; `more` of the file."""
    status = status or ("passed" if tests and "failed" not in dict(tests) else "failed")
    entries = [
        {"ancestorTitles": ["", "group"], "title": "same", "status": state, "duration": duration}
        for state, duration in tests
    ]
    file = str(root / "web/tests/core/a.test.ts")
    results_of_file = {
        "name": file,
        "startTime": 1798102800700.5,
        "status": status,
        "assertionResults": entries,
        **more,
    }
    return json.dumps({"startTime": 1798102800000, "testResults": [results_of_file]})


def test_vitest_tests_of_one_name_are_cases_of_one_row(root: Path) -> None:
    report = results.read(vitest(root, ("passed", 2.4), ("failed", 3)), "1", root)
    assert report == {
        (VITEST_ROW, ""): Run(AT, "0.002", "1", "pass"),
        (VITEST_ROW, "#2"): Run(AT, "0.003", "1", "fail"),
    }
    listed = results.read(vitest_list(root), "", root)
    assert listed == dict.fromkeys(report, NEVER)
    assert results.rows_of([listed, report]) == {VITEST_ROW: Run(AT, "0.005", "1", "fail")}


def test_a_skipped_vitest_test_has_no_result_and_a_broken_file_is_refused(root: Path) -> None:
    assert results.read(vitest(root, ("skipped", None)), "1", root) == {(VITEST_ROW, ""): Run(AT, "0.000", "1", "")}
    with pytest.raises(results.ReportError, match=r"a\.test\.ts: did not run"):
        results.read(vitest(root), "1", root)


@pytest.mark.parametrize(
    ("tests", "more", "expected"),
    [
        # a hook of the file or of a group failed after its tests
        ((("passed", 1), ("passed", 1)), {"status": "failed", "message": ""}, ["fail", "fail"]),
        ((("passed", 1), ("skipped", None)), {"status": "failed", "message": "hook"}, ["fail", ""]),
        # an error of the file next to a failed test
        ((("passed", 1), ("failed", 1)), {"message": "hook"}, ["fail", "fail"]),
        ((("passed", 1), ("failed", 1)), {"message": ""}, ["pass", "fail"]),
    ],
)
def test_the_tests_of_a_vitest_file_that_failed_by_itself_have_failed(
    root: Path, tests: tuple[tuple[str, float | None], ...], more: dict[str, str], expected: list[str]
) -> None:
    report = results.read(vitest(root, *tests, **more), "1", root)
    assert [run.result for run in report.values()] == expected


def test_a_vitest_report_that_failed_without_a_failed_file_has_no_pass(root: Path) -> None:
    report = json.loads(vitest(root, ("passed", 1)))
    for success, result in ((True, "pass"), (False, "fail")):
        text = json.dumps({**report, "success": success})
        assert results.read(text, "1", root)[VITEST_ROW, ""].result == result
    # a failed file explains it, and the others keep their results
    other = root / "web/tests/core/b.test.ts"
    failed = {**json.loads(vitest(root, ("failed", 1)))["testResults"][0], "name": str(other)}
    text = json.dumps({"success": False, "testResults": [*report["testResults"], failed]})
    assert [run.result for run in results.read(text, "1", root).values()] == ["pass", "fail"]


@pytest.mark.parametrize("text", ["<testsuites/>", "<testsuite/>", "vitest", "vitest file", "playwright", "[]"])
def test_a_report_without_a_test_is_refused_and_leaves_the_file(
    root: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    texts = {
        "vitest": '{"success": true, "testResults": []}',
        "vitest file": vitest(root, status="passed"),
        "playwright": json.dumps({"config": {"rootDir": "/repository/web/e2e"}, "suites": []}),
    }
    table, report = root / "results.csv", root / "report"
    before = results.text_of({OLD: Run(AT, "1.000", "4", "pass")})
    table.write_text(before, encoding="utf-8")
    report.write_text(texts.get(text, text), encoding="utf-8")
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 1
    assert "names no test" in capsys.readouterr().err
    assert table.read_text(encoding="utf-8") == before


def test_vitest_names_made_from_a_template_are_its_cases(root: Path) -> None:
    file = "web/tests/core/a.test.ts"
    titles = ["reads %s", "reads $file.name twice", 'says \\"${word}\\"', "never %i", "plain", "100% plain"]
    entries = [{"name": title, "file": str(root / file)} for title in titles]
    listed = results.read(json.dumps(entries), "", root)
    names = ["reads a.json", "reads b.json", "reads c twice", 'says "x"', "plain", "100% plain", "made at run time"]
    report = {(f"{file} > {name}", ""): Run(AT, "1.000", "1", "pass") for name in names}
    report[f"{file} > reads b.json", "#2"] = Run(AT, "1.000", "1", "fail")
    report[f"{file} > made at run time", "#2"] = Run(AT, "1.000", "1", "pass")
    once, twice = Run(AT, "1.000", "1", "pass"), Run(AT, "2.000", "1", "pass")
    assert results.rows_of([report, listed]) == {
        f"{file} > reads %s": Run(AT, "3.000", "1", "fail"),
        f"{file} > reads $file.name twice": once,
        f'{file} > says "${{word}}"': once,
        f"{file} > never %i": NEVER,
        f"{file} > plain": once,
        f"{file} > 100% plain": once,
        f"{file} > made at run time": twice,
    }


@pytest.mark.parametrize(
    ("status", "last", "result"),
    [
        ("expected", "passed", "pass"),
        ("unexpected", "timedOut", "fail"),
        ("flaky", "passed", "fail"),
        ("skipped", "skipped", ""),
        ("unexpected", "interrupted", ""),
    ],
)
def test_playwright_tells_the_verdict_of_the_last_attempt(status: str, last: str, result: str) -> None:
    text = playwright(desktop={"status": status, "results": [attempt("failed"), attempt(last)]})
    assert results.read(text, "4") == {(PAGE_ROW, "desktop"): Run(AT, "1.500", "4", result)}


def test_the_projects_of_playwright_are_cases_of_one_row() -> None:
    passed: dict[str, object] = {"status": "expected", "results": [attempt("passed")]}
    never: dict[str, object] = {"status": "skipped", "results": []}
    listed = results.read(playwright(desktop=never, mobile=never))
    desktop, mobile = (results.read(playwright(**{name: passed}), "4") for name in ("desktop", "mobile"))
    assert results.rows_of([listed, desktop]) == {PAGE_ROW: Run(AT, "1.500", "4", "")}
    assert results.rows_of([listed, desktop, mobile]) == {PAGE_ROW: Run(AT, "3.000", "4", "pass")}


def test_a_playwright_report_belongs_to_the_suite_of_its_configuration() -> None:
    text = playwright(desktop={"status": "expected", "results": [attempt("passed")]})
    second = results.read(text.replace("/web/e2e", "/e2e/platform"), "4")
    assert second == {("e2e/platform/a.spec.ts > page > opens", "desktop"): Run(AT, "1.500", "4", "pass")}
    with pytest.raises(results.ReportError, match="/repository/elsewhere: no Playwright suite"):
        results.read(text.replace("/web/e2e", "/elsewhere"), "4")


def job(
    name: str, conclusion: str | None, end: str | None = "2026-12-24T09:00:07Z", /, **more: object
) -> dict[str, object]:
    """A job as GitHub names it in a run of `heavy-results.yml` on develop; `more` changes what binds it to the run."""
    run = {"run_id": 7, "run_attempt": 1, "head_sha": COMMIT, "head_branch": "develop"}
    times = {"started_at": AT, "completed_at": end, "workflow_name": "heavy-results"}
    place = "DFXswiss/agent/actions/runs/7"
    urls = {"run_url": f"https://api.github.com/repos/{place}", "html_url": f"https://github.com/{place}/job/70"}
    return {"name": name, "conclusion": conclusion, **times, **run, **urls, **more}


CALLED = (
    "platform-web / web",
    "platform-web / vitest",
    "platform-web / e2e static",
)
"""Every job that is a run, as a run of `heavy-results.yml` names it."""


@pytest.mark.parametrize("head", ['{"jobs": ', '{\n  "total_count": 7,\n  "jobs": '])
def test_the_jobs_the_definition_names_have_a_row(head: str) -> None:
    jobs = [
        job("platform-web / web", "success"),
        job("platform-web / e2e static", None, None),
        job("another job", "failure"),
        job("test / pytest", "failure"),
        job("platform-web / vitest", "skipped", "2026-12-24T08:59:59Z"),
        job("platform-web / web", "timed_out"),
        job("platform-runner / guest-linux / guest-linux", "success"),
    ]
    report = results.read(head + json.dumps(jobs) + "}", "4")
    assert report == {
        ("job::platform-web/web", ""): Run(AT, "7.000", "4", "pass"),
        ("job::platform-web/web", "#2"): Run(AT, "7.000", "4", "fail"),
        ("job::platform-web/e2e static", ""): Run(AT, "0.000", "4", ""),
        ("job::platform-web/vitest", ""): Run(AT, "0.000", "4", ""),
    }
    assert results.rows_of([report])["job::platform-web/web"] == Run(AT, "14.000", "4", "fail")


def test_a_run_without_a_job_of_the_definition_is_refused() -> None:
    with pytest.raises(results.ReportError, match="no job of the heavy suites"):
        results.read(json.dumps({"jobs": [job("another job", "success")]}), "4")


EVIL = "evil/agent/actions/runs/7"
EVIL_RUN, EVIL_PAGE = f"https://api.github.com/repos/{EVIL}", f"https://github.com/{EVIL}/job/70"


def test_the_jobs_of_another_repository_count_only_when_it_is_named() -> None:
    text = json.dumps({"jobs": [job(name, "success", run_url=EVIL_RUN, html_url=EVIL_PAGE) for name in CALLED]})
    assert len(results.read(text, "4", repository="evil/agent")) == 3
    with pytest.raises(results.ReportError, match="is not one of DFXswiss/agent/actions/runs/7"):
        results.read(text, "4")


@pytest.mark.parametrize(
    ("total", "names", "every", "first", "message"),
    [
        (45, CALLED[:1], {}, {}, "1 of the 45 jobs of the run"),
        (45, CALLED, {}, {}, "3 of the 45 jobs of the run"),
        (None, CALLED[:-1], {}, {}, "job::platform-web/e2e static is not among the jobs of the run"),
        (3, CALLED, {"head_branch": "feature"}, {}, "one of the branch feature, not of develop"),
        (3, CALLED, {"head_sha": "b" * 40}, {}, f"one of the commit {'b' * 40}, not of {COMMIT}"),
        (3, CALLED, {}, {"head_sha": "b" * 40}, "do not name one head_sha"),
        (3, CALLED, {}, {"run_id": 8}, "do not name one run_id"),
        (3, CALLED, {"head_sha": None}, {}, "do not name one head_sha"),
        (3, CALLED, {}, {"run_attempt": None}, "a job does not name its run_attempt"),
        (3, CALLED, {"workflow_name": "mine"}, {}, "one of the workflow mine, not of heavy-results"),
        # a run of one suite, for example of a pull request from the branch develop of a fork
        (3, ("web", "vitest", "e2e static"), {"workflow_name": "platform-web"}, {}, "one of the workflow platform-web"),
        (3, CALLED, {"run_url": EVIL_RUN, "html_url": EVIL_PAGE}, {}, "is not one of DFXswiss/agent/actions/runs/7"),
        (3, CALLED, {}, {"run_url": EVIL_RUN}, "platform-web / web: its run_url or html_url is not one of"),
        (3, CALLED, {}, {"html_url": EVIL_PAGE}, "platform-web / web: its run_url or html_url is not one of"),
        (3, CALLED, {}, {"run_url": None}, "platform-web / web: its run_url or html_url is not one of"),
        (3, CALLED, {}, {"html_url": None}, "platform-web / web: its run_url or html_url is not one of"),
    ],
)
def test_jobs_that_are_not_all_of_one_run_on_develop_give_no_pass(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    total: int | None,
    names: tuple[str, ...],
    every: dict[str, object],
    first: dict[str, object],
    message: str,
) -> None:
    jobs = [job(name, "success", **every, **(first if name == names[0] else {})) for name in names]
    report, table = root / "jobs.json", root / "results.csv"
    report.write_text(json.dumps({**({"total_count": total} if total else {}), "jobs": jobs}), encoding="utf-8")
    arguments = ["--cores", "4", "--commit", COMMIT, "--file", str(table), str(report)]
    assert results.main(arguments, root, NOW) == 1
    assert message in capsys.readouterr().err
    assert not table.exists()


@pytest.mark.parametrize("times", [{"completed_at": None}, {"started_at": None, "created_at": AT}])
def test_a_job_without_an_end_is_no_result(
    root: Path, capsys: pytest.CaptureFixture[str], times: dict[str, object]
) -> None:
    before = held(root, {BUILD: Run("2026-12-24T08:00:00Z", "2.000", "4", "pass")})
    jobs = [job(CALLED[0], None, **times), *(job(name, "success") for name in CALLED[1:])]
    assert enter(root, json.dumps({"jobs": jobs})) == 0
    passed = Run(AT, "7.000", "4", "pass")
    assert held(root) == {**before, "web coverage": passed, "web static": passed}
    assert f"{BUILD}: no result, job::platform-web/web is missing or skipped\n" in capsys.readouterr().out


def test_a_job_without_any_time_is_refused() -> None:
    jobs = [job(CALLED[0], None, started_at=None), *(job(name, "success") for name in CALLED[1:])]
    with pytest.raises(results.ReportError, match="web: names no time"):
        results.read(json.dumps({"jobs": jobs}), "4")


def test_of_several_attempts_of_a_job_the_last_one_counts() -> None:
    again = [job(CALLED[0], "failure"), *(job(name, "success", run_attempt=2) for name in CALLED)]
    for jobs in (again, again[::-1]):
        report = results.read(json.dumps({"total_count": 4, "jobs": jobs}), "4")
        assert report["job::platform-web/web", ""].result == "pass"
        assert len(report) == 3


def test_the_list_of_pytest(root: Path) -> None:
    text = (
        "hub/test_a.py::test_c[a b]\n"
        "tests/test_old.py::test_d\n"
        "In hub/test_b.py::test_e: no argument\n\n"
        "2 tests collected in 0.10s\n"
    )
    assert results.read(text, "", root) == {
        ("tests/platform/hub/test_a.py::test_c", "[a b]"): NEVER,
        ("tests/test_old.py::test_d", ""): NEVER,
    }


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no report", "no report or list"),
        ("hub/test_gone.py::test_a\n", "no such test file"),
        (PYTEST.replace("hub.test_a", "hub.test_gone"), "no such test file"),
        (PYTEST.replace("tests.test_old", ""), "not collected"),
        # `gh api --paginate` without `--slurp` writes one page behind the other
        ('{"jobs": []}{"jobs": []}', "several pages one behind the other"),
        ('{"suites": []}{"suites": []}', "several pages one behind the other"),
        ("[][]", "several pages one behind the other"),
        ('{"message": "Not Found"}', "no report or list"),
        ('[{"total_count": 1, "jobs": []}]', "the pages of a run are not merged"),
        (PYTEST[:-30], "cut off or not a whole report"),
        ('[{"name": "a"}]', "cut off or not a whole report"),
    ],
)
def test_what_it_cannot_place_is_refused(root: Path, text: str, message: str) -> None:
    with pytest.raises(results.ReportError, match=message):
        results.read(text, "1", root)


def test_a_report_of_runs_needs_the_cores(root: Path) -> None:
    with pytest.raises(results.ReportError, match="--cores"):
        results.read(PYTEST, "", root)


def test_a_table_with_another_head_is_refused() -> None:
    with pytest.raises(results.ReportError, match="first line"):
        results.table("run,result\n")


def test_a_file_with_a_line_out_of_its_form_stays_as_it_is(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, listed = root / "results.csv", root / "list.txt"
    listed.write_text("hub/test_a.py::test_c\n", encoding="utf-8")
    text = results.text_of({OLD: EMPTY})
    for blank, number in (("", 3), ("\n", 4)):
        table.write_text(f"{text}{blank}a,b\n", encoding="utf-8")
        assert results.main(["--file", str(table), str(listed)], root) == 1
        assert capsys.readouterr().err == f"{table}: line {number}: 2 columns instead of 6\n"
        assert table.read_text(encoding="utf-8") == f"{text}{blank}a,b\n"


THREE = {name: Run(AT, "1.000", "4", "pass") for name in ("a", "b", "c")}


@pytest.mark.parametrize("blank", [False, True])
def test_a_file_with_and_without_blank_lines_holds_the_same_rows_and_keeps_its_form(root: Path, blank: bool) -> None:
    file, run, never = root / "results.csv", Run(LATER, "2.000", "4", "pass"), dict.fromkeys(sorted(RUNS), EMPTY)
    lines = [f"{name},0,0,,,\n" for name in never]
    text = f"{','.join(results.HEADER)}\n" + ("\n" if blank else "").join(lines)
    assert results.text_of(never, blank) == text
    assert results.table(text) == never
    file.write_text(text, encoding="utf-8")
    results.enter(file, {OLD: run}, results.heavy_tests.load(root), NOW)
    row = f"{OLD},{LATER},2.000,4,pass,\n"
    assert file.read_text(encoding="utf-8") == text.replace(f"{OLD},0,0,,,\n", row)


@pytest.mark.parametrize("rows", [None, {}, {OLD: EMPTY}])
def test_a_file_that_shows_no_form_gets_the_blank_lines(root: Path, rows: dict[str, Any] | None) -> None:
    file = root / "results.csv"
    if rows is not None:
        file.write_text(results.text_of(rows), encoding="utf-8")
    results.enter(file, {}, results.heavy_tests.load(root), NOW)
    assert file.read_text(encoding="utf-8") == results.text_of(dict.fromkeys(RUNS, EMPTY))


@pytest.mark.parametrize("blank", [False, True])
def test_two_changes_of_neighbouring_rows_merge_without_a_conflict(tmp_path: Path, blank: bool) -> None:
    """Git joins changes of adjacent lines to one conflict; the blank line between two rows keeps them apart."""
    new = Run(LATER, "2.000", "4", "fail")
    sides = {"ours": THREE | {"a": new}, "base": THREE, "theirs": THREE | {"b": new}}
    for name, rows in sides.items():
        (tmp_path / name).write_text(results.text_of(rows, blank), encoding="utf-8")
    command = ["git", "merge-file", "-p", *sides]
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
    assert done.returncode == int(not blank), done.stderr
    if blank:
        assert done.stdout == results.text_of(THREE | {"a": new, "b": new})


@pytest.mark.parametrize(
    ("first", "second", "result"),
    [("pass", "pass", "pass"), ("pass", "fail", "fail"), ("", "pass", ""), ("", "fail", "fail"), ("", "", "")],
)
def test_a_row_folds_its_cases(first: str, second: str, result: str) -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(AT, "1.250", "1", first), ("t", "[2]"): Run(AT, "0.500", "1", second)}
    assert results.rows_of([report, listed]) == {"t": Run(AT, "1.750", "1", result)}


def test_a_row_is_as_old_as_its_oldest_case() -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(LATER, "1.000", "1", "pass"), ("t", "[2]"): Run(AT, "1.000", "1", "pass")}
    assert results.rows_of([report, listed]) == {"t": Run(AT, "2.000", "1", "pass")}


def test_the_repeat_of_a_case_replaces_that_case_unless_it_failed() -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(AT, "1.000", "1", "pass"), ("t", "[2]"): Run(AT, "9.000", "1", "fail")}
    repeat = {("t", "[2]"): Run(LATER, "2.000", "4", "pass")}
    assert results.rows_of([listed, repeat, report]) == {"t": Run(AT, "3.000", "4", "fail")}
    report["t", "[2]"] = Run(AT, "9.000", "1", "")
    assert results.rows_of([listed, repeat, report]) == {"t": Run(AT, "3.000", "4", "pass")}
    assert results.rows_of([listed, repeat]) == {"t": Run(LATER, "2.000", "4", "")}
    with pytest.raises(results.ReportError, match="t: has cases"):
        results.rows_of([repeat])


@pytest.mark.parametrize("passed_at", ["2026-12-24T08:00:00Z", AT, LATER])
@pytest.mark.parametrize("order", [1, -1])
def test_a_failure_in_one_report_of_a_call_is_never_replaced(root: Path, passed_at: str, order: int) -> None:
    last = max(AT, passed_at)
    held(root, {OLD: Run(last, "2.000", "4", "pass")})
    reports = [case(inside="<failure/>"), case(start=passed_at)]
    assert enter(root, *reports[::order]) == 0
    assert held(root) == {OLD: Run(last, "1.000", "4", "fail")}


@pytest.mark.parametrize("cut", ["report.xml", "results.csv"])
def test_a_file_cut_inside_of_a_character_is_refused(root: Path, capsys: pytest.CaptureFixture[str], cut: str) -> None:
    table, report = root / "results.csv", root / "report.xml"
    report.write_text(case(), encoding="utf-8")
    table.write_text(results.text_of({OLD: EMPTY}), encoding="utf-8")
    (root / cut).write_bytes((root / cut).read_bytes() + "\u00fc".encode()[:1])
    before = table.read_bytes()
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 1
    assert "'utf-8' codec can't decode" in capsys.readouterr().err
    assert table.read_bytes() == before


@pytest.mark.parametrize(
    ("broken", "content", "message"),
    [
        (DEFINITION, b"{", "Expecting property name"),
        (DEFINITION, b"[]", "TypeError"),
        (DEFINITION, b"\xff", "'utf-8' codec can't decode"),
        (DEFINITION, None, "No such file"),
        (DEFINITION, b"names", "unhashable type"),
        ("report.xml", None, "No such file"),
        ("report.xml", b"<a>\xff</a>", "report.xml: 'utf-8' codec can't decode"),
        ("report.xml", b"[" * 200_000, "report.xml: cut off or not a whole report (RecursionError"),
    ],
)
def test_what_cannot_be_read_gives_a_message_and_writes_nothing(
    root: Path, capsys: pytest.CaptureFixture[str], broken: str, content: bytes | None, message: str
) -> None:
    table, report = root / "results.csv", root / "report.xml"
    before = results.text_of({OLD: EMPTY})
    table.write_text(before, encoding="utf-8")
    report.write_text(case(), encoding="utf-8")
    if content == b"names":
        data = json.loads((root / DEFINITION).read_text(encoding="utf-8"))
        data["runs"][0]["name"] = ["a list"]
        content = json.dumps(data).encode()
    if content is None:
        (root / broken).unlink()
    else:
        (root / broken).write_bytes(content)
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 1
    assert message in capsys.readouterr().err
    assert table.read_text(encoding="utf-8") == before


LISTED = "tests/test_old.py::test_c[1]\ntests/test_old.py::test_c[2]\n"
OLDER = Run("2026-12-24T08:00:00Z", "2.000", "4", "pass")


def test_a_run_that_lacks_a_case_is_a_failure_or_no_result(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    held(root, {OLD: OLDER})
    assert enter(root, LISTED, case("test_c[1]")) == 0
    assert capsys.readouterr().out == f"{OLD}: no result, tests/test_old.py::test_c is missing or skipped\n"
    assert held(root) == {OLD: OLDER}
    assert enter(root, LISTED, case("test_c[1]", "<failure/>")) == 0
    assert capsys.readouterr().out == f"{OLD}: fail\n"
    assert held(root) == {OLD: Run(AT, "1.000", "4", "fail")}


def test_a_run_passes_only_with_every_test_the_source_holds(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (root / "tests/test_old.py").write_text("def test_c(): ...\ndef test_d(): ...\n", encoding="utf-8")
    for second, code in (("", "missing"), (case("test_d", "<skipped/>"), "skipped")):
        assert enter(root, case(), *filter(None, [second])) == 0, code
        assert capsys.readouterr().out == f"{OLD}: no result, tests/test_old.py::test_d is missing or skipped\n"
        assert held(root) == {}
    # its start is the one of its first test, its seconds are those of all
    assert enter(root, case(start=LATER), case("test_d")) == 0
    assert held(root) == {OLD: Run(AT, "2.000", "4", "pass")}


def test_a_timing_test_its_run_skips_holds_and_another_skip_is_no_result(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test marked `timing` that a test run skips because no test run judges a time (docs/a38.md, ADR-3753) is no
    missing result: the run passes by its other tests, and fails when one of them fails. Another skip is still no
    result."""
    (root / "tests/test_old.py").write_text("def test_c(): ...\ndef test_d(): ...\n", encoding="utf-8")
    timed = case("test_d", f'<skipped type="pytest.skip" message="{results.TIME_BOUND_SKIP}"/>')
    assert enter(root, case(), timed) == 0
    assert capsys.readouterr().out == f"{OLD}: pass\n"
    assert held(root) == {OLD: Run(AT, "2.000", "4", "pass")}
    assert enter(root, case(start=LATER, inside="<failure/>"), timed) == 0
    assert held(root)[OLD].result == "fail"
    (root / "results.csv").unlink()
    capsys.readouterr()
    assert enter(root, case(), case("test_d", '<skipped message="needs a device"/>')) == 0
    assert capsys.readouterr().out == f"{OLD}: no result, tests/test_old.py::test_d is missing or skipped\n"
    assert results.skip_result(None) is None
    longer = ET.fromstring(f'<skipped message="{results.TIME_BOUND_SKIP} and more"/>')
    assert results.skip_result(longer) == ""


def test_a_run_that_executes_no_test_never_passes(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A run whose every test skipped as a time bound tested nothing: it is no result, its row stays as it is with its
    `ignored_until`, and the call names one of its tests. A case that ran beside a skipped one decides its test."""
    ignored = OLDER._replace(result="fail", ignored_until="2026-12-26T08:00:00Z")
    held(root, {OLD: ignored})
    skipped = f'<skipped type="pytest.skip" message="{results.TIME_BOUND_SKIP}"/>'
    assert enter(root, case(inside=skipped)) == 0
    assert capsys.readouterr().out == f"{OLD}: no result, tests/test_old.py::test_c is missing or skipped\n"
    assert held(root) == {OLD: ignored}
    # the same for one with cases, until one of them ran
    assert enter(root, LISTED, case("test_c[1]", skipped), case("test_c[2]", skipped)) == 0
    assert held(root) == {OLD: ignored}
    # another skip beside it is a missing result as before
    assert enter(root, LISTED, case("test_c[1]", skipped), case("test_c[2]", "<skipped/>")) == 0
    assert held(root) == {OLD: ignored}
    capsys.readouterr()
    assert enter(root, LISTED, case("test_c[1]", skipped), case("test_c[2]")) == 0
    assert capsys.readouterr().out == f"{OLD}: pass\n"
    assert held(root) == {OLD: Run(AT, "2.000", "4", "pass")}


SKIPPING_CONFTEST = f"""import sys
sys.path.insert(0, {str(ROOT)!r})
from tests.platform import timing_guard


def pytest_collection_modifyitems(config, items):
    timing_guard.skip_time_bounds(config, items)


def pytest_ignore_collect(collection_path, config):
    return "platform" in collection_path.parts and config.inipath.parent.name != "platform" or None
"""
"""The conftest of a throwaway repository: the skip of the tests marked `timing`, and no platform test in a legacy run,
as the conftests of this repository have them."""
MARKED = """import pytest


@pytest.fixture
def server():
    raise AssertionError("a fixture ran")


@pytest.mark.timing
@pytest.mark.parametrize("n", [1, 2])
def test_bound(server, n):
    raise AssertionError("a body ran")
"""
ORDINARY = "\n\ndef test_c():\n    pass\n"


def listed_by_the_workflow(root: Path) -> list[Path]:
    """The lists and the reports the step "The lists of the tests" of heavy-results.yml writes for the repository
    `root`, without those of the web client."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/heavy-results.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["enter"]["steps"]
    [script] = [step["run"] for step in steps if step.get("name") == "The lists of the tests"]
    programs, out = root / "programs", root / "out"
    programs.mkdir(exist_ok=True)
    for name, text in (("python", f'exec "{sys.executable}" "$@"'), ("npx", "exit 0")):
        (programs / name).write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
        (programs / name).chmod(0o755)
    env = {
        "PATH": f"{programs}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(root),
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
        "LISTS": str(out / "lists"),
        "REPORTS": str(out / "reports"),
    }
    done = subprocess.run(["bash", "-e", "-c", script], cwd=root, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    return sorted(path for path in out.rglob("*") if path.suffix in (".txt", ".xml"))


def test_a_run_whose_marked_tests_no_job_reports_is_judged_by_its_other_tests(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No job of the suites starts the tests marked `timing` (ADR-3753), so heavy-results.yml reports their skips
    itself, beside the lists: a run with other tests passes by those, a missing other test still leaves it without a
    result, and a run of marked tests alone never passes. A report of a suite that holds such a skip changes nothing."""
    volume = "hub/volume"
    data = definition()
    data["runs"].append({"name": volume, "kind": "legacy", "paths": ["tests/platform/hub/volume/"]})
    markers = "markers =\n    timing: a time bound\n    volume: a large scene\n"
    files = {
        DEFINITION: json.dumps(data),
        "pytest.ini": f"[pytest]\ntestpaths = tests\n{markers}",
        "tests/platform/pytest.ini": f"[pytest]\n{markers}",
        "tests/conftest.py": SKIPPING_CONFTEST,
        "tests/platform/conftest.py": SKIPPING_CONFTEST,
        "tests/test_old.py": MARKED,
        "tests/platform/hub/test_a.py": MARKED + ORDINARY,
        "tests/platform/hub/volume/test_v.py": f"import pytest\n\n\n@pytest.mark.volume{ORDINARY[1:]}",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    table = root / "results.csv"

    def entered(*texts: str) -> tuple[str, dict[str, str]]:
        """What the script says of these reports of the suites with the files of the step, and the results it holds."""
        table.unlink(missing_ok=True)
        given = [root / f"given-{number}" for number in range(len(texts))]
        for file, text in zip(given, texts, strict=True):
            file.write_text(text, encoding="utf-8")
        capsys.readouterr()
        call = ["--cores", "4", "--leave-out", "--file", str(table), *map(str, [*given, *listed_by_the_workflow(root)])]
        assert results.main(call, root, datetime.now(UTC)) == 0
        rows = results.table(table.read_text(encoding="utf-8"))
        return capsys.readouterr().out, {name: run.result for name, run in rows.items() if run != EMPTY}

    ordinary, scene = case(file="hub.test_a"), case(file="hub.volume.test_v")
    said, held_now = entered(ordinary, scene)
    assert held_now == {HUB: "pass", volume: "pass"}
    # the legacy run holds marked tests alone
    assert f"{OLD}: no result, tests/test_old.py::test_bound is missing or skipped\n" in said
    # the other test is in no report
    said, held_now = entered(scene)
    assert held_now == {volume: "pass"}
    assert f"{HUB}: no result, tests/platform/hub/test_a.py::test_c is missing or skipped\n" in said
    # a report of a suite holds a skip as well
    skip = f'<skipped type="pytest.skip" message="{results.TIME_BOUND_SKIP}"/>'
    assert entered(ordinary, scene, case("test_bound[1]", skip, file="hub.test_a"))[1] == {HUB: "pass", volume: "pass"}
    # no marked test is left: the step ends well, and the run passes as every other
    for name in ("tests/test_old.py", "tests/platform/hub/test_a.py"):
        (root / name).write_text(ORDINARY.lstrip(), encoding="utf-8")
    assert entered(case(), ordinary, scene)[1] == {OLD: "pass", HUB: "pass", volume: "pass"}


def test_the_reason_of_a_skipped_timing_test_is_the_one_of_the_guard() -> None:
    """The script knows the skip of a test marked `timing` by the reason `tests/platform/timing_guard.py` gives it."""
    assert results.TIME_BOUND_SKIP == timing_guard.SKIPPED


def test_a_listed_skip_and_a_file_that_cannot_be_read(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = definition()
    data["skipped"] = [{"tests": ["tests/test_old.py::test_d"], "reason": "needs a device"}]
    (root / DEFINITION).write_text(json.dumps(data), encoding="utf-8")
    (root / "tests/test_old.py").write_text("def test_c(): ...\ndef test_d(): ...\n", encoding="utf-8")
    assert enter(root, case()) == 0
    assert held(root) == {OLD: Run(AT, "1.000", "4", "pass")}
    # its own skip alone is no result, and nothing is missing
    (root / "results.csv").unlink()
    capsys.readouterr()
    (root / "tests/test_old.py").write_text("def test_d(): ...\n", encoding="utf-8")
    assert enter(root, case("test_d", "<skipped/>")) == 0
    assert (held(root), capsys.readouterr().out) == ({}, "")
    (root / "tests/test_broken.py").write_text("def test_(:\n", encoding="utf-8")
    (root / "tests/test_old.py").write_text("def test_c(): ...\n", encoding="utf-8")
    assert enter(root, case()) == 0
    assert capsys.readouterr().out == f"{OLD}: no result, tests/test_broken.py is missing or skipped\n"
    assert held(root) == {}


def test_a_test_the_source_does_not_hold_counts_with_its_failure(root: Path) -> None:
    """A test another file registers: the reader of the source does not see it, the report does."""
    assert enter(root, case(), case("test_other", "<failure/>")) == 0
    assert held(root) == {OLD: Run(AT, "2.000", "4", "fail")}


def test_a_computed_title_is_filled_by_every_row_it_fits(root: Path) -> None:
    text = "test.describe('page', () => { test(`opens${lang}`, f); });\n"
    (root / "web/e2e/a.spec.ts").write_text(text, encoding="utf-8")
    passed: dict[str, object] = {"status": "expected", "results": [attempt("passed")]}
    never: dict[str, object] = {"status": "skipped", "results": []}
    assert enter(root, playwright(desktop=never), playwright(desktop=passed)) == 0
    assert held(root) == {PAGES: Run(AT, "1.500", "4", "pass")}


@pytest.mark.parametrize("start", ["2026-12-25T09:00:00Z", "yesterday"])
def test_a_real_run_fills_a_row_whose_start_no_run_is_newer_than(root: Path, start: str) -> None:
    held(root, dict.fromkeys([OLD, HUB], Run(start, "1.000", "4", "pass")))
    assert enter(root, case()) == 0
    # the other row does not become a fresh pass once its start has come
    assert held(root) == {OLD: Run(AT, "1.000", "4", "pass")}


@pytest.mark.parametrize(
    ("before", "inside", "result"),
    [("pass", "<failure/>", "fail"), ("pass", "", "pass"), ("", "<failure/>", "fail"), ("", "", "pass")],
)
@pytest.mark.parametrize("ahead", ["2026-12-24T12:00:01Z", "2026-12-24T12:05:00Z"])
def test_a_row_ahead_of_the_clock_gives_way_to_every_real_run(
    root: Path, *, ahead: str, before: str, inside: str, result: str
) -> None:
    held(root, {OLD: Run(ahead, "2.000", "4", before)})
    assert enter(root, case(inside=inside)) == 0
    assert held(root) == {OLD: Run(AT, "1.000", "4", result)}


def test_an_earlier_pass_never_replaces_a_failure_ahead_of_the_clock() -> None:
    failed, passed = Run("2026-12-24T12:03:00Z", "1.000", "4", "fail"), Run(AT, "1.000", "4", "pass")
    assert results.merged({"a": failed}, {"a": passed}, ["a"], NOW) == {"a": failed}
    later = passed._replace(last_run="2026-12-24T12:03:01Z")
    assert results.merged({"a": failed}, {"a": later}, ["a"], NOW) == {"a": later}


@pytest.mark.parametrize(("start", "code"), [("2026-12-24T12:05:00Z", 0), ("2026-12-24T12:05:01Z", 1)])
def test_a_run_of_the_future_is_refused(root: Path, capsys: pytest.CaptureFixture[str], start: str, code: int) -> None:
    assert enter(root, case(start=start)) == code
    assert ("in the future" in capsys.readouterr().err) == bool(code)
    assert (root / "results.csv").exists() == (not code)


def test_the_newer_run_wins_and_the_definition_names_the_rows() -> None:
    old, new = Run(AT, "1.000", "4", "fail"), Run(LATER, "2.000", "1", "pass")
    assert results.merged({"a": old}, {"a": new}, ["a"], NOW) == {"a": new}
    assert results.merged({"a": new}, {"a": old}, ["a"], NOW) == {"a": new}
    assert results.merged({"a": new, "gone": old}, {}, ["a", "b"], NOW) == {"a": new, "b": EMPTY}
    assert results.merged({"b": EMPTY}, {"b": old}, ["b"], NOW) == {"b": old}
    passed = old._replace(result="pass")
    assert results.merged({"a": old}, {"a": passed}, ["a"], NOW) == {"a": old}
    assert results.merged({"a": passed}, {"a": old}, ["a"], NOW) == {"a": old}


UNTIL = "2027-01-10T00:00:00Z"


SOON = "2026-12-27T00:00:00Z"
TASK = "01a2b852-4481-792b-b74a-ad21e12f5c24"


def option(root: Path, *options: str) -> int:
    return int(results.main(["--file", str(root / "results.csv"), *options], root, NOW))


def listed(root: Path, rows: dict[str, Any]) -> Path:
    """`results.csv` with these rows and the folder of its entries."""
    held(root, dict.fromkeys(sorted(RUNS), EMPTY) | rows)
    (root / "results").mkdir()
    return root / "results.csv"


def test_a_row_is_ignored_and_counts_again_through_the_script(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    failed = Run(AT, "1.000", "4", "fail")
    file = listed(root, {OLD: failed})
    assert option(root, "--ignore", OLD, SOON, TASK) == 0
    assert results.held(file)[OLD] == failed._replace(ignored_until=SOON)
    held_entries = results.entries.held(file)
    assert results.entries.repairs(results.entries.TESTS, held_entries) == {(OLD, SOON): TASK}
    assert option(root, "--unignore", OLD) == 0
    assert results.held(file)[OLD] == failed
    assert capsys.readouterr().out == f"{OLD}: ignored until {SOON}, repaired by {TASK}\n{OLD}: counts again\n"


@pytest.mark.parametrize(
    ("until", "code"),
    [
        ("2026-12-27T12:00:00Z", 0),  # exactly 3 days
        ("2026-12-27T12:00:01Z", 1),
        ("2027-01-23T12:00:00Z", 1),
        ("2026-12-24T12:00:00Z", 1),
        ("2026-12-24T12:00:01Z", 0),
        ("2026-12-26", 1),
        ("2026-12-26T00:00:00+00:00", 1),
        ("soon", 1),
    ],
)
def test_only_a_time_at_most_3_days_ahead_is_set(
    root: Path, capsys: pytest.CaptureFixture[str], until: str, code: int
) -> None:
    file = listed(root, {})
    assert option(root, "--ignore", OLD, until, TASK) == code
    assert results.held(file)[OLD] == EMPTY._replace(ignored_until="" if code else until)
    assert ("is not a time in the future, at most 3 days ahead" in capsys.readouterr().err) == bool(code)


@pytest.mark.parametrize("task", ["", "a session", TASK.upper(), TASK.replace("-7", "-4", 1), f"{TASK} "])
def test_no_time_is_set_without_the_task_that_repairs_the_row(
    root: Path, capsys: pytest.CaptureFixture[str], task: str
) -> None:
    file = listed(root, {})
    assert option(root, "--ignore", OLD, SOON, task) == 1
    assert "without the ID of the task that repairs it" in capsys.readouterr().err
    assert results.held(file)[OLD] == EMPTY
    assert results.entries.held(file) == {}


OVER = "506.2 ms: SELECT 1, 'pulls'"


@pytest.mark.parametrize(
    ("until", "why", "result", "message"),
    [
        ("2027-01-23T12:00:00Z", OVER, "fail", ""),  # exactly 30 days
        ("2027-01-23T12:00:01Z", OVER, "fail", "at most 30 days ahead"),
        (SOON, "500.001 ms: COMMIT", "fail", ""),
        (SOON, "500 ms: COMMIT", "fail", "within the default maximum of 500 ms"),
        (SOON, "106.2 ms: COMMIT", "fail", "within the default maximum of 500 ms"),
        (SOON, "506.2 ms: ", "fail", "or an overrun"),
        (SOON, "506.2 ms", "fail", "or an overrun"),
        (SOON, "506.2 ms: a\nb", "fail", "or an overrun"),
        (SOON, "too slow", "fail", "or an overrun"),
        (SOON, OVER, "pass", "its last run is not red"),
        (SOON, OVER, "", "its last run is not red"),
    ],
)
def test_an_overrun_of_a_red_run_is_ignored_for_30_days_without_a_task(
    root: Path, capsys: pytest.CaptureFixture[str], *, until: str, why: str, result: str, message: str
) -> None:
    run = Run(AT, "1.000", "4", result) if result else EMPTY
    file = listed(root, {OLD: run})
    assert option(root, "--ignore", OLD, until, why) == int(bool(message))
    assert message in capsys.readouterr().err
    assert results.held(file)[OLD] == run._replace(ignored_until="" if message else until)
    named = {} if message else {(OLD, until): why}
    assert results.entries.repairs(results.entries.TESTS, results.entries.held(file)) == named


def test_another_reason_for_the_same_time_is_written(root: Path) -> None:
    """Red on the old state: the script named the new reason and wrote nothing."""
    file = listed(root, {OLD: Run(AT, "1.000", "4", "fail")})
    for why in (TASK, TASK.replace("01a2", "01a3"), OVER, TASK):
        assert option(root, "--ignore", OLD, SOON, why) == 0
        assert results.held(file)[OLD].ignored_until == SOON
        assert results.entries.repairs(results.entries.TESTS, results.entries.held(file)) == {(OLD, SOON): why}
    before = results.entries.held(file)
    assert option(root, "--ignore", OLD, SOON, TASK) == 0
    assert results.entries.held(file) == before  # the same reason adds nothing


@pytest.mark.parametrize(("why", "until"), [(OVER, ""), (TASK, SOON)])
def test_a_new_failure_takes_the_time_of_an_overrun_back_and_no_other(root: Path, why: str, until: str) -> None:
    """The overrun was the reason of the run before; a functional failure would hide behind it."""
    file = listed(root, {OLD: Run(AT, "1.000", "4", "fail")})
    assert option(root, "--ignore", OLD, SOON, why) == 0
    definition = results.heavy_tests.load(root)
    results.enter(file, {OLD: Run(AT, "1.000", "4", "fail")}, definition, NOW)  # the same run
    assert results.held(file)[OLD].ignored_until == SOON
    results.enter(file, {OLD: Run(LATER, "1.000", "4", "fail")}, definition, NOW)
    assert results.held(file)[OLD] == Run(LATER, "1.000", "4", "fail", until)


def test_a_list_that_can_name_no_task_takes_no_time(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    held(root, dict.fromkeys(sorted(RUNS), EMPTY))
    assert option(root, "--ignore", OLD, SOON, TASK) == 1
    assert "has no folder of entries" in capsys.readouterr().err
    assert held(root) == {}


def test_an_option_that_makes_no_sense_is_refused(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    listed(root, {})
    assert option(root, "--ignore", "gone", SOON, TASK) == 1
    assert "no row gone" in capsys.readouterr().err
    for options in (
        ["--ignore", OLD],
        ["--ignore", OLD, SOON],
        ["--ignore", OLD, SOON, TASK, "x.xml", "--resolve"],
        ["--ignore", OLD, SOON, "--unignore", OLD],
        ["--resolve", "x"],
    ):
        with pytest.raises(SystemExit):
            option(root, *options)
    assert held(root) == {}


@pytest.mark.parametrize(("inside", "result", "until"), [("", "pass", ""), ("<failure/>", "fail", UNTIL)])
def test_a_pass_takes_the_time_back_and_a_failure_leaves_it(root: Path, inside: str, result: str, until: str) -> None:
    held(root, {OLD: Run("0", "0", ignored_until=UNTIL), HUB: Run(LATER, "1.000", "4", "pass", UNTIL)})
    assert enter(root, case(inside=inside)) == 0
    other = Run(LATER, "1.000", "4", "pass", UNTIL)
    assert held(root) == {OLD: Run(AT, "1.000", "4", result, until), HUB: other}


def test_an_older_run_that_is_not_entered_leaves_the_time(root: Path) -> None:
    newer = Run(LATER, "1.000", "4", "fail", UNTIL)
    held(root, {OLD: newer})
    assert enter(root, case()) == 0
    assert held(root) == {OLD: newer}


def test_a_row_without_the_last_column_is_not_ignored(root: Path) -> None:
    row = f"{OLD},{AT},1.000,4,pass\n"
    for head in (results.HEADER, results.HEADER[:-1]):
        assert results.table(f"{','.join(head)}\n{row}") == {OLD: Run(AT, "1.000", "4", "pass")}


def test_a_file_from_before_the_last_column_keeps_every_other_line(root: Path) -> None:
    file = root / "results.csv"
    text = results.text_of(dict.fromkeys(RUNS, Run(AT, "1.000", "4", "fail")), every=False)
    file.write_text(text, encoding="utf-8")
    assert text.startswith("test,last_run,duration_seconds,cpu_cores,result\n")
    results.ignore(file, OLD, UNTIL, NOW)
    row = f"\n{OLD},{AT},1.000,4,fail"
    assert file.read_text(encoding="utf-8") == text.replace(row, f"{row},{UNTIL}")
    assert held(root)[OLD].ignored_until == UNTIL
    assert option(root, "--unignore", OLD) == 0
    assert file.read_text(encoding="utf-8") == text
    results.ignore(file, OLD, UNTIL, NOW)
    later = case(start=LATER)
    assert enter(root, later) == 0  # a pass takes the time and with it the column back
    lines = zip(text.splitlines(), file.read_text(encoding="utf-8").splitlines(), strict=True)
    assert [after for before, after in lines if before != after] == [f"{OLD},{LATER},1.000,4,pass"]
    assert option(root, "--column") == 0
    whole = file.read_text(encoding="utf-8")
    assert whole == results.text_of(results.table(whole))
    assert whole.startswith(",".join(results.HEADER) + "\n")


def test_the_script_resolves_the_conflicts_of_a_change_from_before_the_last_column(root: Path) -> None:
    """A pull request whose rows have the old form, against a base that gave every row the last column."""
    old, new = Run(AT, "1.000", "4", "pass"), Run(LATER, "2.000", "4", "pass")
    base = dict.fromkeys(sorted(RUNS), old) | {HUB: old._replace(ignored_until=UNTIL), UNITS: new}
    ancestor = dict.fromkeys(sorted(RUNS), old)
    mine = ancestor | {OLD: new, HUB: new, UNITS: old._replace(result="fail"), PAGES: new._replace(result="fail")}
    for name, rows in {"ours": mine, "ancestor": ancestor, "base": base}.items():
        text = results.text_of(rows)
        if name != "base":
            text = "\n".join(line.removesuffix(",").removesuffix(",ignored_until") for line in text.split("\n"))
        (root / name).write_text(text, encoding="utf-8")
    for style in ([], ["--diff3"]):
        command = ["git", "merge-file", "-p", *style, "ours", "ancestor", "base"]
        done = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)
        assert done.returncode > 0, done.stderr
        (root / "results.csv").write_text(done.stdout, encoding="utf-8")
        assert option(root, "--resolve") == 0
        found = held(root)
        assert found == ancestor | {OLD: new, HUB: new, UNITS: new, PAGES: new._replace(result="fail")}


@pytest.mark.parametrize(
    ("mine", "old", "base", "until"),
    [
        ("", "", UNTIL, UNTIL),  # the base ignored the row
        (UNTIL, "", "", UNTIL),  # the change did
        ("", UNTIL, UNTIL, ""),  # the change took it back
        (UNTIL, UNTIL, "", ""),
        ("2027-01-05T00:00:00Z", "", UNTIL, UNTIL),  # both did
    ],
)
def test_a_merge_of_one_run_keeps_the_side_that_changed_the_time(
    root: Path, mine: str, old: str, base: str, until: str
) -> None:
    run = Run(AT, "1.000", "4", "fail")
    texts = [results.text_of({OLD: run._replace(ignored_until=value)}).splitlines(True) for value in (mine, old, base)]
    conflict = ["<<<<<<< pull request\n", texts[0][1], "||||||| common ancestor\n", texts[1][1], "=======\n"]
    text = "".join([texts[0][0], *conflict, texts[2][1], ">>>>>>> base\n"])
    (root / "results.csv").write_text(text, encoding="utf-8")
    assert option(root, "--resolve") == 0
    assert held(root) == {OLD: run._replace(ignored_until=until)}
    (root / "results.csv").write_text(text.replace(">>>>>>> base\n", ""), encoding="utf-8")
    assert option(root, "--resolve") == 1


def test_a_report_of_every_kind_is_entered(root: Path) -> None:
    never: dict[str, object] = {"status": "skipped", "results": []}
    passed: dict[str, object] = {"status": "expected", "results": [attempt("passed")]}
    given = {
        UNITS: [vitest(root, ("passed", 2), ("passed", 2))],
        OLD: [case()],
        HUB: [case(file="hub.test_a")],
        # with its list, which names the projects: the cases of the test
        PAGES: [playwright(desktop=never), playwright(desktop=passed)],
        BUILD: [json.dumps({"jobs": [job(name, "success") for name in CALLED]})],
    }
    for name, texts in given.items():
        (root / "results.csv").unlink(missing_ok=True)
        assert enter(root, *texts) == 0, name
        names = {BUILD, "web coverage", "web static"} if name == BUILD else {name}
        assert {found: run.result for found, run in held(root).items()} == dict.fromkeys(names, "pass")
    # a test no heavy suite runs, and a light one, are no part of a run
    (root / "results.csv").unlink()
    outside = [playwright("e2e/platform", desktop=run) for run in (never, passed)]
    (root / "tests/test_light.py").write_text("def test_c(): ...\n", encoding="utf-8")
    assert enter(root, *outside, case(file="tests.test_light")) == 0
    assert held(root) == {}


def test_a_refused_report_ends_the_call_or_is_left_out(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, good, bad = root / "results.csv", root / "good.xml", root / "bad.xml"
    good.write_text(case(), encoding="utf-8")
    bad.write_text("nothing", encoding="utf-8")
    options = ["--cores", "4", "--file", str(table), str(bad), str(good)]
    assert results.main(options, root, NOW) == 1
    assert "bad.xml: no report or list" in capsys.readouterr().err
    assert not table.exists()
    assert results.main(["--leave-out", *options], root, NOW) == 0
    assert capsys.readouterr().out.startswith(f"left out {bad}: no report or list")
    assert held(root) == {OLD: Run(AT, "1.000", "4", "pass")}


def test_with_leave_out_a_report_of_the_future_and_a_missing_list_hold_back_no_other(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = {
        "future.xml": case().replace("2026-12-24", "2026-12-25"),
        "cases.xml": case("test_c[1]", file="hub.test_a"),
        "good.xml": case(),
    }
    for name, text in texts.items():
        (root / name).write_text(text, encoding="utf-8")
    options = ["--cores", "4", "--file", str(root / "results.csv"), *(str(root / name) for name in texts)]
    assert results.main(options, root, NOW) == 1
    capsys.readouterr()
    assert results.main(["--leave-out", *options], root, NOW) == 0
    out = capsys.readouterr().out
    assert "future.xml: tests/test_old.py::test_c: ran at 2026-12-25T09:00:00Z, in the future" in out
    assert "left out tests/platform/hub/test_a.py::test_c: has cases, so the report needs the list" in out
    assert held(root) == {OLD: Run(AT, "1.000", "4", "pass")}


def test_two_calls_at_the_same_time_keep_both_rows(root: Path) -> None:
    """The second call waits from its reading on until the first one wrote."""
    file = root / "results.csv"
    loaded = results.heavy_tests.load(root)
    run = Run(AT, "1.000", "4", "pass")
    results.enter(file, {}, loaded, NOW)
    second = threading.Thread(target=results.enter, args=(file, {HUB: run}, loaded, NOW))
    directory = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        second.start()
        second.join(0.2)
        assert second.is_alive()
        rows = results.merged(results.held(file), {OLD: run}, [run.name for run in loaded.runs], NOW)
        file.write_text(results.text_of(rows), encoding="utf-8")
    finally:
        os.close(directory)
    second.join(10)
    assert held(root) == {HUB: run, OLD: run}


def test_a_file_of_which_a_run_has_a_part_holds_that_run_back_while_it_cannot_be_read(root: Path) -> None:
    data = definition()
    data["runs"].append({"name": "part", "kind": "legacy", "paths": ["tests/test_old.py::test_part"]})
    (root / DEFINITION).write_text(json.dumps(data), encoding="utf-8")
    (root / "tests/test_old.py").write_text("def test_(:\n", encoding="utf-8")
    loaded = results.heavy_tests.load(root)
    run = Run(AT, "1.000", "4", "pass")
    inventory = results.heavy_tests.tests_of(root, loaded)
    found, held_back = results.runs_of({"tests/test_old.py::test_part": run}, loaded, inventory)
    assert (found, held_back) == ({}, {"part": "tests/test_old.py"})


def test_a_call_without_a_report_writes_one_row_per_run(root: Path) -> None:
    held(root, {OLD: OLDER, "gone": OLDER})
    assert enter(root) == 0
    assert held(root) == {OLD: OLDER}
    text = (root / "results.csv").read_text(encoding="utf-8")
    assert text.startswith(f"test,last_run,duration_seconds,cpu_cores,result,ignored_until\n{HUB},0,0,,,\n")
    assert enter(root) == 0
    assert (root / "results.csv").read_text(encoding="utf-8") == text


def test_a_test_with_cases_needs_its_list(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert enter(root, case("test_c[1]")) == 1
    assert "has cases" in capsys.readouterr().err
    assert not (root / "results.csv").exists()
