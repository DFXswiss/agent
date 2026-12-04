"""`scripts/pytest_shard.py` (ADR-552): the shards of a matrix are disjoint, together the whole suite, and stable per
test file; without `PYTEST_SHARD` every test runs, an invalid value stops the run."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pytest_shard_under_test", ROOT / "scripts" / "pytest_shard.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


shard = load()

FILES = [f"tests/test_{name}.py" for name in ("a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l")]


def items() -> list[Any]:
    return [SimpleNamespace(nodeid=f"{path}::test_{n}") for path in FILES for n in range(3)]


class Config:
    def __init__(self) -> None:
        self.deselected: list[Any] = []
        self.hook = SimpleNamespace(pytest_deselected=self._deselected)

    def _deselected(self, *, items: list[Any]) -> None:
        self.deselected.extend(items)


def run(monkeypatch: pytest.MonkeyPatch, value: str | None) -> tuple[list[Any], list[Any]]:
    if value is None:
        monkeypatch.delenv(shard.VARIABLE, raising=False)
    else:
        monkeypatch.setenv(shard.VARIABLE, value)
    config = Config()
    found = items()
    shard.pytest_collection_modifyitems(config, found)
    return found, config.deselected


@pytest.mark.parametrize("value", [None, ""])
def test_without_the_variable_every_test_runs(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    kept, dropped = run(monkeypatch, value)
    assert [item.nodeid for item in kept] == [item.nodeid for item in items()]
    assert dropped == []


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_the_shards_are_disjoint_and_together_the_whole_suite(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    seen: list[str] = []
    for index in range(1, count + 1):
        kept, dropped = run(monkeypatch, f"{index}/{count}")
        assert len(kept) + len(dropped) == len(items())
        seen.extend(item.nodeid for item in kept)
        # every test of one file lands on the same shard (module fixtures stay in one job)
        files = {item.nodeid.split("::")[0] for item in kept}
        assert files.isdisjoint({item.nodeid.split("::")[0] for item in dropped})
    assert sorted(seen) == sorted(item.nodeid for item in items())


def test_a_file_keeps_its_shard() -> None:
    assert shard.shard_of("tests/test_a.py", 4) == shard.shard_of("tests/test_a.py", 4)
    assert all(1 <= shard.shard_of(path, 4) <= 4 for path in FILES)


@pytest.mark.parametrize(("value", "parsed"), [("1/1", (1, 1)), (" 2/3 ", (2, 3)), ("999/999", (999, 999))])
def test_parse(value: str, parsed: tuple[int, int]) -> None:
    assert shard.parse(value) == parsed


@pytest.mark.parametrize("value", ["0/3", "4/3", "1", "a/b", "1/0", "-1/2", "1000/1000", "1/2/3"])
def test_an_invalid_value_stops_the_run(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    with pytest.raises(shard.ShardError):
        run(monkeypatch, value)


# --- balancing by measured time -------------------------------------------------------------------------------------

TIMES = {"tests/test_a.py": 300.0, "tests/test_b.py": 200.0, "tests/test_c.py": 100.0, "tests/test_d.py": 100.0}


def test_balance_puts_the_longest_file_first_onto_the_least_loaded_shard() -> None:
    assignment = shard.balance(TIMES, 2, TIMES)
    assert assignment == {
        "tests/test_a.py": 1,
        "tests/test_b.py": 2,
        # b's shard has 200 s, a's 300 s: the next file goes to b's, then the loads are 300 and 300 (tie: lower shard)
        "tests/test_c.py": 2,
        "tests/test_d.py": 1,
    }


def test_balance_counts_an_unmeasured_file_with_the_median() -> None:
    times = {"tests/test_a.py": 10.0, "tests/test_b.py": 30.0, "tests/test_c.py": 20.0}
    # the new file counts with the median, 20 s: the order is b (30), c (20), the new file (20), a (10)
    assignment = shard.balance([*times, "tests/test_new.py"], 2, times)
    assert assignment == {"tests/test_b.py": 1, "tests/test_c.py": 2, "tests/test_new.py": 2, "tests/test_a.py": 1}


def test_balance_without_any_measurement_spreads_the_files_evenly() -> None:
    assignment = shard.balance(FILES, 4, {})
    assert sorted(list(assignment.values()).count(index) for index in range(1, 5)) == [3, 3, 3, 3]


def test_balance_keeps_more_shards_than_files_valid() -> None:
    assert shard.balance(["tests/test_a.py"], 3, {}) == {"tests/test_a.py": 1}


def write_times(tmp_path: Path, payload: object) -> str:
    path = tmp_path / "times.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_with_a_times_file_the_shards_are_disjoint_and_together_the_whole_suite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, count: int
) -> None:
    monkeypatch.setenv(shard.TIMES_VARIABLE, write_times(tmp_path, {"files": {FILES[0]: 50, FILES[5]: 7.5}}))
    seen: list[str] = []
    for index in range(1, count + 1):
        kept, dropped = run(monkeypatch, f"{index}/{count}")
        files = {item.nodeid.split("::")[0] for item in kept}
        assert files.isdisjoint({item.nodeid.split("::")[0] for item in dropped})
        seen.extend(item.nodeid for item in kept)
    assert sorted(seen) == sorted(item.nodeid for item in items())


def test_with_a_times_file_the_longest_file_has_a_shard_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    times = {path: 1 for path in FILES} | {FILES[3]: 99}
    monkeypatch.setenv(shard.TIMES_VARIABLE, write_times(tmp_path, {"files": times}))
    kept, _ = run(monkeypatch, "1/2")
    assert {item.nodeid.split("::")[0] for item in kept} == {FILES[3]}


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        [],
        {},
        {"files": []},
        {"files": {"tests/test_a.py": "slow"}},
        {"files": {"tests/test_a.py": -1}},
        {"files": {"tests/test_a.py": True}},
    ],
)
def test_an_unusable_times_file_stops_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: object) -> None:
    path = tmp_path / "times.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv(shard.TIMES_VARIABLE, str(path))
    with pytest.raises(shard.ShardError):
        run(monkeypatch, "1/2")


def test_a_missing_times_file_stops_the_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(shard.TIMES_VARIABLE, str(tmp_path / "absent.json"))
    with pytest.raises(shard.ShardError):
        run(monkeypatch, "1/2")


# --- the measurement of a run ---------------------------------------------------------------------------------------


class Terminal:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write_line(self, line: str) -> None:
        self.lines.append(line)


def test_the_report_sums_the_seconds_per_file_and_writes_them(tmp_path: Path) -> None:
    report = shard.Report(str(tmp_path / "report.json"), "2/12")
    for nodeid, seconds in [("tests/test_a.py::x", 1.25), ("tests/test_a.py::y", 2.0), ("tests/test_b.py::z", 0.5)]:
        report.pytest_runtest_logreport(SimpleNamespace(nodeid=nodeid, duration=seconds))
    report.pytest_sessionfinish()
    terminal = Terminal()
    report.pytest_terminal_summary(terminal)
    expected = {"shard": "2/12", "files": {"tests/test_a.py": 3.25, "tests/test_b.py": 0.5}}
    assert json.loads((tmp_path / "report.json").read_text(encoding="utf-8")) == expected
    assert terminal.lines == [shard.REPORT_PREFIX + json.dumps(expected, sort_keys=True)]


class PluginManager:
    def __init__(self) -> None:
        self.registered: list[tuple[object, str]] = []

    def register(self, plugin: object, name: str) -> None:
        self.registered.append((plugin, name))


@pytest.mark.parametrize(("report", "worker", "registered"), [("", False, 0), ("r.json", True, 0), ("r.json", False, 1)])
def test_only_the_controlling_process_reports(
    monkeypatch: pytest.MonkeyPatch, report: str, worker: bool, registered: int
) -> None:
    monkeypatch.setenv(shard.REPORT_VARIABLE, report)
    monkeypatch.setenv(shard.VARIABLE, "3/12")
    config = SimpleNamespace(pluginmanager=PluginManager())
    if worker:
        config.workerinput = {}
    shard.pytest_configure(config)
    assert len(config.pluginmanager.registered) == registered
    if registered:
        plugin, name = config.pluginmanager.registered[0]
        assert name == "pytest_shard_report"
        assert isinstance(plugin, shard.Report)
        assert plugin.shard == "3/12"
