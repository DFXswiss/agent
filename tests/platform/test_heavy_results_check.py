"""The one definition of the heavy suites (`tests/platform/heavy-suites.json`) and the check that reads it.

`scripts/heavy_results_check.py` passes only when every heavy test of the source passed within 72 hours; every other
state of a row, and every test or row it cannot place, has its own message. `scripts/heavy_tests.py` finds the tests in
the source. The last part holds the definition to the repository: every row, every test file and every other list of
the heavy suites."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

from tests.platform import ci_workflows, dispatch_status

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "heavy_results_check.py"
WORKFLOWS = ROOT / ".github" / "workflows"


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
PAGE = "web/e2e/page.spec.ts > page > opens in de"
UNIT = "web/tests/unit.test.ts > adds"
JOB = "job::platform-web-e2e/merge"
LIGHT = "tests/test_light.py::test_quick"
ROWS = {
    A: f"{OLDEST},1.000,4,pass",
    B: f"{FRESH},1.000,4,pass",
    SKIPPED: ",,,",
    LIGHT: ",,,",
    "launcher/a::TestA": ",,,",
    PAGE: f"{FRESH},1.000,4,pass",
    UNIT: f"{FRESH},1.000,4,pass",
    JOB: f"{FRESH},1.000,4,pass",
}
FILES = {
    "tests/test_a.py": "def test_one(): ...\ndef test_device(): ...\nclass TestGroup:\n    def test_two(self): ...\n",
    "tests/test_light.py": "def test_quick(): ...\n",
    "web/tests/unit.test.ts": "it('adds', () => {});\n",
    "web/e2e/page.spec.ts": "test.describe('page', () => {\n  test(`opens in ${lang}`, async () => {});\n});\n",
    "tests/light.json": '{"platform": ["tests/test_light.py"], "web": ["tests/light.test.ts"]}',
}


def suite(name: str, discovery: str, rows: str, called_by: str | None = None) -> dict[str, Any]:
    texts = {"name": name, "workflow": f"{name}.yml", "called_by": called_by, "check": None, "discovery": discovery}
    return {**texts, "rows": [rows], "jobs": ["merge"] if discovery == "playwright" else []}


def definition() -> dict[str, Any]:
    return {
        "schema": "heavy-suites/v1",
        "max_age_hours": 72,
        "suites": [
            suite("unit", "pytest", "tests/"),
            suite("web", "vitest", "web/tests/", "unit"),
            suite("platform-web-e2e", "playwright", "web/e2e/"),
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
    """A small repository whose heavy tests all passed; a test changes one thing."""

    def __init__(self, root: Path, out: Path) -> None:
        self.root = root
        self.out = out
        """Where the files of `--json` and `--list` go, outside of the repository as in the workflows."""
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
    text = "All 5 heavy tests passed within 72 h; valid until 2026-12-25T09:00:00Z"
    assert repository.verdict(0) == {
        "schema": "heavy-results-check/v1",
        "verdict": "passed",
        "message": text,
        "now": "2026-12-24T12:00:00Z",
        "valid_until": "2026-12-25T09:00:00Z",
        "heavy_tests": {"unit": 2, "web": 1, "platform-web-e2e": 2},
        "reasons": {},
        "suites_to_run": [],
        "skipped": {SKIPPED: "needs a device"},
    }
    out = capsys.readouterr().out
    assert out.startswith(text + "\n\n# Heavy results check: passed\n")
    assert "every heavy test needs a pass younger than 72 hours.\n" in out
    assert "The verdict is valid until 2026-12-25T09:00:00Z." in out
    assert f"## 1 listed skips, no result expected\n\n- `{SKIPPED}`: needs a device" in out
    assert "- `other/`: of another repository" in out
    assert "Suites to run" not in out


RUN = "1.000,4,pass"


@pytest.mark.parametrize(
    ("run", "reason", "text"),
    [
        (f"{FRESH},1.000,4,fail", "failed", "1 failed"),
        (f",{RUN[:-4]}fail", "failed", "1 failed"),
        # exactly 72 hours old is no longer younger than 72 hours
        (f"2026-12-21T12:00:00Z,{RUN}", "too_old", "1 too old"),
        (f"2026-12-20T12:00:00Z,{RUN}", "too_old", "1 too old"),
        (f"{FRESH},0.000,4,", "no_result", "1 without a result"),
        (",,,", "never_ran", "1 never ran"),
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
    repository.rows[A] = run
    verdict = repository.verdict(1)
    assert verdict["message"] == f"Heavy tests: {text}: test_one"
    assert verdict["valid_until"] is None
    assert verdict["suites_to_run"] == ["unit"]
    words, remedy = check.REASONS[reason]
    assert verdict["reasons"] == {reason: {"count": 1, "text": words, "remedy": remedy, "first": [A]}}


def test_a_run_a_second_younger_than_72_hours_is_green(repository: Repository) -> None:
    """The owner's limit is judged exactly, without a reserve (ADR-2559 point 10)."""
    repository.rows[A] = f"2026-12-21T12:00:01Z,{RUN}"
    assert repository.verdict(0)["valid_until"] == "2026-12-24T12:00:01Z"


@pytest.mark.parametrize("row", [A, UNIT, PAGE, JOB])
def test_a_test_without_a_row_is_red(repository: Repository, row: str) -> None:
    del repository.rows[row]
    shown = row.replace("de", "${lang}") if row == PAGE else row
    verdict = repository.verdict(1)
    assert verdict["reasons"]["no_row"]["first"] == [shown]
    assert verdict["message"] == f"Heavy tests: 1 not in the file: {check.short(shown)}"


def test_a_row_without_a_test_is_red_and_pruned_with_the_list(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = "tests/test_a.py::test_gone"
    repository.rows[gone] = f"{FRESH},{RUN}"
    repository.rows["launcher/a::TestGone"] = f"{FRESH},{RUN}"
    del repository.rows[B]
    listed, table = repository.out / "tests.csv", repository.root / RESULTS
    assert repository.check("--list", str(listed)) == 1
    out = capsys.readouterr().out
    assert out.startswith("Heavy tests: 1 not in the file, 1 rows without a test: test_two, test_gone\n")
    assert "`scripts/last_test_results.py --prune <file>`" in out
    assert "- `unit` (`unit.yml`)\n" in out
    held = results.table(listed.read_text(encoding="utf-8"))
    assert held == dict.fromkeys([*ROWS, "launcher/a::TestGone"], results.NEVER)
    assert results.main(["--prune", "--file", str(table), str(listed)], repository.root) == 0
    pruned = results.table(table.read_text(encoding="utf-8"))
    assert pruned.keys() == held.keys()
    assert pruned[A].result == "pass"


def test_every_row_of_a_computed_title_is_judged(repository: Repository) -> None:
    other = "web/e2e/page.spec.ts > page > opens in en"
    repository.rows[other] = f"{FRESH},1.000,4,fail"
    assert repository.verdict(1)["reasons"]["failed"]["first"] == [other]


def test_the_name_of_a_variable_is_no_run_of_its_test(repository: Repository) -> None:
    repository.write("web/tests/unit.test.ts", "for (const check of all) it(check.name, check.run);\n")
    del repository.rows[UNIT]
    stand_in = "web/tests/unit.test.ts > check"
    repository.rows[stand_in] = f"{FRESH},{RUN}"
    reasons = repository.verdict(1)["reasons"]
    assert reasons["no_test"]["first"] == [stand_in]
    assert reasons["no_row"]["first"] == ["web/tests/unit.test.ts > <check>"]
    del repository.rows[stand_in]
    repository.rows["web/tests/unit.test.ts > adds one"] = f"{FRESH},{RUN}"
    assert repository.check() == 0


def test_a_listed_skip_passes_only_without_a_result(repository: Repository) -> None:
    repository.rows[SKIPPED] = "2026-12-01T09:00:00Z,0.000,4,"
    verdict = repository.verdict(0)
    assert (verdict["valid_until"], verdict["heavy_tests"]["unit"]) == ("2026-12-25T09:00:00Z", 2)
    del repository.rows[SKIPPED]
    assert repository.check() == 0


@pytest.mark.parametrize(
    ("result", "reason"), [("fail", "failed"), ("pass", "skip_ran"), ("skipped", "unreadable"), (" ", "unreadable")]
)
def test_a_listed_skip_with_a_result_is_red(repository: Repository, result: str, reason: str) -> None:
    repository.rows[SKIPPED] = f"{FRESH},1.000,4,{result}"
    verdict = repository.verdict(1)
    assert {name: entry["first"] for name, entry in verdict["reasons"].items()} == {reason: [SKIPPED]}
    assert verdict["suites_to_run"] == []


@pytest.mark.parametrize(
    ("run", "reason"), [(f"{FRESH},9.000,4,fail", "failed"), (f"{FRESH},9.000,4,", "no_result"), (",,,", "never_ran")]
)
def test_a_job_counts_like_a_test(repository: Repository, run: str, reason: str) -> None:
    repository.rows[JOB] = run
    verdict = repository.verdict(1)
    assert verdict["reasons"][reason]["first"] == [JOB]
    assert verdict["suites_to_run"] == ["platform-web-e2e"]


def test_a_job_the_definition_does_not_name_is_a_row_without_a_test(repository: Repository) -> None:
    repository.rows["job::platform-web-e2e/old"] = f"{FRESH},{RUN}"
    repository.rows["job::gone/merge"] = f"{FRESH},{RUN}"
    reasons = repository.verdict(1)["reasons"]
    assert reasons["no_test"]["first"] == ["job::platform-web-e2e/old"]
    assert reasons["unclaimed"]["first"] == ["job::gone/merge"]


def test_a_job_is_no_test_of_its_suite(repository: Repository) -> None:
    repository.write("web/e2e/page.spec.ts", "")
    del repository.rows[PAGE]
    assert repository.verdict(1)["message"] == "Heavy tests: 1 suites without a test: platform-web-e2e"


OPENS = "test('opens', async () => {});\n"


def test_a_row_of_a_test_no_heavy_suite_runs_is_kept_and_needs_no_fresh_pass(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    row, listed = "other/a.spec.ts > opens", repository.out / "tests.csv"
    repository.write("other/a.spec.ts", OPENS)
    for run in (f"2026-12-01T09:00:00Z,{RUN}", ",,,", f"{FRESH},1.000,4,"):
        repository.rows[row] = run
        verdict = repository.verdict(0)
        assert verdict["message"] == "All 5 heavy tests passed within 72 h; valid until 2026-12-25T09:00:00Z"
    heading = "## Tests no heavy suite runs, no pass needed"
    assert f"{heading}\n\n- `other/`: of another repository" in capsys.readouterr().out
    assert repository.check("--list", str(listed)) == 0
    assert row in results.table(listed.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("result", "reason"), [("fail", "failed"), ("passed", "unreadable"), ("skipped", "unreadable"), (" ", "unreadable")]
)
def test_a_failed_or_unreadable_row_no_heavy_suite_runs_is_red_and_kept(
    repository: Repository, result: str, reason: str
) -> None:
    row, listed = "other/a.spec.ts > opens", repository.out / "tests.csv"
    repository.write("other/a.spec.ts", OPENS)
    repository.rows[row] = f"{FRESH},1.000,4,{result}"
    verdict = repository.verdict(1)
    assert {name: entry["first"] for name, entry in verdict["reasons"].items()} == {reason: [row]}
    assert verdict["suites_to_run"] == []
    assert repository.check("--list", str(listed)) == 1
    assert row in results.table(listed.read_text(encoding="utf-8"))


@pytest.mark.parametrize("source", [None, "", "test('opens now', async () => {});\n"])
@pytest.mark.parametrize("result", ["fail", "pass", "", "skipped"])
def test_a_row_no_heavy_suite_runs_is_pruned_once_its_test_is_gone(
    repository: Repository, result: str, source: str | None
) -> None:
    row = "other/gone.spec.ts > opens"
    if source is not None:
        repository.write("other/gone.spec.ts", source)
    repository.rows[row] = f"{FRESH},1.000,4,{result}"
    verdict = repository.verdict(1)
    assert {name: entry["first"] for name, entry in verdict["reasons"].items()} == {"no_test": [row]}
    listed, table = repository.out / "tests.csv", repository.root / RESULTS
    assert repository.check("--list", str(listed)) == 1
    assert results.main(["--prune", "--file", str(table), str(listed)], repository.root) == 0
    assert check.main([], repository.root, NOW) == 0


def test_a_row_no_heavy_suite_runs_stays_while_its_test_cannot_be_told(repository: Repository) -> None:
    sources = {
        "other/a.spec.ts > opens": "it('open', () => {",
        "other/b.spec.ts > opens in de": "test(`opens in ${lang}`, async () => {});",
        "other/run.go::TestA": "package other",
        "other/test_c.py::test_c": "def test_c(): ...",
    }
    for row, source in sources.items():
        repository.write(heavy.file_of(row), source)
        repository.rows[row] = f"{FRESH},1.000,4,fail"
    assert repository.verdict(1)["reasons"]["failed"]["first"] == sorted(sources)


def test_the_list_of_an_earlier_run_is_gone_when_nothing_is_judged(repository: Repository) -> None:
    listed = repository.out / "tests.csv"
    listed.write_text("of an earlier run", encoding="utf-8")
    repository.definition["schema"] = "v0"
    assert repository.check("--list", str(listed)) == 2
    assert not listed.exists()


def test_only_regular_files_and_links_to_them_are_deleted(repository: Repository) -> None:
    pipe, device, link, file = (repository.out / name for name in ("pipe", "device", "link", "file"))
    os.mkfifo(pipe)
    device.symlink_to(os.devnull)
    file.write_text("of an earlier run", encoding="utf-8")
    link.symlink_to(file)
    assert repository.check("--json", str(device)) == 0
    assert device.is_symlink()
    repository.definition["schema"] = "v0"  # so that nothing opens the pipe
    assert repository.check("--list", str(pipe)) == 2
    assert pipe.is_fifo()
    assert repository.check("--list", str(link)) == 2
    assert not link.is_symlink()
    assert file.read_text(encoding="utf-8") == "of an earlier run"


@pytest.mark.parametrize("option", ["--json", "--list"])
def test_a_link_to_itself_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    loop = repository.out / "loop"
    loop.symlink_to(loop)
    assert repository.check(option, str(loop)) == 2
    assert capsys.readouterr().out.startswith("Not judged: [Errno ")


def test_a_skip_that_is_not_listed_is_red(repository: Repository) -> None:
    repository.definition["skipped"] = []
    assert repository.verdict(1)["message"] == "Heavy tests: 1 never ran: test_device"


def test_a_listed_skip_without_a_test_is_red(repository: Repository) -> None:
    repository.definition["skipped"][0]["tests"].append("tests/test_a.py::test_old")
    assert repository.verdict(1)["message"] == "Heavy tests: 1 listed skips without a test: test_old"


def test_a_suite_without_a_judged_test_is_red(repository: Repository) -> None:
    repository.write("web/tests/unit.test.ts", "")
    del repository.rows[UNIT]
    assert repository.verdict(1)["message"] == "Heavy tests: 1 suites without a test: web"
    repository.write("web/tests/unit.test.ts", "it('adds', () => {});\n")
    repository.definition["skipped"][0]["tests"].append(UNIT)
    assert repository.verdict(1)["message"] == "Heavy tests: 1 suites without a test: web"


def test_what_no_suite_claims_is_red(repository: Repository) -> None:
    repository.definition["suites"][0]["rows"] = ["tests/platform/", "tests/test_b.py"]
    repository.write("tests/test_b.py", "def test_b(): ...\n")
    repository.rows["tests/test_b.py::test_b"] = f"{FRESH},{RUN}"
    repository.rows["elsewhere/x::y"] = f"{FRESH},{RUN}"
    repository.definition["skipped"] = []
    verdict = repository.verdict(1)
    assert verdict["reasons"]["unclaimed"]["first"] == ["elsewhere/x::y", B, SKIPPED, A]
    assert verdict["heavy_tests"]["unit"] == 1
    # a test of the source is never put aside without a suite
    repository.definition["outside"][0]["rows"] = ["tests/test_a.py"]
    assert repository.verdict(1)["reasons"]["unclaimed"]["first"] == ["elsewhere/x::y", B, SKIPPED, A]


def test_a_source_that_cannot_be_read_is_red_and_says_why(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.write("tests/test_broken.py", "def test_(:\n")
    assert repository.check() == 1
    out = capsys.readouterr().out
    assert out.startswith("Heavy tests: 1 files not readable: tests/test_broken.py\n")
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
    ],
}
"""Tests a runner collects and the source reader does not follow."""


@pytest.mark.parametrize(("file", "form"), [(file, form) for file, forms in HIDDEN.items() for form in forms])
def test_a_form_of_a_test_that_is_not_followed_turns_the_check_red(
    repository: Repository, capsys: pytest.CaptureFixture[str], file: str, form: str
) -> None:
    repository.write(file, f"{FILES[file]}{form}")
    assert list(repository.verdict(1)["reasons"]["source"]["first"]) == [file]
    listed = repository.out / "tests.csv"
    listed.write_text("of an earlier run", encoding="utf-8")
    capsys.readouterr()
    assert repository.check("--list", str(listed)) == 2
    assert "tests.csv not written: 1 files not readable" in capsys.readouterr().err
    assert not listed.exists()


@pytest.mark.parametrize("name", ["tests/test_a.py", "web/tests/unit.test.ts"])
def test_a_test_file_that_cannot_be_opened_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    (repository.root / name).unlink()
    (repository.root / name).mkdir()  # reading a directory is an OSError for every user, also for root
    verdict = repository.verdict(2)
    assert verdict["verdict"] == "error"
    assert verdict["valid_until"] is None
    assert verdict["message"].startswith("Not judged: ")
    assert capsys.readouterr().out == f"{verdict['message']}\n"


def test_a_class_that_inherits_one_of_its_own_name_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    source = "from shared import TestGroup\nclass TestGroup(TestGroup):\n    def test_two(self): ...\n"
    repository.write("tests/test_a.py", source)
    verdict = repository.verdict(2)
    assert (verdict["verdict"], verdict["valid_until"]) == ("error", None)
    assert verdict["message"].startswith("Not judged: tests/test_a.py: a class that inherits one of its own name")
    assert capsys.readouterr().out == f"{verdict['message']}\n"


def test_the_message_fits_a_commit_status_and_the_summary_names_the_first_tests(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    names = [f"test_{number:02}_{'long' * 5}" for number in range(25)]
    repository.write("tests/test_many.py", "".join(f"def {name}(): ...\n" for name in names))
    verdict = repository.verdict(1)
    assert verdict["message"] == f"Heavy tests: 25 not in the file: {', '.join(names[:4])}"[:140].rpartition(",")[0]
    assert len(verdict["message"]) <= 140
    assert verdict["reasons"]["no_row"]["count"] == 25
    assert len(verdict["reasons"]["no_row"]["first"]) == 20
    out = capsys.readouterr().out
    assert names[19] in out
    assert names[20] not in out
    assert "- and 5 more\n" in out


def test_many_reasons_become_one_number(repository: Repository) -> None:
    inventory = heavy.Inventory(ROOT, [], {})
    verdict = check.judge({}, heavy.load(ROOT), inventory, NOW)
    crowded = verdict._replace(problems={reason: ["t::x"] for reason in check.REASONS})
    text = check.message(crowded)
    assert text.startswith("Heavy tests: 13 problems, 1 failed: x, x")
    assert len(text) <= 140


def test_the_summary_names_the_suite_that_runs_another_one(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    repository.rows[UNIT] = ",,,"
    assert repository.check() == 1
    assert "## Suites to run\n\n- `web` (`web.yml`, also part of `unit`)\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("table", "text"),
    [
        (f"test,result\n{A},pass\n", "the first line is not"),
        (f"{','.join(results.HEADER)}\n{A},{FRESH},{RUN}\n{A},{FRESH},{RUN}\n", "a row twice"),
        (f"{','.join(results.HEADER)}\n{A},{FRESH},{RUN},more\n", "line 2: 6 columns instead of 5"),
        (f"{','.join(results.HEADER)}\n{A},{FRESH},{RUN}\n\n", "line 3: a blank line"),
        (f"{','.join(results.HEADER)}\r\n{A},{FRESH},{RUN}\r\n", "the line ends"),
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


@pytest.mark.parametrize("option", ["row", "--list", "--json"])
def test_a_file_the_system_refuses_is_not_judged_and_leaves_no_earlier_verdict(
    repository: Repository, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    target = repository.out / "verdict.json"
    assert repository.check("--json", str(target)) == 0
    options = ["--json", str(target)]
    if option == "row":
        (repository.root / "other").mkdir()
        repository.rows[f"other/{'a' * 300}.spec.ts > x"] = ",,,"
    else:
        (repository.out / "directory").mkdir()
        options += [option, str(repository.out / "directory")]
    capsys.readouterr()
    assert repository.check(*options) == 2
    shown = capsys.readouterr()
    assert shown.out.startswith("Not judged: [Errno ")
    assert shown.out.count("\n") == 1
    if option == "--json":  # the last one counts, and no verdict can be written there
        assert "directory not written: " in shown.err
    else:
        assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "error"


@pytest.mark.parametrize("option", ["--list", "--json"])
def test_the_result_file_is_never_written_over(
    repository: Repository, capsys: pytest.CaptureFixture[str], option: str
) -> None:
    target, table = repository.out / "verdict.json", repository.root / RESULTS
    assert repository.check("--json", str(target)) == 0
    text = table.read_bytes()
    capsys.readouterr()
    other = repository.root / "docs" / ".." / RESULTS
    assert check.main(["--json", str(target), option, str(other)], repository.root, NOW) == 2
    assert capsys.readouterr().out.startswith("Not judged: --json and --list never write the result file itself: ")
    assert table.read_bytes() == text
    if option == "--list":
        assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "error"
    target.write_text("of an earlier run", encoding="utf-8")
    earlier = "--list" if option == "--json" else "--json"
    assert check.main([earlier, str(target), option, str(table)], repository.root, NOW) == 2
    assert not target.exists() or "of an earlier run" not in target.read_text(encoding="utf-8")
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


@pytest.mark.parametrize("option", ["--json", "--list"])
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
    repository: Repository, capsys: pytest.CaptureFixture[str], *, option: str, name: str, what: str, linked: bool
) -> None:
    repository.write("notes/any.txt", "text")
    repository.check()
    target, earlier = repository.root / name, repository.out / "earlier"
    if linked:
        target = repository.out / "link"
        target.symlink_to(repository.root / name)
    earlier.write_text("of an earlier run", encoding="utf-8")
    before = files_of(repository.root)
    capsys.readouterr()
    other = "--list" if option == "--json" else "--json"
    assert check.main([option, str(target), other, str(earlier)], repository.root, NOW) == 2
    line = f"Not judged: --json and --list never write {what}: {target}"
    assert capsys.readouterr().out == f"{line[:140]}\n"
    assert files_of(repository.root) == before
    assert target.is_symlink() == linked
    if other == "--json":
        assert json.loads(earlier.read_text(encoding="utf-8"))["verdict"] == "error"
    else:
        assert not earlier.exists()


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


def test_the_options_are_held_against_the_own_repository_also_with_a_commit(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--commit` judges other files, and the result file of the checkout is still never written over."""
    options, table = ["--commit", repository.commit(), "--url", repository.root.as_uri()], repository.root / RESULTS
    text, target = table.read_bytes(), repository.out / "verdict.json"
    for option in ("--json", "--list"):
        assert check.main([*options, option, str(table)], repository.root, NOW) == 2
        assert capsys.readouterr().out.startswith("Not judged: --json and --list never write the result file itself: ")
        assert table.read_bytes() == text
    target.write_text("of an earlier run", encoding="utf-8")
    assert check.main([*options, "--json", str(target)], repository.root, NOW) == 0
    assert json.loads(target.read_text(encoding="utf-8"))["verdict"] == "passed"


@pytest.mark.parametrize("form", ["x", "../out/x", "link"])
@pytest.mark.parametrize("exists", [False, True])
def test_json_and_list_never_name_the_same_file(
    repository: Repository, capsys: pytest.CaptureFixture[str], form: str, *, exists: bool
) -> None:
    target = repository.out / "x"
    (repository.out / "link").symlink_to(target)
    if exists:
        target.write_text("of an earlier run", encoding="utf-8")
    assert repository.check("--json", str(target), "--list", str(repository.out / form)) == 2
    assert capsys.readouterr().out.startswith("Not judged: --json and --list name the same file: ")
    assert target.exists() == exists
    assert not exists or target.read_text(encoding="utf-8") == "of an earlier run"


def test_a_missing_result_file_is_not_judged(repository: Repository) -> None:
    repository.check()
    (repository.root / RESULTS).unlink()
    assert check.main([], repository.root) == 2


def test_a_commit_is_judged_by_its_own_files(repository: Repository, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The gate and the manual check judge the head they name, whatever their own checkout holds."""
    passed = repository.commit()
    repository.rows[A] = f"{FRESH},{RUN[:-4]}fail"
    failed = repository.commit()
    elsewhere, url = tmp_path_factory.mktemp("elsewhere"), repository.root.as_uri()
    for commit, code in ((passed, 0), (failed, 1)):
        assert check.main(["--commit", commit, "--url", url], elsewhere, NOW) == code
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize(
    ("result", "source", "reasons"),
    [
        ("pass", OPENS, set()),
        ("fail", OPENS, {"failed"}),
        ("pass", "test('other', async () => {});\n", {"no_test"}),
    ],
    ids=["stands", "failed", "gone"],
)
def test_a_commit_is_judged_with_the_tests_no_heavy_suite_runs(
    repository: Repository, result: str, source: str, reasons: set[str]
) -> None:
    """Their files are fetched as well: without them each of their rows would be one without a test."""
    repository.write("other/a.spec.ts", source)
    repository.rows["other/a.spec.ts > opens"] = f"{FRESH},1.000,4,{result}"
    target = repository.out / "verdict.json"
    options = ["--commit", repository.commit(), "--url", repository.root.as_uri(), "--json", str(target)]
    assert check.main(options, repository.root, NOW) == (1 if reasons else 0)
    assert set(json.loads(target.read_text(encoding="utf-8"))["reasons"]) == reasons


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
        (lambda data: data["suites"][0].update(rows="tests/"), "rows of unit is no non-empty list"),
        (lambda data: data["suites"][0].update(jobs="merge"), "jobs of unit is no non-empty list"),
        (lambda data: data["suites"][0].pop("jobs"), "KeyError: 'jobs'"),
        # a reserve would shorten the owner's limit
        (lambda data: data.update(margin_minutes=720), "the definition has the unknown key 'margin_minutes'"),
        (lambda data: data.update(max_age_hours=0), "max_age_hours is more than 8784 or less than 1"),
        (lambda data: data.update(max_age_hours=-1), "max_age_hours is more than 8784 or less than 1"),
        (lambda data: data.update(suites=[]), "no names of their own"),
        (lambda data: data["suites"].append(data["suites"][0]), "no names of their own"),
        (lambda data: data["suites"][0].update(name="light"), "no names of their own"),
        (lambda data: data["suites"][0].update(name="outside"), "no names of their own"),
        (lambda data: data["discovery"].pop("pytest"), "unit: no discovery 'pytest'"),
        (lambda data: data["suites"][0].update(discovery="go"), "unit: no discovery 'go'"),
        (lambda data: data["suites"][2]["jobs"].append("merge"), "platform-web-e2e: a job is named twice"),
        (lambda data: data["skipped"][0]["tests"].append(JOB), f"{JOB} is a job, and no job is a listed skip"),
        (lambda data: data.update(max_age=1), "the definition has the unknown key 'max_age'"),
        (lambda data: data["suites"][0].update(job=[]), "a suite has the unknown key 'job'"),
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


def test_a_row_belongs_to_the_longest_path_and_a_light_test_to_none(repository: Repository) -> None:
    repository.definition["suites"][1]["rows"] = ["tests/deep/", "tests/test_a.py"]
    repository.write("tests/light.json", '{"platform": ["tests/test_a.py::TestGroup"], "web": ["tests/light.test.ts"]}')
    repository.check()
    loaded = heavy.load(repository.root)
    rows = {
        "tests/test_b.py::test_a": "unit",
        "tests/deep/test_b.py::test_a": "web",
        A: "web",
        "tests/test_a.pyx::test_a": "unit",
        B: "light",
        "web/tests/light.test.ts > a::b > c": "light",
        "web/tests/dark.test.ts > a": None,
        "launcher/internal/a::TestA": "light",
        "job::unit/any": "unit",
        "job::other/any": None,
        "other/a.spec.ts > a": "outside",
    }
    assert {row: loaded.suite_of(row) for row in rows} == rows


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


def test_every_row_and_every_test_file_has_a_suite(committed: Any) -> None:
    """The names inside of the pytest files stay unread here: the light job has no seconds for 2000 syntax trees."""
    rows = results.table(results.RESULTS.read_text(encoding="utf-8"))
    files = [
        path.relative_to(ROOT).as_posix()
        for place in committed.discovery.values()
        for pattern in place.files
        for path in (ROOT / place.root).rglob(pattern)
    ]
    claims = {name: committed.suite_of(name) for name in (*rows, *files)}
    assert [name for name, suite in claims.items() if suite is None] == []
    assert {claims[file] for file in files} == {suite.name for suite in committed.suites} | {heavy.LIGHT}
    for entry in committed.suites:
        kinds = {kind for kind, place in committed.discovery.items() if entry.rows[0].startswith(place.root)}
        assert kinds == {entry.discovery}, entry.name


def test_every_web_test_file_is_readable(committed: Any) -> None:
    web = {kind: place for kind, place in committed.discovery.items() if kind != "pytest"}
    inventory = heavy.tests_of(ROOT, committed._replace(discovery=web))
    assert inventory.unreadable == {}
    tests = [test.name for test in inventory.tests if not test.name.startswith(heavy.JOB)]
    assert {committed.suite_of(name) for name in tests} >= {"platform-web", "platform-web-e2e"}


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
    assert heavy.LIGHT not in {committed.suite_of(test) for test in committed.skipped}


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


def workflow(name: str) -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return loaded


WITHOUT_A_STATUS = {"platform-hub-volume.yml"}
"""Heavy suites whose dispatched run posts no commit status (ADR-2111) and that no newer commit cancels."""


def literal(text: str, name: str) -> Any:
    """The value of the constant `name` in Python source."""
    found = re.search(rf"^{name} = (?:frozenset\()?([({{].*?[)}}])", text, re.DOTALL | re.MULTILINE)
    assert found is not None, name
    return ast.literal_eval(found.group(1))


def test_the_workflows_of_the_definition(committed: Any) -> None:
    names = {suite.name: suite.workflow for suite in committed.suites}
    for entry in committed.suites:
        assert workflow(entry.workflow)["name"] == entry.name
        if entry.called_by:
            uses = {job.get("uses") for job in workflow(names[entry.called_by])["jobs"].values()}
            assert f"./.github/workflows/{entry.workflow}" in uses


WITHOUT_A_ROW = {
    "test.yml": {"shard", "timing", "cancelled"},
    "platform-runner.yml": {"plan", "runner", "realhub", "timing", "guest-linux", "cancelled"},
    "platform-guest-linux.yml": {"guest-linux", "linux-root"},
    "platform-hub-volume.yml": {"volume"},
    "platform-web.yml": set(),
    "platform-web-e2e.yml": {"vitest", "shard", "cancelled"},
}
"""Jobs of the heavy suites that need no row: their tests have rows, or the suite's last job, which has one, fails with
them (`plan`, and `vitest` of platform-web-e2e), or they only post a status (`cancelled`)."""


def test_every_job_of_a_heavy_suite_has_a_row_or_needs_none(committed: Any) -> None:
    for entry in committed.suites:
        jobs = workflow(entry.workflow)["jobs"]
        named = {key: job.get("name", key) for key, job in jobs.items() if key not in WITHOUT_A_ROW[entry.workflow]}
        assert sorted(named.values()) == sorted(entry.jobs), entry.name
        assert not [key for key in named if "strategy" in jobs[key]], entry.name


def test_every_other_list_of_the_heavy_suites_agrees(committed: Any) -> None:
    """The run a person orders calls every suite that no other suite calls, so each required row can get a result."""
    started = {suite.workflow for suite in committed.suites if not suite.called_by}
    calls = [job["uses"] for job in workflow("heavy-results.yml")["jobs"].values() if "uses" in job]
    assert sorted(calls) == sorted(f"./.github/workflows/{file}" for file in started)
    files = {suite.workflow for suite in committed.suites}
    tests = ROOT / "tests" / "platform"
    rule, hold, parity = (
        (tests / f"test_{name}.py").read_text(encoding="utf-8")
        for name in ("ci_start_rule", "review_hold", "staging_ci_parity")
    )
    assert literal(rule, "HEAVY_SUITES") == started - WITHOUT_A_STATUS
    assert set(literal(hold, "HEAVY")) == started - WITHOUT_A_STATUS
    by_hand = re.search(r'"name",\s*(\[[^\]]*\]),?\s*\)\ndef test_the_heavy_suites_start_by_hand_only', parity)
    assert by_hand is not None
    assert files <= set(ast.literal_eval(by_hand.group(1)))
    assert dispatch_status.HEAVY_STEPS.keys() == files - WITHOUT_A_STATUS
    for file in files:
        cells = ci_workflows.WORKFLOWS[file]
        assert {cells[branch] for branch in ci_workflows.BRANCHES} == {ci_workflows.NONE}, file
    triggers = (ROOT / "src" / "agent_hub" / "prflow" / "triggers.py").read_text(encoding="utf-8")
    dispatched = re.search(r'"event:workflow_dispatch",.*?for name in (\(.*?\))', triggers, re.DOTALL)
    assert dispatched is not None
    assert files < set(ast.literal_eval(dispatched.group(1)))
    checks = json.loads((ROOT / ".agent" / "ci.json").read_text(encoding="utf-8"))["checks"]
    named = {entry["name"] for entry in checks if entry.get("kind", "heavy") == "heavy"}
    assert named == {suite.check for suite in committed.suites if suite.check}


def test_the_documents_name_the_suites_of_the_definition(committed: Any) -> None:
    names = sorted(suite.name for suite in committed.suites)
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert sorted(re.findall(r"^- Suite: `([^`]+)`$", contributing, re.MULTILINE)) == names
    assert "missing in the hub's list of workflows started by hand (`src/agent_hub/prflow/triggers.py`)" in contributing
    protocol = (ROOT / "docs" / "a38.md").read_text(encoding="utf-8")
    spec = (ROOT / "docs" / "platform" / "spec" / "07-testing.md").read_text(encoding="utf-8")
    for text, form in (
        (protocol, r"The repository's heavy suites on GitHub Actions \(([^)]*)\)"),
        (spec, r"The heavy\s+suites \(([^)]*)\) run only"),
    ):
        found = re.search(form, text)
        assert found is not None, form
        assert sorted(re.findall(r"`([^`]+)`", found.group(1))) == names


def test_the_check_runs_without_the_dependencies_of_the_project() -> None:
    done = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "--help"], check=False, capture_output=True)
    assert done.returncode == 0, done.stderr
