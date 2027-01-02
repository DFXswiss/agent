"""The program of a measuring VM (ADR-2852, `agent_runner.ci.measuring_program`) as the VM starts it: `python3 -I`, an
order, an invented repository with its own `.agent/measuring.json`, and the report it leaves."""

from __future__ import annotations

import importlib.util
import json
import logging
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_runner.ci import measuring_program as program
from agent_runner.ci.measuring import MAX_ROWS

ROOT = Path(__file__).resolve().parents[4]
LISTS = {
    "test-results": {
        "file": "results.csv",
        "run": 'echo "$KIND $ENTRY" >> ran && . ./"$ENTRY".sh',
        "line": "ran ",
        "fail": " red$",
        "enter": "cat >> results.csv",
    },
    "response-times": {
        "file": "times.csv",
        "run": '. ./"$ENTRY".sh',
        "line": "\\d+ took ",
        "milliseconds": " ms=([0-9.]+)$",
        "over": 100,
        "enter": "cat >> times.csv",
    },
}


def repository(root: Path, setup: str = "echo prepared > ran", **runs: str) -> Path:
    (root / ".agent").mkdir(parents=True)
    (root / ".agent/measuring.json").write_text(json.dumps({"setup": setup, "lists": LISTS}), encoding="utf-8")
    for name, script in runs.items():
        (root / f"{name}.sh").write_text(script, encoding="utf-8")
    (root / "results.csv").write_text("head\n", encoding="utf-8")
    (root / "times.csv").write_text("head\n", encoding="utf-8")
    return root


def order(kind: str, *rows: str, name: str = "test-results", **more: Any) -> dict[str, Any]:
    entries = [{"list": name, "entry": entry} for entry in rows]
    work = {"kind": kind, "timeout_seconds": 5280, "head": "a" * 40, "rows": entries, "results": []}
    return {**work, "maximum_ms": 500.0, **more}


def start(tmp_path: Path, root: Path, given: dict[str, Any]) -> dict[str, Any]:
    """The report of the program, started as in the VM."""
    file, report = tmp_path / "order.json", tmp_path / "report.json"
    file.write_text(json.dumps(given), encoding="utf-8")
    argv = [sys.executable, "-I", program.__file__, str(file), str(root), str(report)]
    subprocess.run(argv, check=True, timeout=60)
    return dict(json.loads(report.read_text(encoding="utf-8")))


def test_every_row_is_run_once_and_its_last_line_is_its_result(tmp_path: Path) -> None:
    root = repository(
        tmp_path / "repo",
        green="echo noise; echo 'ran early red'; echo 'ran 1 green'",
        red="echo 'ran 2 red'; exit 1",
        silent="echo nothing",
    )
    found = start(tmp_path, root, order("test", "green", "red", "silent"))
    assert found == {
        "outcome": "done",
        "reason": None,
        "rows": [
            {"list": "test-results", "entry": "green", "line": "ran 1 green", "verdict": "pass"},
            {"list": "test-results", "entry": "red", "line": "ran 2 red", "verdict": "fail"},
        ],
    }
    assert (root / "ran").read_text(encoding="utf-8") == "prepared\ntest green\ntest red\ntest silent\n"


def test_a_duration_over_the_default_is_bad_whatever_the_definition_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list names no maxima, and its definition still has the one bound of 100 ms (`over`)."""
    runs = {"fast": "echo '1 took ms=500.0'", "slow": "echo '1 took ms=500.1'", "odd": "echo '1 took x'"}
    root = repository(tmp_path / "repo", **runs)
    monkeypatch.setattr(program, "own_work", lambda _root: 1.0)
    found = program.work(order("time", "fast", "slow", "odd", name="response-times"), root)
    read = [(row["entry"], row["verdict"], row["milliseconds"]) for row in found["rows"]]
    assert read == [("fast", "pass", 500.0), ("slow", "fail", 500.1)]
    assert found["outcome"] == "done"


def test_an_endpoint_is_judged_by_the_maximum_its_row_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Of a repository whose lines name none; a row without a readable one has the default."""
    limits = {"waits": "900,It waits.", "strict": "50,", "plain": "500,", "none": ",", "text": "fast,"}
    root = repository(tmp_path / "repo", **dict.fromkeys((*limits, "short"), "echo '1 took ms=700.0'"))
    rows = [f"{name},1,2026-12-20T00:00:00.000Z,,{limit}\n" for name, limit in limits.items()]
    header = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
    (root / "times.csv").write_text(header + "".join(rows) + "\nshort,0,0\n", encoding="utf-8")
    monkeypatch.setattr(program, "own_work", lambda _root: 1.0)
    found = program.work(order("time", *limits, "short", name="response-times"), root)
    verdicts = {row["entry"]: row["verdict"] for row in found["rows"]}
    assert verdicts == {**dict.fromkeys((*limits, "short"), "fail"), "waits": "pass"}
    assert program.maxima(root / "times.csv") == {"waits": 900.0, "strict": 50.0, "plain": 500.0}
    assert program.maxima(root / "results.csv") == {}


def test_the_row_goes_before_the_line_and_the_line_before_the_default() -> None:
    part = {"line": "took ", "milliseconds": " ms=([0-9.]+)", "maximum": " max=([0-9.]+)"}
    for own, line, verdict in ((900.0, " max=600", "pass"), (None, " max=600", "fail"), (None, "", "fail")):
        found = program.result(part, f"took ms=700.0{line}", 500.0, own)
        assert found == {"line": f"took ms=700.0{line}", "verdict": verdict, "milliseconds": 700.0}
    assert program.verdict(part, "took ms=550.0 max=600", 500.0) == {"verdict": "pass", "milliseconds": 550.0}


def test_a_value_beside_a_disturbance_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = repository(tmp_path / "repo", a="echo '1 took ms=1.0'", b="echo '1 took ms=2.0'")
    seconds = iter([1.0] * 5 + [1.0, 2.1] + [1.0, 2.0])
    monkeypatch.setattr(program, "own_work", lambda _root: next(seconds))
    found = program.work(order("time", "a", "b", name="response-times"), root)
    assert [row["entry"] for row in found["rows"]] == ["b"]
    assert (found["outcome"], found["reason"]) == ("lost", "disturbed")


LEFT_RUNNING = "(touch begun; until [ -e over ]; do sleep 0.1; done; touch late) & sleep 30"
"""A command with a descendant in the background that leaves `late` once the test says that the command is over."""


def ended_with_its_descendant(root: Path) -> bool:
    """Whether the descendant of `LEFT_RUNNING` began and did not outlive the command."""
    (root / "over").touch()
    time.sleep(1.0)  # ten times what the descendant would need
    return (root / "begun").exists() and not (root / "late").exists()


def test_the_time_limit_ends_a_command_with_what_it_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = repository(tmp_path / "repo", long=LEFT_RUNNING, after="echo 'ran 1 green'")
    monkeypatch.setenv("AGENT_CI_SECONDS", str(program.RESERVE_S + 3.0))  # below the order's limit
    found = program.work(order("test", "long", "after"), root)
    assert found == {"outcome": "lost", "reason": "time_up", "rows": []}
    assert ended_with_its_descendant(root)
    # also when it was the last row, whatever it printed until then
    root = repository(tmp_path / "last", long="echo 'ran 1 green'; sleep 30")
    assert program.work(order("test", "long"), root) == {"outcome": "lost", "reason": "time_up", "rows": []}


@pytest.mark.parametrize(
    ("setup", "definition", "reason"),
    [("exit 3", None, "setup_failed"), ("true", "{", "definition_invalid"), ("true", "{}", "definition_invalid")],
)
def test_without_a_prepared_vm_nothing_is_measured(
    tmp_path: Path, setup: str, definition: str | None, reason: str
) -> None:
    root = repository(tmp_path / "repo", setup, green="echo 'ran 1 green'")
    if definition is not None:
        (root / ".agent/measuring.json").write_text(definition, encoding="utf-8")
    assert start(tmp_path, root, order("test", "green")) == {"outcome": "lost", "reason": reason, "rows": []}
    assert not (root / "ran").exists()


def asking(root: Path, ready: str, **runs: str) -> Path:
    """A repository whose command `ready` says whether the VM itself still works."""
    repository(root, **runs)
    file = root / ".agent/measuring.json"
    given = json.loads(file.read_text(encoding="utf-8"))
    file.write_text(json.dumps(given | {"ready": ready}), encoding="utf-8")
    return root


GREEN, RED = "echo 'ran 1 green'", "echo 'ran 2 red'; exit 1"
GREEN_ROW = {"list": "test-results", "entry": "green", "line": "ran 1 green", "verdict": "pass"}
RED_ROW = {"list": "test-results", "entry": "red", "line": "ran 2 red", "verdict": "fail"}


def test_a_red_run_in_a_vm_that_failed_has_no_result(tmp_path: Path) -> None:
    root = asking(tmp_path / "repo", "echo asked >> ran; exit 1", green=GREEN, red=RED, after=GREEN)
    found = start(tmp_path, root, order("test", "green", "red", "after"))
    assert found == {"outcome": "lost", "reason": "setup_failed", "rows": [GREEN_ROW]}
    assert (root / "ran").read_text(encoding="utf-8") == "prepared\ntest green\ntest red\nasked\n"


def test_a_red_run_in_a_vm_that_works_is_a_result(tmp_path: Path) -> None:
    root = asking(tmp_path / "repo", "echo asked >> ran", red=RED, green=GREEN)
    found = start(tmp_path, root, order("test", "red", "green"))
    assert found == {"outcome": "done", "reason": None, "rows": [RED_ROW, GREEN_ROW]}
    assert (root / "ran").read_text(encoding="utf-8") == "prepared\ntest red\nasked\ntest green\n"


def test_only_a_red_test_run_asks_whether_the_vm_works(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = asking(tmp_path / "repo", "touch asked; exit 1", green=GREEN, slow="echo '1 took ms=500.1'")
    assert program.work(order("test", "green"), root) == {"outcome": "done", "reason": None, "rows": [GREEN_ROW]}
    monkeypatch.setattr(program, "own_work", lambda _root: 1.0)
    found = program.work(order("time", "slow", name="response-times"), root)
    assert (found["outcome"], [row["verdict"] for row in found["rows"]]) == ("done", ["fail"])
    assert not (root / "asked").exists()


def test_without_the_command_a_red_run_is_a_result(tmp_path: Path) -> None:
    root = repository(tmp_path / "repo", red=RED)
    assert start(tmp_path, root, order("test", "red")) == {"outcome": "done", "reason": None, "rows": [RED_ROW]}


def test_a_vm_that_does_not_answer_in_time_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert program.READY_LIMIT_S <= program.RESERVE_S / 2  # the report keeps its time, also after a run at the limit
    monkeypatch.setattr(program, "READY_LIMIT_S", 3.0)
    root = asking(tmp_path / "repo", LEFT_RUNNING, red=RED)
    assert program.work(order("test", "red"), root) == {"outcome": "lost", "reason": "setup_failed", "rows": []}
    assert ended_with_its_descendant(root)


@pytest.mark.parametrize(
    ("module", "name", "before"),
    [(tempfile, "TemporaryFile", 6), (subprocess, "Popen", 3)],  # of the setup and the two rows
)
def test_a_vm_that_cannot_start_the_command_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str, before: int
) -> None:
    """The rows finished before it stay."""
    root = asking(tmp_path / "repo", "touch asked", green=GREEN, red=RED, after=GREEN)
    original, calls = getattr(module, name), iter(range(before))

    def failing(*args: Any, **more: Any) -> Any:
        if next(calls, None) is None:
            raise OSError(28, "No space left on device")
        return original(*args, **more)

    monkeypatch.setattr(module, name, failing)
    found = program.work(order("test", "green", "red", "after"), root)
    assert found == {"outcome": "lost", "reason": "setup_failed", "rows": [GREEN_ROW]}
    assert not (root / "asked").exists()
    assert (root / "ran").read_text(encoding="utf-8") == "prepared\ntest green\ntest red\n"


def test_a_command_too_long_to_start_is_a_wrong_definition(tmp_path: Path) -> None:
    """Another VM could not start it either."""
    root = asking(tmp_path / "repo", "touch asked #" + "x" * 2**22, green=GREEN, red=RED)
    found = start(tmp_path, root, order("test", "green", "red"))
    assert found == {"outcome": "lost", "reason": "definition_invalid", "rows": []}
    assert not (root / "asked").exists()


def test_a_vm_that_works_needs_no_readable_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = asking(tmp_path / "repo", "touch asked; echo fine", green=GREEN, red=RED)
    original, calls = tempfile.TemporaryFile, iter(range(6))  # of the setup and the two rows

    def unreadable(*_args: Any) -> bytes:
        raise OSError(5, "Input/output error")

    def opened(*args: Any, **more: Any) -> Any:
        file: Any = original(*args, **more)
        if next(calls, None) is None:
            file.read = unreadable
        return file

    monkeypatch.setattr(tempfile, "TemporaryFile", opened)
    found = program.work(order("test", "green", "red"), root)
    assert found == {"outcome": "done", "reason": None, "rows": [GREEN_ROW, RED_ROW]}
    assert (root / "asked").exists()


RESULTS = [{"list": "test-results", "line": "ran 1 green"}, {"list": "test-results", "line": "ran 2 red"}]


def entering(root: Path, command: str) -> Path:
    """A repository with two rows whose command enters the results of its test runs so."""
    repository(root)
    (root / "results.csv").write_text('head\n"a, b",1\nc,1\n', encoding="utf-8")
    given = json.loads((root / ".agent/measuring.json").read_text(encoding="utf-8"))
    given["lists"]["test-results"]["enter"] = command
    (root / ".agent/measuring.json").write_text(json.dumps(given), encoding="utf-8")
    return root


def test_the_lines_of_a_run_are_entered_by_the_repository(tmp_path: Path) -> None:
    root = entering(tmp_path / "repo", "sed 's/^ran //' > new; sed -i 's/^\"a, b\",.*/\"a, b\",2/' results.csv; exit 1")
    assert start(tmp_path, root, order("enter", results=RESULTS)) == {
        "outcome": "done",
        "reason": None,
        "rows": [],
        "changes": [{"list": "test-results", "entry": "a, b", "was": '"a, b",1', "becomes": '"a, b",2'}],
    }
    assert (root / "new").read_text(encoding="utf-8") == "1 green\n2 red\n"
    assert (root / "times.csv").read_text(encoding="utf-8") == "head\n"  # no line of this list


def test_a_changed_line_is_reported_with_every_column_it_has(tmp_path: Path) -> None:
    root = repository(tmp_path / "repo")
    held = ['"GET /a",1,x,,900,"It waits, long."', "GET /b,1,x,,500,"]
    (root / "times.csv").write_text("\n".join(["endpoint,a,b,c,max_ms,max_reason", *held, ""]), encoding="utf-8")
    definition = json.loads((root / ".agent/measuring.json").read_text(encoding="utf-8"))
    definition["lists"]["response-times"]["enter"] = "cat > /dev/null; sed -i 's/1,x/2,y/' times.csv"
    (root / ".agent/measuring.json").write_text(json.dumps(definition), encoding="utf-8")
    results = [{"list": "response-times", "entry": "GET /a", "line": "1 took ms=2.0"}]
    found = start(tmp_path, root, order("enter", results=results))
    changed = [(one["entry"], one["was"], one["becomes"]) for one in found["changes"]]
    assert changed == [
        (name, line, line.replace("1,x", "2,y")) for name, line in zip(("GET /a", "GET /b"), held, strict=True)
    ]


def test_a_command_that_ends_in_order_may_leave_every_row(tmp_path: Path) -> None:
    """As for a value of production that stays."""
    found = start(tmp_path, entering(tmp_path / "repo", "cat > /dev/null"), order("enter", results=RESULTS))
    assert (found["outcome"], found["changes"]) == ("done", [])


def test_results_that_were_not_entered_are_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = entering(tmp_path / "failed", "exit 1")
    assert program.work(order("enter", results=RESULTS), root)["reason"] == "enter_failed"
    monkeypatch.setenv("AGENT_CI_SECONDS", str(program.RESERVE_S + 1.5))
    cut = entering(tmp_path / "cut", "sed -i 's/^c,1/c,2/' results.csv; sleep 30")  # a part of the lines is no result
    assert program.work(order("enter", results=RESULTS), cut) == {"outcome": "lost", "reason": "time_up", "rows": []}


SCRIPTS = ("scripts/response_times.py", "scripts/list_entries.py", "tests/platform/hub_call_inventory.py")
ROUTE = (
    "| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n| GET | `{route}` | none | plain | measured |\n"
)


def test_agents_own_command_reports_the_rows_it_entered_alone(tmp_path: Path) -> None:
    """A full job beside entries of others (ADR-3245): its rows and no other are lines of the report, which holds no
    more than the hub takes, and a value of production that stays is none of them, also when it stands in an entry."""
    root = tmp_path / "repo"
    given = json.loads((ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))
    setup = " && ".join(["mkdir -p opt", "touch opt/env", "python3 scripts/response_times.py --new"])
    enter = given["lists"]["response-times"]["enter"].replace("/opt/measuring/env", "./opt/env")
    assert "./opt/env" in enter
    given = {"setup": setup, "lists": {"response-times": given["lists"]["response-times"] | {"enter": enter}}}
    routes = root / "docs/platform/hub-call-inventory/routes"
    folder = root / "docs/platform/measurements/response-times"
    for place in (root / ".agent", root / "scripts", root / "tests/platform", routes, folder):
        place.mkdir(parents=True)
    (root / ".agent/measuring.json").write_text(json.dumps(given), encoding="utf-8")
    for name in SCRIPTS:
        shutil.copy(ROOT / name, root / name)
    measured, others = ([f"/{kind}/{number}" for number in range(MAX_ROWS)] for kind in ("own", "other"))
    for route in (*measured, *others):
        (routes / f"GET{route.replace('/', '_')}.md").write_text(ROUTE.format(route=route), encoding="utf-8")
    old, new = "2026-12-20T00:00:00.000Z", "2026-12-21T00:00:00.000Z"
    rows = [f"GET {route},5.0,{old},,500,\n" for route in sorted((*measured[1:], *others))]
    file = folder.with_suffix(".csv")
    header = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
    file.write_text(header + "".join(rows), encoding="utf-8")
    until = f"{datetime.now(UTC) + timedelta(days=20):%Y-%m-%dT%H:%M:%SZ}"  # it stays only while it is ignored
    slow = f"00000000,{new},650.0,{until},GET {measured[1]}\n"
    lines = [f"00000000,{new},6.0,,GET {route}\n" for route in (*others, measured[0])]
    (folder / "20261221T000100Z-00000000.csv").write_text("".join([*lines, slow]), encoding="utf-8")
    (file.parent / "production-values.csv").write_text(
        f"endpoint,duration_ms,measured_at\nGET {measured[1]},650.0,{new}\n", encoding="utf-8"
    )
    line = "2026-12-22T00:00:00.000Z hub.request method=GET route={} kind=plain status=200 ms=7.0 budget=ok"
    results = [{"list": "response-times", "line": line.format(route)} for route in measured]
    found = start(tmp_path, root, order("enter", results=results))
    assert found["outcome"] == "done"
    assert {one["entry"] for one in found["changes"]} == {f"GET {route}" for route in (measured[0], *measured[2:])}
    changes = {one["entry"]: (one["was"], one["becomes"]) for one in found["changes"]}
    becomes = "7.0,2026-12-22T00:00:00.000Z,,500,"
    assert changes[f"GET {measured[0]}"] == (f"GET {measured[0]},0,0,,500,", f"GET {measured[0]},{becomes}")
    assert changes[f"GET {measured[2]}"] == (f"GET {measured[2]},5.0,{old},,500,", f"GET {measured[2]},{becomes}")


def test_an_oversized_line_is_no_result() -> None:
    part = {"line": "ran ", "fail": "red"}
    assert program.result(part, "ran " + "x" * program.LINE_MAX, 500.0) is None
    assert program.result(part, "ran red", 500.0) == {"line": "ran red", "verdict": "fail"}


def script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"measuring_{name}", ROOT / f"scripts/{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("ms", "verdict"), [("499.9", "pass"), ("528.4", "fail")])
def test_agents_own_definition_reads_the_line_of_a_measured_endpoint(tmp_path: Path, ms: str, verdict: str) -> None:
    log = tmp_path / "log"
    text = f"hub.request method=GET route=/v1/a kind=plain status=200 ms={ms} budget=ok statements=2 db_ms=101.0"
    script("response_times_recorder").Recorder(str(log)).emit(logging.makeLogRecord({"msg": text}))
    line = log.read_text(encoding="utf-8").strip()
    part = json.loads((ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))["lists"]["response-times"]
    assert program.result(part, f"GET /v1/a: {ms} ms\n{line}\n", 500.0) == {
        "line": line,
        "verdict": verdict,
        "milliseconds": float(ms),
    }


@pytest.mark.parametrize(
    ("ms", "limit", "verdict"),
    [("499.9", "500", "pass"), ("700.0", "20500", "pass"), ("20500.1", "20500", "fail"), ("60.0", "50", "fail")],
)
def test_agents_own_definition_judges_a_line_by_the_maximum_it_names(ms: str, limit: str, verdict: str) -> None:
    """`max_ms=` of the line holds; `over` is the default, for a runner from before the maxima."""
    part = json.loads((ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))["lists"]["response-times"]
    assert part["over"] == script("list_entries").DEFAULT_MAX_MS
    line = "2026-12-30T00:00:00.000Z hub.request method=GET route=/v1/a kind=plain status=200 ms={} max_ms={} budget=ok"
    found = program.result(part, line.format(ms, limit), 500.0)
    assert found is not None
    assert (found["milliseconds"], found["verdict"]) == (float(ms), verdict)


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_agents_own_definition_reads_the_line_of_a_test_run(verdict: str) -> None:
    due = script("due_tests")
    values = (due.SCHEMA, "hub/tasks", "2026-12-27T00:00:00Z", "1.0", "4", verdict, "a" * 64)
    line = json.dumps(dict(zip(due.FIELDS, values, strict=True)))
    part = json.loads((ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))["lists"]["test-results"]
    assert program.result(part, f"some output\n{line}\n", 500.0) == {"line": line, "verdict": verdict}
