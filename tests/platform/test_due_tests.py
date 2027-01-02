"""`scripts/due_tests.py`: it names the heavy test runs a change touches or a release needs, starts one run by itself
and enters its row. The commands of these tests are real processes in a small repository of their own."""

from __future__ import annotations

import csv
import fcntl
import functools
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import sys
import tempfile
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.platform.test_heavy_results_check import GROUP, MERGE, ONE, PAGES, RESULTS, UNITS, Repository

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("due_tests_under_test", ROOT / "scripts" / "due_tests.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


due = load()
NOW = datetime(2026, 12, 24, 12, tzinfo=UTC)
PYTEST = f'{shlex.quote(sys.executable)} -m pytest -m "%s" --junitxml={{out}}/%s.xml {{paths}}'
TESTS = """import pytest

@pytest.mark.parametrize("value", [1, 2])
def test_one(value): assert value
def test_device(): pytest.skip("no device")
class TestGroup:
    def test_two(self): ...
"""
PAGE = "web/tests/unit.test.ts"
NPX = """#!/usr/bin/env python3
import json, os, sys, time
file = os.path.abspath("tests/unit.test.ts")
listed = next((word.split("=")[1] for word in sys.argv if word.startswith("--json=")), "")
if listed:
    json.dump([{"file": file, "name": "adds"}], open(listed, "w"))
else:
    test = {"ancestorTitles": [], "title": "adds", "status": "passed", "duration": 2}
    entry = {"name": file, "status": "passed", "startTime": time.time() * 1000, "assertionResults": [test]}
    json.dump({"success": True, "testResults": [entry]}, open(os.environ["VITEST_RESULTS"], "w"))
"""


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repository:
    """The runs of the small repository, none of which ever ran, with commands that work."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", None)
    # four processes of pytest per run: none loads the plugins of this installation that the small repository never uses
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    made = Repository(tmp_path / "repository", tmp_path)
    made.write("tests/test_a.py", TESTS)
    made.write("scripts/leave_out.py", (ROOT / "scripts" / "leave_out.py").read_text(encoding="utf-8"))
    made.write("pytest.ini", "[pytest]\nmarkers =\n    timing: a time bound\n")
    made.definition["kinds"][0]["commands"] = [PYTEST % ("not timing", "results"), PYTEST % ("timing", "timing")]
    made.definition["kinds"][1]["commands"] = ["VITEST_RESULTS={out}/results.json npx vitest run {paths}"]
    made.definition["kinds"][3]["commands"] = ["true", "true"]
    made.definition["code"] = {"src/": ["tests/"]}
    made.definition["runs"][1]["paths"].append("tests/group/")
    made.rows = dict.fromkeys(made.rows, "0,0,,")
    made.save()
    return made


def call(repository: Repository, *args: str, now: datetime | None = None, stdin: str = "") -> int:
    return int(due.main(args, repository.root, now, io.StringIO(stdin)))


def rows(repository: Repository) -> dict[str, Any]:
    """The rows of the runs that ran."""
    held = due.results.held(repository.root / RESULTS)
    return {name: run for name, run in held.items() if run != due.results.EMPTY}


def left(repository: Repository) -> list[str]:
    """What a run left in the directory for temporary files."""
    return [path.name for path in repository.out.iterdir() if path.name.startswith("heavy-run-")]


def test_a_run_is_started_alone_and_entered(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    before = datetime.now(UTC).replace(microsecond=0)
    assert call(repository, "run", ONE) == 0
    [(name, run)] = rows(repository).items()
    assert (name, run.result, run.cores) == (ONE, "pass", str(len(os.sched_getaffinity(0))))
    assert before <= due.check.time_of(run.last_run) <= datetime.now(UTC)
    assert left(repository) == []
    assert not list(repository.root.rglob("results.xml"))
    assert not (repository.root / ".pytest_cache").exists()
    out, err = capfd.readouterr()
    assert json.loads(out) == dict(
        zip(due.FIELDS, (due.SCHEMA, ONE, *run[:-1], json.loads(out)["sources"]), strict=True)
    )
    assert f"{ONE}: pass" in err


def test_a_red_run_is_entered_red_and_the_others_still_run(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    repository.write("tests/test_a.py", TESTS.replace("assert value", "assert value == 1"))
    assert call(repository, "run", ONE, GROUP) == 1
    assert {name: run.result for name, run in rows(repository).items()} == {ONE: "fail", GROUP: "pass"}
    assert len(capfd.readouterr().out.splitlines()) == 2


@pytest.mark.parametrize("workers", ["", "-p xdist.plugin -n 2 "])
@pytest.mark.parametrize(
    ("red", "result"),
    [
        ("group", {ONE: "pass", GROUP: "fail"}),
        ("generated", {ONE: "fail", GROUP: "pass"}),
        ("longer", {ONE: "fail", GROUP: "pass"}),
        ("case", {ONE: "pass", GROUP: "fail"}),
        ("sibling", {ONE: "fail", GROUP: "pass"}),
        ("sibling class", {ONE: "fail", GROUP: "pass"}),
    ],
)
def test_each_test_of_a_shared_file_runs_in_one_run(
    repository: Repository, workers: str, red: str, result: dict[str, str]
) -> None:
    """`GROUP` names a class and a test of the file and `ONE` has the rest: also a test that only a call makes, which no
    list of the source knows, a class whose name begins like the other run's, and a test or class whose name holds `::`
    and so reads like a child of the other run's."""
    repository.definition["runs"][1]["paths"].append("tests/test_a.py::test_named")
    commands = repository.definition["kinds"][0]["commands"]
    repository.definition["kinds"][0]["commands"] = [
        command.replace("-m pytest ", f"-m pytest {workers}") for command in commands
    ]
    repository.save()
    source = TESTS.replace("test_two(self): ...", f"test_two(self): assert {red != 'group'}")
    source += f"class TestGroupOfOthers:\n    def test_three(self): assert {red != 'longer'}\n"
    source += f"def made():\n    assert {red != 'generated'}\nglobals()['test_generated'] = made\n"
    source += f"@pytest.mark.parametrize('value', ['a::b'])\ndef test_named(value): assert {red != 'case'}\n"
    source += f"def beside():\n    assert {red != 'sibling'}\nglobals()['test_named::extra'] = beside\n"
    source += f"def inside(self):\n    assert {red != 'sibling class'}\n"
    source += "globals()['TestGroup::extra'] = type('Extra', (), {'test_inside': inside})\n"
    repository.write("tests/test_a.py", source)
    assert call(repository, "run", ONE, GROUP) == 1
    assert {name: run.result for name, run in rows(repository).items()} == result


@pytest.mark.parametrize(("value", "code", "result"), [("0", 0, "pass"), ("1", 1, "fail")])
def test_a_strict_expected_failure_is_a_result(repository: Repository, value: str, code: int, result: str) -> None:
    """What pytest itself writes: the mark that holds passes, one a repair made needless fails the run."""
    expected = f"@pytest.mark.xfail(strict=True, reason='later')\ndef test_later(): assert {value}\n"
    repository.write("tests/test_a.py", TESTS + expected)
    assert call(repository, "run", ONE) == code
    assert {name: run.result for name, run in rows(repository).items()} == {ONE: result}


def test_an_expected_failure_that_never_starts_is_no_result(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    """`run=False` leaves the test out, whatever its code does: the run has no result and its row stays."""
    never = "@pytest.mark.xfail(run=False, reason='later')\ndef test_later(): assert 0\n"
    repository.write("tests/test_a.py", TESTS + never)
    call(repository, "run", ONE)
    assert rows(repository) == {}
    assert "tests/test_a.py::test_later is missing or skipped" in "".join(capfd.readouterr())


def test_every_test_passed_and_the_command_failed_is_a_failure(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = iter([0, 1, 5])
    shell = due.shell

    def run(command: str, root: Path) -> int:
        shell(command, root)
        return next(codes)

    monkeypatch.setattr(due, "shell", run)
    assert call(repository, "run", GROUP) == 1
    assert rows(repository)[GROUP].result == "fail"


@pytest.mark.parametrize(
    ("source", "why"),
    [
        (TESTS + "def test_skips(): pytest.skip('no')\n", "tests/test_a.py::test_skips is missing or skipped"),
        (TESTS + "raise OSError\n", "its tests cannot be listed (exit code 2)"),
        ("import pytest\npytestmark = pytest.mark.skip\ndef test_device(): ...\n", "no test of it ran"),
    ],
)
def test_a_run_without_a_result_keeps_its_row(
    repository: Repository, capfd: pytest.CaptureFixture[str], source: str, why: str
) -> None:
    repository.write("tests/test_a.py", source)
    assert call(repository, "run", ONE) == 2
    assert rows(repository) == {}
    out, err = capfd.readouterr()
    assert out == ""
    assert f"{ONE}: no result, {why}" in err


def test_a_run_that_cannot_start_here_is_named_and_the_next_one_runs(
    repository: Repository, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.definition["kinds"][0]["needs"] = ["bash", "web/tests/", "A_SERVER"]
    repository.definition["kinds"][2]["commands"] = ["no-such-program {paths}"]
    repository.save()
    monkeypatch.delenv("A_SERVER", raising=False)
    assert call(repository, "run", ONE, "gone", PAGES, MERGE) == 2
    assert {name: run.result for name, run in rows(repository).items()} == {MERGE: "pass"}
    err = capfd.readouterr().err
    assert f"{ONE}: no result, A_SERVER is not set; scripts/measuring_setup.sh prepares a VM for every run" in err
    assert "gone: no result, no such run in tests/platform/heavy-suites.json" in err
    assert f"{PAGES}: no result, a program is missing here (exit code 127): cd web && no-such-program" in err
    monkeypatch.setenv("A_SERVER", "here")
    assert call(repository, "run", ONE) == 0
    # a check without a report would be entered red for a program or a package that is not there
    for need, why in (("web/node_modules/", "is not installed"), ("no-such-program", "the program no-such-program is")):
        repository.definition["kinds"][3]["needs"] = [need]
        repository.rows[MERGE] = "0,0,,"
        repository.save()
        assert call(repository, "run", MERGE) == 2
        assert f"{MERGE}: no result, " in (err := capfd.readouterr().err)
        assert why in err
        assert MERGE not in rows(repository)


def test_the_options_of_the_caller_reach_no_run(repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
    """Such an option could leave a case out of both the list and the run."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "--no-such-option")
    assert call(repository, "run", ONE) == 0
    assert rows(repository)[ONE].result == "pass"


def test_a_command_that_wrote_no_report_gives_no_result(
    repository: Repository, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = due.shell
    monkeypatch.setattr(due, "shell", lambda command, root: shell(command, root) if "--collect-only" in command else 0)
    assert call(repository, "run", GROUP) == 2
    assert f"{GROUP}: no result, no test of it ran" in capfd.readouterr().err


def test_a_report_that_is_cut_off_gives_no_result(
    repository: Repository, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = due.shell

    def run(command: str, root: Path) -> int:
        code = int(shell(command, root))
        if "--collect-only" not in command:
            Path(command.partition("--junitxml=")[2].split()[0]).write_text("<testsuite>", encoding="utf-8")
        return code

    monkeypatch.setattr(due, "shell", run)
    assert call(repository, "run", GROUP) == 2
    assert f"{GROUP}: no result, cut off or not a whole report" in capfd.readouterr().err


def test_a_check_without_a_report_passes_with_all_of_its_commands(repository: Repository) -> None:
    repository.definition["kinds"][3]["commands"] = ["true", "false", "touch not-reached"]
    repository.save()
    assert call(repository, "run", MERGE) == 1
    assert rows(repository)[MERGE].result == "fail"
    assert not (repository.root / "not-reached").exists()


def test_a_run_of_vitest_lists_its_tests_first(repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
    programs = repository.out / "bin"
    programs.mkdir()
    (programs / "npx").write_text(NPX, encoding="utf-8")
    (programs / "npx").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
    assert call(repository, "run", UNITS) == 0
    assert rows(repository)[UNITS].result == "pass"


def test_the_list_of_each_kind_of_test() -> None:
    out = Path("/a b")
    assert due.listing("pytest", "pytest x", out) == (
        "pytest x --collect-only -q > '/a b/list.txt'",
        out / "list.txt",
    )
    assert due.listing("vitest", "R=r npx vitest run x", out) == (
        "R=r npx vitest list --json='/a b/list.json' x",
        out / "list.json",
    )
    command = "R='/a b'/results.json npx playwright test --reporter=json x"
    assert due.listing("playwright", command, out) == (f"{command} --list > /dev/null", out / "results.json")


def test_each_command_of_the_definition_has_a_list() -> None:
    kinds = due.heavy.load(ROOT).kinds.values()
    commands = [(kind, command) for kind in kinds for command in kind.commands if not kind.job]
    assert {kind.discovery for kind, _command in commands} == {"pytest", "vitest", "playwright"}
    for kind, command in commands:
        assert "{out}/results" in command, kind.name
        assert ("vitest run " in command) == (kind.discovery == "vitest"), kind.name


def test_two_runs_that_share_something_wait_for_each_other(repository: Repository) -> None:
    repository.definition["kinds"][3]["alone"] = "one address"
    repository.save()
    second = threading.Thread(target=call, args=(repository, "run", MERGE))
    name = f"heavy-run-{hashlib.sha256(b'one address').hexdigest()[:16]}.lock"
    with open(repository.out / name, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        second.start()
        second.join(0.5)
        assert second.is_alive()
        assert rows(repository) == {}
    second.join(20)
    assert rows(repository)[MERGE].result == "pass"


def test_another_checkout_enters_the_line_of_a_run(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    assert call(repository, "run", ONE, MERGE) == 0
    ran = rows(repository)
    text = f"some output\n{capfd.readouterr().out}the end\n"
    repository.save()
    assert rows(repository) == {}
    assert call(repository, "enter", stdin=text) == 0
    assert rows(repository) == ran
    # a line of other tests, and one of other commands
    repository.write("tests/test_a.py", TESTS + "\n")
    assert call(repository, "enter", stdin=text) == 1
    assert "the line is of other test files or commands than the ones here" in capfd.readouterr().err


def test_a_red_line_is_entered_and_named(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    assert call(repository, "run", MERGE) == 0
    line = capfd.readouterr().out.replace('"pass"', '"fail"')
    repository.save()
    assert call(repository, "enter", stdin=line) == 1
    assert rows(repository)[MERGE].result == "fail"


def test_a_line_older_than_the_row_is_not_reported_as_entered(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    assert call(repository, "run", MERGE) == 0
    line = capfd.readouterr().out
    newer = f"{datetime.now(UTC) + timedelta(minutes=1):%Y-%m-%dT%H:%M:%SZ}"
    repository.rows[MERGE] = f"{newer},1.000,4,fail"
    repository.save()
    assert call(repository, "enter", stdin=line) == 1
    assert f"{MERGE}: pass, not entered: the row of {newer} (fail) stays" in capfd.readouterr().err
    assert rows(repository)[MERGE].last_run == newer


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"test": "gone"}, "gone: no run of"),
        ({"last_run": "yesterday"}, "out of its form"),
        ({"last_run": "2999-12-24T09:00:00Z"}, "in the future"),
        ({"duration_seconds": "-1.000"}, "out of its form"),
        ({"cpu_cores": "0"}, "out of its form"),
        ({"cpu_cores": 4}, "no line of a run"),
        ({"result": ""}, "out of its form"),
        ({"more": "x"}, "no line of a run"),
        ({"schema": "heavy-run/v1", "sources": "0" * 64}, "other test files or commands"),
    ],
)
def test_a_line_out_of_its_form_is_refused(
    repository: Repository, capfd: pytest.CaptureFixture[str], change: dict[str, Any], text: str
) -> None:
    assert call(repository, "run", MERGE) == 0
    line = json.dumps({**json.loads(capfd.readouterr().out), **change})
    repository.save()
    assert call(repository, "enter", stdin=line) == 1
    assert text in capfd.readouterr().err
    assert rows(repository) == {}


@pytest.mark.parametrize(
    ("text", "why"),
    [("", "holds no line of a run"), ('{"schema": "heavy-run/v1", "te', "no line of a run")],
)
def test_input_without_a_whole_line_is_refused(
    repository: Repository, capfd: pytest.CaptureFixture[str], text: str, why: str
) -> None:
    assert call(repository, "enter", stdin=text) == 1
    assert why in capfd.readouterr().err


def test_what_a_change_touches(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    fresh = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.rows[UNITS] = fresh
    base = repository.commit()
    assert call(repository, "list", "--base", base) == 0
    assert capfd.readouterr().out == f"0 heavy test runs touched since {base[:12]}, 0 ignored\n"
    repository.write("tests/test_a.py", TESTS + "\n")
    repository.write("src/group/new.py", "")
    repository.write("web/tests/unit.test.ts", "it('adds', () => {});\n\n")
    repository.write("src/any.py", "")
    repository.write("NOTES.md", "")
    repository.rows[ONE] = fresh
    repository.save()
    assert call(repository, "list", "--base", base) == 0
    assert capfd.readouterr().out.splitlines() == [
        f"3 heavy test runs touched since {base[:12]}, 0 ignored",
        f"- {GROUP}: not renewed (src/group/new.py and 1 more)",
        f"- {ONE}: pass (tests/test_a.py)",
        # a fresh row from before the change does not count
        f"- {UNITS}: not renewed (web/tests/unit.test.ts)",
        "",
        "1 central files touch no run by themselves",
        "- src/any.py",
    ]


def test_no_name_of_a_run_holds_the_separator() -> None:
    assert not [run.name for run in due.heavy.load(ROOT).runs if ";" in run.name or run.name != run.name.strip()]


def test_the_check_of_what_a_change_touches(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    base = repository.commit()
    repository.git("branch", "develop")
    assert call(repository, "check", "--base", "develop") == 0
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.commit()
    capfd.readouterr()
    assert call(repository, "check", "--base", "develop") == 1
    assert capfd.readouterr().out.splitlines() == [
        f"1 heavy test runs touched since {base[:12]}, 0 ignored",
        f"- {UNITS}: not renewed ({PAGE})",
        "",
        "Start each one alone, enter the line it prints, commit the row (a red run needs its repair first):",
        f"  python3 scripts/due_tests.py run {shlex.quote(UNITS)}",
    ]
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,fail"
    repository.commit()
    assert call(repository, "check", "--base", "develop") == 1
    assert f"- {UNITS}: fail ({PAGE})" in capfd.readouterr().out
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,pass"
    repository.save()  # entered, not committed yet
    assert call(repository, "check", "--base", "develop") == 0
    repository.commit()
    assert call(repository, "check", "--base", "develop") == 0


def test_an_ignored_run_holds_no_change_back(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    until = "2027-01-10T00:00:00Z"
    repository.rows[UNITS] = f"0,0,,,{until}"  # from before ADR-3374
    base = repository.commit()
    repository.write(PAGE, "it('adds', () => {});\\n\\n")
    for run, state in (("0,0,,", "not renewed"), ("2026-12-24T09:00:00Z,1.000,4,fail", "fail")):
        repository.rows[UNITS] = f"{run},{until}"
        repository.commit()
        capfd.readouterr()
        assert call(repository, "check", "--base", base, now=NOW) == 0
        assert capfd.readouterr().out.splitlines() == [
            f"1 heavy test runs touched since {base[:12]}, 1 ignored",
            f"- {UNITS}: {state}, ignored until {until} ({PAGE})",
        ]
        assert (
            call(repository, "check", "--base", base, now=datetime(2027, 1, 10, tzinfo=UTC)) == 1
        )  # its time has come
        assert f"- {UNITS}: {state} ({PAGE})" in capfd.readouterr().out
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,pass"
    repository.rows[ONE] = "0,0,,,2027-01-23T12:00:01Z"  # no run the change touches, and never valid
    repository.commit()
    assert call(repository, "check", "--base", base, now=NOW) == 1
    assert f"- {ONE}: ignored for over 30 days" in capfd.readouterr().out


TASK = "01a2b852-4481-792b-b74a-ad21e12f5c24"
UNNAMED = "without the ID of the task that repairs it or an overrun"
OVER = "506.2 ms: SELECT 1, 'pulls'"
FAR = "is not a time in the future, at most 3 days ahead"


@pytest.mark.parametrize(
    ("until", "task", "why"),
    [
        ("2026-12-27T12:00:00Z", TASK, ""),
        ("2026-12-27T12:00:00Z", "", f"ignored until 2026-12-27T12:00:00Z {UNNAMED}"),
        ("2026-12-27T12:00:01Z", TASK, f"2026-12-27T12:00:01Z {FAR}"),
        ("2026-12-24T11:00:00Z", "", ""),  # its time has come
    ],
)
def test_a_row_the_branch_ignores_names_its_task_and_lasts_3_days(
    repository: Repository, capfd: pytest.CaptureFixture[str], until: str, task: str, why: str
) -> None:
    """In any row, whether the change touches it or not, and committed or not."""
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    base = repository.commit()
    due.results.ignore(repository.root / RESULTS, UNITS, until, NOW, task)
    for committed in (False, True):
        if committed:
            repository.commit()
        capfd.readouterr()
        assert call(repository, "check", "--base", base, now=NOW) == int(bool(why))
        assert (f"- {UNITS}: {why}" in capfd.readouterr().out.splitlines()) == bool(why)


@pytest.mark.parametrize(
    ("until", "why", "result", "message"),
    [
        ("2027-01-23T12:00:00Z", OVER, "fail", ""),
        ("2027-01-23T12:00:00Z", TASK, "fail", f"2027-01-23T12:00:00Z {FAR}"),
        ("2026-12-26T00:00:00Z", "", "fail", f"ignored until 2026-12-26T00:00:00Z {UNNAMED}"),
        ("2026-12-26T00:00:00Z", "99.9 ms: COMMIT", "fail", f"ignored until 2026-12-26T00:00:00Z {UNNAMED}"),
        (
            "2026-12-26T00:00:00Z",
            OVER,
            "pass",
            "ignored until 2026-12-26T00:00:00Z for an overrun, but its last run is not red",
        ),
    ],
)
def test_only_an_overrun_of_a_red_run_needs_no_task(
    repository: Repository, capfd: pytest.CaptureFixture[str], *, until: str, why: str, result: str, message: str
) -> None:
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    repository.rows[UNITS] = f"2026-12-24T09:00:00Z,1.000,4,{result}"
    base = repository.commit()
    due.results.ignore(repository.root / RESULTS, UNITS, until, NOW, why)
    repository.commit()
    capfd.readouterr()
    assert call(repository, "check", "--base", base, now=NOW) == int(bool(message))
    assert (f"- {UNITS}: {message}" in capfd.readouterr().out.splitlines()) == bool(message)


def test_a_time_of_the_base_stays_and_is_extended_only_with_a_task(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    old, soon = "2027-01-10T00:00:00Z", "2026-12-25T00:00:00Z"
    repository.rows |= {UNITS: f"0,0,,,{old}", ONE: f"0,0,,,{soon}"}
    base = repository.commit()
    repository.git("branch", "develop")
    assert call(repository, "check", "--base", "develop", now=NOW) == 0
    due.results.ignore(file, UNITS, soon, NOW)  # a shorter time is no new one
    assert call(repository, "check", "--base", "develop", now=NOW) == 0
    due.results.ignore(file, ONE, "2026-12-26T00:00:00Z", NOW)
    capfd.readouterr()
    assert call(repository, "check", "--base", "develop", now=NOW) == 1
    assert f"- {ONE}: ignored until 2026-12-26T00:00:00Z {UNNAMED}" in capfd.readouterr().out
    due.results.ignore(file, ONE, "2026-12-26T01:00:00Z", NOW, TASK)
    assert call(repository, "check", "--base", "develop", now=NOW) == 0
    repository.git("checkout", "--quiet", "--force", base)
    repository.git("clean", "--quiet", "--force", "-d")
    repository.rows[ONE] = "0,0,,,2026-12-26T00:00:00Z"  # a line of the CSV file can name no task
    repository.save()
    assert call(repository, "check", "--base", "develop", now=NOW) == 1


@pytest.mark.parametrize(
    ("until", "why", "message"),
    [
        ("2026-12-26T00:00:00Z", TASK, ""),
        ("2026-12-26T00:00:00Z", "", f"ignored until 2026-12-26T00:00:00Z {UNNAMED}"),
        ("2027-01-10T00:00:00Z", TASK, f"2027-01-10T00:00:00Z {FAR}"),
        ("2027-01-23T12:00:00Z", "", f"2027-01-23T12:00:00Z {FAR}"),
        ("2027-01-23T12:00:00Z", OVER, ""),
    ],
)
def test_the_overrun_of_the_base_holds_no_newer_failure(
    repository: Repository, capfd: pytest.CaptureFixture[str], until: str, why: str, message: str
) -> None:
    """Red on the old state: the later time of the base let every reason through, and none."""
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,fail"
    repository.save()
    due.results.ignore(file, UNITS, "2027-01-23T12:00:00Z", NOW, OVER)
    base = repository.commit()
    assert call(repository, "check", "--base", base, now=NOW) == 0
    rows = due.results.held(file)
    rows[UNITS] = rows[UNITS]._replace(last_run="2026-12-24T11:00:00Z", ignored_until=until)
    due.results.save(file, rows, NOW, {UNITS: why})
    assert due.results.held(file)[UNITS] == rows[UNITS]
    capfd.readouterr()
    assert call(repository, "check", "--base", base, now=NOW) == int(bool(message))
    assert (f"- {UNITS}: {message}" in capfd.readouterr().out.splitlines()) == bool(message)


@pytest.mark.parametrize(
    ("base", "covered"),
    [
        ("2026-12-29T23:00:00Z", True),
        ("2026-12-29T22:59:59Z", False),
        ("2026-12-29T23:00:00+00:00", False),  # no check reads this form
        ("2027-02-10T00:00:00Z", False),  # nor a time over 30 days ahead
        ("", False),
    ],
)
def test_only_a_time_in_force_on_the_base_covers_a_row(
    repository: Repository, capfd: pytest.CaptureFixture[str], *, base: str, covered: bool
) -> None:
    """The branch changes the time in the CSV file, which can name no reason. Red on the old state: a time that ignored
    nothing on the base let the one that does through unjudged."""
    until = "2026-12-29T23:00:00Z"
    run = due.results.Run("2026-12-24T09:00:00Z", "1.000", "4", "fail", until)
    old = run._replace(last_run="2026-12-24T09:00:00+00:00", ignored_until=base)
    assert due.covers(old, TASK, run, "", NOW) is covered
    assert due.covers(old, OVER, run, OVER, NOW) is covered  # the same run, whichever form it is written in
    repository.rows[UNITS] = f"2026-12-24T09:00:00Z,1.000,4,fail,{base}"
    start = repository.commit()
    repository.rows[UNITS] = f"2026-12-24T09:00:00Z,1.000,4,fail,{until}"
    repository.save()
    capfd.readouterr()
    assert call(repository, "check", "--base", start, now=NOW) == int(not covered)
    assert (f"- {UNITS}: {until} {FAR}" in capfd.readouterr().out.splitlines()) is not covered


def test_a_task_named_for_a_far_overrun_lets_no_newer_failure_through(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    """A line the script refuses to write, by hand on the base: its time would hide every later failure."""
    file, far = repository.root / RESULTS, "2027-01-23T12:00:00Z"
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,fail"
    repository.save()
    for why in (f"506.2 ms: SELECT {'x' * 120}", TASK):  # a long line stays beside the one after it
        due.results.ignore(file, UNITS, far, NOW, why)
    base = repository.commit()
    assert call(repository, "check", "--base", base, now=NOW) == 0
    rows = due.results.held(file)
    rows[UNITS] = rows[UNITS]._replace(last_run="2026-12-24T11:00:00Z")
    due.results.save(file, rows, NOW, {UNITS: TASK})
    assert due.results.held(file)[UNITS] == rows[UNITS]
    capfd.readouterr()
    assert call(repository, "check", "--base", base, now=NOW) == 1
    assert f"- {UNITS}: {far} {FAR}" in capfd.readouterr().out.splitlines()


@pytest.mark.parametrize(
    ("until", "why", "message"),
    [
        ("2027-01-23T12:00:00Z", TASK, f"2027-01-23T12:00:00Z {FAR}"),
        ("2027-01-23T12:00:00Z", "", f"2027-01-23T12:00:00Z {FAR}"),
        ("2026-12-26T00:00:00Z", "", f"ignored until 2026-12-26T00:00:00Z {UNNAMED}"),
        ("2026-12-26T00:00:00Z", TASK, ""),
        ("2027-01-23T12:00:00Z", "507.0 ms: COMMIT", ""),
    ],
)
def test_nothing_takes_the_place_of_an_overrun_of_the_base_with_its_far_time(
    repository: Repository, capfd: pytest.CaptureFixture[str], until: str, why: str, message: str
) -> None:
    """The entry of the overrun is removed and another one gives its run the time. Red on the old state: nothing said
    any more that the time was for one run, so it would have held every later failure."""
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,fail"
    repository.save()
    due.results.ignore(file, UNITS, "2027-01-23T12:00:00Z", NOW, OVER)
    base = repository.commit()
    for entry in file.with_suffix("").glob("*.csv"):
        entry.unlink()
    due.results.ignore(file, UNITS, until, NOW, why)
    capfd.readouterr()
    assert call(repository, "check", "--base", base, now=NOW) == int(bool(message))
    assert (f"- {UNITS}: {message}" in capfd.readouterr().out.splitlines()) == bool(message)


def test_a_time_a_merge_brings_from_develop_is_none_of_the_branch(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    repository.commit()
    repository.git("branch", "topic")
    repository.rows[UNITS] = "0,0,,,2027-01-10T00:00:00Z"
    develop = repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.write("NOTES.md", "")
    repository.git("add", "--all")
    repository.git("commit", "--quiet", "--message", "a change")
    repository.git("merge", "--quiet", "--no-commit", develop)  # the branch left develop before the time
    assert call(repository, "check", "--base", develop, now=NOW) == 0
    assert UNNAMED not in capfd.readouterr().out


def test_a_change_of_the_ignored_time_alone_is_no_run(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    """Neither one of the branch, nor does it hide that develop held the run."""
    run = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.rows[UNITS] = run
    base = repository.commit()
    repository.write(PAGE, "it('adds', () => {});\\n\\n")
    repository.rows[UNITS] = f"{run},2026-12-24T11:00:00Z"
    repository.commit()
    assert call(repository, "check", "--base", base, now=NOW) == 1
    assert f"- {UNITS}: not renewed ({PAGE})" in capfd.readouterr().out
    repository.git("checkout", "--quiet", "-b", "develop", base)
    repository.rows[UNITS] = f"2026-12-24T10:00:00Z,1.000,4,pass,{'2027-01-10T00:00:00Z'}"
    develop = repository.commit()
    repository.git("checkout", "--quiet", "-")
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,pass"  # copied from develop, not run here
    repository.commit()
    assert call(repository, "check", "--base", develop, now=NOW) == 1


def test_a_newer_row_of_develop_leaves_a_run_renewed(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    repository.commit()
    repository.git("branch", "topic")
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,pass"  # develop, after the run of the branch
    develop = repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.commit()
    repository.git("merge", "--quiet", "--strategy-option", "theirs", "--message", "take develop", develop)
    assert rows(repository)[UNITS].last_run == "2026-12-24T10:00:00Z"
    assert call(repository, "check", "--base", develop) == 0
    assert f"- {UNITS}: pass ({PAGE})" in capfd.readouterr().out
    # a newer row of develop alone renews nothing for a branch that ran nothing
    repository.git("checkout", "--quiet", "-b", "other", f"{develop}~1")
    repository.write(PAGE, "it('adds', () => {});\n\n\n")
    repository.git("commit", "--quiet", "--all", "--message", "a change without a run")
    repository.git("merge", "--quiet", "--message", "take develop", develop)
    assert call(repository, "check", "--base", develop) == 1


def test_an_older_pass_hides_no_newer_failure(repository: Repository, capfd: pytest.CaptureFixture[str]) -> None:
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    base = repository.commit()
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,fail"
    repository.commit()
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.commit()
    assert call(repository, "check", "--base", base) == 1
    assert f"- {UNITS}: fail ({PAGE})" in capfd.readouterr().out
    repository.rows[UNITS] = "2026-12-24T11:00:00Z,1.000,4,pass"
    repository.commit()
    assert call(repository, "check", "--base", base) == 0
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.commit()
    assert call(repository, "check", "--base", base) == 1
    assert f"- {UNITS}: older than the run of the branch ({PAGE})" in capfd.readouterr().out


def test_a_newer_pass_of_develop_hides_no_failure_of_the_branch(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    repository.commit()
    repository.git("branch", "topic")
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,pass"
    develop = repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,fail"
    repository.commit()
    repository.git("merge", "--quiet", "--strategy-option", "theirs", "--message", "take develop", develop)
    assert rows(repository)[UNITS].result == "pass"
    assert call(repository, "check", "--base", develop) == 1
    assert f"- {UNITS}: fail ({PAGE})" in capfd.readouterr().out
    # nor when the merge keeps the failure and a later commit takes the row of develop
    repository.git("reset", "--quiet", "--hard", "HEAD~1")
    repository.git("merge", "--quiet", "--strategy-option", "ours", "--message", "keep the failure", develop)
    assert rows(repository)[UNITS].result == "fail"
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,pass"
    repository.commit()
    assert call(repository, "check", "--base", develop) == 1
    assert f"- {UNITS}: fail ({PAGE})" in capfd.readouterr().out


@pytest.mark.parametrize("ran", ["2026-12-24T10:00:00Z", "2026-12-24T10:00:00"], ids=["UTC", "without a time zone"])
@pytest.mark.parametrize("moved", [False, True])
def test_a_row_of_develop_is_no_run_of_the_branch_without_a_merge_either(
    repository: Repository, capfd: pytest.CaptureFixture[str], moved: bool, ran: str
) -> None:
    repository.commit()
    repository.git("branch", "topic")
    repository.rows[UNITS] = f"{ran},1.000,4,pass"
    develop = repository.commit()
    if moved:
        repository.rows[UNITS] = "2026-12-24T12:00:00Z,1.000,4,pass"
        develop = repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.rows[UNITS] = f"{ran},1.000,4,pass"
    assert call(repository, "check", "--base", develop) == 1  # not committed yet
    repository.commit()
    assert call(repository, "check", "--base", develop) == 1
    assert capfd.readouterr().out.count(f"- {UNITS}: not renewed ({PAGE})") == 2


def test_an_older_pass_in_place_of_a_failure_of_develop_is_no_run(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    repository.rows[UNITS] = "2026-12-24T10:00:00Z,1.000,4,fail"
    base = repository.commit()
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.commit()
    assert call(repository, "check", "--base", base) == 1
    assert f"- {UNITS}: not renewed ({PAGE})" in capfd.readouterr().out


def test_a_row_entered_in_a_merge_is_one_of_the_branch(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    base = repository.commit()
    repository.git("branch", "topic")
    repository.rows[ONE] = "2026-12-24T08:00:00Z,1.000,4,pass"
    develop = repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.git("commit", "--quiet", "--all", "--message", "a change")
    repository.git("merge", "--quiet", "--no-commit", develop)
    assert call(repository, "check", "--base", develop) == 1
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.commit()
    assert repository.git("rev-list", "--count", "--merges", f"{base}..HEAD") == "1"
    assert call(repository, "check", "--base", develop) == 0
    assert set(due.renewed(repository.root, base, develop)) == {UNITS}  # not the row of develop


def test_a_run_entered_in_a_folder_of_entries_is_one_of_the_branch(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    """A list with a folder beside it (ADR-3245): the branch renewed what it added, whatever develop entered, and
    whether it is committed or superseded meanwhile."""
    folder = RESULTS.removesuffix(".csv")
    repository.write(f"{folder}/README.md", "What these files are.\n")
    repository.commit()
    repository.git("branch", "topic")

    def ran(at: str, result: str, name: str = UNITS) -> None:
        run = due.results.Run(at, "1.000", "4", result)
        held = due.results.held(repository.root / RESULTS)
        due.results.save(repository.root / RESULTS, held | {name: run}, NOW)

    def judged(base: str) -> tuple[int, str]:
        capfd.readouterr()
        code = call(repository, "check", "--base", base, now=NOW)
        return code, capfd.readouterr().out.splitlines()[1]

    ran("2026-12-24T10:00:00Z", "pass")
    develop = repository.commit()
    repository.git("checkout", "--quiet", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    assert judged(develop) == (1, f"- {UNITS}: not renewed ({PAGE})")
    due.results.ignore(repository.root / RESULTS, UNITS, "2026-12-25T00:00:00Z", NOW, TASK)  # that is no run
    assert judged(develop)[1] == f"- {UNITS}: not renewed, ignored until 2026-12-25T00:00:00Z ({PAGE})"
    ran("2026-12-24T09:00:00Z", "fail")
    assert judged(develop) == (1, f"- {UNITS}: fail ({PAGE})")  # not committed yet
    repository.commit()
    ran("2026-12-24T09:30:00Z", "pass")
    assert judged(develop) == (0, f"- {UNITS}: pass ({PAGE})")
    repository.commit()
    assert judged(develop) == (0, f"- {UNITS}: pass ({PAGE})")
    # a file of another form holds the branch only until it is removed
    wrong = f"{folder}/20261224T093000Z-0011aabb.csv"
    repository.write(wrong, "of another form\n")
    repository.commit()
    assert call(repository, "check", "--base", develop, now=NOW) == 2
    (repository.root / wrong).unlink()
    repository.commit()
    assert judged(develop) == (0, f"- {UNITS}: pass ({PAGE})")
    repository.git("merge", "--quiet", "--message", "take develop", develop)
    assert rows(repository)[UNITS].last_run == "2026-12-24T10:00:00Z"
    assert judged(develop) == (0, f"- {UNITS}: pass ({PAGE})")
    ran("2026-12-24T11:00:00Z", "fail")
    repository.commit()
    assert judged(develop) == (1, f"- {UNITS}: fail ({PAGE})")
    # a merge brings the entry of develop, and that alone is no run of the branch
    repository.git("checkout", "--quiet", "-b", "other", f"{develop}~1")
    repository.write(PAGE, "it('adds', () => {});\n\n\n")
    repository.git("commit", "--quiet", "--all", "--message", "a change without a run")
    repository.git("merge", "--quiet", "--message", "take develop", develop)
    assert judged(develop) == (1, f"- {UNITS}: not renewed ({PAGE})")
    due.results.ignore(
        repository.root / RESULTS, UNITS, "2026-12-25T00:00:00Z", NOW, TASK
    )  # repeats the run of develop
    repository.commit()
    assert "not renewed, ignored until" in judged(develop)[1]


def test_a_file_that_is_not_named_as_an_entry_holds_the_branch_only_until_it_is_removed(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    """Also when the commit that removes it ignores a row, which is compared with the list before that commit."""
    folder = RESULTS.removesuffix(".csv")
    repository.write(f"{folder}/README.md", "What these files are.\n")
    develop = repository.commit()
    repository.git("checkout", "--quiet", "-b", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.write(f"{folder}/results.csv", "")
    repository.commit()
    assert call(repository, "check", "--base", develop, now=NOW) == 2
    (repository.root / folder / "results.csv").unlink()
    due.results.ignore(repository.root / RESULTS, UNITS, "2026-12-25T00:00:00Z", NOW, TASK)
    repository.commit()
    capfd.readouterr()
    call(repository, "check", "--base", develop, now=NOW)
    assert f"- {UNITS}: not renewed, ignored until 2026-12-25T00:00:00Z ({PAGE})" in capfd.readouterr().out


@pytest.mark.parametrize("commits", [0, 1, 2], ids=["not committed", "in one commit", "in two commits"])
def test_a_failure_the_branch_ignored_stays_its_result_after_a_newer_pass_of_develop(
    repository: Repository, capfd: pytest.CaptureFixture[str], commits: int
) -> None:
    """The pass takes the ignored time back, but no list before the entry holds the failure."""
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    base = repository.commit()

    def ran(at: str, result: str) -> None:
        run = due.results.Run(at, "1.000", "4", result)
        due.results.save(file, due.results.held(file) | {UNITS: run}, NOW)

    ran("2026-12-24T11:00:00Z", "pass")
    develop = repository.commit()
    repository.git("checkout", "--quiet", "-b", "topic", base)
    repository.write(PAGE, "it('adds', () => {});\n\n")
    ran("2026-12-24T09:00:00Z", "pass")
    repository.commit()
    ran("2026-12-24T10:00:00Z", "fail")
    if commits == 2:
        repository.commit()
    due.results.ignore(file, UNITS, "2026-12-25T00:00:00Z", NOW, TASK)
    if commits:
        repository.commit()
    repository.git("merge", "--quiet", "--message", "take develop", develop)
    assert rows(repository)[UNITS].result == "pass"
    capfd.readouterr()
    assert call(repository, "check", "--base", develop, now=NOW) == 1
    assert f"- {UNITS}: fail ({PAGE})" in capfd.readouterr().out


@pytest.mark.parametrize("after", ["committed", "not committed", "rebased"])
@pytest.mark.parametrize("in_file", [False, True])
def test_a_failure_of_develop_the_branch_only_ignored_is_none_of_the_branch(
    repository: Repository, capfd: pytest.CaptureFixture[str], after: str, in_file: bool
) -> None:
    """Also when develop passed since and removed the entry of its failure, so no list before the entry holds it."""
    file, folder = repository.root / RESULTS, repository.root / RESULTS.removesuffix(".csv")

    def ran(at: str, result: str) -> None:
        if in_file:
            repository.rows[UNITS] = f"{at},1.000,4,{result}"
        else:
            run = due.results.Run(at, "1.000", "4", result)
            due.results.save(file, due.results.held(file) | {UNITS: run}, NOW)

    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    ran("2026-12-24T09:00:00Z", "fail")
    failed, row = repository.commit(), repository.rows[UNITS]
    old = set(folder.glob("*.csv"))
    ran("2026-12-24T11:00:00Z", "pass")
    develop, passed = repository.commit(), repository.rows[UNITS]
    assert not old & set(folder.glob("*.csv"))
    repository.git("checkout", "--quiet", "-b", "topic", failed)
    repository.rows[UNITS] = row
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.commit()
    due.results.ignore(file, UNITS, "2026-12-25T00:00:00Z", NOW)
    if after == "rebased":
        ignoring = repository.commit()
        repository.git("checkout", "--quiet", "-B", "topic", develop)
        repository.git("cherry-pick", f"{failed}..{ignoring}")
    else:
        repository.git("merge", "--quiet", "--message", "take develop", develop)
        repository.rows[UNITS] = passed
        if after == "committed":
            repository.commit()
    assert list(folder.glob("*.csv"))
    capfd.readouterr()
    assert call(repository, "check", "--base", develop, now=NOW) == 1
    assert f"- {UNITS}: not renewed ({PAGE})" in capfd.readouterr().out


@pytest.mark.parametrize("in_file", [False, True])
def test_a_run_of_develop_whose_clock_was_ahead_is_none_of_the_branch(
    repository: Repository, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, in_file: bool
) -> None:
    """Its commit is older than the run, by less than the clocks may lie apart (`CLOCKS`)."""
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    base = repository.commit()
    committed = datetime(2026, 12, 24, 10, tzinfo=UTC)
    monkeypatch.setenv("GIT_COMMITTER_DATE", committed.isoformat())
    row = "2026-12-24T10:01:00Z,1.000,4,pass"
    if in_file:
        repository.rows[UNITS] = row
    else:
        due.results.save(file, due.results.held(file) | {UNITS: due.results.Run(*row.split(","))}, committed)
    develop = repository.commit()
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    repository.git("checkout", "--quiet", "-b", "topic", base if in_file else develop)
    repository.write(PAGE, "it('adds', () => {});\n\n")
    if not in_file:
        due.results.ignore(file, UNITS, "2026-12-24T10:10:00Z", committed)
    repository.commit()
    capfd.readouterr()
    assert call(repository, "check", "--base", develop, now=NOW) == 1
    assert f"- {UNITS}: not renewed ({PAGE})" in capfd.readouterr().out


def test_the_history_of_develop_is_fetched_at_once(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The light check has the history without the contents of its files, and git fetches each one it lacks alone."""
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    repository.commit()
    for minute in range(12):
        run = due.results.Run(f"2026-12-24T10:{minute:02}:00Z", "1.000", "4", "pass")
        due.results.save(file, due.results.held(file) | {ONE: run}, NOW)
        develop = repository.commit()
    repository.git("config", "uploadpack.allowFilter", "true")
    repository.git("config", "uploadpack.allowAnySHA1InWant", "true")
    clone = tmp_path / "clone"
    repository.git("clone", "--quiet", "--no-checkout", "--filter=blob:none", f"file://{repository.root}", str(clone))
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    ask = functools.partial(due.git, clone)
    asked = {(ONE, "2026-12-24T10:03:00Z"), (UNITS, "2026-12-24T10:02:00Z")}
    found = due.results.times.held_by(ask, Path(RESULTS), due.results.entries.TESTS, develop, asked)
    assert found == {(ONE, "2026-12-24T10:03:00Z")}
    assert trace.read_text("utf-8").count("built-in: git fetch") == 1


@pytest.mark.parametrize(
    "why",
    ["", "01234567-89ab-7cde-8f01-23456789abcd", "506.2 ms: SELECT a FROM b", '506.2 ms: SELECT a, "b" FROM c'],
    ids=["no reason", "a task", "an overrun", "a quoted overrun"],
)
@pytest.mark.parametrize("marked", ["with random characters", "with the mark alone"])
def test_a_run_of_develop_is_found_in_an_entry_whatever_its_first_field_says(
    repository: Repository, why: str, marked: str
) -> None:
    """The line of an ignored row names its task or its overrun after the mark, quoted where that has a comma. Red on
    the old state with each of the three reasons: the search took the mark alone for the first field, so a branch that
    only ignored such a row had the failure of develop counted as its own run. The mark stands alone in an entry from
    before the random characters, and has them behind it since."""
    file = repository.root / RESULTS
    repository.write(f"{RESULTS.removesuffix('.csv')}/README.md", "What these files are.\n")
    repository.commit()
    run = due.results.Run("2026-12-24T10:03:00Z", "1.000", "4", "fail", "2026-12-25T00:00:00Z")
    due.results.save(file, due.results.held(file) | {ONE: run}, NOW, {ONE: why})
    [(entry, text)] = due.results.entries.held(file).items()
    if marked == "with the mark alone":
        text = re.sub(rf'^("?{entry[-12:-4]})[0-9a-f]*', r"\1", text)
        (due.results.entries.folder(file) / entry).write_text(text, encoding="utf-8")
    [first, *_values, name] = next(csv.reader(io.StringIO(text), strict=True))
    assert (first.partition(" ")[2], name) == (why, ONE)
    # the mark with its random characters, or the 8 characters of the mark
    assert (len(first.partition(" ")[0]) >= 64) is (marked == "with random characters")
    assert first.partition(" ")[0] == entry[-12:-4] or marked == "with random characters"
    assert text.startswith('"') is ("," in why)
    develop = repository.commit()
    ask = functools.partial(due.git, repository.root)
    asked = {(ONE, "2026-12-24T10:03:00Z"), (ONE, "2026-12-24T10:04:00Z"), (UNITS, "2026-12-24T10:03:00Z")}
    found = due.results.times.held_by(ask, Path(RESULTS), due.results.entries.TESTS, develop, asked)
    assert found == {(ONE, "2026-12-24T10:03:00Z")}


def test_an_entry_that_is_no_text_holds_the_branch_only_until_it_is_removed(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = RESULTS.removesuffix(".csv")
    repository.write(f"{folder}/README.md", "What these files are.\n")
    develop = repository.commit()
    repository.git("checkout", "--quiet", "-b", "topic")
    repository.write(PAGE, "it('adds', () => {});\n\n")
    wrong = repository.root / folder / "20261224T093000Z-0011aabb.csv"
    wrong.write_bytes(b"\xff\xfe\n")
    repository.commit()
    assert call(repository, "check", "--base", develop, now=NOW) == 2
    wrong.unlink()
    repository.commit()
    capfd.readouterr()
    assert call(repository, "check", "--base", develop, now=NOW) == 1
    assert f"- {UNITS}: not renewed ({PAGE})" in capfd.readouterr().out


def test_a_row_that_cannot_be_compared_is_not_taken_as_renewed(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    base = repository.commit()
    repository.write(PAGE, "it('adds', () => {});\n\n")
    repository.rows[UNITS] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.commit()
    held = repository.git("rev-parse", f"{base}:{RESULTS}")
    (repository.root / ".git" / "objects" / held[:2] / held[2:]).unlink()
    assert call(repository, "check", "--base", base) == 2
    assert capfd.readouterr().err.startswith("git: ")


def test_a_base_without_the_result_file_and_one_that_is_no_commit(
    repository: Repository, capfd: pytest.CaptureFixture[str]
) -> None:
    repository.commit()
    (repository.root / RESULTS).unlink()
    repository.git("commit", "--quiet", "--all", "--message", "none")
    base = repository.git("rev-parse", "HEAD")
    repository.write("tests/group/test_b.py", "def test_b(): ...\n")
    repository.save()
    assert call(repository, "list", "--base", base) == 0
    assert f"- {GROUP}: not renewed (tests/group/test_b.py)" in capfd.readouterr().out
    assert call(repository, "list", "--base", "gone") == 2
    assert capfd.readouterr().err.startswith("git: ")


def test_what_a_release_needs(
    repository: Repository, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository.rows[ONE] = "2026-12-24T09:00:00Z,1.000,4,pass"
    repository.rows[GROUP] = "2026-12-24T09:00:00Z,1.000,4,fail"
    repository.rows[UNITS] = "2026-12-20T09:00:00Z,1.000,4,pass"
    del repository.rows[MERGE]
    repository.save()
    at = due.times.times.written(NOW - timedelta(hours=1))
    header = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason"
    text = f"{header}\nGET /a,1.0,{at},,500,\nGET /b,0,0,,500,\n"
    repository.write("docs/platform/measurements/response-times.csv", text)
    monkeypatch.setattr(due.times.times, "endpoints", lambda root: ["GET /a", "GET /b"])
    assert call(repository, "list", now=NOW) == 0
    assert capfd.readouterr().out.splitlines() == [
        "4 of 5 heavy test runs are due, 0 ignored",
        f"- {GROUP}: failed",
        f"- {UNITS}: too old",
        f"- {PAGES}: never ran",
        f"- {MERGE}: not in the file",
        "",
        "1 of 2 endpoints are due, 0 ignored",
        "- GET /b: not measured",
    ]
    until = "2027-01-10T00:00:00Z"
    repository.rows |= {
        GROUP: f"2026-12-24T09:00:00Z,1.000,4,fail,{until}",
        UNITS: f"0,0,,,{until}",
        PAGES: "0,0,,,soon",
    }
    repository.save()
    repository.write("docs/platform/measurements/response-times.csv", text.replace("/b,0,0,", f"/b,0,0,{until}"))
    assert call(repository, "list", now=NOW) == 0
    assert capfd.readouterr().out.splitlines() == [
        "2 of 5 heavy test runs are due, 2 ignored",
        f"- {PAGES}: with an unreadable ignored_until",
        f"- {MERGE}: not in the file",
        f"- {GROUP}: failed, ignored until {until}",
        f"- {UNITS}: never ran, ignored until {until}",
        "",
        "0 of 2 endpoints are due, 1 ignored",
        f"- GET /b: not measured, ignored until {until}",
    ]
    (repository.root / RESULTS).unlink()
    assert call(repository, "list") == 2
    assert "test-results.csv" in capfd.readouterr().err


def test_the_lists_of_this_repository_are_read() -> None:
    text = due.due_text(ROOT, datetime.now(UTC))
    assert f"of {len(due.heavy.load(ROOT).runs)} heavy test runs are due" in text.splitlines()[0]


PROVIDED = {
    "AGENT_TEST_PG": "export AGENT_TEST_PG=",
    "AGENT_CORE_TEST_POSTGRES": "export AGENT_CORE_TEST_POSTGRES=",
    "AGENT_HUB_TEST_POSTGRES": "export AGENT_HUB_TEST_POSTGRES=",
    "contracts/node_modules/": "npm ci --silent --prefix contracts",
    "web/node_modules/": "npm ci --silent --prefix web",
    "python": "python3 -m venv /opt/measuring",
    "ruff": "pip install -q -e '.[test,platform,platform-test,login]'",
    "mypy": "pip install -q -e '.[test,platform,platform-test,login]'",
}
"""What `scripts/measuring_setup.sh` does for each of the `needs` a kind of heavy runs names."""


def test_every_heavy_run_can_be_renewed_outside_the_ci() -> None:
    """No workflow runs a heavy suite (ADR-4554), so the hub's measuring run and `due_tests.py run` are the only ways to
    renew a row (ADR-2852): the VM both prepare the same way has what every kind of runs needs, each run starts from its
    own commands, and the rows are entered with this script."""
    setup = (ROOT / "scripts" / "measuring_setup.sh").read_text(encoding="utf-8")
    definition = due.heavy.load(ROOT)
    needs = {need for kind in definition.kinds.values() for need in kind.needs}
    assert needs == PROVIDED.keys()
    assert [need for need in sorted(needs) if PROVIDED[need] not in setup] == []
    given = set(re.findall(r"^ *echo \"export (\w+)=", setup, re.MULTILINE))
    assert {"A38_TEST_DOCKER", "WEB_E2E_PYTHON", "PYTHONPATH", "PLAYWRIGHT_BROWSERS_PATH"} <= given
    assert "playwright install --with-deps chromium" in setup
    assert "refs/remotes/origin/develop" in setup
    assert "useradd --create-home --shell /bin/bash --groups docker measuring" in setup
    measured = json.loads((ROOT / ".agent" / "measuring.json").read_text(encoding="utf-8"))
    assert measured["setup"] == "bash scripts/measuring_setup.sh"
    listed = measured["lists"]["test-results"]
    assert 'runuser -u measuring -- python3 scripts/due_tests.py run "$ENTRY"' in listed["run"]
    assert "python3 scripts/due_tests.py enter" in listed["enter"]
    assert all(definition.kinds[run.kind].commands for run in definition.runs)
    assert set(due.results.held(ROOT / listed["file"])) == {run.name for run in definition.runs}
