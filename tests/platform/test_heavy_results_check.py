"""The one definition of the heavy suites (`tests/platform/heavy-suites.json`) and the check that reads it.

`scripts/heavy_results_check.py` passes only when every heavy test run passed within 72 hours; every other state of a
row, and every test or row it cannot place, has its own message. `scripts/heavy_tests.py` finds the tests in the source
and the commands of a run. The last part holds the definition to the repository: every row, every test file and every
other list of the heavy suites."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "heavy_results_check.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("heavy_results_check_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load()
heavy, results = check.heavy, check.results

NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
FRESH = "2026-12-24T09:00:00Z"
OLDEST = "2026-12-22T09:00:00Z"
RESULTS = "docs/platform/test-results.csv"
A, B = "tests/test_a.py::test_one", "tests/test_a.py::TestGroup::test_two"
SKIPPED = "tests/test_a.py::test_device"
UNIT = "web/tests/unit.test.ts > adds"
ONE, GROUP, UNITS, PAGES, MERGE = "unit/one", "unit/group", "web/units", "web e2e/pages", "web e2e/merge"
NEVER_RAN = "0,0,,"
RUN = "1.000,4,pass"
ROWS = {
    ONE: f"{OLDEST},{RUN}",
    GROUP: f"{FRESH},{RUN}",
    UNITS: f"{FRESH},{RUN}",
    PAGES: f"{FRESH},{RUN}",
    MERGE: f"{FRESH},{RUN}",
}
FILES = {
    "tests/test_a.py": "def test_one(): ...\ndef test_device(): ...\nclass TestGroup:\n    def test_two(self): ...\n",
    "tests/test_light.py": "def test_quick(): ...\n",
    "web/tests/unit.test.ts": "it('adds', () => {});\n",
    "web/e2e/page.spec.ts": "test.describe('page', () => {\n  test(`opens in ${lang}`, async () => {});\n});\n",
    "tests/light.json": '{"platform": ["tests/test_light.py"], "web": ["tests/light.test.ts"]}',
}


def suite(name: str) -> dict[str, Any]:
    return {"name": name, "workflow": None, "called_by": None, "check": None}


def kind(name: str, in_suite: str, discovery: str | None, *commands: str, **more: Any) -> dict[str, Any]:
    texts = {"name": name, "suite": in_suite, "discovery": discovery, "job": None, "directory": "", **more}
    return {**texts, "commands": list(commands)}


def definition() -> dict[str, Any]:
    return {
        "schema": "heavy-suites/v2",
        "max_age_hours": 72,
        "suites": [suite("unit"), suite("web"), suite("platform-web-e2e")],
        "kinds": [
            kind("pytest", "unit", "pytest", "pytest -n 4 {paths}", "pytest -m timing {paths}"),
            kind("vitest", "web", "vitest", "npx vitest run {paths}", directory="web"),
            kind("playwright", "platform-web-e2e", "playwright", "npx playwright test {paths}", directory="web"),
            kind("merge", "platform-web-e2e", None, "make merge", job="merge"),
        ],
        "runs": [
            {"name": ONE, "kind": "pytest", "paths": ["tests/"]},
            {"name": GROUP, "kind": "pytest", "paths": ["tests/test_a.py::TestGroup"]},
            {"name": UNITS, "kind": "vitest", "paths": ["web/tests/"]},
            {"name": PAGES, "kind": "playwright", "paths": ["web/e2e/page*"]},
            {"name": MERGE, "kind": "merge", "paths": []},
        ],
        "discovery": {
            "pytest": {"root": "tests/", "files": ["test_*.py"]},
            "vitest": {"root": "web/tests/", "files": ["*.test.ts"]},
            "playwright": {"root": "web/e2e/", "files": ["*.spec.ts"]},
        },
        "light": {"rows": ["launcher/"], "list": "tests/light.json"},
        "outside": [{"rows": ["other/"], "reason": "of another repository"}],
        "skipped": [{"tests": [SKIPPED], "reason": "needs a device"}],
    }


class Repository:
    """A small repository whose heavy test runs all passed; a test changes one thing."""

    def __init__(self, root: Path, out: Path) -> None:
        self.root = root
        self.out = out
        """Where the file of `--json` goes, outside of the repository as in the workflows."""
        self.rows = dict(ROWS)
        self.definition = definition()
        for name, text in FILES.items():
            self.write(name, text)

    def write(self, name: str, text: str) -> None:
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")

    def save(self) -> None:
        self.write("tests/platform/heavy-suites.json", json.dumps(self.definition))
        lines = [",".join(results.HEADER), *(f"{name},{run}" for name, run in sorted(self.rows.items()))]
        self.write(RESULTS, "\n".join(lines) + "\n")

    def check(self, *options: str) -> int:
        self.save()
        return int(check.main(options, self.root, NOW))

    def git(self, *args: str) -> str:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        done = subprocess.run(["git", "-C", str(self.root), *who, *args], check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def commit(self) -> str:
        """The SHA of a new commit of everything, which a check fetches from this directory."""
        self.save()
        self.git("init", "--quiet")
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "state")
        return self.git("rev-parse", "HEAD")

    def verdict(self, code: int) -> dict[str, Any]:
        assert self.check("--json", str(self.out / "verdict.json")) == code
        loaded: dict[str, Any] = json.loads((self.out / "verdict.json").read_text(encoding="utf-8"))
        return loaded


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    (tmp_path / "out").mkdir()
    return Repository(tmp_path / "repository", tmp_path / "out")


def test_everything_passed_and_fresh_is_green(repository: Repository, capsys: pytest.CaptureFixture[str]) -> None:
    text = "All 5 heavy test runs passed within 72 h, 0 ignored"
    assert repository.verdict(0) == {
        "schema": "heavy-results-check/v1",
        "verdict": "passed",
        "message": text,
        "now": "2026-12-24T12:00:00Z",
        "runs": 5,
        "reasons": {},
        "to_run": [],
        "ignored": {},
        "skipped": {SKIPPED: "needs a device"},
    }
    out = capsys.readouterr().out
    assert out.startswith(text + "\n\n# Heavy results check: passed\n")
    assert "every run needs a pass younger than 72 hours.\n" in out
    assert "valid until" not in out
    assert f"## 1 tests listed as skipped, no result expected\n\n- `{SKIPPED}`: needs a device" in out
    assert "- `other/`: of another repository" in out


@pytest.mark.parametrize(
    ("run", "reason", "text"),
    [
        (f"{FRESH},1.000,4,fail", "failed", "1 failed"),
        (f",{RUN[:-4]}fail", "failed", "1 failed"),
        # exactly 72 hours old is no longer younger than 72 hours
        (f"2026-12-21T12:00:00Z,{RUN}", "too_old", "1 too old"),
        (f"2026-12-20T12:00:00Z,{RUN}", "too_old", "1 too old"),
        (NEVER_RAN, "never_ran", "1 never ran"),
        (f"{FRESH},0.000,4,", "unreadable", "1 unreadable"),
        (",,,", "unreadable", "1 unreadable"),
        (f"2026-12-24T12:00:01Z,{RUN}", "future", "1 run in the future"),
        (f"yesterday,{RUN}", "unreadable", "1 unreadable"),
        (f"2026-12-24 09:00:00,{RUN}", "unreadable", "1 unreadable"),
        (f"2026-13-24T09:00:00Z,{RUN}", "unreadable", "1 unreadable"),
        (f",{RUN}", "unreadable", "1 unreadable"),
        # digits of another script, which `int` reads as well
        ("\u0662\u0660\u0662\u0666-12-24T09:00:00Z," + RUN, "unreadable", "1 unreadable"),
        (f"{FRESH},1.000,4,passed", "unreadable", "1 unreadable"),
    ],
)
def test_a_row_that_is_no_fresh_pass_is_red(repository: Repository, run: str, reason: str, text: str) -> None:
    repository.rows[ONE] = run
    verdict = repository.verdict(1)
    assert verdict["message"] == f"Heavy test runs: 0 ignored, {text}: {ONE}"
    assert verdict["to_run"] == [ONE]
    words, remedy = check.REASONS[reason]
    assert verdict["reasons"] == {reason: {"count": 1, "text": words, "remedy": remedy, "first": [ONE]}}


IN_30_DAYS = "2027-01-23T12:00:00Z"
"""Exactly 30 days after `NOW`."""


@pytest.mark.parametrize(
    ("run", "result"),
    [
        (f"{FRESH},1.000,4,fail", "failed"),
        (f"2026-12-20T12:00:00Z,{RUN}", "too old"),
        (NEVER_RAN, "never ran"),
        (f"{FRESH},{RUN}", "passed"),
    ],
)
def test_an_ignored_row_holds_nothing_back_and_is_named(
    repository: Repository, capsys: pytest.CaptureFixture[str], run: str, result: str
) -> None:
    repository.rows[ONE] = f"{run},{IN_30_DAYS}"
    verdict = repository.verdict(0)
    assert verdict["message"] == "4 of 5 heavy test runs passed within 72 h, 1 ignored"
    assert verdict["ignored"] == {ONE: {"result": result, "until": IN_30_DAYS}}
    assert verdict["to_run"] == []
    assert f"\n## 1 ignored\n\n- `{ONE}`: {result}, ignored until {IN_30_DAYS}\n" in capsys.readouterr().out


def test_a_time_a_second_ahead_still_counts_and_every_row_may_be_ignored(repository: Repository) -> None:
    repository.rows[ONE] = f"{FRESH},1.000,4,fail,2026-12-24T12:00:01Z"
    assert repository.verdict(0)["ignored"] == {ONE: {"result": "failed", "until": "2026-12-24T12:00:01Z"}}
    repository.rows = dict.fromkeys(ROWS, f"{NEVER_RAN},{IN_30_DAYS}")
    assert repository.verdict(0)["message"] == "0 of 5 heavy test runs passed within 72 h, 5 ignored"


@pytest.mark.parametrize("until", ["", "2026-12-24T12:00:00Z", "2026-12-01T00:00:00Z"])
def test_a_row_counts_again_once_its_time_has_come(repository: Repository, until: str) -> None:
    repository.rows[ONE] = f"{FRESH},1.000,4,fail,{until}"
    assert repository.verdict(1)["message"] == f"Heavy test runs: 0 ignored, 1 failed: {ONE}"
    repository.rows[ONE] = f"{OLDEST},{RUN},{until}"
    assert repository.verdict(0)["ignored"] == {}


@pytest.mark.parametrize(
    ("until", "reason", "words"),
    [
        ("2027-01-23T12:00:01Z", "ignored_too_far", "ignored for over 30 days"),
        ("2027-01-10", "ignored_unreadable", "with an unreadable ignored_until"),
        ("2027-02-30T00:00:00Z", "ignored_unreadable", "with an unreadable ignored_until"),
        ("soon", "ignored_unreadable", "with an unreadable ignored_until"),
    ],
)
def test_a_time_too_far_ahead_or_unreadable_is_red_also_for_a_pass(
    repository: Repository, until: str, reason: str, words: str
) -> None:
    repository.rows[ONE] = f"{FRESH},{RUN},{until}"
    verdict = repository.verdict(1)
    assert verdict["message"] == f"Heavy test runs: 0 ignored, 1 {words}: {ONE}"
    assert (list(verdict["reasons"]), verdict["to_run"]) == ([reason], [])
    repository.rows[ONE] = f"{FRESH},1.000,4,fail,{until}"
    verdict = repository.verdict(1)
    assert (list(verdict["reasons"]), verdict["to_run"]) == (["failed", reason], [ONE])


def test_a_file_from_before_the_last_column_is_judged_as_it_is(repository: Repository) -> None:
    repository.save()
    table = repository.root / RESULTS
    lines = [",".join(results.HEADER[:-1]), *(f"{name},{run}" for name, run in sorted(ROWS.items()))]
    for text in ("\n".join(lines) + "\n", "\n".join([",".join(results.HEADER), *lines[1:]]) + "\n"):
        table.write_text(text, encoding="utf-8")
        assert check.main([], repository.root, NOW) == 0
        table.write_text(text.replace("\n", "\r\n"), encoding="utf-8", newline="")
        assert check.main([], repository.root, NOW) == 2


def test_a_run_a_second_younger_than_72_hours_is_green(repository: Repository) -> None:
    """The owner's limit is judged exactly, without a reserve (ADR-2559 point 10)."""
    repository.rows[ONE] = f"2026-12-21T12:00:01Z,{RUN}"
    assert repository.verdict(0)["verdict"] == "passed"


@pytest.mark.parametrize("name", ROWS)
def test_a_run_without_a_row_is_red(repository: Repository, name: str) -> None:
    del repository.rows[name]
    verdict = repository.verdict(1)
    assert verdict["reasons"]["no_row"]["first"] == verdict["to_run"] == [name]
    assert verdict["message"] == f"Heavy test runs: 0 ignored, 1 not in the file: {name}"


def test_a_row_without_a_run_is_red_until_the_script_writes_the_file(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.rows["unit/gone"] = f"{FRESH},{RUN}"
    del repository.rows[GROUP]
    assert repository.check() == 1
    out = capsys.readouterr().out
    assert out.startswith(f"Heavy test runs: 0 ignored, 1 not in the file, 1 rows without a run: {GROUP}, unit/gone\n")
    assert "`python3 scripts/last_test_results.py`" in out
    table = repository.root / RESULTS
    assert results.main(["--file", str(table)], repository.root) == 0
    written = results.table(table.read_text(encoding="utf-8"))
    assert written.keys() == ROWS.keys()
    assert (written[GROUP], written[ONE].result) == (results.EMPTY, "pass")


def test_a_file_without_any_run_names_every_run(repository: Repository) -> None:
    repository.rows = dict.fromkeys(ROWS, NEVER_RAN)
    verdict = repository.verdict(1)
    assert verdict["to_run"] == [ONE, GROUP, UNITS, PAGES, MERGE]
    assert verdict["reasons"]["never_ran"]["count"] == 5


def test_only_regular_files_and_links_to_them_are_deleted(repository: Repository) -> None:
    pipe, device, link, file = (repository.out / name for name in ("pipe", "device", "link", "file"))
    os.mkfifo(pipe)
    device.symlink_to(os.devnull)
    file.write_text("of an earlier run", encoding="utf-8")
    link.symlink_to(file)
    assert repository.check("--json", str(device)) == 0
    assert device.is_symlink()
    check.clear(pipe)
    assert pipe.is_fifo()
    assert repository.check("--json", str(link)) == 0
    assert not link.is_symlink()
    assert file.read_text(encoding="utf-8") == "of an earlier run"


def test_a_link_to_itself_is_not_judged(repository: Repository, capsys: pytest.CaptureFixture[str]) -> None:
    loop = repository.out / "loop"
    loop.symlink_to(loop)
    assert repository.check("--json", str(loop)) == 2
    assert capsys.readouterr().out.startswith("Not judged: [Errno ")


def test_a_listed_skip_without_a_test_is_red(repository: Repository) -> None:
    repository.definition["skipped"][0]["tests"].append("tests/test_a.py::test_old")
    verdict = repository.verdict(1)
    assert verdict["message"] == "Heavy test runs: 0 ignored, 1 listed skips without a test: tests/test_a.py::test_old"


def test_a_run_without_a_test_to_run_is_red(repository: Repository) -> None:
    text = f"Heavy test runs: 0 ignored, 1 runs without a test: {UNITS}"
    repository.write("web/tests/unit.test.ts", "")
    assert repository.verdict(1)["message"] == text
    repository.write("web/tests/unit.test.ts", "it('adds', () => {});\n")
    repository.definition["skipped"][0]["tests"].append(UNIT)
    assert repository.verdict(1)["message"] == text


def test_a_test_in_no_run_is_red(repository: Repository) -> None:
    repository.definition["runs"][0]["paths"] = ["tests/platform/", "tests/test_b.py"]
    repository.write("tests/test_b.py", "def test_b(): ...\n")
    assert repository.verdict(1)["reasons"]["unclaimed"]["first"] == [SKIPPED, A]
    # a test of the source is never put aside without a run
    repository.definition["outside"][0]["rows"] = ["tests/test_a.py"]
    assert repository.verdict(1)["reasons"]["unclaimed"]["first"] == [SKIPPED, A]


def test_a_source_that_cannot_be_read_is_red_and_says_why(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.write("tests/test_broken.py", "def test_(:\n")
    assert repository.check() == 1
    out = capsys.readouterr().out
    assert out.startswith("Heavy test runs: 0 ignored, 1 files not readable: tests/test_broken.py\n")
    assert "- `tests/test_broken.py` (SyntaxError: " in out


HIDDEN = {
    "web/tests/unit.test.ts": [
        "it.each<[() => void]>([[f]])('lost', f);",
        "it.skip(name, f);",
        "it.only(name, () => {});",
        "test.skip(name, () => {});",
        "it\n  .each([1])('lost %i', f);",
        "it.each([1]).skip('lost', f);",
        "it /* why */ ('lost', f);",
        "it.skip // why\n  ('lost', f);",
        "it?.('lost', f);",
        "it['skip']('lost', f);",
        "(slow ? it.skip : it)('lost', f);",
        "const each = it.each([1]); each('lost', f);",
        "it('long', () => <p>(</p>); it('lost', f); const end = <p>)</p>;",
        "it('long', () => <p>(</p>); it.each([1])('lost', f); const end = <p>)</p>;",
        "it('long', () => <p>[</p>); it('lost', f);",
        "import { it as run } from 'vitest'; run('lost', f);",
        "const run = it.skip; run('lost', f);",
        "const run: Run = slow ? it : it.skip; run('lost', f);",
        "it.unknown('lost', f);",
        "it.extend({ a: 1 })('lost', f);",
        "it<Context('lost', f);",
        "it<Context>;",
        "for (const t of [it, it.skip]) t('lost', f);",
        "const { skip } = it; skip('lost', f);",
        "import * as v from 'vitest'; const { it: run } = v; run('lost', f);",
        "v.it('lost', f);",
        "v.it.each([1])('lost %i', f);",
        "v['it']('lost', f);",
        "base.test('lost', f);",
        "const run = (it); run('lost', f);",
        "const run = flag && it; run('lost', f);",
        "it.bind(null)('lost', f);",
        "const run = it.bind(null); run('lost', f);",
        "register(it);",
        "const run = mergeTests(a, b); run('lost', f);",
        "test.skip(name, 'text', f);",
        "test.skip(name, 'text');",
        "const a = <p>some 'tis</p>; it('lost', f);",
        "const a = <p>rock, 'n roll</p>; it('lost', f);",
        "const a = <p>('n roll)</p>; it('lost', f);",
        "const { it: run } = await import('vitest'); run('lost', f);",
        "const v = await import('vitest'); v.it('lost', f);",
        "const { a, it: run } = runner; run('lost', f);",
        "runner.run = it; runner.run('lost', f);",
        "runner.itOnly = it.only; runner.itOnly('lost', f);",
        "import { test } from 'vitest'; const it = test; for (const t of [it]) t('lost', f);",
    ],
    "web/e2e/page.spec.ts": [
        "test.only(name, async () => {});",
        "const phoneTest = test.extend({ a: 1 }); phoneTest('lost', f);",
        "const onPhone = base.extend<Fixtures>({ a: 1 }); onPhone.skip('lost', f);",
        "import { phoneTest } from './fixtures'; phoneTest('lost', f);",
        "const { describe: group } = test; group('lost', f);",
        "const both = mergeTests(a, b); both('lost', f);",
        "test.skip(name, 'text', f);",
    ],
    "tests/test_a.py": [
        "if LINUX:\n    def test_lost(): ...\n",
        "if LINUX:\n    pass\nelse:\n    async def test_lost(): ...\n",
        "try:\n    import a\nexcept ImportError:\n    def test_lost(): ...\n",
        "match LINUX:\n    case True:\n        with a:\n            def test_lost(): ...\n",
        "if LINUX:\n    class Child(Base):\n        def test_lost(self): ...\n",
        "if LINUX:\n    class TestLost(Base): ...\n",
        "class TestMore:\n    if LINUX:\n        def test_lost(self): ...\n",
        "class TestMore:\n    class TestInner:\n        def test_lost(self): ...\n",
        "test_lost = test_one\n",
        "test_lost = functools.partial(check, 1)\n",
        "test_lost, other = make()\n",
        "if LINUX:\n    test_lost = test_one\n",
        "TestLost = TestGroup\n",
        "class TestMore:\n    test_lost = TestGroup.test_two\n",
        "Base = TestGroup\nclass TestMore(Base): ...\n",
        "from shared import Base\nclass TestMore(Base): ...\n",
        "from shared import SharedCase\nclass More(SharedCase): ...\n",
        "from shared import Base\nclass More(Base):\n    def test_lost(self): ...\n",
        "class Base: ...\nBase = other\nclass TestMore(Base): ...\n",
        "from shared import Shared\nclass Base(Shared): ...\nclass TestMore(Base): ...\n",
        "import shared\nclass Base(shared.Shared): ...\nclass Next(Base): ...\nclass TestMore(Next): ...\n",
    ],
}
"""Tests a runner collects and the source reader does not follow."""
HELPERS = (
    "def test_lost(): ...\n"
    "def check(): ...\n"
    "class TestShared:\n    def test_lost(self): ...\n"
    "class TestChild(TestShared): ...\n"
    "class TestDouble:\n    def answer(self): ...\n"
    "test_words = ['a']\n"
    "class Loop(Loop):\n    def answer(self): ...\n"
)
"""A file of the tests that is no test file itself."""
CASES = (
    "import unittest\nimport unittest as plain\nfrom unittest import TestCase as Plain\n"
    "if LINUX:\n    def test_low(): ...\n"
    "try:\n    class TestLow:\n        def test_lost(self): ...\nexcept OSError: ...\n"
    "test_made = make()\n"
    "test_typed: object = make()\n"
    "class Shared(unittest.TestCase):\n    def test_lost(self): ...\n"
    "class Next(Shared): ...\n"
    "class Renamed(Plain):\n    def test_lost(self): ...\n"
    "class Module(plain.IsolatedAsyncioTestCase):\n    def test_lost(self): ...\n"
    "class Third(other.ThirdCase): ...\n"
    "Again = Next\n"
    "class Empty(unittest.TestCase):\n    def answer(self): ...\n"
    "class Mixin:\n    def test_lost(self): ...\n"
)
"""One whose tests do not stand in its body or are collected under every name; the last two are none."""


@pytest.mark.parametrize(
    ("place", "line"),
    [
        ("tests/shared.py", "from shared import TestShared"),
        ("tests/shared.py", "from tests.shared import TestShared"),
        ("tests/shared.py", "from .shared import TestShared"),
        ("tests/shared/__init__.py", "from shared import test_lost"),
        ("tests/shared.py", "from shared import TestChild"),
        ("tests/shared.py", "from shared import check as test_check"),
        ("tests/shared.py", "from shared import *"),
        ("tests/shared.py", "if LINUX:\n    from shared import test_lost"),
    ],
)
def test_a_test_imported_from_another_file_turns_the_check_red(repository: Repository, place: str, line: str) -> None:
    repository.write(place, HELPERS)
    repository.write("tests/test_a.py", f"{FILES['tests/test_a.py']}{line}\n")
    assert list(repository.verdict(1)["reasons"]["source"]["first"]) == ["tests/test_a.py"]


@pytest.mark.parametrize(
    "names",
    [
        *("test_low", "TestLow", "test_made", "test_typed", "Shared", "Shared as Base", "Next", "Renamed", "Module"),
        *("Third", "Again", "Mixin as TestMixin", "*"),
    ],
)
def test_a_test_another_file_hides_turns_the_check_red(repository: Repository, names: str) -> None:
    repository.write("tests/cases.py", CASES)
    repository.write("tests/test_a.py", f"{FILES['tests/test_a.py']}from cases import {names}\n")
    assert list(repository.verdict(1)["reasons"]["source"]["first"]) == ["tests/test_a.py"]


def test_everything_of_a_file_brings_its_cases_but_no_private_one(repository: Repository) -> None:
    repository.write("tests/test_a.py", f"{FILES['tests/test_a.py']}from cases import *\n")
    for name, code in (("_Shared", 0), ("Shared", 1)):
        source = f"from unittest import TestCase\nclass {name}(TestCase):\n    def test_lost(self): ...\n"
        repository.write("tests/cases.py", source)
        repository.verdict(code)


@pytest.mark.parametrize("names", ["Empty", "Empty as TestEmpty", "Mixin", "test_low as low", "plain as test_plain"])
def test_an_import_of_a_name_that_is_no_test_changes_nothing(repository: Repository, names: str) -> None:
    repository.write("tests/cases.py", CASES)
    repository.write("tests/test_a.py", f"{FILES['tests/test_a.py']}from cases import {names}\n")
    assert repository.verdict(0)["verdict"] == "passed"


@pytest.mark.parametrize(
    "line",
    [
        "from shared import TestDouble",
        "from shared import test_words",
        "from shared import check, Loop",
        "from shared import check, TestShared as Shared",
        "from tests import test_light",
        "from starlette.testclient import TestClient",
        "def late():\n    from shared import test_lost",
        "import shared",
    ],
)
def test_an_import_that_brings_no_test_changes_nothing(repository: Repository, line: str) -> None:
    repository.write("tests/shared.py", HELPERS)
    repository.write("tests/test_a.py", f"{FILES['tests/test_a.py']}{line}\n")
    assert repository.verdict(0)["verdict"] == "passed"


@pytest.mark.parametrize(
    "form",
    [
        "type Page = import('@playwright/test').Page;",
        "RuleTester.it = it; RuleTester.itOnly = it.only;",
        "const a = <p>don't</p>;",
        "const words = { it: 'a word', test: 1 };",
    ],
)
def test_a_form_that_registers_no_test_changes_nothing(repository: Repository, form: str) -> None:
    repository.write("web/tests/unit.test.ts", f"{FILES['web/tests/unit.test.ts']}{form}\n")
    assert repository.verdict(0)["verdict"] == "passed"


@pytest.mark.parametrize(("file", "form"), [(file, form) for file, forms in HIDDEN.items() for form in forms])
def test_a_form_of_a_test_that_is_not_followed_turns_the_check_red(
    repository: Repository, file: str, form: str
) -> None:
    repository.write(file, f"{FILES[file]}{form}")
    assert list(repository.verdict(1)["reasons"]["source"]["first"]) == [file]


@pytest.mark.parametrize("name", ["tests/test_a.py", "web/tests/unit.test.ts"])
def test_a_test_file_that_cannot_be_opened_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    (repository.root / name).unlink()
    (repository.root / name).mkdir()  # reading a directory is an OSError for every user, also for root
    verdict = repository.verdict(2)
    assert verdict["verdict"] == "error"
    assert verdict["message"].startswith("Not judged: ")
    assert capsys.readouterr().out == f"{verdict['message']}\n"


def test_a_class_that_inherits_one_of_its_own_name_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    source = "from shared import TestGroup\nclass TestGroup(TestGroup):\n    def test_two(self): ...\n"
    repository.write("tests/test_a.py", source)
    verdict = repository.verdict(2)
    assert verdict["verdict"] == "error"
    assert verdict["message"].startswith("Not judged: tests/test_a.py: a class that inherits one of its own name")
    assert capsys.readouterr().out == f"{verdict['message']}\n"


def test_the_message_fits_a_commit_status_and_the_summary_names_the_first_rows(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    names = [f"run {number:02} {'long' * 5}" for number in range(25)]
    for name in names:
        repository.rows[name] = f"{FRESH},{RUN}"
    verdict = repository.verdict(1)
    assert verdict["message"] == f"Heavy test runs: 0 ignored, 25 rows without a run: {', '.join(names[:3])}"
    assert len(verdict["message"]) <= 140
    assert verdict["reasons"]["no_run"]["count"] == 25
    assert len(verdict["reasons"]["no_run"]["first"]) == 20
    out = capsys.readouterr().out
    assert names[19] in out
    assert names[20] not in out
    assert "- and 5 more\n" in out


def test_many_reasons_become_one_number(repository: Repository) -> None:
    inventory = heavy.Inventory(ROOT, [], {})
    verdict = check.judge({}, heavy.load(ROOT), inventory, NOW)
    crowded = verdict._replace(problems={reason: ["x"] for reason in check.REASONS})
    text = check.message(crowded)
    assert text.startswith(f"Heavy test runs: 0 ignored, {len(check.REASONS)} problems, 1 failed: x, x")
    assert len(text) <= 140


HEAD = ",".join(results.HEADER)


@pytest.mark.parametrize(
    ("table", "text"),
    [
        (f"run,result\n{ONE},pass\n", "the first line is not"),
        (f"{HEAD}\n{ONE},{FRESH},{RUN}\n{ONE},{FRESH},{RUN}\n", "a row twice"),
        (f"{HEAD}\n{ONE},{FRESH},{RUN},,more\n", "line 2: 7 columns instead of 6"),
        (f"{HEAD}\n{ONE},{FRESH},{RUN}\n\n", "the blank lines"),
        (f"{HEAD}\n{ONE},{FRESH},{RUN}\n\n\n{GROUP},{FRESH},{RUN}\n", "the blank lines"),
        (f"{HEAD}\r\n{ONE},{FRESH},{RUN}\r\n", "the line ends"),
    ],
)
def test_a_result_file_out_of_its_form_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], table: str, text: str
) -> None:
    repository.check()
    repository.write(RESULTS, table)
    capsys.readouterr()
    target = repository.out / "verdict.json"
    assert check.main([], repository.root, NOW) == 2
    assert check.main(["--json", str(target)], repository.root, NOW) == 2
    verdict = json.loads(target.read_text(encoding="utf-8"))
    assert capsys.readouterr().out == f"{verdict['message']}\n" * 2
    assert verdict["verdict"] == "error"
    assert verdict["message"].startswith("Not judged: ")
    assert text in verdict["message"]
    assert len(verdict["message"]) <= 140


@pytest.mark.parametrize(("run", "code"), [(f"{FRESH},{RUN}", 0), (NEVER_RAN, 1)])
def test_a_file_with_a_blank_line_between_its_rows_is_judged_as_one_without(
    repository: Repository, capsys: pytest.CaptureFixture[str], run: str, code: int
) -> None:
    repository.rows[ONE] = run
    assert repository.check() == code
    dense = capsys.readouterr().out
    head, *rows = (repository.root / RESULTS).read_text(encoding="utf-8").splitlines(keepends=True)
    assert len(rows) == len(ROWS)
    repository.write(RESULTS, head + "\n".join(rows))
    assert check.main([], repository.root, NOW) == code
    assert capsys.readouterr().out == dense


def test_a_file_the_system_refuses_is_not_judged(repository: Repository, capsys: pytest.CaptureFixture[str]) -> None:
    (repository.out / "directory").mkdir()
    assert repository.check("--json", str(repository.out / "directory")) == 2
    shown = capsys.readouterr()
    assert shown.out.startswith("Not judged: [Errno ")
    assert shown.out.count("\n") == 1
    assert "directory not written: " in shown.err


def test_the_result_file_is_never_written_over(repository: Repository, capsys: pytest.CaptureFixture[str]) -> None:
    table = repository.root / RESULTS
    repository.save()
    text = table.read_bytes()
    for target in (table, repository.root / "docs" / ".." / RESULTS):
        assert check.main(["--json", str(target)], repository.root, NOW) == 2
        assert capsys.readouterr().out.startswith("Not judged: --json never writes the result file itself: ")
        assert table.read_bytes() == text


def test_an_open_file_of_a_process_is_written_and_not_deleted(repository: Repository) -> None:
    """`/dev/stdout` with its output in a file leads through `/proc` to a regular one."""
    link = repository.out / "stdout"
    with (repository.out / "file").open("w", encoding="utf-8") as opened:
        for place in (f"/proc/self/fd/{opened.fileno()}", f"/dev/fd/{opened.fileno()}"):
            assert repository.check("--json", place) == 0
        link.symlink_to(f"/proc/self/fd/{opened.fileno()}")
        assert repository.check("--json", str(link)) == 0
    assert link.is_symlink()
    assert json.loads((repository.out / "file").read_text(encoding="utf-8"))["verdict"] == "passed"


def files_of(root: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    ("name", "what"),
    [
        ("tests/platform/heavy-suites.json", "a file the check reads"),
        ("tests/light.json", "a file the check reads"),
        ("tests/test_a.py", "a file the check reads"),
        ("web/tests/unit.test.ts", "a file the check reads"),
        ("notes/any.txt", "a file of the repository"),
    ],
)
@pytest.mark.parametrize("linked", [False, True])
def test_no_file_of_the_repository_is_deleted_or_written_over(
    repository: Repository, capsys: pytest.CaptureFixture[str], *, name: str, what: str, linked: bool
) -> None:
    repository.write("notes/any.txt", "text")
    repository.check()
    target = repository.root / name
    if linked:
        target = repository.out / "link"
        target.symlink_to(repository.root / name)
    before = files_of(repository.root)
    capsys.readouterr()
    assert check.main(["--json", str(target)], repository.root, NOW) == 2
    line = f"Not judged: --json never writes {what}: {target}"
    assert capsys.readouterr().out == f"{line[:140]}\n"
    assert files_of(repository.root) == before
    assert target.is_symlink() == linked


def test_a_file_the_check_reads_through_a_link_and_a_broken_definition_stay(repository: Repository) -> None:
    light, definition = repository.out / "light.json", repository.root / "tests/platform/heavy-suites.json"
    (repository.root / "tests/light.json").rename(light)
    (repository.root / "tests/light.json").symlink_to(light)
    text = light.read_bytes()
    assert repository.check("--json", str(light)) == 2
    assert light.read_bytes() == text
    definition.write_text("{", encoding="utf-8")
    assert check.main(["--json", str(definition)], repository.root, NOW) == 2
    assert definition.read_text(encoding="utf-8") == "{"
    definition.unlink()
    assert check.main(["--json", str(definition)], repository.root, NOW) == 2
    assert not definition.exists()


def test_a_new_file_in_the_repository_is_written(repository: Repository) -> None:
    assert repository.check("--json", str(repository.root / "new.json")) == 0
    assert json.loads((repository.root / "new.json").read_text(encoding="utf-8"))["verdict"] == "passed"


def test_the_verdict_of_an_earlier_run_in_the_repository_does_not_stay(repository: Repository) -> None:
    target = repository.root / "new.json"
    assert repository.check("--json", str(target)) == 0
    repository.rows[ONE] = f"{FRESH},1.000,4,fail"
    assert repository.check("--json", str(target)) == 1
    assert json.loads(target.read_text(encoding="utf-8"))["verdict"] != "passed"
    repository.write("tests/platform/heavy-suites.json", "{")
    assert check.main(["--json", str(target)], repository.root, NOW) == 2
    assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "error"
    # any other JSON of the repository is no verdict and stays
    for text in ('{"schema": "other/v1"}', '["heavy-results-check/v1"]', '{"schema": "heavy-results-check/v1"'):
        target.write_text(text, encoding="utf-8")
        assert repository.check("--json", str(target)) == 2
        assert target.read_text(encoding="utf-8") == text


def test_the_option_is_held_against_the_own_repository_also_with_a_commit(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--commit` judges other files, and the result file of the checkout is still never written over."""
    options, table = ["--commit", repository.commit(), "--url", repository.root.as_uri()], repository.root / RESULTS
    text, target = table.read_bytes(), repository.out / "verdict.json"
    assert check.main([*options, "--json", str(table)], repository.root, NOW) == 2
    assert capsys.readouterr().out.startswith("Not judged: --json never writes the result file itself: ")
    assert table.read_bytes() == text
    target.write_text("of an earlier run", encoding="utf-8")
    assert check.main([*options, "--json", str(target)], repository.root, NOW) == 0
    assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "passed"


def test_a_missing_result_file_is_not_judged(repository: Repository) -> None:
    repository.check()
    (repository.root / RESULTS).unlink()
    assert check.main([], repository.root) == 2


def test_a_commit_is_judged_by_its_own_files(repository: Repository, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The gate and the manual check judge the head they name, whatever their own checkout holds."""
    passed = repository.commit()
    repository.rows[ONE] = f"{FRESH},{RUN[:-4]}fail"
    failed = repository.commit()
    elsewhere, url = tmp_path_factory.mktemp("elsewhere"), repository.root.as_uri()
    # an entry beside the file counts as well (ADR-3245), a newer one over the row of the file
    entry = f"{RESULTS.removesuffix('.csv')}/20261224T110000Z-0011aabb.csv"
    repository.write(entry, f"0011aabb,2026-12-24T10:59:00Z,1.000,4,pass,,{ONE}\n")
    renewed = repository.commit()
    repository.write(entry, "of another form\n")
    unreadable = repository.commit()
    for commit, code in ((passed, 0), (failed, 1), (renewed, 0), (unreadable, 2)):
        assert check.main(["--commit", commit, "--url", url], elsewhere, NOW) == code
    assert list(elsewhere.iterdir()) == []


IN_PROCESSES = """
import importlib.util, os, struct, sys
spec = importlib.util.spec_from_file_location("check", sys.argv[1])
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
started, real = [], check.heavy.started
check.heavy.started = lambda *args: started.append(args) or real(*args)
def half(pipe, answer):
    os.write(pipe.fileno(), struct.pack("!i", 1000) + b"half")
    os._exit(1)
if "HALF_AN_ANSWER" in os.environ:
    check.heavy.Connection.send = half
code = check.main(sys.argv[3:], processes=int(sys.argv[2]))
print("started", len(started), file=sys.stderr)
sys.exit(code)
"""
"""The check with a number of processes, and how many it started; with `HALF_AN_ANSWER` each of them ends while it sends
its answer. It runs as a program of its own: a test run has threads, and a copy of a process with threads may hang."""


@pytest.mark.parametrize(
    ("file", "source", "code", "half"),
    [
        ("tests/test_a.py", FILES["tests/test_a.py"], 0, False),
        ("tests/test_a.py", FILES["tests/test_a.py"], 0, True),
        ("tests/many/test_120.py", "def test_(:\n", 1, False),
        (
            "tests/many/test_121.py",
            "from shared import TestB\nclass TestB(TestB):\n    def test_two(self): ...\n",
            2,
            False,
        ),
    ],
    ids=["all-readable", "processes-that-break-within-their-answer", "a-file-not-readable", "a-process-that-breaks"],
)
def test_several_processes_give_the_verdict_of_one(
    repository: Repository, file: str, source: str, code: int, half: bool
) -> None:
    """Release #4093: one process alone read the tests for 8 s of the 32 s the release gate has."""
    env = {**os.environ, **({"HALF_AN_ANSWER": "1"} if half else {})}
    for number in range(heavy.MANY):
        repository.write(f"tests/many/test_{number}.py", f"def test_{number}(): ...\n")
    repository.write(file, source)
    # a pattern of a computed title comes back from the other processes as well
    repository.write("web/e2e/page-two.spec.ts", "test(`shows ${name}`, async () => {});\n")
    fresh = f"{datetime.now(UTC) - timedelta(hours=1):%Y-%m-%dT%H:%M:%SZ}"
    repository.rows = dict.fromkeys(ROWS, f"{fresh},{RUN}")
    options = ["--commit", repository.commit(), "--url", repository.root.as_uri()]
    verdicts = []
    for processes in (1, 3):
        target = repository.out / f"{processes}.json"
        call = [sys.executable, "-I", "-c", IN_PROCESSES, str(SCRIPT), str(processes), *options, "--json", str(target)]
        done = subprocess.run(call, check=False, capture_output=True, text=True, timeout=60, env=env)
        assert done.returncode == code, done.stderr
        assert done.stderr == f"started {processes - 1}\n"
        verdicts.append({**json.loads(target.read_text(encoding="utf-8")), "now": ""})
    assert verdicts[0] == verdicts[1]


KILLED = """
import importlib.util, os, pathlib, sys
spec = importlib.util.spec_from_file_location("heavy", sys.argv[1])
heavy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(heavy)
root = pathlib.Path(sys.argv[2])
files, others = list(heavy.sources(root, heavy.load(root))), []
for number in range(2):
    others.append(heavy.started(root, files[number::2], [answer for _process, answer in others]))
os.kill(os.getpid(), 9)
"""


def test_the_processes_end_when_the_one_that_reads_them_is_killed(repository: Repository) -> None:
    """Their answers are longer than a pipe holds. They keep the output open while they run, so its end is theirs."""
    names = "".join(f"def test_{'long' * 10}_{number}(): ...\n" for number in range(100))
    for number in range(40):
        repository.write(f"tests/many/test_{number}.py", names)
    repository.save()
    script = SCRIPT.with_name("heavy_tests.py")
    call = [sys.executable, "-I", "-c", KILLED, str(script), str(repository.root)]
    assert subprocess.run(call, check=False, capture_output=True, timeout=30).returncode == -9


def test_a_file_of_two_kinds_has_the_tests_of_both(repository: Repository) -> None:
    repository.definition["discovery"]["playwright"] = {"root": "web/tests/", "files": ["*.test.ts"]}
    repository.write("web/tests/unit.test.ts", "it(`adds ${name}`, () => {});\n")
    repository.save()
    found = heavy.tests_of(repository.root, heavy.load(repository.root)).tests
    assert [test.pattern is None for test in found if test.name.startswith("web/tests/")] == [True, False]


def test_one_request_brings_every_file(repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every request of its own costs the release gate GitHub's answer, so the roots of the committed definition are
    asked for together."""
    roots = {f"/{place.root}" for place in heavy.load(ROOT).discovery.values()}
    calls: list[list[str]] = []

    def run(command: list[str], **options: Any) -> object:
        calls.append(command[3:])
        return subprocess.run(command, check=options.pop("check"), **options)

    monkeypatch.setattr(check, "subprocess", SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError))
    commit = repository.commit()
    assert check.main(["--commit", commit, "--url", repository.root.as_uri()], repository.root, NOW) == 0
    [first] = [call for call in calls if call[:2] == ["sparse-checkout", "set"]]
    assert roots <= set(first)


def test_all_calls_of_git_share_one_deadline(repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second passes with every call, and each one gets only what the calls before it left."""
    commit = repository.commit()
    given: list[float] = []

    def run(command: list[str], *, timeout: float, **options: Any) -> object:
        given.append(timeout)
        return subprocess.run(command, check=options.pop("check"), timeout=60, **options)

    monkeypatch.setattr(check, "time", SimpleNamespace(monotonic=lambda: float(len(given))))
    monkeypatch.setattr(check, "subprocess", SimpleNamespace(run=run, SubprocessError=subprocess.SubprocessError))
    assert check.main(["--commit", commit, "--url", repository.root.as_uri()], repository.root, NOW) == 0
    assert len(given) > 1
    assert given == [check.GIT_SECONDS - number for number in range(len(given))]


def test_a_link_in_a_commit_is_read_as_its_text(repository: Repository) -> None:
    """A commit cannot point the check at a file of the machine that judges it."""
    outside = repository.root.parent / f"{repository.root.name}-results.csv"
    repository.save()
    outside.write_text((repository.root / RESULTS).read_text(encoding="utf-8"), encoding="utf-8")
    repository.commit()
    (repository.root / RESULTS).unlink()
    (repository.root / RESULTS).symlink_to(outside)
    repository.git("add", "--all")
    repository.git("commit", "--quiet", "--message", "link")
    commit = repository.git("rev-parse", "HEAD")
    assert check.main(["--commit", commit, "--url", repository.root.as_uri()], repository.root, NOW) == 2


@pytest.mark.parametrize(
    ("commit", "text"),
    [
        ("HEAD", "the commit is no full lower-case SHA"),
        ("A" * 40, "the commit is no full lower-case SHA"),
        ("a" * 39, "the commit is no full lower-case SHA"),
        ("--upload-pack=touch x", "the commit is no full lower-case SHA"),
        ("0" * 40, "commit 00000000 could not be fetched (CalledProcessError)"),
    ],
)
def test_a_commit_that_cannot_be_read_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], commit: str, text: str
) -> None:
    repository.commit()
    target = repository.root.parent / f"{repository.root.name}.json"
    options = [f"--commit={commit}", "--url", repository.root.as_uri(), "--json", str(target)]
    assert check.main(options, repository.root, NOW) == 2
    assert capsys.readouterr().out == f"Not judged: {text}\n"
    assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "error"


def test_a_fetch_without_an_end_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = repository.commit()
    monkeypatch.setattr(check, "GIT_SECONDS", 0)
    assert check.main(["--commit", commit, "--url", repository.root.as_uri()], repository.root, NOW) == 2
    assert capsys.readouterr().out == f"Not judged: commit {commit[:8]} could not be fetched (TimeoutExpired)\n"


def test_a_commit_without_the_definition_is_not_judged_and_names_no_directory(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.commit()
    repository.git("rm", "--quiet", "tests/platform/heavy-suites.json")
    repository.git("commit", "--quiet", "--message", "no definition")
    commit = repository.git("rev-parse", "HEAD")
    assert check.main(["--commit", commit, "--url", repository.root.as_uri()], repository.root, NOW) == 2
    out = capsys.readouterr().out
    assert out.endswith("No such file or directory: 'tests/platform/heavy-suites.json'\n")


Change = Callable[[dict[str, Any]], object]


@pytest.mark.parametrize(
    ("change", "text"),
    [
        (lambda data: data.update(schema="v0"), "schema 'v0'"),
        (lambda data: data.pop("skipped"), "KeyError: 'skipped'"),
        (lambda data: data.update(discovery=[]), "AttributeError"),
        (lambda data: data["skipped"][0].update(reason=" "), "an entry of tests has no reason"),
        (lambda data: data["skipped"].append(data["skipped"][0]), "is named twice"),
        (lambda data: data["skipped"][0].update(tests=[]), "tests is no non-empty list"),
        (lambda data: data["runs"][0].update(paths="tests/"), "paths of unit/one is no non-empty list"),
        (lambda data: data["runs"][0].update(paths=[]), "unit/one: a run has either paths or a job"),
        (lambda data: data["runs"][4].update(paths=["x"]), "web e2e/merge: a run has either paths or a job"),
        (lambda data: data["runs"][1].update(paths=["tests/"]), "tests/ is the path of two runs"),
        (lambda data: data["runs"][0].update(kind="go"), "unit/one: no kind 'go'"),
        (lambda data: data["runs"][0].pop("kind"), "KeyError: 'kind'"),
        (lambda data: data.update(runs=[]), "the runs have no names of their own"),
        (lambda data: data["runs"].append(data["runs"][4]), "the runs have no names of their own"),
        (lambda data: data["runs"][0].update(name="light"), "the runs have no names of their own"),
        (lambda data: data["runs"][0].update(name="outside"), "the runs have no names of their own"),
        (lambda data: data["runs"].append({**data["runs"][4], "name": "again"}), "a job is two runs"),
        (lambda data: data["kinds"].append(data["kinds"][0]), "two kinds have one name"),
        (lambda data: data["kinds"][0].update(suite="gone"), "pytest: no suite 'gone'"),
        (lambda data: data["kinds"][0].update(commands=[]), "commands of pytest is no non-empty list"),
        (lambda data: data["kinds"][0].update(needs="A"), "needs of pytest is no non-empty list"),
        (lambda data: data.update(code={"src/": []}), "code of src/ is no non-empty list"),
        # a reserve would shorten the owner's limit
        (lambda data: data.update(margin_minutes=720), "the definition has the unknown key 'margin_minutes'"),
        (lambda data: data.update(max_age_hours=0), "max_age_hours is more than 8784 or less than 1"),
        (lambda data: data.update(max_age_hours=-1), "max_age_hours is more than 8784 or less than 1"),
        (lambda data: data["suites"].append(data["suites"][0]), "two suites have one name"),
        (lambda data: data["discovery"].pop("pytest"), "pytest: no discovery 'pytest'"),
        (lambda data: data["kinds"][0].update(discovery="go"), "pytest: no discovery 'go'"),
        (lambda data: data["skipped"][0]["tests"].append("job::a/b"), "job::a/b is a job, and no job is a listed skip"),
        (lambda data: data.update(max_age=1), "the definition has the unknown key 'max_age'"),
        (lambda data: data["suites"][0].update(job=[]), "a suite has the unknown key 'job'"),
        (lambda data: data["kinds"][0].update(job_name=""), "a kind has the unknown key 'job_name'"),
        (lambda data: data["runs"][0].update(path=""), "a run has the unknown key 'path'"),
        (lambda data: data["discovery"]["pytest"].update(file=[]), "a discovery has the unknown key 'file'"),
        (lambda data: data["light"].update(row=[]), "light has the unknown key 'row'"),
        (lambda data: data["outside"][0].update(why=""), "outside has the unknown key 'why'"),
        (lambda data: data["skipped"][0].update(why=""), "skipped has the unknown key 'why'"),
        (lambda data: data.update(max_age_hours=10**9), "max_age_hours is more than 8784"),
        (lambda data: data.update(max_age_hours=1e9), "max_age_hours is no whole number"),
        (lambda data: data.update(max_age_hours="72"), "max_age_hours is no whole number"),
    ],
)
def test_a_definition_out_of_its_form_is_refused(repository: Repository, change: Change, text: str) -> None:
    change(repository.definition)
    assert repository.check() == 2
    with pytest.raises(heavy.DefinitionError, match=re.escape(text)):
        heavy.load(repository.root)


@pytest.mark.parametrize(
    ("name", "old", "new", "key"),
    [
        ("heavy-suites.json", '"max_age_hours": 72', '"max_age_hours": 72, "max_age_hours": 8000', "max_age_hours"),
        ("heavy-suites.json", '"check": null', '"check": null, "check": null', "check"),
        ("heavy-suites.json", '"root": "tests/"', '"root": "tests/", "root": "web/"', "root"),
        ("heavy-suites.json", '"reason": "needs', '"reason": "x", "reason": "needs', "reason"),
        ("tests/light.json", '"web": [', '"web": ["tests/a.test.ts"], "web": [', "web"),
    ],
)
def test_a_key_written_twice_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], *, name: str, old: str, new: str, key: str
) -> None:
    assert repository.check() == 0
    path = repository.root / (name if name == "tests/light.json" else f"tests/platform/{name}")
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    capsys.readouterr()
    assert check.main([], repository.root, NOW) == 2
    assert f"the key {key!r} is written twice" in capsys.readouterr().out


def test_a_definition_nested_too_deep_is_not_judged(repository: Repository) -> None:
    repository.check()
    repository.write("tests/platform/heavy-suites.json", "[" * 200_000)
    assert check.main([], repository.root, NOW) == 2


def test_a_test_belongs_to_the_run_with_the_longest_path_and_a_light_one_to_none(repository: Repository) -> None:
    runs = repository.definition["runs"]
    runs[2]["paths"] = ["tests/deep/", "tests/test_a*", "tests/test_a.py::test_one"]
    runs[1]["paths"] = ["tests/test_a.py", "tests/test_ab*"]
    repository.write("tests/light.json", '{"platform": ["tests/test_a.py::TestGroup"], "web": ["tests/light.test.ts"]}')
    repository.save()
    loaded = heavy.load(repository.root)
    tests = {
        "tests/test_b.py::test_a": ONE,
        "tests/deep/test_b.py::test_a": UNITS,
        "tests/deeper.py::test_a": ONE,
        A: UNITS,
        "tests/test_a.py::test_other": GROUP,
        "tests/test_a.pyx::test_a": UNITS,
        "tests/test_a_b.py::test_a": UNITS,
        "tests/test_abc.py::test_a": GROUP,
        B: "light",
        "web/tests/light.test.ts > a::b > c": "light",
        "web/tests/dark.test.ts > a": None,
        "web/e2e/page.spec.ts > page": PAGES,
        "web/e2e/other.spec.ts > page": None,
        "launcher/internal/a::TestA": "light",
        "job::platform-web-e2e/merge": MERGE,
        "job::unit/any": None,
        "other/a.spec.ts > a": "outside",
    }
    assert {test: loaded.run_of(test) for test in tests} == tests


def test_the_commands_of_a_run_name_its_files_and_tests(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.write("tests/test_a b.py", "def test_b(): ...\n")
    repository.save()
    leave_out = "-p scripts.leave_out --leave-out=tests/test_a.py::TestGroup"  # the next run names it
    expected = {
        ONE: [
            f"pytest -n 4 {leave_out} 'tests/test_a b.py' tests/test_a.py",
            f"pytest -m timing {leave_out} 'tests/test_a b.py' tests/test_a.py",
        ],
        GROUP: ["pytest -n 4 tests/test_a.py::TestGroup", "pytest -m timing tests/test_a.py::TestGroup"],
        UNITS: ["cd web && npx vitest run tests/unit.test.ts"],
        PAGES: ["cd web && npx playwright test e2e/page.spec.ts"],
        MERGE: ["make merge"],
    }
    for name, commands in expected.items():
        assert heavy.main([name], repository.root) == 0
        assert capsys.readouterr().out.splitlines() == commands
    assert heavy.main([], repository.root) == 0
    assert capsys.readouterr().out.splitlines() == list(expected)
    assert heavy.main(["gone"], repository.root) == 1
    assert capsys.readouterr().err == "no run 'gone' in tests/platform/heavy-suites.json\n"


def test_the_reports_of_a_run_go_where_the_caller_says(repository: Repository) -> None:
    repository.definition["kinds"][1]["commands"] = ["R={out}/r.json npx vitest run {paths}"]
    repository.save()
    loaded = heavy.load(repository.root)
    inventory = heavy.tests_of(repository.root, loaded)
    assert heavy.commands(loaded, inventory, UNITS) == ["cd web && R=./r.json npx vitest run tests/unit.test.ts"]
    assert heavy.commands(loaded, inventory, UNITS, "/a b") == [
        "cd web && R='/a b'/r.json npx vitest run tests/unit.test.ts"
    ]


def test_a_change_touches_the_runs_of_its_test_files_and_of_its_topics(repository: Repository) -> None:
    repository.definition["runs"][0]["paths"] = ["tests/", "tests/deep/", "tests/sums/test_add*"]
    repository.definition["runs"][2]["paths"] = ["web/tests/", "web/tests/board*"]
    repository.definition["runs"][3]["paths"] = ["web/e2e/", "web/e2e/board*"]
    repository.definition["code"] = {
        "src/": ["tests/"],
        "web/src/": ["web/tests/"],
        "web/src/screens/": ["web/tests/", "web/e2e/"],
        "src/shared.py": ["tests/test_a.py"],
        "web/src/top.ts": ["web/tests/unit.test.ts", "web/e2e/page.spec.ts"],
    }
    repository.save()
    loaded = heavy.load(repository.root)
    for file, runs in {
        "src/shared.py": {ONE, GROUP},  # an entry of its own, whose test file holds the tests of two runs
        "web/src/top.ts": {UNITS, PAGES},
        "tests/test_new.py": {ONE},
        "tests/test_a.py": {ONE, GROUP},  # it holds the tests of two runs
        "web/tests/unit.test.ts": {UNITS},
        "tests/test_light.py": set(),
        "src/deep/any.py": {ONE},
        "src/sums/add_all.py": {ONE},
        "web/src/BoardRow.tsx": {UNITS},
        "web/src/screens/board/Row.tsx": {UNITS, PAGES},
        "docs/any.txt": set(),
        "src/deep/README.md": set(),
        "NOTES.md": set(),
    }.items():
        found = heavy.touched(loaded, [file])
        assert (set(found.runs), found.central) == (runs, []), file
    # what only the directory of all tests would hold, and what no entry names
    central = ["src/sums/test_helpers.txt", "src/any.py", "web/src/top.tsx", "tests/conftest.py", "pyproject.toml"]
    assert heavy.touched(loaded, central) == ({}, central)
    both = heavy.touched(loaded, ["src/deep/a.py", "tests/test_new.py"])
    assert both == ({ONE: ["src/deep/a.py", "tests/test_new.py"]}, [])


# The tests of the source.


def test_pytest_functions_and_classes() -> None:
    source = """
import unittest
from unittest import TestCase
test_ids = ["a", "b"]
test_url: str
def test_plain(): ...
async def test_async(): ...
def test_plain(): ...
def helper(): ...
value = 1
class Base(unittest.TestCase):
    def test_base(self): ...
class Child(Base):
    attribute = 1
    def test_child(self): ...
class Mixin:
    def test_mixed(self): ...
class TestBoth(Mixin, object):
    async def test_own(self): ...
class Direct(TestCase):
    def test_direct(self): ...
class Fake(other.Unknown):
    def close(self): ...
class Plain:
    class Inner:
        value = 1
    if value:
        def helper(self): ...
try:
    def helper():
        def test_inner(): ...
except ImportError:
    class Helper:
        def close(self): ...
"""
    assert [test.name for test in heavy.pytest_tests(source, "f.py")] == [
        "f.py::test_plain",
        "f.py::test_async",
        "f.py::Base::test_base",
        "f.py::Child::test_child",
        "f.py::Child::test_base",
        "f.py::TestBoth::test_own",
        "f.py::TestBoth::test_mixed",
        "f.py::Direct::test_direct",
    ]


@pytest.mark.parametrize(
    ("source", "names"),
    [
        ("describe('a', () => { it('b', f); });\ntest(\"c\", f);", ["a > b", "c"]),
        ("describe('a', () => {});\nit('b', f);", ["b"]),
        ("suite('a', () => test.skip('b', f));", ["a > b"]),
        ("test.describe.serial('a', () => {\n  test('b', f);\n});", ["a > b"]),
        ("it('it\\'s', f); it('a' + /* why */ \"b\" // so\n + `c`, f);", ["it's", "abc"]),
        ("it.each([[1, ')']])('n %i', f);", ["n %i"]),
        ("it.each`a|b\n${1}|${{ a: '}' }}`('t $a', f);", ["t $a"]),
        ("it.each<Row<string>>([1])('typed', f); it.runIf(x)('when', f);", ["typed", "when"]),
        ("it<Context>('generic', f);", ["generic"]),
        ("it(`t ${a} \\` ${`n ${b}`}`, f);", ["t ${a} ` ${`n ${b}`}"]),
        ("// it('no', f)\n/* it('no', f) */ const s = \"it('no', f)\"; it('yes', f);", ["yes"]),
        ("const r = /it('no', f)[/'\"]\\//g; it('yes', f);", ["yes"]),
        ("function f() { return /'/.exec(a / b / c); }\nit('yes', f);", ["yes"]),
        ("const a = <b title=\"x\" />; const c = <i>don't</i>;\nit('yes', f);", ["yes"]),
        ("test.step('no', f); test.use({ a: 1 }); a.test('no'); const test = it; it('yes', f); // end", ["yes"]),
        ("test('a', () => { test.skip(phone, 'why'); test.fail(); });", ["a"]),
        ("test.describe('a', () => { test.skip(phone, 'why'); test('b', f); });", ["a > b"]),
        ("it('a', () => { const test = (state) => state; test('no'); }); it('b', f);", ["a", "b"]),
        ("const a = x) + 1; it('yes', f);", ["yes"]),
        ("const b = 1; it('yes', f); /* open", ["yes"]),
        ("test('a', () => { test.skip(phone, 'why'); test.step('no', f); test.info(); });", ["a"]),
        ("test.skip(({ phone, wide }) => phone || wide, 'why'); test.fail(); test('b', f);", ["b"]),
        ("describe.skip(name, () => { it('b', f); });", ["name > b"]),
        ("tester.it = it; tester.itOnly = it.only; const info = test.info(); info('no', f); it('yes', f);", ["yes"]),
        ("const wide = test.extend({ a: 1 }); wide.use({ a: 2 }); it('yes', f);", ["yes"]),
        ("suite.runAll(); makeIt(1, 2); submitTest('one'); it('yes', f);", ["yes"]),
        ("import { it } from 'vitest';\nrows.map((test) => f(test)); it('yes', f);", ["yes"]),
        ("const row = { test: 1, it: 2 }; let run: typeof it; it('yes', f);", ["yes"]),
        ("const test = mergeTests(a, b); test('yes', f);", ["yes"]),
        ("const a = <i>don't</i>; it('yes', f);", ["yes"]),
        ("import {it} from'./a'; it('yes', () => {}); const r = 1/2;", ["yes"]),
        ("import'./a'; it('yes', () => {}); const r = 1/2;", ["yes"]),
        ("const a = /x/.test('it'); b.test(`it('no', f)`); it('yes', f);", ["yes"]),
    ],
)
def test_the_titles_of_vitest_and_playwright(source: str, names: list[str]) -> None:
    assert [" > ".join(title.text for title in titles) for titles in heavy.scan(source)] == names


@pytest.mark.parametrize(
    ("source", "text"),
    [
        ("const a = 1;\nit('a', () => {", "line 2: a bracket without an end"),
        ("\nconst a = `x ${1}", "line 2: a template without an end"),
        ("const a = `x ${f(1`", "line 1: a template without an end"),
        ("const a = `${(1", "line 1: a bracket without an end"),
        ("const a = `\n  it('lost', f);\n`;", "line 2: a test inside of a string or comment"),
        ("it.each(table)\nconst b = 1;", "line 1: a test without a title"),
        ("\nconst a = (1];", "line 2: a bracket that closes another one"),
        ("it('a', () => {\n  test('b', f); });", "line 2: a test inside of a test"),
        ("\nit.skip(name, f);", "line 2: a skipped or single test with a computed title"),
    ],
)
def test_a_file_whose_tests_are_not_certain_is_refused(source: str, text: str) -> None:
    with pytest.raises(heavy.SourceError, match=re.escape(text)):
        list(heavy.scan(source))


def test_a_title_the_source_does_not_spell_is_a_pattern() -> None:
    source = "describe('g (1)', () => { it(check.name, f); it('a' + b, f); it(['x'][0], f); it('x'.trim(), f); });"
    first, second, third, fourth = heavy.vitest_tests(source, "f.test.ts")
    assert (first.name, first.stand_in) == ("f.test.ts > g (1) > <check>", "f.test.ts > g (1) > check")
    assert first.pattern.fullmatch("f.test.ts > g (1) > any > name")
    assert not first.pattern.fullmatch("f.test.ts > g 1 > any")
    assert [second.name, third.name, fourth.name] == ["f.test.ts > g (1) > <>"] * 3
    (spelled,) = heavy.vitest_tests("it(`in ${lang}`, f);", "f.test.ts")
    assert spelled == heavy.Found("f.test.ts > in ${lang}")
    (page,) = heavy.playwright_tests("test(`in ${lang} (%s)`, f);", "f.spec.ts")
    assert (page.name, page.stand_in) == ("f.spec.ts > in ${lang} (%s)", "")
    assert page.pattern.fullmatch("f.spec.ts > in de (%s)")
    assert not page.pattern.fullmatch("f.spec.ts > on de (%s)")
    assert list(heavy.playwright_tests("test('plain', f);", "f.spec.ts")) == [heavy.Found("f.spec.ts > plain")]


# The definition and the repository.


def test_the_definition_asks_for_a_run_of_the_last_72_hours(committed: Any) -> None:
    """The age is the owner's decision; another one is no edit of a file by the way."""
    assert committed.max_age_hours == 72


@pytest.fixture(scope="module")
def committed() -> Any:
    return heavy.load(ROOT)


def files_found(committed: Any) -> dict[str, str]:
    """Every test file of the repository with the kind of its discovery."""
    return {path.relative_to(ROOT).as_posix(): kind for kind, path in heavy.sources(ROOT, committed)}


def test_the_committed_file_has_one_row_per_run(committed: Any) -> None:
    text = results.RESULTS.read_text(encoding="utf-8")
    rows = results.table(text)
    # a run comes and goes with an entry, and the file gets its line with the next measuring run (ADR-3245)
    assert sorted(results.held(results.RESULTS)) == sorted(run.name for run in committed.runs)
    assert results.text_of(rows, every=results.times.full(text, results.HEADER)) == text, (
        "one blank line between two rows, none elsewhere"
    )


def test_every_test_file_belongs_to_a_run_of_its_kind_or_is_light(committed: Any) -> None:
    """The names inside of the pytest files stay unread here: the light job has no seconds for 2000 syntax trees."""
    kinds = {run.name: committed.kinds[run.kind] for run in committed.runs}
    files = files_found(committed)
    claims = {file: committed.run_of(file) for file in files}
    assert [file for file, name in claims.items() if name is None] == []
    wrong = {file: name for file, name in claims.items() if name in kinds and kinds[name].discovery != files[file]}
    assert wrong == {}


def test_every_path_of_a_run_names_something(committed: Any) -> None:
    """A path that a renamed directory left behind would move its tests to another run unseen."""
    files = files_found(committed)
    lost = [
        path
        for run in committed.runs
        for path in run.paths
        if not any(file.startswith(path.rstrip("*").partition("::")[0]) for file in files)
    ]
    assert lost == []


def test_the_topics_of_the_code_name_directories_that_exist(committed: Any) -> None:
    topics = {source: tests for source, tests in committed.code.items() if source.endswith("/")}
    named = [path for source, tests in topics.items() for path in (source, *tests)]
    assert [path for path in named if not path.endswith("/") or not (ROOT / path).is_dir()] == []
    packages = {f"src/{path.name}/" for path in (ROOT / "src").glob("agent_*") if (path / "__init__.py").is_file()}
    assert packages <= committed.code.keys()


QUOTED = re.compile(r"""["'`]([^"'`\n]+)["'`]""")
PYTHON_IMPORT = re.compile(
    r"""(?:^|(?<!: )["';])[ \t]*"""
    r"(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n]*)|import[ \t]+([\w., \t]+))",
    re.M,
)
"""Also at the start of a text, the code of a program a test starts, but not after `: `: that is the content of an
example file (`{"src/agent_x/y.py": "import agent_x.z"}`)."""


def named_modules(file: str, text: str) -> set[str]:
    """What a test file names of other files, as paths without an ending: its imports, wherever they stand in it, and
    its texts that spell a module (`monkeypatch.setattr("agent_x.y.LIMIT", ...)`, `vi.mock("../x")`). The path of
    a source file in a text (`src/agent_guest/ogg.py`) is mostly an example of a changed file, so it does not count."""
    here = file.rpartition("/")[0]
    if not file.endswith(".py"):
        paths = [path for path in QUOTED.findall(text) if path.startswith(".")]
        return {re.sub(r"\.[jt]sx?$", "", os.path.normpath(f"{here}/{path}")) for path in paths}
    found: set[str] = set()
    for source, names, modules in PYTHON_IMPORT.findall(text):
        for module in modules.split(","):
            found.add(module.split(" as ")[0].strip().replace(".", "/"))
        dots = len(source) - len(source.lstrip("."))
        base = source.lstrip(".").replace(".", "/")
        if dots:
            base = "/".join(filter(None, [*here.split("/")[: len(here.split("/")) - dots + 1], base]))
        found.add(base)
        for name in re.sub(r"#[^\n]*|[()]", "", names).split(","):
            if word := re.match(r"\s*(\w+)", name):
                found.add(f"{base}/{word[1]}")
    for spelled in re.findall(r"""(?<!== )"([^"\n]+)"|'([^'\n]+)'""", text):
        for module in re.findall(r"^agent_\w+(?:\.\w+)+", "".join(spelled)):
            parts = module.split(".")
            found.update("/".join(parts[:end]) for end in range(2, len(parts) + 1))
    return found


SHARED = 5
"""The most runs that import a source file with an entry of its own; a file of more is shared and central (ADR-2663)."""


def without_topic(root: Path, definition: Any) -> list[str]:
    """The central source files that have a test of the same path and name: it lies in a run by its directory alone."""
    found = []
    for top in (source for source in definition.code if source.endswith("/")):
        for path in (root / top).rglob("*"):
            file = path.relative_to(root).as_posix()
            owner = max((other for other in definition.code if other[-1] == "/" and file.startswith(other)), key=len)
            if path.suffix not in (".py", ".ts", ".tsx") or owner != top or file in definition.code:
                continue
            tests = [f"{tests}{heavy.mirrored(file.removeprefix(top))}" for tests in definition.code[top]]
            if any((root / test).is_file() or (root / f"{test}x").is_file() for test in tests):
                found.append(file)
    central: list[str] = heavy.touched(definition, found).central
    return central


def misplaced(root: Path, definition: Any) -> list[str]:
    """What the entries of `code` for single source files say other than the imports of the tests do, and the files that
    lack an entry: those `without_topic` that at least one run imports and at most `SHARED` do.

    A test file imports a source file itself, through a file beside the tests that it imports, or through a
    `conftest.py` above it. That a source file imports another one does not count, as for a topic."""
    entries = {source: tests for source, tests in definition.code.items() if not source.endswith("/")}
    bare = without_topic(root, definition)
    sources = {
        source.removeprefix("src/").rpartition(".")[0].removesuffix("/__init__").removesuffix("/index"): source
        for source in (*entries, *bare)
    }
    names: dict[str, set[str]] = {}
    for top in ("tests", "web/tests", "web/e2e"):
        for path in (root / top).rglob("*"):
            if path.suffix in (".py", ".ts", ".tsx"):
                file = path.relative_to(root).as_posix()
                names[file] = named_modules(file, path.read_text(encoding="utf-8"))
    helpers = {file.rpartition(".")[0].removesuffix("/__init__").removesuffix("/index"): file for file in names}
    steps: dict[str, set[str]] = {}
    for file, named in names.items():
        # pytest puts the directory of a test file on the path, so a helper beside it has no package
        beside = {f"{file.rpartition('/')[0]}/{name}" for name in named}
        steps[file] = {helpers[name] for name in named | beside if name in helpers}
    direct = {file: {sources[name] for name in named if name in sources} for file, named in names.items()}

    def imported(test: str) -> set[str]:
        above = [f"{folder.as_posix()}/conftest.py" for folder in Path(test).parents]
        seen: set[str] = set()
        left = [test, *(file for file in above if file in names)]
        while left:
            if (file := left.pop()) not in seen:
                seen.add(file)
                left.extend(steps[file])
        return {source for file in seen for source in direct[file]}

    patterns = [(place.root, pattern) for place in definition.discovery.values() for pattern in place.files]
    tests = [file for file in names if any(file.startswith(top) and Path(file).match(name) for top, name in patterns)]
    imports = {test: found for test in tests if (found := imported(test))}
    wrong = [f"{source}: no such file" for source in entries if not (root / source).is_file()]
    importers: dict[str, dict[str, str]] = {source: {} for source in (*entries, *bare)}
    """By source file, the first test file of each run that imports it."""
    for test in sorted(imports):
        holding = heavy.runs_of_file(definition, test)
        for source in imports[test]:
            for name in holding:
                importers[source].setdefault(name, test)
    for source, listed in entries.items():
        wrong += [f"{source}: {test} does not import it" for test in listed if source not in imports.get(test, ())]
        if len(importers[source]) > SHARED:
            wrong.append(f"{source}: {len(importers[source])} runs import it, more than {SHARED}, so it has no entry")
            continue
        runs = {name for test in listed for name in heavy.runs_of_file(definition, test)}
        missing = {name: test for name, test in importers[source].items() if name not in runs}
        wrong += [f"{source}: the run {name} is missing, its {test} imports it" for name, test in missing.items()]
    for source in bare:
        if 1 <= len(importers[source]) <= SHARED:
            wrong.append(f"{source}: no entry, for example {sorted(set(importers[source].values()))}")
    return sorted(wrong)


def test_a_source_file_with_an_entry_of_its_own_belongs_to_every_run_that_imports_it(committed: Any) -> None:
    """A run that starts to import such a file gets one of its test files into the entry. A new source file whose test
    lies in a run by its directory alone gets an entry; one that more than `SHARED` runs import has none."""
    assert misplaced(ROOT, committed) == []


def test_an_entry_other_than_the_imports_is_found(repository: Repository) -> None:
    files = {
        "src/agent_a/one.py": "",
        "src/agent_a/two.py": "",
        "web/src/top.ts": "",
        "tests/helper.py": "from agent_a import (\n    one,  # used below\n)\n",
        "tests/deep/conftest.py": "import agent_a.two as two\n",
        "tests/deep/test_deep.py": "def test_deep(): ...\n",
        "tests/test_a.py": FILES["tests/test_a.py"] + "from tests import helper\n",
        "tests/test_light.py": FILES["tests/test_light.py"] + "from agent_a import one, two\n",
        "web/tests/unit.test.ts": "import { top } from '../src/top';\n" + FILES["web/tests/unit.test.ts"],
    }
    for file, text in files.items():
        repository.write(file, text)
    repository.definition["runs"][0]["paths"] = ["tests/deep/"]
    repository.definition["runs"][1]["paths"] = ["tests/test_a.py"]
    right = {
        "src/agent_a/one.py": ["tests/test_a.py"],
        "src/agent_a/two.py": ["tests/deep/test_deep.py"],
        "web/src/top.ts": ["web/tests/unit.test.ts"],
    }

    def wrong(**changes: list[str]) -> list[str]:
        repository.definition["code"] = right | {f"src/agent_a/{name}.py": tests for name, tests in changes.items()}
        repository.save()
        return misplaced(repository.root, heavy.load(repository.root))

    assert wrong() == []
    assert wrong(one=["tests/deep/test_deep.py"]) == [
        "src/agent_a/one.py: tests/deep/test_deep.py does not import it",
        f"src/agent_a/one.py: the run {GROUP} is missing, its tests/test_a.py imports it",
    ]
    assert wrong(two=["tests/deep/test_deep.py", "tests/test_a.py"]) == [
        "src/agent_a/two.py: tests/test_a.py does not import it"
    ]
    assert wrong(gone=["tests/test_a.py"]) == [
        "src/agent_a/gone.py: no such file",
        "src/agent_a/gone.py: tests/test_a.py does not import it",
    ]
    deep = 'def test_deep(monkeypatch):\n    monkeypatch.setattr("agent_a.one.LIMIT", 1)\n'
    repository.write("tests/deep/test_deep.py", deep)
    assert wrong() == [f"src/agent_a/one.py: the run {ONE} is missing, its tests/deep/test_deep.py imports it"]


def test_a_missing_entry_and_one_of_a_shared_file_are_found(repository: Repository) -> None:
    names = ["c", "d", "e", "f"]
    repository.definition["runs"] += [
        {"name": f"unit/{name}", "kind": "pytest", "paths": [f"tests/{name}/"]} for name in names
    ]
    repository.definition["discovery"]["vitest"]["files"].append("*.test.tsx")
    topics = {"src/agent_a/": ["tests/"], "src/agent_a/c/": ["tests/c/"], "web/src/": ["web/tests/"]}
    files = {
        "src/agent_a/one.py": "",
        "src/agent_a/unused.py": "",
        "src/agent_a/untested.py": "",
        "src/agent_a/c/__init__.py": "",
        "src/agent_a/c/three.py": "",
        "web/src/TopRow.tsx": "",
        "tests/test_one.py": "from agent_a import one, untested\n",
        "tests/test_unused.py": "",
        "tests/c/test_three.py": "from agent_a.c import three\n",
        "web/tests/top-row.test.tsx": "import { TopRow } from '../src/TopRow';\n",
    }
    for file, text in files.items():
        repository.write(file, text)

    def wrong(entries: dict[str, list[str]]) -> list[str]:
        repository.definition["code"] = topics | entries
        repository.save()
        return misplaced(repository.root, heavy.load(repository.root))

    one, three, row = ("src/agent_a/one.py", "src/agent_a/c/three.py", "web/src/TopRow.tsx")
    right = {
        one: ["tests/test_one.py"],
        three: ["tests/c/test_three.py"],
        row: ["web/tests/top-row.test.tsx"],
    }
    # no run imports `unused`, and `untested` has no test of its own name: both stay central
    assert wrong(right) == []
    assert wrong({}) == [
        f"{three}: no entry, for example ['tests/c/test_three.py']",
        f"{one}: no entry, for example ['tests/test_one.py']",
        f"{row}: no entry, for example ['web/tests/top-row.test.tsx']",
    ]
    # with the run of `tests/`, five runs import it, then six
    for name in names:
        repository.write(f"tests/{name}/test_{name}.py", "from agent_a import one\n")
    five = [f"tests/{name}/test_{name}.py" for name in names]
    assert wrong(right | {one: [*right[one], *five]}) == []
    assert wrong({name: tests for name, tests in right.items() if name != one}) == [
        f"{one}: no entry, for example {sorted([*right[one], *five])}"
    ]
    repository.write("tests/test_a.py", FILES["tests/test_a.py"] + "from agent_a import one\n")
    assert wrong(right | {one: [*right[one], *five]}) == [
        f"{one}: 6 runs import it, more than {SHARED}, so it has no entry"
    ]
    assert wrong({name: tests for name, tests in right.items() if name != one}) == []


@pytest.mark.parametrize(
    ("file", "runs"),
    [
        ("src/agent_hub/tasks/query.py", {"hub/tasks: query"}),
        ("src/agent_hub/config.py", set()),
        ("src/agent_guest/ogg.py", {"guest/basics", "linux/guest"}),
        ("src/agent_runner/registry.py", set()),
        ("src/agent_runner/telegram/bot.py", {"runner/telegram"}),
        ("web/src/core/tasks/store.ts", {"web core/tasks"}),
        (
            "web/src/ui/screens/home/Home.tsx",
            {"web e2e devices/dashboard and home", "web e2e volume/home and overview"},
        ),
        # a pull request that adds a hub column owes the run that compares the columns with their map (ADR-046)
        ("src/agent_hub/db/migrations/20991231235959_a_new_column.sql", {"hub/crypto and db"}),
        ("tests/platform/hub/db/test_column_map.py", {"hub/crypto and db"}),
        ("pyproject.toml", set()),
    ],
)
def test_a_file_of_a_topic_touches_its_runs(committed: Any, file: str, runs: set[str]) -> None:
    found = heavy.touched(committed, [file])
    assert set(found.runs) == runs
    assert found.central == ([] if runs else [file])


def test_a_change_of_the_hand_off_touches_the_run_that_counts_its_statements(committed: Any) -> None:
    """These tests reach the hand-off through the webhook route and import nothing of it, so no entry of `code` can name
    them: they lie in the run of its topic (#4884 added a statement, and no run it touched held them)."""
    file = "tests/platform/hub/monitoring/test_github_webhooks_kinds_timing.py"
    counting = {
        f"{file}::test_the_relay_hands_on_with_the_hook_s_kind_from_its_one_read",
        f"{file}::test_the_relay_makes_no_hand_off_statement_for_an_app_hook",
    }
    source = (ROOT / file).read_text(encoding="utf-8")
    inventory = heavy.Inventory(ROOT, list(heavy.pytest_tests(source, file)), {})
    assert counting < {test.name for test in inventory.tests}
    [touched] = heavy.touched(committed, ["src/agent_hub/pulls/handoff.py"]).runs
    assert {committed.run_of(name) for name in counting} == {touched}
    [rest] = {committed.run_of(test.name) for test in inventory.tests if test.name not in counting}
    [command] = heavy.commands(committed, inventory, rest)
    assert [word for word in command.split() if word.startswith(file)] == [file]
    left_out = {word.removeprefix("--leave-out=") for word in command.split() if word.startswith("--leave-out=")}
    assert left_out == counting


def marked(source: str, marker: str) -> Callable[[str], bool]:
    """Whether a test of this pytest source, by its name without the file, has the marker."""
    body = ast.parse(source).body
    whole = any(isinstance(node, ast.Assign) and f"mark.{marker}" in ast.unparse(node) for node in body)
    own: set[str] = set()
    for node in body:
        members = node.body if isinstance(node, ast.ClassDef) else []
        for part in (node, *members):
            decorators = getattr(part, "decorator_list", [])
            if any(ast.unparse(decorator).startswith(f"pytest.mark.{marker}") for decorator in decorators):
                own.add(part.name if part is node else f"{node.name}::{part.name}")  # type: ignore[attr-defined]
    return lambda name: whole or name in own or name.partition("::")[0] in own


def test_a_test_with_a_marker_of_its_own_job_lies_in_a_run_of_that_kind(committed: Any) -> None:
    """The commands of the other kinds leave these markers out, so such a run would lack the test for ever."""
    kinds = {run.name: run.kind for run in committed.runs}
    for marker, kind_name in (("linux", "linux as root"), ("volume", "volume")):
        found = 0
        for file, discovery in files_found(committed).items():
            text = (ROOT / file).read_text(encoding="utf-8") if discovery == "pytest" else ""
            if f"pytest.mark.{marker}" not in text or committed.run_of(file) == heavy.LIGHT:
                continue
            has = marked(text, marker)
            for test in heavy.pytest_tests(text, file):
                expected = has(test.name.partition("::")[2])
                found += expected
                assert (kinds.get(committed.run_of(test.name)) == kind_name) == expected, test.name
        assert found


def test_every_web_test_file_is_readable(committed: Any) -> None:
    web = {kind: place for kind, place in committed.discovery.items() if kind != "pytest"}
    inventory = heavy.tests_of(ROOT, committed._replace(discovery=web))
    assert inventory.unreadable == {}
    tests = [test.name for test in inventory.tests if not test.name.startswith(heavy.JOB)]
    assert {committed.run_of(name) for name in tests} >= {
        run.name for run in committed.runs if run.paths and run.paths[0].startswith("web/")
    }


def test_the_fixtures_of_the_web_tests_are_named_test() -> None:
    """A test file is read for `it` and `test`, so a function made with `extend` in another file has such a name."""
    files = [path for top in ("web/tests", "web/e2e") for path in (ROOT / top).rglob("*.ts*")]
    texts = [path.read_text(encoding="utf-8") for path in files if path.is_file()]
    names = {name for text in texts for name in re.findall(r"([\w$]+)\s*=\s*[\w$.]+\.extend\s*[<(]", text)}
    assert names == {"test"}


def test_every_listed_skip_is_a_heavy_test(committed: Any) -> None:
    files = sorted({heavy.file_of(test) for test in committed.skipped})
    found = {test.name for file in files for test in heavy.pytest_tests((ROOT / file).read_text("utf-8"), file)}
    assert committed.skipped.keys() - found == set()
    assert heavy.LIGHT not in {committed.run_of(test) for test in committed.skipped}


def test_every_test_file_is_found_or_named_as_outside(committed: Any) -> None:
    """A new directory of tests is no blind spot of the check."""
    done = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True, text=True)
    pattern = re.compile(r"(?:.*/)?(?:test_[^/]*\.py|[^/]*(?:_test\.(?:py|go)|\.(?:test|spec)\.tsx?))")
    found = {
        path.relative_to(ROOT).as_posix()
        for place in committed.discovery.values()
        for files in place.files
        for path in (ROOT / place.root).rglob(files)
    }
    known = (*committed.light_rows, *committed.outside)
    left = [name for name in done.stdout.split("\0") if pattern.fullmatch(name) and name not in found]
    lost = [name for name in left if not heavy.fitting(name, known)]
    holds_a_test = re.compile(r"^(?:async )?def test|^class Test|^\s*(?:it|test)\(|^func Test", re.MULTILINE)
    assert [name for name in lost if holds_a_test.search((ROOT / name).read_text(encoding="utf-8"))] == []


FORMER = ("workflow", "called_by", "check")


def test_no_workflow_and_no_check_of_the_ci_is_named_for_a_suite() -> None:
    """No heavy suite runs in the CI (ADR-4554). The keys stand there, empty: the release gate of an older commit
    reads the definition with its own `scripts/heavy_tests.py`, which asks for them."""
    suites = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))["suites"]
    assert {(entry["name"], key): entry[key] for entry in suites for key in FORMER} == {
        (entry["name"], key): None for entry in suites for key in FORMER
    }


@pytest.mark.parametrize("key", FORMER)
def test_a_suite_that_names_a_start_in_the_ci_is_refused(repository: Repository, key: str) -> None:
    repository.definition["suites"][0][key] = "unit.yml"
    repository.write("tests/platform/heavy-suites.json", json.dumps(repository.definition))
    with pytest.raises(heavy.DefinitionError, match="no workflow and no check of the CI runs a heavy suite"):
        heavy.load(repository.root)


SELECTED: dict[str, set[str]] = {
    "legacy": set(),
    "platform": {"not linux and not live"},
    "linux as root": {"linux"},
    "volume": {"volume"},
}
"""The marker expressions of the kinds that run pytest: together they leave out only the tests against live services.
None names the marker `timing`: every run skips these tests, and its report names them, because only a measuring run of
the response times judges a time (ADR-3753)."""
PROJECTS = {
    "playwright": {"desktop", "mobile", "mobile-iphone"},
    "playwright devices": {"devices", "attention-volume", "mobile-devices", "mobile-iphone-devices"},
    "playwright volume": {"volume", "volume-mobile"},
    "playwright performance": {"performance", "performance-mobile", "performance-mobile-iphone"},
}
"""The projects of the browser suite that open the specs of each kind (`web/playwright.config.ts`)."""


def selections(text: str) -> set[str]:
    """The marker expressions with which pytest is started."""
    return set(re.findall(r'-m "?((?:not )?\w+(?: and (?:not )?\w+)*)"? (?:--junitxml|-s\b)', text))


def test_the_runs_of_all_kinds_select_every_test(committed: Any) -> None:
    """The kinds leave out only the markers another kind selects, and open every project of the browser suite, so no
    test is lost between two rows."""
    started = {name: " ".join(kind.commands) for name, kind in committed.kinds.items()}
    assert {name: selections(started[name]) for name in started if "pytest" in started[name]} == SELECTED
    assert not [name for name, text in started.items() if "timing" in text]
    plan = (ROOT / "web" / "e2e" / "shards" / "plan.ts").read_text(encoding="utf-8")
    lists = re.findall(r"projects\(([^)]*)\)|PERFORMANCE = \[([^\]]*)\]", plan)
    planned = set(re.findall(r"'([\w-]+)'", " ".join(part for pair in lists for part in pair)))
    assert planned == set().union(*PROJECTS.values())
    opened = {
        name: set(re.findall(r"--project=([\w-]+)", text))
        for name, text in started.items()
        if "playwright test" in text
    }
    assert opened == PROJECTS


def test_the_documents_name_the_suites_of_the_definition(committed: Any) -> None:
    names = sorted(suite.name for suite in committed.suites)
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert sorted(re.findall(r"^- Suite: `([^`]+)`$", contributing, re.MULTILINE)) == names
    protocol = (ROOT / "docs" / "a38.md").read_text(encoding="utf-8")
    spec = (ROOT / "docs" / "platform" / "spec" / "07-testing.md").read_text(encoding="utf-8")
    for text, form in (
        (protocol, r"The repository's heavy suites \(([^)]*)\) never run in the CI"),
        (spec, r"The heavy\s+suites \(([^)]*)\) never run in the CI"),
    ):
        found = re.search(form, text)
        assert found is not None, form
        assert sorted(re.findall(r"`([^`]+)`", found.group(1))) == names


def test_the_check_runs_without_the_dependencies_of_the_project() -> None:
    done = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "--help"], check=False, capture_output=True)
    assert done.returncode == 0, done.stderr
