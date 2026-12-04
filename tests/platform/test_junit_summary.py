"""`scripts/junit_summary.py` (ADR-552): the failed tests of a pytest JUnit report as the Markdown of a job summary."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("junit_summary_under_test", ROOT / "scripts" / "junit_summary.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


junit = load()

REPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="2" tests="5">
<testcase classname="tests.platform.guest_linux.test_a" name="test_passes" time="0.1"/>
<testcase classname="tests.platform.guest_linux.test_a" name="test_fails" time="0.2">
<failure message="AssertionError: assert 1 == 2&#10;second line">long traceback</failure></testcase>
<testcase classname="tests.platform.guest_linux.test_b" name="test_breaks" time="0.3">
<error message="">fixture failed&#10;more</error></testcase>
<testcase classname="" name="test_bare" time="0.1"><failure/></testcase>
<testcase classname="tests.platform.guest_linux.test_b" name="test_skipped" time="0.0"><skipped message="no"/></testcase>
</testsuite></testsuites>
"""


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "guest-linux.xml"
    path.write_text(text, encoding="utf-8")
    return path


def test_failures_name_each_failed_or_erroring_test_with_the_first_line_of_its_message(tmp_path: Path) -> None:
    assert junit.failures(write(tmp_path, REPORT)) == [
        ("tests.platform.guest_linux.test_a::test_fails", "AssertionError: assert 1 == 2"),
        ("tests.platform.guest_linux.test_b::test_breaks", "fixture failed"),
        ("test_bare", "failure"),
    ]


def test_the_summary_lists_the_failures(tmp_path: Path) -> None:
    assert junit.summary(write(tmp_path, REPORT)) == (
        "### 3 failed in `guest-linux.xml`\n\n"
        "- `tests.platform.guest_linux.test_a::test_fails`: AssertionError: assert 1 == 2\n"
        "- `tests.platform.guest_linux.test_b::test_breaks`: fixture failed\n"
        "- `test_bare`: failure\n"
    )


def test_a_long_list_is_cut_and_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(junit, "LIMIT", 2)
    text = junit.summary(write(tmp_path, REPORT))
    assert text.endswith("- `tests.platform.guest_linux.test_b::test_breaks`: fixture failed\n- and 1 more\n")


def test_a_report_without_failures_and_a_missing_report_are_said(tmp_path: Path) -> None:
    clean = '<testsuites><testsuite><testcase classname="c" name="t"/></testsuite></testsuites>'
    assert junit.summary(write(tmp_path, clean)) == (
        "No failed test in `guest-linux.xml`; the step failed for another reason.\n"
    )
    missing = junit.summary(tmp_path / "gone.xml")
    assert missing == "No test report `gone.xml`: the run ended before pytest wrote it.\n"


def test_main_prints_the_summary_of_every_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = write(tmp_path, REPORT)
    assert junit.main([str(report), str(tmp_path / "gone.xml")]) == 0
    out = capsys.readouterr().out
    assert out.startswith("### 3 failed in `guest-linux.xml`")
    assert out.endswith("No test report `gone.xml`: the run ended before pytest wrote it.\n")
    assert junit.main([]) == 2


def test_main_reads_its_arguments(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["junit_summary.py"])
    assert junit.main() == 2
    assert capsys.readouterr().out == ""
