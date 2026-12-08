"""`scripts/pytest_shard.py` (ADR-552): the shards of a matrix are disjoint, together the whole suite, keep each test
file whole and are dealt out by the measured seconds of `tests/platform/shard_seconds.json` (the longest first to the
shard with the fewest seconds, a file the table lacks with the default); without `PYTEST_SHARD` every test runs, an
invalid value or a broken table stops the run."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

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


def test_the_longest_files_go_first_to_the_shard_with_the_fewest_seconds() -> None:
    seconds = {"a.py": 50.0, "b.py": 40.0, "c.py": 30.0, "d.py": 20.0, "e.py": 10.0, "f.py": 10.0}
    # a 50 -> 1, b 40 -> 2, c 30 -> 2 (40 < 50), d 20 -> 1 (50 < 70), e 10 -> 1 (70 = 70, the lower index), f 10 -> 2
    assert shard.assign(seconds, 2, seconds) == {"a.py": 1, "b.py": 2, "c.py": 2, "d.py": 1, "e.py": 1, "f.py": 2}
    # the order of the collected files and repeated files change nothing
    assert shard.assign(["f.py", "a.py", "e.py", "a.py", "d.py", "c.py", "b.py"], 2, seconds) == shard.assign(
        seconds, 2, seconds
    )
    # equal seconds: by path, each to the emptiest shard, the lowest index first
    assert shard.assign(["z.py", "y.py", "x.py"], 2, {"x.py": 1.0, "y.py": 1.0, "z.py": 1.0}) == {
        "x.py": 1,
        "y.py": 2,
        "z.py": 1,
    }
    assert shard.assign([], 3, seconds) == {}


def test_a_file_the_table_does_not_name_counts_the_default() -> None:
    seconds = {"long.py": shard.DEFAULT_SECONDS + 1, "short.py": shard.DEFAULT_SECONDS - 1}
    # new.py counts DEFAULT_SECONDS: after long.py and before short.py
    assert shard.assign(["short.py", "new.py", "long.py"], 3, seconds) == {"long.py": 1, "new.py": 2, "short.py": 3}
    # without a table every file counts the same: as many files per shard as possible, by path
    assert shard.assign(FILES, 5, {}) == {path: number % 5 + 1 for number, path in enumerate(FILES)}


def test_a_pull_request_deals_out_only_its_own_files() -> None:
    seconds = {"big.py": 100.0, "mid.py": 60.0, "small.py": 1.0}
    assert shard.assign(seconds, 2, seconds) == {"big.py": 1, "mid.py": 2, "small.py": 2}
    # a pull request that runs only some files deals out just those
    assert shard.assign(["mid.py", "small.py"], 2, seconds) == {"mid.py": 1, "small.py": 2}


def test_the_shards_follow_the_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    table = tmp_path / "seconds.json"
    # test_a.py alone weighs as much as the eleven others together
    table.write_text(json.dumps({"files": {"tests/test_a.py": 1000, **dict.fromkeys(FILES[1:], 1)}}), encoding="utf-8")
    monkeypatch.setattr(shard, "SECONDS_FILE", table)
    kept, dropped = run(monkeypatch, "1/2")
    assert {item.nodeid.split("::")[0] for item in kept} == {"tests/test_a.py"}
    assert len(dropped) == 33
    kept, dropped = run(monkeypatch, "2/2")
    assert {item.nodeid.split("::")[0] for item in kept} == set(FILES[1:])
    assert len(dropped) == 3


def test_one_shard_keeps_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    kept, dropped = run(monkeypatch, "1/1")
    assert [item.nodeid for item in kept] == [item.nodeid for item in items()]
    assert dropped == []


def test_the_committed_table() -> None:
    """The table names measured test files of `tests/platform` (paths as pytest names them under its pytest.ini) and
    balances the twelve shards of a push to `develop`."""
    seconds = shard.load_seconds()
    platform = ROOT / "tests" / "platform"
    assert seconds
    # a removed or renamed test file leaves the table with it (a new one counts the default until the next measurement)
    missing = sorted(name for name in seconds if not (platform / name).is_file())
    assert missing == [], "remove these entries of tests/platform/shard_seconds.json (or rename them)"
    assert all(Path(name).name.startswith("test_") and name.endswith(".py") for name in seconds)
    shards = shard.assign(seconds, 12, seconds)
    loads = [sum(seconds[name] for name, number in shards.items() if number == index) for index in range(1, 13)]
    # no shard carries more than an eighth above the average (the hash of the path left one at twice another)
    assert max(loads) <= 1.125 * sum(loads) / 12


@pytest.mark.parametrize(
    "content",
    [
        "",  # no JSON
        "[]",  # no object
        "{}",  # no files
        '{"files": []}',
        '{"files": {"a.py": "1"}}',
        '{"files": {"a.py": -1}}',
        '{"files": {"a.py": true}}',
    ],
)
def test_a_broken_table_stops_the_run(tmp_path: Path, content: str) -> None:
    table = tmp_path / "seconds.json"
    table.write_text(content, encoding="utf-8")
    with pytest.raises(shard.ShardError, match="seconds"):
        shard.load_seconds(table)


def test_a_missing_table_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(shard.ShardError, match="no table"):
        shard.load_seconds(tmp_path / "absent.json")


def test_a_table_of_whole_seconds_is_read_as_seconds(tmp_path: Path) -> None:
    table = tmp_path / "seconds.json"
    table.write_text('{"files": {"a.py": 3, "b.py": 0.5}, "shard": ""}', encoding="utf-8")
    assert shard.load_seconds(table) == {"a.py": 3.0, "b.py": 0.5}


def test_the_report_of_a_shard_is_an_ignored_run_artifact() -> None:
    """The report a shard of platform-runner.yml writes into the checkout is no change of the branch: an untracked file
    there would count as an added legacy file (`test_legacy_untouched.py` reads every untracked file git does not
    ignore), and the shard that runs that test after the report was first written would fail."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "platform-runner.yml").read_text(encoding="utf-8"))
    report = workflow["jobs"]["runner"]["env"][shard.REPORT_VARIABLE]
    assert "/" not in report  # in the root of the checkout, where the step "Seconds per test file" reads it
    done = subprocess.run(
        ["git", "-C", str(ROOT), "check-ignore", "--no-index", "--quiet", report], capture_output=True, check=False
    )
    assert done.returncode == 0, f"{report} is not in .gitignore"


def test_the_report_renews_the_table(tmp_path: Path) -> None:
    """A report of a whole run is a table as it is."""
    path = tmp_path / "times.json"
    report = shard.Report(str(path), "")
    report.pytest_runtest_logreport(SimpleNamespace(nodeid="test_a.py::x", duration=2.0))
    report.pytest_sessionfinish()
    assert shard.load_seconds(path) == {"test_a.py": 2.0}


@pytest.mark.parametrize(("value", "parsed"), [("1/1", (1, 1)), (" 2/3 ", (2, 3)), ("999/999", (999, 999))])
def test_parse(value: str, parsed: tuple[int, int]) -> None:
    assert shard.parse(value) == parsed


@pytest.mark.parametrize("value", ["0/3", "4/3", "1", "a/b", "1/0", "-1/2", "1000/1000", "1/2/3"])
def test_an_invalid_value_stops_the_run(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    with pytest.raises(shard.ShardError):
        run(monkeypatch, value)


def test_the_report_sums_the_seconds_per_file_and_keeps_them_after_every_file(tmp_path: Path) -> None:
    path = tmp_path / "times.json"
    report = shard.Report(str(path), "2/12")

    def written() -> object:
        return json.loads(path.read_text(encoding="utf-8"))

    report.pytest_runtest_logreport(SimpleNamespace(nodeid="tests/test_a.py::x", duration=1.25))
    report.pytest_runtest_logreport(SimpleNamespace(nodeid="tests/test_a.py::y", duration=2.0))
    assert not path.exists()  # nothing finished yet
    report.pytest_runtest_logreport(SimpleNamespace(nodeid="tests/test_b.py::z", duration=0.5))
    # test_a.py finished: a run killed now still leaves it
    assert written() == {"shard": "2/12", "files": {"tests/test_a.py": 3.2}}
    report.pytest_sessionfinish()
    assert written() == {"shard": "2/12", "files": {"tests/test_a.py": 3.2, "tests/test_b.py": 0.5}}


class PluginManager:
    def __init__(self) -> None:
        self.registered: list[tuple[object, str]] = []

    def register(self, plugin: object, name: str) -> None:
        self.registered.append((plugin, name))


@pytest.mark.parametrize(
    ("report", "worker", "registered"), [("", False, 0), ("r.json", True, 0), ("r.json", False, 1)]
)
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
