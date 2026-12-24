"""The one definition of the heavy suites (`tests/platform/heavy-suites.json`) and the check that reads it.

`scripts/heavy_results_check.py` passes only when every heavy test of the source passed within 72 hours; every other
state of a row, and every test or row it cannot place, has its own message. `scripts/heavy_tests.py` finds the tests in
the source. The last part holds the definition to the repository: every row, every test file and every other list of
the heavy suites."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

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
LIGHT = "tests/test_light.py::test_quick"
ROWS = {
    A: f"{OLDEST},1.000,4,pass",
    B: f"{FRESH},1.000,4,pass",
    SKIPPED: ",,,",
    LIGHT: ",,,",
    "launcher/a::TestA": ",,,",
    PAGE: f"{FRESH},1.000,4,pass",
    UNIT: f"{FRESH},1.000,4,pass",
}
FILES = {
    "tests/test_a.py": "def test_one(): ...\ndef test_device(): ...\nclass TestGroup:\n    def test_two(self): ...\n",
    "tests/test_light.py": "def test_quick(): ...\n",
    "web/tests/unit.test.ts": "it('adds', () => {});\n",
    "web/e2e/page.spec.ts": "test.describe('page', () => {\n  test(`opens in ${lang}`, async () => {});\n});\n",
    "light.json": '{"platform": ["tests/test_light.py"], "web": ["tests/light.test.ts"]}',
}


def suite(name: str, discovery: str, rows: str, called_by: str | None = None) -> dict[str, Any]:
    texts = {"name": name, "workflow": f"{name}.yml", "called_by": called_by, "check": None, "discovery": discovery}
    return {**texts, "rows": [rows]}


def definition() -> dict[str, Any]:
    return {
        "schema": "heavy-suites/v1",
        "max_age_hours": 72,
        "margin_minutes": 60,
        "suites": [
            suite("unit", "pytest", "tests/"),
            suite("web", "vitest", "web/tests/", "unit"),
            suite("pages", "playwright", "web/e2e/"),
        ],
        "discovery": {
            "pytest": {"root": "tests/", "files": ["test_*.py"]},
            "vitest": {"root": "web/tests/", "files": ["*.test.ts"]},
            "playwright": {"root": "web/e2e/", "files": ["*.spec.ts"]},
        },
        "light": {"rows": ["launcher/"], "list": "light.json"},
        "outside": [{"rows": ["other/"], "reason": "of another repository"}],
        "skipped": [{"tests": [SKIPPED], "reason": "needs a device"}],
    }


class Repository:
    """A small repository whose heavy tests all passed; a test changes one thing."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.rows = dict(ROWS)
        self.definition = definition()
        for name, text in FILES.items():
            self.write(name, text)

    def write(self, name: str, text: str) -> None:
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8")

    def check(self, *options: str) -> int:
        self.write("tests/platform/heavy-suites.json", json.dumps(self.definition))
        lines = [",".join(results.HEADER), *(f"{name},{run}" for name, run in sorted(self.rows.items()))]
        self.write(RESULTS, "\n".join(lines) + "\n")
        return int(check.main(options, self.root, NOW))

    def verdict(self, code: int) -> dict[str, Any]:
        assert self.check("--json", str(self.root / "verdict.json")) == code
        loaded: dict[str, Any] = json.loads((self.root / "verdict.json").read_text(encoding="utf-8"))
        return loaded


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(tmp_path)


def test_everything_passed_and_fresh_is_green(repository: Repository, capsys: pytest.CaptureFixture[str]) -> None:
    text = "All 4 heavy tests passed within 72 h; valid until 2026-12-25T09:00:00Z"
    assert repository.verdict(0) == {
        "schema": "heavy-results-check/v1",
        "verdict": "passed",
        "message": text,
        "now": "2026-12-24T12:00:00Z",
        "valid_until": "2026-12-25T09:00:00Z",
        "heavy_tests": {"unit": 2, "web": 1, "pages": 1},
        "reasons": {},
        "suites_to_run": [],
        "skipped": {SKIPPED: "needs a device"},
    }
    out = capsys.readouterr().out
    assert out.startswith(text + "\n\n# Heavy results check: passed\n")
    assert "The verdict is valid until 2026-12-25T09:00:00Z." in out
    assert f"## 1 listed skips, not judged\n\n- `{SKIPPED}`: needs a device" in out
    assert "- `other/`: of another repository" in out
    assert "Suites to run" not in out


RUN = "1.000,4,pass"


@pytest.mark.parametrize(
    ("run", "reason", "text"),
    [
        (f"{FRESH},1.000,4,fail", "failed", "1 failed"),
        (f",{RUN[:-4]}fail", "failed", "1 failed"),
        (f"2026-12-21T12:00:00Z,{RUN}", "too_old", "1 too old"),
        (f"2026-12-20T12:00:00Z,{RUN}", "too_old", "1 too old"),
        # fresh now, but too old within the margin until the merge
        (f"2026-12-21T13:00:00Z,{RUN}", "too_old", "1 too old"),
        (f"{FRESH},0.000,4,", "no_result", "1 without a result"),
        (",,,", "never_ran", "1 never ran"),
        (f"2026-12-24T12:00:01Z,{RUN}", "future", "1 run in the future"),
        (f"yesterday,{RUN}", "unreadable", "1 unreadable"),
        (f"2026-12-24 09:00:00,{RUN}", "unreadable", "1 unreadable"),
        (f"2026-13-24T09:00:00Z,{RUN}", "unreadable", "1 unreadable"),
        (f",{RUN}", "unreadable", "1 unreadable"),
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


def test_a_run_just_outside_of_the_margin_is_green(repository: Repository) -> None:
    repository.rows[A] = f"2026-12-21T13:00:01Z,{RUN}"
    assert repository.verdict(0)["valid_until"] == "2026-12-24T13:00:01Z"


@pytest.mark.parametrize("row", [A, UNIT, PAGE])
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
    listed, table = repository.root / "tests.csv", repository.root / RESULTS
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


def test_a_listed_skip_passes_without_a_result_but_never_with_a_failure(repository: Repository) -> None:
    repository.rows[SKIPPED] = f"2026-12-01T09:00:00Z,{RUN}"
    assert repository.verdict(0)["valid_until"] == "2026-12-25T09:00:00Z"
    repository.rows[SKIPPED] = f"2026-12-24T11:00:00Z,{RUN}"
    assert repository.verdict(0)["heavy_tests"]["unit"] == 2
    del repository.rows[SKIPPED]
    assert repository.check() == 0
    repository.rows[SKIPPED] = f"{FRESH},1.000,4,fail"
    assert repository.verdict(1)["reasons"]["failed"]["first"] == [SKIPPED]


def test_a_row_of_a_test_no_workflow_runs_is_kept_and_only_its_failure_counts(
    repository: Repository, capsys: pytest.CaptureFixture[str]
) -> None:
    row, listed = "other/a.spec.ts > opens", repository.root / "tests.csv"
    for run in (f"2026-12-01T09:00:00Z,{RUN}", ",,,", f"{FRESH},1.000,4,"):
        repository.rows[row] = run
        verdict = repository.verdict(0)
        assert verdict["message"] == "All 4 heavy tests passed within 72 h; valid until 2026-12-25T09:00:00Z"
    assert "## Tests no workflow runs, not judged\n\n- `other/`: of another repository" in capsys.readouterr().out
    assert repository.check("--list", str(listed)) == 0
    assert row in results.table(listed.read_text(encoding="utf-8"))
    repository.rows[row] = f"{FRESH},1.000,4,fail"
    verdict = repository.verdict(1)
    assert verdict["message"] == "Heavy tests: 1 failed: opens"
    assert verdict["suites_to_run"] == []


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
    inventory = heavy.Inventory([], {})
    verdict = check.judge({}, heavy.load(ROOT), inventory, NOW)
    crowded = verdict._replace(problems={reason: ["t::x"] for reason in check.REASONS})
    text = check.message(crowded)
    assert text.startswith("Heavy tests: 12 problems, 1 failed: x, x")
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
        (f"{','.join(results.HEADER)}\n{A},{FRESH},{RUN},more\n", "Run"),
    ],
)
def test_a_result_file_out_of_its_form_is_not_judged(
    repository: Repository, capsys: pytest.CaptureFixture[str], table: str, text: str
) -> None:
    repository.check()
    repository.write(RESULTS, table)
    capsys.readouterr()
    target = repository.root / "verdict.json"
    assert check.main([], repository.root, NOW) == 2
    assert check.main(["--json", str(target)], repository.root, NOW) == 2
    verdict = json.loads(target.read_text(encoding="utf-8"))
    assert capsys.readouterr().out == f"{verdict['message']}\n" * 2
    assert verdict["verdict"] == "error"
    assert verdict["message"].startswith("Not judged: ")
    assert text in verdict["message"]
    assert len(verdict["message"]) <= 140


def test_a_missing_result_file_is_not_judged(repository: Repository) -> None:
    repository.check()
    (repository.root / RESULTS).unlink()
    assert check.main([], repository.root) == 2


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
        (lambda data: data.update(margin_minutes=72 * 60), "margin_minutes"),
        (lambda data: data.update(margin_minutes=-1), "margin_minutes"),
        (lambda data: data.update(suites=[]), "no names of their own"),
        (lambda data: data["suites"].append(data["suites"][0]), "no names of their own"),
        (lambda data: data["suites"][0].update(name="light"), "no names of their own"),
        (lambda data: data["suites"][0].update(name="outside"), "no names of their own"),
        (lambda data: data["discovery"].pop("pytest"), "unit: no discovery 'pytest'"),
        (lambda data: data["suites"][0].update(discovery="go"), "unit: no discovery 'go'"),
    ],
)
def test_a_definition_out_of_its_form_is_refused(repository: Repository, change: Change, text: str) -> None:
    change(repository.definition)
    assert repository.check() == 2
    with pytest.raises(heavy.DefinitionError, match=re.escape(text)):
        heavy.load(repository.root)


def test_a_row_belongs_to_the_longest_path_and_a_light_test_to_none(repository: Repository) -> None:
    repository.definition["suites"][1]["rows"] = ["tests/deep/", "tests/test_a.py"]
    repository.write("light.json", '{"platform": ["tests/test_a.py::TestGroup"], "web": ["tests/light.test.ts"]}')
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
        "other/a.spec.ts > a": "outside",
    }
    assert {row: loaded.suite_of(row) for row in rows} == rows


# The tests of the source.


def test_pytest_functions_and_classes() -> None:
    source = """
import unittest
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
class TestBoth(Mixin, other.Unknown):
    async def test_own(self): ...
"""
    assert [test.name for test in heavy.pytest_tests(source, "f.py")] == [
        "f.py::test_plain",
        "f.py::test_async",
        "f.py::Base::test_base",
        "f.py::Child::test_child",
        "f.py::Child::test_base",
        "f.py::TestBoth::test_own",
        "f.py::TestBoth::test_mixed",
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
        ("it.each(table)\nconst b = 1; it('yes', f); /* open", ["yes"]),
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
    assert {committed.suite_of(test.name) for test in inventory.tests} >= {"platform-web", "platform-web-e2e"}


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


NOT_ON_THE_RELEASE_HEAD = {"platform-hub-volume.yml"}
"""Heavy suites that no release head needs today (ADR-1191 section 7: a hosted runner is no place for it)."""


def workflow(name: str) -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    return loaded


def literal(text: str, name: str) -> Any:
    """The value of the constant `name` in Python source, also inside of a workflow."""
    found = re.search(rf"^( *){name} = (?:frozenset\()?(\{{.*?\}})", text, re.DOTALL | re.MULTILINE)
    assert found is not None, name
    return ast.literal_eval(found.group(2))


def test_the_workflows_of_the_definition(committed: Any) -> None:
    names = {suite.name: suite.workflow for suite in committed.suites}
    for entry in committed.suites:
        assert workflow(entry.workflow)["name"] == entry.name
        if entry.called_by:
            uses = {job.get("uses") for job in workflow(names[entry.called_by])["jobs"].values()}
            assert f"./.github/workflows/{entry.workflow}" in uses


def test_every_other_list_of_the_heavy_suites_agrees(committed: Any) -> None:
    started = {suite.workflow: suite.name for suite in committed.suites if not suite.called_by}
    released = {file: name for file, name in started.items() if file not in NOT_ON_THE_RELEASE_HEAD}
    assert released.keys() | NOT_ON_THE_RELEASE_HEAD == started.keys()
    gate = (WORKFLOWS / "platform-release-gate.yml").read_text(encoding="utf-8")
    assert literal(gate, "HEAVY") == released
    calls = {job["uses"] for job in workflow("platform-release-suites.yml")["jobs"].values() if "uses" in job}
    assert calls == {f"./.github/workflows/{file}" for file in released}
    rule = (ROOT / "tests" / "platform" / "test_ci_start_rule.py").read_text(encoding="utf-8")
    assert literal(rule, "HEAVY_SUITES") == released.keys()
    checks = json.loads((ROOT / ".agent" / "ci.json").read_text(encoding="utf-8"))["checks"]
    named = {entry["name"] for entry in checks if entry.get("kind", "heavy") == "heavy"}
    assert named == {suite.check for suite in committed.suites if suite.check}


def test_the_documents_name_the_suites_of_the_definition(committed: Any) -> None:
    names = [suite.name for suite in committed.suites]
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert sorted(re.findall(r"^- Suite: `([^`]+)`$", contributing, re.MULTILINE)) == sorted(names)
    protocol = (ROOT / "docs" / "a38.md").read_text(encoding="utf-8")
    listed = re.search(r"The repository's heavy suites on GitHub Actions \(([^)]*)\)", protocol)
    assert listed is not None
    assert sorted(re.findall(r"`([^`]+)`", listed.group(1))) == sorted(names)
    spec = (ROOT / "docs" / "platform" / "spec" / "07-testing.md").read_text(encoding="utf-8")
    released = [suite.name for suite in committed.suites if suite.workflow not in NOT_ON_THE_RELEASE_HEAD]
    started = [suite.name for suite in committed.suites if suite.name in released and not suite.called_by]
    for text, form, expected in (
        (protocol, r"mandatory in stage 3\): ([^;]*);", released),
        (protocol, r"itself the heavy suites on GitHub Actions \(([^)]*)\)", started),
        (spec, r"heavy\s+suites \(([^)]*)\) run only", released),
    ):
        found = re.search(form, text)
        assert found is not None, form
        assert sorted(re.findall(r"`([^`]+)`", found.group(1))) == sorted(expected)


def test_the_check_runs_without_the_dependencies_of_the_project() -> None:
    done = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), "--help"], check=False, capture_output=True)
    assert done.returncode == 0, done.stderr
