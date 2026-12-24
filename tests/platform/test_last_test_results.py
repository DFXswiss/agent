"""`scripts/last_test_results.py`: the reports of pytest, Vitest, Playwright and Go become one row per test, the newest
run wins, and a test without a verdict has none."""

from __future__ import annotations

import importlib.util
import json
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
NEVER = Run()
AT = "2026-12-24T09:00:00Z"

PYTEST = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" timestamp="2026-12-24T10:00:00.5+01:00">
<testcase classname="hub.test_a.TestB" name="test_c[x.y::z]" time="0.1234"/>
<testcase classname="tests.test_old" name="test_fails" time="2"><failure message="no"/></testcase>
<testcase classname="hub.test_a" name="test_skips" time="0"><skipped message="no"/></testcase>
<testcase classname="hub.test_a" name="test_torn" time="1"><failure message="no"/></testcase>
<testcase classname="hub.test_a" name="test_torn" time="0"><skipped message="no"/></testcase>
<testcase classname="hub.test_a" name="test_late" time="1"/>
<testcase classname="hub.test_a" name="test_late" time="3"><error message="teardown"/></testcase>
</testsuite></testsuites>
"""
VITEST = """<?xml version="1.0" encoding="UTF-8" ?>
<testsuites><testsuite name="tests/core/a.test.ts" timestamp="2026-12-24T09:00:00.000Z">
<testcase classname="tests/core/a.test.ts" name="group &gt; same" time="0.002"/>
<testcase classname="tests/core/a.test.ts" name="group &gt; same" time="0.003"><failure message="no"/></testcase>
</testsuite></testsuites>
"""
GO = "github.com/example/launcher"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for name in ("tests/platform/hub/test_a.py", "tests/test_old.py", "web/tests/core/a.test.ts"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    (tmp_path / "launcher").mkdir()
    (tmp_path / "launcher" / "go.mod").write_text(f"module {GO}\n\ngo 1.27\n", encoding="utf-8")
    return tmp_path


def events(*rows: dict[str, object]) -> str:
    return "".join(json.dumps({"Action": "output", "Package": f"{GO}/internal/a", **row}) + "\n" for row in rows)


def playwright(*tests: dict[str, object]) -> str:
    spec = {"title": "opens", "file": "a.spec.ts", "tests": [{"projectName": "desktop", **test} for test in tests]}
    return json.dumps({"config": {}, "suites": [{"title": "a.spec.ts", "suites": [{"title": "page", "specs": [spec]}]}]})


def attempt(status: str) -> dict[str, object]:
    return {"status": status, "startTime": "2026-12-24T09:00:00.700Z", "duration": 1500}


def test_pytest_names_are_node_ids_of_the_repository(root: Path) -> None:
    assert results.read(PYTEST, "4", root) == {
        "tests/platform/hub/test_a.py::TestB::test_c[x.y::z]": Run(AT, "0.123", "4", "pass"),
        "tests/test_old.py::test_fails": Run(AT, "2.000", "4", "fail"),
        "tests/platform/hub/test_a.py::test_skips": Run(AT, "0.000", "4", ""),
        "tests/platform/hub/test_a.py::test_torn": Run(AT, "1.000", "4", "fail"),
        "tests/platform/hub/test_a.py::test_late": Run(AT, "3.000", "4", "fail"),
    }


def test_vitest_tests_of_one_name_keep_a_row_each(root: Path) -> None:
    listed = [{"name": "group > same", "file": str(root / "web/tests/core/a.test.ts")}] * 2
    names = ["web/tests/core/a.test.ts > group > same", "web/tests/core/a.test.ts > group > same #2"]
    assert results.read(VITEST, "1", root) == {
        names[0]: Run(AT, "0.002", "1", "pass"),
        names[1]: Run(AT, "0.003", "1", "fail"),
    }
    assert results.read(json.dumps(listed), "", root) == dict.fromkeys(names, NEVER)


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
    text = playwright({"status": status, "results": [attempt("failed"), attempt(last)]})
    assert results.read(text, "4") == {"web/e2e/a.spec.ts [desktop] > page > opens": Run(AT, "1.500", "4", result)}


def test_a_playwright_test_that_never_started_has_an_empty_row() -> None:
    text = playwright({"status": "skipped", "results": []})
    assert results.read(text) == {"web/e2e/a.spec.ts [desktop] > page > opens": NEVER}


def test_go_tests_and_subtests(root: Path) -> None:
    report = events(
        {"Action": "start"},
        {"Output": "TestListed\n"},
        {"Output": "ok  \tpackage\n"},
        {"Action": "run", "Test": "TestA", "Time": AT},
        {"Action": "run", "Test": "TestA/case", "Time": "2026-12-24T09:00:01.9Z"},
        {"Test": "TestA/case", "Output": "text\n"},
        {"Action": "fail", "Test": "TestA/case", "Elapsed": 0.25},
        {"Action": "fail", "Test": "TestA", "Elapsed": 1},
        {"Action": "run", "Test": "TestB", "Time": AT},
        {"Action": "skip", "Test": "TestB", "Elapsed": 0},
        {"Action": "fail", "Elapsed": 2},
    )
    assert results.read(report, "2", root) == {
        "launcher/internal/a::TestListed": NEVER,
        "launcher/internal/a::TestA/case": Run("2026-12-24T09:00:01Z", "0.250", "2", "fail"),
        "launcher/internal/a::TestA": Run(AT, "1.000", "2", "fail"),
        "launcher/internal/a::TestB": Run(AT, "0.000", "2", ""),
    }


def test_the_list_of_pytest(root: Path) -> None:
    text = "hub/test_a.py::test_c[a b]\ntests/test_old.py::test_d\nIn hub/test_b.py::test_e: no argument\n\n2 tests collected in 0.10s\n"
    assert results.read(text, "", root) == {
        "tests/platform/hub/test_a.py::test_c[a b]": NEVER,
        "tests/test_old.py::test_d": NEVER,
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


def test_the_newer_run_wins_and_a_list_changes_no_result() -> None:
    old, new = Run("2026-12-23T09:00:00Z", "1.000", "4", "fail"), Run(AT, "2.000", "1", "")
    assert results.merged({"a": old}, [{"a": new}]) == {"a": new}
    assert results.merged({"a": new}, [{"a": old}]) == {"a": new}
    assert results.merged({"a": new}, [{"a": NEVER, "b": NEVER}]) == {"a": new, "b": NEVER}
    assert results.merged({"b": NEVER}, [{"b": old}]) == {"b": old}


def test_prune_drops_what_no_list_names_but_keeps_go_subtests() -> None:
    held = dict.fromkeys(["gone", "kept", "launcher/a::TestA/case", "launcher/a::TestGone/case"], NEVER)
    assert sorted(results.merged(held, [{"kept": NEVER, "launcher/a::TestA": NEVER}], prune=True)) == [
        "kept",
        "launcher/a::TestA",
        "launcher/a::TestA/case",
    ]


def test_main_writes_sorted_rows_and_reads_them_again(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table, report, listed = root / "results.csv", root / "junit.xml", root / "list.txt"
    report.write_text(VITEST, encoding="utf-8")
    listed.write_text('hub/test_a.py::test_c[a,"b"]\n', encoding="utf-8")
    text = (
        "test,last_run,duration_seconds,cpu_cores,result\n"
        '"tests/platform/hub/test_a.py::test_c[a,""b""]",,,,\n'
        f"web/tests/core/a.test.ts > group > same,{AT},0.002,1,pass\n"
        f"web/tests/core/a.test.ts > group > same #2,{AT},0.003,1,fail\n"
    )
    assert results.main(["--cores", "1", "--file", str(table), str(report), str(listed)], root) == 0
    assert table.read_text(encoding="utf-8") == text
    assert results.main(["--file", str(table), str(table)], root) == 0
    assert table.read_text(encoding="utf-8") == text
    assert results.main(["--prune", "--file", str(table), str(listed)], root) == 0
    assert table.read_text(encoding="utf-8").count("\n") == 2
    report.write_text("nothing", encoding="utf-8")
    assert results.main(["--file", str(table), str(report)], root) == 1
    assert "junit.xml: no report or list" in capsys.readouterr().err


def test_the_committed_file_is_what_the_script_writes() -> None:
    text = results.RESULTS.read_text(encoding="utf-8")
    assert results.text_of(results.table(text)) == text
