"""`scripts/last_test_results.py`: the reports of pytest, Vitest, Playwright and Go become one row per test function,
the newest run wins, and a test without a verdict or without all of its cases has none."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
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


def vitest(root: Path, *tests: tuple[str, float | None], status: str = "failed") -> str:
    entries = [
        {"ancestorTitles": ["", "group"], "title": "same", "status": state, "duration": duration}
        for state, duration in tests
    ]
    file = str(root / "web/tests/core/a.test.ts")
    results_of_file = {"name": file, "startTime": 1798102800700.5, "status": status, "assertionResults": entries}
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
    assert results.rows_of([listed, desktop]) == {PAGE_ROW: NEVER}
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


@pytest.mark.parametrize(
    ("first", "second", "result"),
    [("pass", "pass", "pass"), ("pass", "fail", "fail"), ("", "pass", "pass"), ("", "fail", "fail"), ("", "", "")],
)
def test_a_row_folds_its_cases(first: str, second: str, result: str) -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(AT, "1.250", "1", first), ("t", "[2]"): Run(AT, "0.500", "1", second)}
    assert results.rows_of([report, listed]) == {"t": Run(AT, "1.750", "1", result)}


def test_the_repeat_of_a_case_replaces_that_case() -> None:
    listed = {("t", "[1]"): NEVER, ("t", "[2]"): NEVER}
    report = {("t", "[1]"): Run(AT, "1.000", "1", "pass"), ("t", "[2]"): Run(AT, "9.000", "1", "fail")}
    repeat = {("t", "[2]"): Run(LATER, "2.000", "4", "pass")}
    assert results.rows_of([listed, repeat, report]) == {"t": Run(LATER, "3.000", "4", "pass")}
    assert results.rows_of([listed, repeat]) == {"t": NEVER}
    with pytest.raises(results.ReportError, match="t: has cases"):
        results.rows_of([repeat])


def test_the_newer_run_wins_and_a_list_changes_no_result() -> None:
    old, new = Run(AT, "1.000", "4", "fail"), Run(LATER, "2.000", "1", "")
    assert results.merged({"a": old}, [{"a": new}]) == {"a": new}
    assert results.merged({"a": new}, [{"a": old}]) == {"a": new}
    assert results.merged({"a": new}, [{"a": NEVER, "b": NEVER}]) == {"a": new, "b": NEVER}
    assert results.merged({"b": NEVER}, [{"b": old}]) == {"b": old}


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
        assert {name: run.result for name, run in written.items()} == {row: "pass"}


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
