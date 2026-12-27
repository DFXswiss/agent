"""The program of a measuring VM (ADR-2852, `agent_runner.ci.measuring_program`) as the VM starts it: `python3 -I`, an
order, an invented repository with its own `.agent/measuring.json`, and the report it leaves."""

from __future__ import annotations

import importlib.util
import json
import logging
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_runner.ci import measuring_program as program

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
    return {"kind": kind, "timeout_seconds": 5280, "head": "a" * 40, "rows": entries, "results": []} | more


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


def test_a_duration_over_the_bound_is_bad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = {"fast": "echo '1 took ms=100.0'", "slow": "echo '1 took ms=100.1'", "odd": "echo '1 took x'"}
    root = repository(tmp_path / "repo", **runs)
    monkeypatch.setattr(program, "own_work", lambda _root: 1.0)
    found = program.work(order("time", "fast", "slow", "odd", name="response-times"), root)
    read = [(row["entry"], row["verdict"], row["milliseconds"]) for row in found["rows"]]
    assert read == [("fast", "pass", 100.0), ("slow", "fail", 100.1)]
    assert found["outcome"] == "done"


def test_a_value_beside_a_disturbance_is_left_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = repository(tmp_path / "repo", a="echo '1 took ms=1.0'", b="echo '1 took ms=2.0'")
    seconds = iter([1.0] * 5 + [1.0, 2.1] + [1.0, 2.0])
    monkeypatch.setattr(program, "own_work", lambda _root: next(seconds))
    found = program.work(order("time", "a", "b", name="response-times"), root)
    assert [row["entry"] for row in found["rows"]] == ["b"]
    assert (found["outcome"], found["reason"]) == ("lost", "disturbed")


def test_the_time_limit_ends_a_command_with_what_it_started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = repository(tmp_path / "repo", long="(sleep 30; touch late) & sleep 30", after="echo 'ran 1 green'")
    monkeypatch.setenv("AGENT_CI_SECONDS", str(program.RESERVE_S + 1.5))  # below the order's limit
    found = program.work(order("test", "long", "after"), root)
    assert found == {"outcome": "lost", "reason": "time_up", "rows": []}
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


def test_an_oversized_line_is_no_result() -> None:
    part = {"line": "ran ", "fail": "red"}
    assert program.result(part, "ran " + "x" * program.LINE_MAX) is None
    assert program.result(part, "ran red") == {"line": "ran red", "verdict": "fail"}


def script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"measuring_{name}", ROOT / f"scripts/{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("ms", "verdict"), [("99.9", "pass"), ("128.4", "fail")])
def test_agents_own_definition_reads_the_line_of_a_measured_endpoint(tmp_path: Path, ms: str, verdict: str) -> None:
    log = tmp_path / "log"
    text = f"hub.request method=GET route=/v1/a kind=plain status=200 ms={ms} budget=ok statements=2 db_ms=101.0"
    script("response_times_recorder").Recorder(str(log)).emit(logging.makeLogRecord({"msg": text}))
    line = log.read_text(encoding="utf-8").strip()
    part = json.loads((ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))["lists"]["response-times"]
    assert program.result(part, f"GET /v1/a: {ms} ms\n{line}\n") == {
        "line": line,
        "verdict": verdict,
        "milliseconds": float(ms),
    }


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_agents_own_definition_reads_the_line_of_a_test_run(verdict: str) -> None:
    due = script("due_tests")
    values = (due.SCHEMA, "hub/tasks", "2026-12-27T00:00:00Z", "1.0", "4", verdict, "a" * 64)
    line = json.dumps(dict(zip(due.FIELDS, values, strict=True)))
    part = json.loads((ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))["lists"]["test-results"]
    assert program.result(part, f"some output\n{line}\n") == {"line": line, "verdict": verdict}
