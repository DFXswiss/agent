"""`scripts/last_test_results.py`: the reports of pytest, Vitest, Playwright and Go become one row per test function,
the newest run wins, and a test without a verdict or without all of its cases has none."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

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
NEVER = results.NEVER
AT = "2026-12-24T09:00:00Z"
LATER = "2026-12-24T10:00:00Z"
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
COMMIT = "a" * 40

PYTEST = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" timestamp="2026-12-24T10:00:00.5+01:00">
<testcase classname="hub.test_a.TestB" name="test_c[x.y::z[0]]" time="0.1234"/>
<testcase classname="tests.test_old" name="test_fails" time="2"><failure message="no"/></testcase>
<testcase classname="hub.test_a" name="test_skips" time="0"><skipped message="no"/></testcase>
<testcase classname="hub.test_a" name="test_torn" time="1"><failure message="no"/></testcase>
<testcase classname="hub.test_a" name="test_torn" time="0"><skipped message="no"/></testcase>
<testcase classname="hub.test_a" name="test_late" time="1"/>
<testcase classname="hub.test_a" name="test_late" time="3"><error message="teardown"/></testcase>
</testsuite></testsuites>
"""
VITEST_ROW = "web/tests/core/a.test.ts > group > same"
PAGE_ROW = "web/e2e/a.spec.ts > page > opens"
GO = "github.com/example/launcher"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name in ("tests/platform/hub/test_a.py", "tests/test_old.py", "web/tests/core/a.test.ts"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    for name in ("heavy-suites.json", "light-consistency.json"):
        shutil.copy(ROOT / "tests" / "platform" / name, tmp_path / "tests" / "platform" / name)
    (tmp_path / "launcher").mkdir()
    (tmp_path / "launcher" / "go.mod").write_text(f"module {GO}\n\ngo 1.27\n", encoding="utf-8")
    return tmp_path


def events(*rows: dict[str, object]) -> str:
    return "".join(json.dumps({"Action": "output", "Package": f"{GO}/internal/a", **row}) + "\n" for row in rows)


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
        ("tests/platform/hub/test_a.py::test_torn", ""): Run(AT, "1.000", "4", "fail"),
        ("tests/platform/hub/test_a.py::test_late", ""): Run(AT, "3.000", "4", "fail"),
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
    held = results.text_of({"tests/test_old.py::test_c": Run(AT, "1.000", "4", "pass")})
    table.write_text(held, encoding="utf-8")
    report.write_text(texts.get(text, text), encoding="utf-8")
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 1
    assert "names no test" in capsys.readouterr().err
    assert table.read_text(encoding="utf-8") == held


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


@pytest.mark.parametrize(
    ("rows", "name"),
    [
        ([{"Action": "start"}, {"Action": "fail", "Elapsed": 0}], "launcher/internal/a"),
        ([{"Action": "fail", "Elapsed": 0}], "launcher/internal/a"),
        ([{"Action": "start"}], "launcher/internal/a"),
        ([{"Action": "run", "Test": "TestA", "Time": AT}], "launcher/internal/a::TestA"),
    ],
    ids=["not built", "failed without a start", "package cut off", "test cut off"],
)
def test_a_go_run_that_broke_off_is_refused(root: Path, rows: list[dict[str, object]], name: str) -> None:
    with pytest.raises(results.ReportError, match=f"^{name}: did not run to its end"):
        results.read(events(*rows), "1", root)


@pytest.mark.parametrize("result", ["pass", "fail"])
def test_a_go_run_that_reached_its_end_is_accepted(root: Path, result: str) -> None:
    """A panic ends as `fail` as well: the test that panicked has failed, the ones after it are not in the report."""
    report = events(
        {"Action": "start"},
        {"Action": "run", "Test": "TestA", "Time": AT},
        {"Action": result, "Test": "TestA", "Elapsed": 1},
        {"Action": result, "Elapsed": 1},
    )
    assert results.read(report, "1", root) == {("launcher/internal/a::TestA", ""): Run(AT, "1.000", "1", result)}


def test_a_go_package_without_tests_and_a_list_are_accepted(root: Path) -> None:
    assert results.read(events({"Action": "start"}, {"Action": "skip", "Elapsed": 0}), "1", root) == {}
    listed = events({"Action": "start"}, {"Output": "TestA\n"}, {"Action": "pass", "Elapsed": 0})
    assert results.read(listed, "", root) == {("launcher/internal/a::TestA", ""): NEVER}


def test_go_test_functions_hold_their_subtests(root: Path) -> None:
    report = events(
        {"Action": "start"},
        {"Output": "TestListed\n"},
        {"Output": "ok  \tpackage\n"},
        {"Action": "run", "Test": "TestA", "Time": AT},
        {"Action": "run", "Test": "TestA/case", "Time": "2026-12-24T09:00:01.9Z"},
        {"Test": "TestA", "Output": "text\n"},
        {"Action": "fail", "Test": "TestA/case", "Elapsed": 0.25},
        {"Action": "fail", "Test": "TestA", "Elapsed": 1},
        {"Action": "run", "Test": "TestB", "Time": AT},
        {"Action": "skip", "Test": "TestB", "Elapsed": 0},
        {"Action": "fail", "Elapsed": 2},
    )
    assert results.read(report, "2", root) == {
        ("launcher/internal/a::TestListed", ""): NEVER,
        ("launcher/internal/a::TestA", ""): Run(AT, "1.000", "2", "fail"),
        ("launcher/internal/a::TestB", ""): Run(AT, "0.000", "2", ""),
    }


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
    "test / pytest",
    "platform-runner / combine",
    "platform-web / web",
    "platform-web / vitest",
    "platform-web / e2e static",
    "platform-web-e2e / e2e merge",
)
"""Every job of the definition, as a run of `heavy-results.yml` names it."""


@pytest.mark.parametrize("head", ['{"jobs": ', '{\n  "total_count": 9,\n  "jobs": '])
def test_the_jobs_the_definition_names_have_a_row(head: str) -> None:
    jobs = [
        job("platform-web / web", "success"),
        job("platform-web / e2e static", None, None),
        job("another job", "failure"),
        job("platform-runner / combine", "failure"),
        job("platform-runner / guest-linux / guest-linux", "success"),
        job("test / pytest", "success"),
        job("test / pytest", "timed_out"),
        job("platform-web / vitest", "cancelled"),
        job("platform-web-e2e / e2e merge", "skipped", "2026-12-24T08:59:59Z"),
    ]
    report = results.read(head + json.dumps(jobs) + "}", "4")
    assert report == {
        ("job::platform-web/web", ""): Run(AT, "7.000", "4", "pass"),
        ("job::platform-web/e2e static", ""): Run(AT, "0.000", "4", ""),
        ("job::platform-runner/combine", ""): Run(AT, "7.000", "4", "fail"),
        ("job::test/pytest", ""): Run(AT, "7.000", "4", "pass"),
        ("job::test/pytest", "#2"): Run(AT, "7.000", "4", "fail"),
        ("job::platform-web/vitest", ""): Run(AT, "7.000", "4", ""),
        ("job::platform-web-e2e/e2e merge", ""): Run(AT, "0.000", "4", ""),
    }
    rows = results.claimed(results.rows_of([report]), results.ROOT, NOW)
    assert rows["job::test/pytest"] == Run(AT, "14.000", "4", "fail")


def test_a_run_without_a_job_of_the_definition_is_refused() -> None:
    with pytest.raises(results.ReportError, match="no job of the heavy suites"):
        results.read(json.dumps({"jobs": [job("another job", "success")]}), "4")


EVIL = "evil/agent/actions/runs/7"
EVIL_RUN, EVIL_PAGE = f"https://api.github.com/repos/{EVIL}", f"https://github.com/{EVIL}/job/70"


def test_the_jobs_of_another_repository_count_only_when_it_is_named() -> None:
    text = json.dumps({"jobs": [job(name, "success", run_url=EVIL_RUN, html_url=EVIL_PAGE) for name in CALLED]})
    assert len(results.read(text, "4", repository="evil/agent")) == 6
    with pytest.raises(results.ReportError, match="is not one of DFXswiss/agent/actions/runs/7"):
        results.read(text, "4")


@pytest.mark.parametrize(
    ("total", "names", "every", "first", "message"),
    [
        (45, CALLED[:1], {}, {}, "1 of the 45 jobs of the run"),
        (45, CALLED, {}, {}, "6 of the 45 jobs of the run"),
        (None, CALLED[:-1], {}, {}, "job::platform-web-e2e/e2e merge is not among the jobs of the run"),
        (6, CALLED, {"head_branch": "feature"}, {}, "one of the branch feature, not of develop"),
        (6, CALLED, {"head_sha": "b" * 40}, {}, f"one of the commit {'b' * 40}, not of {COMMIT}"),
        (6, CALLED, {}, {"head_sha": "b" * 40}, "do not name one head_sha"),
        (6, CALLED, {}, {"run_id": 8}, "do not name one run_id"),
        (6, CALLED, {"head_sha": None}, {}, "do not name one head_sha"),
        (6, CALLED, {}, {"run_attempt": None}, "a job does not name its run_attempt"),
        (6, CALLED, {"workflow_name": "mine"}, {}, "one of the workflow mine, not of heavy-results"),
        # a run of one suite, for example of a pull request from the branch develop of a fork
        (3, ("web", "vitest", "e2e static"), {"workflow_name": "platform-web"}, {}, "one of the workflow platform-web"),
        (6, CALLED, {"run_url": EVIL_RUN, "html_url": EVIL_PAGE}, {}, "is not one of DFXswiss/agent/actions/runs/7"),
        (6, CALLED, {}, {"run_url": EVIL_RUN}, "test / pytest: its run_url or html_url is not one of"),
        (6, CALLED, {}, {"html_url": EVIL_PAGE}, "test / pytest: its run_url or html_url is not one of"),
        (6, CALLED, {}, {"run_url": None}, "test / pytest: its run_url or html_url is not one of"),
        (6, CALLED, {}, {"html_url": None}, "test / pytest: its run_url or html_url is not one of"),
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
def test_a_job_without_an_end_leaves_no_older_pass(root: Path, times: dict[str, object]) -> None:
    row, table, report = "job::test/pytest", root / "results.csv", root / "jobs.json"
    table.write_text(results.text_of({row: Run("2026-12-24T08:00:00Z", "2.000", "4", "pass")}), encoding="utf-8")
    jobs = [job("test / pytest", None, **times), *(job(name, "success") for name in CALLED[1:])]
    report.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 0
    assert results.table(table.read_text(encoding="utf-8"))[row] == Run(AT, "0.000", "4", "")


def test_a_job_without_any_time_is_refused() -> None:
    jobs = [job("test / pytest", None, started_at=None), *(job(name, "success") for name in CALLED[1:])]
    with pytest.raises(results.ReportError, match="pytest: names no time"):
        results.read(json.dumps({"jobs": jobs}), "4")


def test_of_several_attempts_of_a_job_the_last_one_counts() -> None:
    again = [job("test / pytest", "failure"), *(job(name, "success", run_attempt=2) for name in CALLED)]
    for jobs in (again, again[::-1]):
        report = results.read(json.dumps({"total_count": 7, "jobs": jobs}), "4")
        assert report["job::test/pytest", ""].result == "pass"
        assert len(report) == 6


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
        (events({"Action": "start"}, {"Action": "run", "Test": "TestA", "Time": AT})[:-9], "cut off"),
        (events({"Action": "pass", "Test": "TestA", "Elapsed": 1}), "cut off or not a whole report"),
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
        results.table("test,result\n")


def test_a_file_with_a_line_out_of_its_form_stays_as_it_is(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, listed = root / "results.csv", root / "list.txt"
    listed.write_text("hub/test_a.py::test_c\n", encoding="utf-8")
    text = results.text_of({"tests/test_old.py::test_c": NEVER})
    for line, why in (("\n", "a blank line"), ("a,b\n", "2 columns instead of 5")):
        table.write_text(text + line, encoding="utf-8")
        assert results.main(["--file", str(table), str(listed)], root) == 1
        assert capsys.readouterr().err == f"{table}: line 3: {why}\n"
        assert table.read_text(encoding="utf-8") == text + line


@pytest.mark.parametrize(
    ("first", "second", "result"),
    [("pass", "pass", "pass"), ("pass", "fail", "fail"), ("", "pass", ""), ("", "fail", "fail"), ("", "", "")],
)
def test_a_row_folds_its_cases(first: str, second: str, result: str) -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(AT, "1.250", "1", first), ("t", "[2]"): Run(AT, "0.500", "1", second)}
    assert results.rows_of([report, listed]) == {"t": Run(AT, "1.750", "1", result)}


def test_the_repeat_of_a_case_replaces_that_case_unless_it_failed() -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(AT, "1.000", "1", "pass"), ("t", "[2]"): Run(AT, "9.000", "1", "fail")}
    repeat = {("t", "[2]"): Run(LATER, "2.000", "4", "pass")}
    assert results.rows_of([listed, repeat, report]) == {"t": Run(LATER, "3.000", "4", "fail")}
    report["t", "[2]"] = Run(AT, "9.000", "1", "")
    assert results.rows_of([listed, repeat, report]) == {"t": Run(LATER, "3.000", "4", "pass")}
    assert results.rows_of([listed, repeat]) == {"t": Run(LATER, "2.000", "4", "")}
    with pytest.raises(results.ReportError, match="t: has cases"):
        results.rows_of([repeat])


@pytest.mark.parametrize("passed_at", ["2026-12-24T08:00:00Z", AT, LATER])
@pytest.mark.parametrize("order", [1, -1])
def test_a_failure_in_one_report_of_a_call_is_never_replaced(root: Path, passed_at: str, order: int) -> None:
    row, table = "tests/test_old.py::test_c", root / "results.csv"
    last = max(AT, passed_at)
    table.write_text(results.text_of({row: Run(last, "2.000", "4", "pass")}), encoding="utf-8")
    reports = []
    for name, start, inside in (("failed.xml", AT, "<failure/>"), ("passed.xml", passed_at, "")):
        case = f'<testcase classname="tests.test_old" name="test_c" time="1">{inside}</testcase>'
        (root / name).write_text(f'<testsuite timestamp="{start}">{case}</testsuite>', encoding="utf-8")
        reports.append(str(root / name))
    assert results.main(["--cores", "4", "--file", str(table), *reports[::order]], root, NOW) == 0
    assert results.table(table.read_text(encoding="utf-8")) == {row: Run(last, "1.000", "4", "fail")}


@pytest.mark.parametrize("cut", ["report.xml", "results.csv"])
def test_a_file_cut_inside_of_a_character_is_refused(root: Path, capsys: pytest.CaptureFixture[str], cut: str) -> None:
    table, report = root / "results.csv", root / "report.xml"
    case = '<testcase classname="tests.test_old" name="test_c" time="1"/>'
    report.write_text(f'<testsuite timestamp="{AT}">{case}</testsuite>', encoding="utf-8")
    table.write_text(results.text_of({"tests/test_old.py::test_c": NEVER}), encoding="utf-8")
    (root / cut).write_bytes((root / cut).read_bytes() + "\u00fc".encode()[:1])
    held = table.read_bytes()
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 1
    assert capsys.readouterr().err.startswith(f"{root / cut}: 'utf-8' codec can't decode")
    assert table.read_bytes() == held


DEFINITION = "tests/platform/heavy-suites.json"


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
    held = results.text_of({"tests/test_old.py::test_c": NEVER})
    table.write_text(held, encoding="utf-8")
    case = '<testcase classname="tests.test_old" name="test_c" time="1"/>'
    report.write_text(f'<testsuite timestamp="{AT}">{case}</testsuite>', encoding="utf-8")
    if content == b"names":
        data = json.loads((root / DEFINITION).read_text(encoding="utf-8"))
        data["suites"][0]["name"] = ["a list"]
        content = json.dumps(data).encode()
    if content is None:
        (root / broken).unlink()
    else:
        (root / broken).write_bytes(content)
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 1
    assert message in capsys.readouterr().err
    assert table.read_text(encoding="utf-8") == held


@pytest.mark.parametrize(("first", "result"), [("<failure/>", "fail"), ("", "")])
def test_a_run_that_lacks_a_listed_case_leaves_no_older_pass(root: Path, first: str, result: str) -> None:
    row = "tests/test_old.py::test_c"
    table, listed, report = root / "results.csv", root / "list.txt", root / "report.xml"
    table.write_text(results.text_of({row: Run("2026-12-24T08:00:00Z", "2.000", "4", "pass")}), encoding="utf-8")
    listed.write_text("tests/test_old.py::test_c[1]\ntests/test_old.py::test_c[2]\n", encoding="utf-8")
    case = f'<testcase classname="tests.test_old" name="test_c[1]" time="1">{first}</testcase>'
    report.write_text(f'<testsuite timestamp="{AT}">{case}</testsuite>', encoding="utf-8")
    assert results.main(["--cores", "4", "--file", str(table), str(listed), str(report)], root, NOW) == 0
    assert results.table(table.read_text(encoding="utf-8")) == {row: Run(AT, "1.000", "4", result)}


@pytest.mark.parametrize("start", ["2026-12-25T09:00:00Z", "yesterday"])
def test_a_real_run_fills_a_row_whose_start_no_run_is_newer_than(root: Path, start: str) -> None:
    row, other = "tests/test_old.py::test_c", "tests/test_old.py::test_d"
    held = dict.fromkeys([row, other], Run(start, "1.000", "4", "pass"))
    table, report = root / "results.csv", root / "report.xml"
    table.write_text(results.text_of(held), encoding="utf-8")
    case = '<testcase classname="tests.test_old" name="test_c" time="1"/>'
    report.write_text(f'<testsuite timestamp="{AT}">{case}</testsuite>', encoding="utf-8")
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 0
    # the other row does not become a fresh pass once its start has come
    filled = {row: Run(AT, "1.000", "4", "pass"), other: NEVER}
    assert results.table(table.read_text(encoding="utf-8")) == filled


@pytest.mark.parametrize(
    ("held", "inside", "result"),
    [("pass", "<failure/>", "fail"), ("pass", "", "pass"), ("", "<failure/>", "fail"), ("", "", "pass")],
)
@pytest.mark.parametrize("ahead", ["2026-12-24T12:00:01Z", "2026-12-24T12:05:00Z"])
def test_a_row_ahead_of_the_clock_gives_way_to_every_real_run(
    root: Path, *, ahead: str, held: str, inside: str, result: str
) -> None:
    row, table, report = "tests/test_old.py::test_c", root / "results.csv", root / "report.xml"
    table.write_text(results.text_of({row: Run(ahead, "2.000", "4", held)}), encoding="utf-8")
    case = f'<testcase classname="tests.test_old" name="test_c" time="1">{inside}</testcase>'
    report.write_text(f'<testsuite timestamp="{AT}">{case}</testsuite>', encoding="utf-8")
    assert results.main(["--cores", "4", "--file", str(table), str(report)], root, NOW) == 0
    assert results.table(table.read_text(encoding="utf-8")) == {row: Run(AT, "1.000", "4", result)}


def test_an_earlier_pass_never_replaces_a_failure_ahead_of_the_clock() -> None:
    failed, passed = Run("2026-12-24T12:03:00Z", "1.000", "4", "fail"), Run(AT, "1.000", "4", "pass")
    assert results.merged({"a": failed}, [{"a": passed}], now=NOW) == {"a": failed}
    later = passed._replace(last_run="2026-12-24T12:03:01Z")
    assert results.merged({"a": failed}, [{"a": later}], now=NOW) == {"a": later}


@pytest.mark.parametrize(("start", "code"), [("2026-12-24T12:05:00Z", 0), ("2026-12-24T12:05:01Z", 1)])
def test_a_run_of_the_future_is_refused(root: Path, capsys: pytest.CaptureFixture[str], start: str, code: int) -> None:
    table, report, given = root / "results.csv", root / "report.xml", root / "given.csv"
    case = '<testcase classname="tests.test_old" name="test_c" time="1"/>'
    report.write_text(f'<testsuite timestamp="{start}">{case}</testsuite>', encoding="utf-8")
    given.write_text(results.text_of({"tests/test_old.py::test_c": Run(start, "1", "4", "pass")}), encoding="utf-8")
    for source in (report, given):
        assert results.main(["--cores", "4", "--file", str(table), str(source)], root, NOW) == code
        assert ("in the future" in capsys.readouterr().err) == bool(code)
        assert table.exists() == (not code)


def test_the_newer_run_wins_and_a_list_changes_no_result() -> None:
    old, new = Run(AT, "1.000", "4", "fail"), Run(LATER, "2.000", "1", "")
    assert results.merged({"a": old}, [{"a": new}]) == {"a": new}
    assert results.merged({"a": new}, [{"a": old}]) == {"a": new}
    assert results.merged({"a": new}, [{"a": NEVER, "b": NEVER}]) == {"a": new, "b": NEVER}
    assert results.merged({"b": NEVER}, [{"b": old}]) == {"b": old}
    passed = old._replace(result="pass")
    assert results.merged({"a": old}, [{"a": passed}]) == {"a": old}
    assert results.merged({"a": passed}, [{"a": old}]) == {"a": old}


def test_a_test_no_suite_claims_is_refused(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, given = root / "results.csv", root / "given.csv"
    given.write_text(results.text_of({"elsewhere/test_a.py::test_b": NEVER}), encoding="utf-8")
    assert results.main(["--file", str(table), str(given)], root) == 1
    assert "elsewhere/test_a.py::test_b: neither light nor in a heavy suite" in capsys.readouterr().err
    assert not table.exists()
    data = json.loads((root / results.heavy_tests.DEFINITION).read_text(encoding="utf-8"))
    data["outside"].append({"rows": ["elsewhere/"], "reason": "the definition of this root places it"})
    (root / results.heavy_tests.DEFINITION).write_text(json.dumps(data), encoding="utf-8")
    assert results.main(["--file", str(table), str(given)], root) == 0


def test_a_report_of_every_kind_is_entered(root: Path) -> None:
    """The definition places the rows of every report `read` knows, whatever suite they come from."""
    never: dict[str, object] = {"status": "skipped", "results": []}
    passed: dict[str, object] = {"status": "expected", "results": [attempt("passed")]}
    started: dict[str, object] = {"Action": "run", "Test": "TestA", "Time": AT}
    legacy, platform = (
        f'<testsuite timestamp="{AT}"><testcase classname="{file}" name="test_c" time="1"/></testsuite>'
        for file in ("tests.test_old", "hub.test_a")
    )
    given = {
        VITEST_ROW: [vitest(root, ("passed", 2))],
        "launcher/internal/a::TestA": [events(started, {"Action": "pass", "Test": "TestA", "Elapsed": 1})],
        "tests/test_old.py::test_c": [legacy],
        "tests/platform/hub/test_a.py::test_c": [platform],
        "job::test/pytest": [json.dumps({"jobs": [job(name, "success") for name in CALLED]})],
    }
    for top in results.PLAYWRIGHT_ROOTS:
        # with its list, which names the projects: the cases of the test
        given[f"{top}/a.spec.ts > page > opens"] = [playwright(top, desktop=run) for run in (never, passed)]
    for number, (row, texts) in enumerate(given.items()):
        table = root / f"{number}.csv"
        reports = [root / f"{number}-{place}" for place in range(len(texts))]
        for report, text in zip(reports, texts, strict=True):
            report.write_text(text, encoding="utf-8")
        assert results.main(["--cores", "4", "--file", str(table), *map(str, reports)], root) == 0, row
        written = results.table(table.read_text(encoding="utf-8"))
        rows = [f"job::{name.replace(' / ', '/')}" for name in CALLED] if row.startswith("job::") else [row]
        assert {name: run.result for name, run in written.items()} == dict.fromkeys(rows, "pass")


def test_prune_drops_what_nothing_names() -> None:
    held = dict.fromkeys(["gone", "kept"], NEVER)
    assert results.merged(held, [{"kept": NEVER}]) == held
    assert results.merged(held, [{"kept": NEVER}], prune=True) == {"kept": NEVER}


def test_main_writes_sorted_rows_and_reads_them_again(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, report = root / "results.csv", root / "report.json"
    vitest_names, listed = root / "vitest.json", root / "list.txt"
    report.write_text(vitest(root, ("passed", 2), ("failed", 3)), encoding="utf-8")
    vitest_names.write_text(vitest_list(root), encoding="utf-8")
    listed.write_text("hub/test_a.py::test_c[a]\nhub/test_a.py::test_c[b]\n", encoding="utf-8")
    text = (
        "test,last_run,duration_seconds,cpu_cores,result\n"
        "tests/platform/hub/test_a.py::test_c,,,,\n"
        f"{VITEST_ROW},{AT},0.005,1,fail\n"
    )
    parametrized = root / "pytest.xml"
    parametrized.write_text(PYTEST, encoding="utf-8")
    assert results.main(["--cores", "1", "--file", str(table), str(parametrized)], root) == 1
    assert "has cases" in capsys.readouterr().err
    assert not table.exists()
    assert results.main(["--cores", "1", "--file", str(table), str(report), str(vitest_names), str(listed)], root) == 0
    assert table.read_text(encoding="utf-8") == text
    assert results.main(["--file", str(table), str(table)], root) == 0
    assert table.read_text(encoding="utf-8") == text
    assert results.main(["--prune", "--file", str(table), str(listed)], root) == 0
    assert table.read_text(encoding="utf-8").count("\n") == 2
    report.write_text("nothing", encoding="utf-8")
    assert results.main(["--file", str(table), str(report)], root) == 1
    assert "report.json: no report or list" in capsys.readouterr().err


def test_the_committed_file_is_what_the_script_writes() -> None:
    text = results.RESULTS.read_text(encoding="utf-8")
    assert results.text_of(results.table(text)) == text
