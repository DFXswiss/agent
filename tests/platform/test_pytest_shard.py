"""`scripts/pytest_shard.py` (ADR-552): the shards of a matrix are disjoint, together the whole suite, keep each test
file whole (a file above `PYTEST_SHARD_SPLIT` in pieces of its tests) and are dealt out by the measured seconds of
`tests/platform/shard_seconds/`, one file per test file (the longest first to the shard with the fewest seconds, a file
the table lacks with the default); without `PYTEST_SHARD` every test runs, an invalid value or a broken table stops the
run."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Mapping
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
    balances the shards of a push to `develop`."""
    seconds = shard.load_seconds()
    platform = ROOT / "tests" / "platform"
    assert seconds
    # a removed or renamed test file leaves the table with it (a new one needs its entry: `affected_tests.unmeasured`)
    missing = sorted(name for name in seconds if not (platform / name).is_file())
    assert missing == [], "remove their files from tests/platform/shard_seconds/ (or rename them)"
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
        # Review 2 of #2201 at 50bef042: seconds without a finite float, and a name of a test file in another spelling
        '{"files": {"a.py": 1e400}}',
        '{"files": {"a.py": NaN}}',
        '{"files": {"a.py": 1' + "0" * 329 + "}}",
        '{"files": {"./a.py": 1}}',
        '{"files": {"b//a.py": 1}}',
        # Review 2 of #2201 at 16fd001e: seconds above MAX_SECONDS, and an escaped lone surrogate in a name
        '{"files": {"a.py": 1e308}}',
        '{"files": {"a.py": 86400.5}}',
        '{"files": {"test_\\udcc3\\udca9.py": 1}}',
    ],
)
def test_a_broken_table_stops_the_run(tmp_path: Path, content: str) -> None:
    table = tmp_path / "seconds.json"
    table.write_text(content, encoding="utf-8")
    with pytest.raises(shard.ShardError, match="seconds"):
        shard.load_seconds(table)


def test_the_committed_tables_are_directories_of_one_file_per_test_file() -> None:
    """The shard table and the timing table hold one file per test file (`SUFFIX` for `.py`), so two pull requests that
    each add a test file never change the same line."""
    for table in (shard.SECONDS_FILE, shard.SECONDS_FILE.with_name("timing_seconds")):
        assert table.is_dir(), table
        files = sorted(path.relative_to(table).as_posix() for path in table.rglob("*") if path.is_file())
        assert files
        assert all(name.endswith(shard.SUFFIX) for name in files)
        assert sorted(shard.load_seconds(table)) == sorted(name.removesuffix(shard.SUFFIX) + ".py" for name in files)
    assert not (shard.SECONDS_FILE.parent / "shard_seconds.json").exists()
    assert not (shard.SECONDS_FILE.parent / "timing_seconds.json").exists()


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("a/test_a.json", "", "holds no seconds"),
        ("a/test_a.json", "[1]", "as one number"),
        ("a/test_a.json", '"1"', "as one number"),
        ("a/test_a.json", "-1", "as one number"),
        ("a/test_a.json", "true", "as one number"),
        ("a/test_a.py", "1", "no file of seconds"),
        ("a/.test_a.json", "1", "no file of seconds"),
        ("a\\test_a.json", "1", "no file of seconds"),
        ("a.json/test_a.json", "1", "no file of seconds"),
        # Review 2 of #2201 at 50bef042: infinity and an integer without a float are no seconds
        ("a/test_a.json", "1e400", "as one number"),
        ("a/test_a.json", "Infinity", "as one number"),
        ("a/test_a.json", "NaN", "as one number"),
        ("a/test_a.json", "1" + "0" * 329, "as one number"),
        # Review 2 of #2201 at 16fd001e: finite seconds the plan cannot count with
        ("a/test_a.json", "1e308", "as one number"),
        ("a/test_a.json", "86400.5", "as one number"),
    ],
)
def test_a_broken_table_directory_stops_the_run(tmp_path: Path, name: str, content: str, message: str) -> None:
    table = tmp_path / "seconds"
    (table / "b").mkdir(parents=True)
    (table / "b" / "test_b.json").write_text("2.5\n", encoding="utf-8")
    assert shard.load_seconds(table) == {"b/test_b.py": 2.5}
    (table / name).parent.mkdir(parents=True, exist_ok=True)
    (table / name).write_text(content, encoding="utf-8")
    with pytest.raises(shard.ShardError, match=message):
        shard.load_seconds(table)


def test_the_table_directory_is_written_one_file_per_test_file(tmp_path: Path) -> None:
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"a/test_a.py": 3, "test_b.py": 0.5})
    assert (table / "a" / "test_a.json").read_text(encoding="utf-8") == "3\n"
    assert shard.load_seconds(table) == {"a/test_a.py": 3.0, "test_b.py": 0.5}
    shard.write_seconds(table, {"test_b.py": 1.5})  # replaced; the other file stays
    assert shard.load_seconds(table) == {"a/test_a.py": 3.0, "test_b.py": 1.5}
    for name, seconds in (
        ("a/test_a.txt", 1.0),
        ("../test_a.py", 1.0),
        ("/test_a.py", 1.0),
        ("./test_a.py", 1.0),
        ("a//test_a.py", 1.0),
        ("a/test_a.py/", 1.0),
        ("a/.py", 1.0),
        ("a.json/test_a.py", 1.0),
        ("test_a.py\0", 1.0),
        ("test_a.py", -1.0),
        ("test_a.py", float("inf")),
        ("test_a.py", float("nan")),
        ("test_a.py", 1e308),
        ("test_\udcc3\udca9.py", 1.0),
    ):
        with pytest.raises(shard.ShardError, match="no test file"):
            shard.write_seconds(table, {name: seconds})
    # every name and value is checked before the first file is written (Review 2 of #2201 at 50bef042)
    with pytest.raises(shard.ShardError, match=r"'z\.txt'"):
        shard.write_seconds(table, {"test_b.py": 9.0, "test_c.py": 9.0, "z.txt": 5.0})
    assert shard.load_seconds(table) == {"a/test_a.py": 3.0, "test_b.py": 1.5}


def test_the_reports_of_a_run_renew_the_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`python3 scripts/pytest_shard.py <table> <report>...` writes every test file of the reports into the table."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"test_old.py": 9.0, "a/test_a.py": 1.0})
    reports = [tmp_path / "one.json", tmp_path / "two.json"]
    reports[0].write_text(json.dumps({"shard": "1/2", "files": {"a/test_a.py": 4.2}}), encoding="utf-8")
    reports[1].write_text(json.dumps({"shard": "2/2", "files": {"b/test_b.py": 0.3}}), encoding="utf-8")
    assert shard.main([str(table), *map(str, reports)]) == 0
    assert "2 test files written" in capsys.readouterr().out
    assert shard.load_seconds(table) == {"test_old.py": 9.0, "a/test_a.py": 4.2, "b/test_b.py": 0.3}
    # a test file two reports name, a broken report, no table directory, no report
    assert shard.main([str(table), str(reports[0]), str(reports[0])]) == 1
    assert "another report names too" in capsys.readouterr().err
    (tmp_path / "broken.json").write_text("{}", encoding="utf-8")
    assert shard.main([str(table), str(tmp_path / "broken.json")]) == 1
    assert shard.main([str(tmp_path / "absent"), str(reports[0])]) == 2
    assert shard.main([str(table)]) == 2


def test_the_reports_of_a_file_in_pieces_add_up(tmp_path: Path) -> None:
    """A file dealt out in pieces (`SPLIT_VARIABLE`) is named by the report of each shard of a piece: the table gets
    the sum, the seconds of the whole file."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"test_old.py": 9.0})
    reports = [tmp_path / "one.json", tmp_path / "two.json"]
    one = piece("1/2", {"test_big.py": 100.2, "a.py": 1.0}, {"test_big.py": [1, 2]})
    reports[0].write_text(json.dumps(one), encoding="utf-8")
    reports[1].write_text(json.dumps(piece("2/2", {"test_big.py": 99.9}, {"test_big.py": [1, 2]})), "utf-8")
    assert shard.main([str(table), *map(str, reports)]) == 0
    assert shard.load_seconds(table) == {"test_old.py": 9.0, "test_big.py": 200.1, "a.py": 1.0}


def piece(
    at: str, files: dict[str, float], split: dict[str, list[int]], plan: str = "p1", complete: bool = True
) -> dict[str, object]:
    """The report of shard `at` that holds pieces of the split files `split`, as `Report` writes it at its end."""
    return {"shard": at, "files": files, "split": split, "plan": plan, "complete": complete}


def _renew(tmp_path: Path, *reports: Mapping[str, object]) -> int:
    table = tmp_path / "seconds"
    table.mkdir(exist_ok=True)
    paths = []
    for number, payload in enumerate(reports):
        path = tmp_path / f"report{number}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths.append(str(path))
    return int(shard.main([str(table), *paths]))


@pytest.mark.parametrize(
    "reports",
    [
        # a report without a shard (the jobs `timing` and `realhub`) and a shard's report of one file, in either order
        ({"shard": "", "files": {"test_a.py": 5.0}}, {"shard": "1/2", "files": {"test_a.py": 7.0}}),
        ({"shard": "1/2", "files": {"test_a.py": 7.0}}, {"shard": "", "files": {"test_a.py": 5.0}}),
        # also when the shard holds a piece of it (tool/hostchrome/test_hostchrome_actions.py: split, and timing)
        (
            {"shard": "", "files": {"test_a.py": 5.0}},
            piece("1/2", {"test_a.py": 7.0}, {"test_a.py": [1, 2]}),
            piece("2/2", {"test_a.py": 7.0}, {"test_a.py": [1, 2]}),
        ),
        # two reports without a shard
        ({"shard": "", "files": {"test_a.py": 5.0}}, {"shard": "", "files": {"test_a.py": 5.0}}),
        # shards of two plans (different counts), also of a whole file
        ({"shard": "1/4", "files": {"test_a.py": 7.0}}, {"shard": "2/5", "files": {"test_a.py": 7.0}}),
        ({"shard": "1/4", "files": {"test_a.py": 7.0}}, {"shard": "2/5", "files": {"test_b.py": 7.0}}),
        # one whole (unsplit) file in two shards of one plan
        ({"shard": "1/4", "files": {"test_a.py": 7.0}}, {"shard": "2/4", "files": {"test_a.py": 7.0}}),
        # pieces that disagree, or a report that names the file without its pieces
        (
            piece("1/4", {"test_a.py": 7.0}, {"test_a.py": [1, 2]}),
            piece("2/4", {"test_a.py": 7.0}, {"test_a.py": [2, 3]}),
        ),
        (
            piece("1/4", {"test_a.py": 7.0}, {"test_a.py": [1, 2]}),
            {"shard": "2/4", "files": {"test_a.py": 7.0}},
        ),
        # a shard that holds no piece of the file
        (
            piece("1/4", {"test_a.py": 7.0}, {"test_a.py": [1, 2]}),
            piece("3/4", {"test_a.py": 7.0}, {"test_a.py": [1, 2]}),
        ),
        # pieces of two plans that deal the file alike and differ elsewhere: {big.py: 300, a.py: 1, b.py: 1} and
        # {big.py: 300, x.py: 50, a.py: 1} both deal big.py to [1, 2] of two shards
        (
            piece("1/2", {"big.py": 150.0}, {"big.py": [1, 2]}, plan="a"),
            piece("2/2", {"big.py": 150.0}, {"big.py": [1, 2]}, plan="b"),
        ),
        # the same shard twice
        ({"shard": "1/4", "files": {"test_a.py": 7.0}}, {"shard": "1/4", "files": {"test_b.py": 7.0}}),
        # malformed: pieces without a shard, pieces that are no list of shards, a piece beyond the shard count, pieces
        # without their plan, a plan without pieces, a shard that is no text, a completion that is no flag
        ({"shard": "", "files": {"test_a.py": 7.0}, "split": {"test_a.py": [1, 2]}, "plan": "p1"},),
        ({"shard": "1/4", "files": {"test_a.py": 7.0}, "split": {"test_a.py": "1,2"}, "plan": "p1"},),
        (piece("1/2", {"test_big.py": 5.0}, {"test_big.py": [1, 3]}),),
        ({"shard": "1/4", "files": {"test_a.py": 7.0}, "split": {"test_a.py": [1, 2]}},),
        ({"shard": "1/4", "files": {"test_a.py": 7.0}, "plan": "p1"},),
        ({"shard": 3, "files": {"test_a.py": 7.0}},),
        ({"shard": "1/4", "files": {"test_a.py": 7.0}, "complete": "yes"},),
    ],
)
def test_the_renewal_refuses_seconds_counted_twice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reports: tuple[dict[str, object], ...]
) -> None:
    """Only the pieces of one split file of one plan add up (`_renewed`); every other file several reports name, and a
    malformed report, is refused in any order, and the table stays as it was."""
    assert _renew(tmp_path, *reports) == 1
    assert capsys.readouterr().err
    assert shard.load_seconds(tmp_path / "seconds") == {}


@pytest.mark.parametrize(
    "reports",
    [
        # one report of a split file, the other pieces missing
        (piece("1/4", {"test_big.py": 0.2, "test_a.py": 3.0}, {"test_big.py": [1, 2, 3]}),),
        # a subset: the shards 1 and 4 reported, shard 2 and 3 of the pieces [1, 2, 3] did not
        (
            piece("1/4", {"test_big.py": 0.2}, {"test_big.py": [1, 2, 3]}),
            {"shard": "4/4", "files": {"test_a.py": 3.0}, "complete": True},
        ),
        (
            piece("1/4", {"test_big.py": 0.2}, {"test_big.py": [1, 2, 3]}),
            piece("3/4", {"test_big.py": 0.2, "test_a.py": 3.0}, {"test_big.py": [1, 2, 3]}),
        ),
        # every piece reported, but shard 2 ran out of its time: its report has no `complete`
        (
            piece("1/4", {"test_big.py": 0.2}, {"test_big.py": [1, 2, 3]}),
            piece("2/4", {"test_big.py": 0.2}, {"test_big.py": [1, 2, 3]}, complete=False),
            piece("3/4", {"test_big.py": 0.2, "test_a.py": 3.0}, {"test_big.py": [1, 2, 3]}),
        ),
    ],
)
def test_a_split_file_with_a_missing_piece_keeps_its_seconds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], reports: tuple[dict[str, object], ...]
) -> None:
    """A split file counts only when the reports of exactly the shards of its pieces name it and each of them finished
    its run: from a subset, or with a piece cut off by the job's time limit, its sum is a fraction of the file (0.2 of
    0.6 here), which the next plan would deal out whole. It keeps its entry of the table, as a file no report names
    does, the output names it, and the other files of the reports are written."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"test_big.py": 400.0, "test_a.py": 1.0})
    assert _renew(tmp_path, *reports) == 0
    out, err = capsys.readouterr()
    assert "test_big.py: not every shard of its pieces reported it complete" in err
    assert "1 test files written" in out
    assert shard.load_seconds(table) == {"test_big.py": 400.0, "test_a.py": 3.0}
    # with the finished reports of all its pieces it is renewed
    complete = [piece(f"{index}/4", {"test_big.py": 0.2}, {"test_big.py": [1, 2, 3]}) for index in (1, 2, 3)]
    assert _renew(tmp_path, *complete) == 0
    assert shard.load_seconds(table) == {"test_big.py": 0.6, "test_a.py": 3.0}


@pytest.mark.parametrize("shard_value", ["1/1", ""])
def test_an_unfinished_run_only_raises_the_entry_of_a_whole_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], shard_value: str
) -> None:
    """A report without `complete` (a run cut off by the job's time limit; under `-n 2` also of a file still running on
    the other worker) holds a lower bound of a whole file's seconds: it raises the entry, never lowers it (Review 1 of
    #2201: a file of 8 x 2 s with the entry 16 cut off after 4.5 s reported 4.0), and a file the table lacks takes it;
    a complete report sets the entry as it measured it."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"zzprobe/test_whole.py": 16.0, "test_slower.py": 5.0})
    cut = {"shard": shard_value, "files": {"zzprobe/test_whole.py": 4.0, "test_slower.py": 7.5, "test_new.py": 1.0}}
    assert _renew(tmp_path, cut) == 0
    out, err = capsys.readouterr()
    assert err == (
        "zzprobe/test_whole.py: a run that did not finish measured it below its entry; its seconds stay as they were\n"
    )
    assert "2 test files written" in out
    assert shard.load_seconds(table) == {"zzprobe/test_whole.py": 16.0, "test_slower.py": 7.5, "test_new.py": 1.0}
    # a run that finished: its seconds are the file's, also below the entry
    assert _renew(tmp_path, {**cut, "complete": True}) == 0
    assert shard.load_seconds(table) == {"zzprobe/test_whole.py": 4.0, "test_slower.py": 7.5, "test_new.py": 1.0}


@pytest.mark.parametrize("report", ["directory", "missing", "undecodable", "list", "nofiles", "badfiles"])
def test_a_report_that_cannot_be_read_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], report: str
) -> None:
    """Every report is read and decoded once (`_read_report`): a table directory given as a report (Review 2 of #2201:
    `pytest_shard.py <table> tests/platform/shard_seconds` ended in an uncaught IsADirectoryError), a missing,
    undecodable or malformed file is refused with the message `main` prints, and the table stays as it was."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"test_a.py": 1.0})
    path = tmp_path / "report.json"
    if report == "directory":
        path = tmp_path / "shard_seconds"
        shard.write_seconds(path, {"test_a.py": 9.0})
    elif report != "missing":
        content = {"undecodable": "{", "list": "[]", "nofiles": '{"shard": "1/1"}', "badfiles": '{"files": [1]}'}
        path.write_text(content[report], encoding="utf-8")
    assert shard.main([str(table), str(path)]) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"{path}: ")
    assert "Traceback" not in err
    assert shard.load_seconds(table) == {"test_a.py": 1.0}


@pytest.mark.parametrize(
    "texts",
    [
        # another spelling of `hub/test_a.py` from a run that did not finish: it would escape the rule that such a run
        # never lowers an entry and write 0.2 over 100
        *(
            (json.dumps({"files": {name: 0.2}, "shard": "1/1"}),)
            for name in (
                "hub//test_a.py",
                "./hub/test_a.py",
                "hub/./test_a.py",
                "hub/../hub/test_a.py",
                "/hub/test_a.py",
                "hub/test_a.py/",
                ".hub/test_a.py",
                "hub\\test_a.py",
                "hub/test_a.py\0",
                "hub/.py",
                "",
            )
        ),
        # `a.py` and `./a.py`: one file in two shards, which would escape the refusal of a double count
        (
            json.dumps({"files": {"a.py": 1.0}, "shard": "1/2", "complete": True}),
            json.dumps({"files": {"./a.py": 2.0}, "shard": "2/2", "complete": True}),
        ),
        # seconds without a finite float: infinity (`1e400`, `Infinity`), NaN, an integer of 330 digits
        ('{"files": {"a.py": 1e400}, "shard": "1/1", "complete": true}',),
        ('{"files": {"a.py": Infinity}, "shard": "1/1", "complete": true}',),
        ('{"files": {"a.py": NaN}, "shard": "1/1", "complete": true}',),
        ('{"files": {"a.py": 1' + "0" * 329 + '}, "shard": "1/1", "complete": true}',),
        # two pieces within MAX_SECONDS whose sum is above it (at 50bef042: two of 1.7e308, whose sum is no float)
        (
            json.dumps(piece("1/2", {"a.py": 50000.0}, {"a.py": [1, 2]})),
            json.dumps(piece("2/2", {"a.py": 50000.0}, {"a.py": [1, 2]})),
        ),
        # Review 2 of #2201 at 16fd001e: finite seconds the plan cannot count with (they renewed the table, exit 0)
        ('{"files": {"a.py": 1e308}, "shard": "1/1", "complete": true}',),
        ('{"files": {"a.py": 86400.5}, "shard": "1/1", "complete": true}',),
        # an escaped lone surrogate: a second spelling of a file (`main` wrote 0.2 over the entry of `hub/test_é.py`)
        ('{"files": {"hub/test_\\udcc3\\udca9.py": 0.2}, "shard": "1/1"}',),
        # the pieces of a file the report does not measure: the measured a.py would be renewed whole with 7
        (json.dumps({"files": {"a.py": 7}, "shard": "1/2", "split": {"b.py": [1, 2]}, "plan": "p", "complete": True}),),
        # a file that is no test file after one that is: a.py must not be written before the refusal
        (json.dumps({"files": {"a.py": 1.0, "z.txt": 5.0}, "shard": "1/1", "complete": True}),),
        (
            json.dumps({"files": {"a.py": 1.0}, "shard": "1/2", "complete": True}),
            json.dumps({"files": {"z.txt": 5.0}, "shard": "2/2", "complete": True}),
        ),
    ],
)
def test_a_malformed_report_leaves_the_table_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], texts: tuple[str, ...]
) -> None:
    """Review 2 of #2201 at 50bef042: a report whose names are not test files in their canonical form (`_is_test_file`),
    whose seconds are no finite float (`_is_seconds`) or whose pieces name a file it does not measure is refused with
    the message `main` prints, and every name and value of every report is checked before the first file of the table
    is written, so the table stays as it was."""
    table = tmp_path / "seconds"
    entries = {"hub/test_a.py": 100.0, "a.py": 100.0}
    shard.write_seconds(table, entries)
    paths = []
    for number, text in enumerate(texts):
        path = tmp_path / f"report{number}.json"
        path.write_text(text, encoding="utf-8")
        paths.append(str(path))
    assert shard.main([str(table), *paths]) == 1
    out, err = capsys.readouterr()
    assert err
    assert "Traceback" not in err
    assert out == ""
    assert shard.load_seconds(table) == entries
    assert sorted(path.relative_to(table).as_posix() for path in table.rglob("*") if path.is_file()) == [
        "a.json",
        "hub/test_a.json",
    ]


@pytest.mark.parametrize(
    ("on_disk", "files"),
    [
        # both names in one report, in either order: `x.py` is the file `x.json`, `x.json/test_y.py` needs a directory
        ({}, {"x.py": 1.0, "x.json/test_y.py": 2.0}),
        ({}, {"x.json/test_y.py": 2.0, "x.py": 1.0}),
        # a report name against a file of the table, in either order (Review 1 of #2201 at 6e8b886b: a.json was
        # written, then an uncaught FileExistsError)
        ({"x.json": "5\n"}, {"a.py": 1.0, "x.json/test_y.py": 2.0}),
        ({"x.json/test_y.json": "5\n"}, {"a.py": 1.0, "x.py": 2.0}),
        # an empty directory of the table where a report's file goes
        ({"x.json/": ""}, {"a.py": 1.0, "x.py": 2.0}),
    ],
)
def test_a_name_that_clashes_with_the_table_leaves_it_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], on_disk: dict[str, str], files: dict[str, float]
) -> None:
    """Review 1 of #2201 at 6e8b886b: the table holds `x.py` as the file `x.json`, so `x.json/test_y.py` (a directory
    segment ending in `SUFFIX`) is no test file (`_is_test_file`), in a report and in the table, and a name whose file
    clashes with a file or directory on disk is refused before the first write: `main` prints the refusal, no
    traceback, and the table stays as it was."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"a.py": 100.0})
    for name, content in on_disk.items():
        if name.endswith("/"):
            (table / name).mkdir(parents=True)
        else:
            (table / name).parent.mkdir(parents=True, exist_ok=True)
            (table / name).write_text(content, encoding="utf-8")
    before = sorted((path.relative_to(table).as_posix(), path.is_dir()) for path in table.rglob("*"))
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"files": files, "shard": "1/1", "complete": True}), encoding="utf-8")
    assert shard.main([str(table), str(report)]) == 1
    out, err = capsys.readouterr()
    assert err
    assert "Traceback" not in err
    assert out == ""
    assert (table / "a.json").read_text(encoding="utf-8") == "100.0\n"
    assert sorted((path.relative_to(table).as_posix(), path.is_dir()) for path in table.rglob("*")) == before


def test_writing_a_name_that_clashes_with_the_table_is_refused(tmp_path: Path) -> None:
    """`write_seconds` refuses a name whose file needs a directory where the table has a file (also the table itself),
    or whose file is a directory, before the first file is written."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"test_a.py": 1.0})
    (table / "b").write_text("", encoding="utf-8")
    (table / "c.json").mkdir()
    for name, message in (("b/test_b.py", "clashes"), ("c.py", "clashes"), ("x.json/test_y.py", "no test file")):
        with pytest.raises(shard.ShardError, match=message):
            shard.write_seconds(table, {"test_a.py": 9.0, name: 2.0})
    assert (table / "test_a.json").read_text(encoding="utf-8") == "1.0\n"
    with pytest.raises(shard.ShardError, match="clashes"):
        shard.write_seconds(table / "test_a.json", {"test_z.py": 2.0})


@pytest.mark.parametrize("complete", [False, True])
def test_a_second_spelling_by_surrogates_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], complete: bool
) -> None:
    """Review 2 of #2201 at 16fd001e: JSON decodes `\\udcc3\\udca9` to lone surrogates, which Python writes as the
    bytes of `é`: the same file as `hub/test_é.py`. From a run that did not finish it wrote 0.2 over the entry 100 (exit
    0); beside a report of `hub/test_é.py` it escaped the refusal of a double count. Both are refused, the table
    stays."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"hub/test_é.py": 100.0})
    texts = [
        '{"files": {"hub/test_\\udcc3\\udca9.py": 0.2}, "shard": "1/2"' + (', "complete": true}' if complete else "}")
    ]
    if complete:
        texts.append(json.dumps({"files": {"hub/test_é.py": 3.0}, "shard": "2/2", "complete": True}))
    paths = []
    for number, text in enumerate(texts):
        path = tmp_path / f"report{number}.json"
        path.write_text(text, encoding="utf-8")
        paths.append(str(path))
    assert shard.main([str(table), *paths]) == 1
    out, err = capsys.readouterr()
    assert "canonical" in err
    assert "Traceback" not in err
    assert out == ""
    assert shard.load_seconds(table) == {"hub/test_é.py": 100.0}
    assert [path.name for path in (table / "hub").iterdir()] == ["test_é.json"]


def test_a_name_the_file_system_cannot_hold_leaves_the_table_as_it_was(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review 2 of #2201 at 16fd001e: `zznew/` and 252 `z` with `.py` is a test file of 255 bytes, but its table file
    needs 257; `main` wrote `a.json` and then stopped with an uncaught `OSError` (Errno 36). A segment above the file
    system's `PC_NAME_MAX` and a path above its `PC_PATH_MAX` are refused before the first write."""
    table = tmp_path / "seconds"
    shard.write_seconds(table, {"a.py": 100.0})
    deep = "/".join(["d" * 250] * 17) + "/test_a.py"  # every segment fits, the path is above 4,096 bytes
    for name in ("zznew/" + "z" * 252 + ".py", "z" * 252 + ".py", deep):
        report = tmp_path / "report.json"
        report.write_text(
            json.dumps({"files": {"a.py": 1.0, name: 2.0}, "shard": "1/1", "complete": True}), encoding="utf-8"
        )
        assert shard.main([str(table), str(report)]) == 1
        out, err = capsys.readouterr()
        assert "longer than the file system allows" in err
        assert "Traceback" not in err
        assert out == ""
        assert sorted(path.name for path in table.iterdir()) == ["a.json"]
        assert shard.load_seconds(table) == {"a.py": 100.0}
    # the longest name that fits: a table file of 255 bytes
    shard.write_seconds(table, {"z" * 250 + ".py": 1.0})
    assert shard.load_seconds(table)["z" * 250 + ".py"] == 1.0


def test_the_limits_of_the_file_system_fall_back_where_the_system_names_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`_fs_limit` reads `os.pathconf`; without it (another system), on an error or without a limit (-1) it takes the
    fallback, so `write_seconds` still refuses a segment above 255 bytes."""
    assert shard._fs_limit(tmp_path, "PC_NAME_MAX", 1) == os.pathconf(tmp_path, "PC_NAME_MAX")
    assert shard._fs_limit(tmp_path / "missing", "PC_NAME_MAX", 7) == 7
    monkeypatch.setattr(os, "pathconf", lambda _path, _name: -1)
    assert shard._fs_limit(tmp_path, "PC_NAME_MAX", 7) == 7
    monkeypatch.delattr(os, "pathconf")
    assert shard._fs_limit(tmp_path, "PC_NAME_MAX", 7) == 7
    table = tmp_path / "new" / "seconds"  # not there yet: the limits of the nearest directory that exists
    with pytest.raises(shard.ShardError, match="longer than the file system allows"):
        shard.write_seconds(table, {"z" * 252 + ".py": 1.0})
    shard.write_seconds(table, {"z" * 250 + ".py": 1.0})
    assert shard.load_seconds(table) == {"z" * 250 + ".py": 1.0}


def finished(exitstatus: int = 0, shouldfail: object = False, shouldstop: object = False) -> dict[str, Any]:
    """The arguments pytest gives `pytest_sessionfinish`."""
    return {"session": SimpleNamespace(shouldfail=shouldfail, shouldstop=shouldstop), "exitstatus": exitstatus}


def logged(nodeid: str, duration: float, when: str = "teardown") -> SimpleNamespace:
    """A report of `pytest_runtest_logreport`: by default the last phase of a test, its teardown."""
    return SimpleNamespace(nodeid=nodeid, duration=duration, when=when)


def collected(report: Any, *nodeids: str) -> None:
    """The tests of a run without xdist workers, as `pytest_collection_finish` gives them."""
    report.pytest_collection_finish(session=SimpleNamespace(items=list(nodeids)))


def test_the_report_names_the_pieces_of_its_split_files(tmp_path: Path) -> None:
    path = tmp_path / "times.json"
    report = shard.Report(str(path), "2/4", {"tests/test_a.py": [2, 3], "tests/test_c.py": [1, 4]}, "p1")
    collected(report, "tests/test_a.py::x", "tests/test_b.py::y")
    report.pytest_runtest_logreport(logged("tests/test_a.py::x", 1.0))
    report.pytest_runtest_logreport(logged("tests/test_b.py::y", 2.0))
    # while it runs: no `complete`, so a shard cut off by its time limit leaves its report without it
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "shard": "2/4",
        "files": {"tests/test_a.py": 1.0},
        "split": {"tests/test_a.py": [2, 3]},
        "plan": "p1",
    }
    report.pytest_sessionfinish(**finished())
    # only the split files it names, with its plan, and `complete` at its end
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "shard": "2/4",
        "files": {"tests/test_a.py": 1.0, "tests/test_b.py": 2.0},
        "split": {"tests/test_a.py": [2, 3]},
        "plan": "p1",
        "complete": True,
    }


@pytest.mark.parametrize(
    ("arguments", "complete"),
    [
        (finished(0), True),
        (finished(1), True),  # failed tests ran to their end
        (finished(2), False),  # interrupted, as by the job's time limit
        (finished(3), False),
        (finished(1, shouldfail="stopping after 1 failures"), False),  # --maxfail
        (finished(1, shouldstop="-x"), False),
    ],
)
def test_a_report_is_complete_only_when_its_tests_ran_to_the_end(
    tmp_path: Path, arguments: dict[str, Any], complete: bool
) -> None:
    path = tmp_path / "times.json"
    report = shard.Report(str(path), "1/2", {"test_a.py": [1, 2]}, "p1")
    collected(report, "test_a.py::x")
    report.pytest_runtest_logreport(logged("test_a.py::x", 1.0))
    report.pytest_sessionfinish(**arguments)
    assert json.loads(path.read_text(encoding="utf-8")).get("complete", False) is complete


def _crash_run(tmp_path: Path, split: dict[str, list[int]], down: object, crashed: bool, unrun: bool) -> bool:
    """A run of three tests of test_m.py with xdist workers, as the controller sees it: the tests the workers
    collected, the reports of the tests that finished, of a test whose worker crashed (`???`, as xdist reports it) and
    of tests that never ran when the restarts ran out, and the end of a worker (`error`); whether it is `complete`."""
    path = tmp_path / "times.json"
    report = shard.Report(str(path), "1/1", split, "p1" if split else "")
    ids = ["test_m.py::test_a", "test_m.py::test_crash", "test_m.py::test_b"]
    report.pytest_xdist_node_collection_finished(node=SimpleNamespace(), ids=ids)
    for phase in ("setup", "call", "teardown"):
        report.pytest_runtest_logreport(logged("test_m.py::test_a", 0.5, phase))
    if crashed:
        report.pytest_runtest_logreport(logged("test_m.py::test_crash", 0.0, "???"))
    if not unrun:
        for phase in ("setup", "call", "teardown"):
            report.pytest_runtest_logreport(
                logged("test_m.py::test_b" if crashed else "test_m.py::test_crash", 0.5, phase)
            )
        if not crashed:
            report.pytest_runtest_logreport(logged("test_m.py::test_b", 0.5))
    report.pytest_testnodedown(node=SimpleNamespace(), error=down)
    report.pytest_sessionfinish(**finished(1 if crashed else 0))
    return bool(json.loads(path.read_text(encoding="utf-8")).get("complete", False))


@pytest.mark.parametrize("split", [{}, {"test_m.py": [1, 1]}])
def test_a_run_that_lost_a_worker_is_not_complete(tmp_path: Path, split: dict[str, list[int]]) -> None:
    """Review 2 of #2201 (pytest 8.4.2, xdist 3.8.0: 61 tests, one calling `os._exit`, `-n 2 --max-worker-restart 0`:
    28 ran, exit status 1, and the report said `complete`): a crashed worker leaves a report without `complete`,
    for a whole file as for a split one, also when the other tests all ran (a restarted worker) and also when xdist
    ended the run with tests unrun; a run whose workers ended without an error and ran every test is complete."""
    assert _crash_run(tmp_path, split, down=None, crashed=False, unrun=False)
    assert not _crash_run(tmp_path, split, down="worker 'gw0' crashed", crashed=True, unrun=False)
    assert not _crash_run(tmp_path, split, down="worker 'gw0' crashed", crashed=True, unrun=True)
    # also without the worker's error: a test without its teardown, or tests that never ran, leave it incomplete
    assert not _crash_run(tmp_path, split, down=None, crashed=True, unrun=False)
    assert not _crash_run(tmp_path, split, down=None, crashed=False, unrun=True)


def test_a_run_whose_tests_were_never_counted_is_not_complete(tmp_path: Path) -> None:
    """Without the count of its collected tests (neither hook came) a report cannot tell that all ran."""
    path = tmp_path / "times.json"
    report = shard.Report(str(path), "1/1")
    report.pytest_runtest_logreport(logged("test_a.py::x", 1.0))
    report.pytest_sessionfinish(**finished())
    assert "complete" not in json.loads(path.read_text(encoding="utf-8"))


def test_the_xdist_hooks_of_the_report_are_optional() -> None:
    """A run without xdist does not know its hooks; `pytest_configure` marks them optional before it registers the
    report, so pytest does not refuse them as unknown."""
    shard._optional_xdist_hooks()
    for name in ("pytest_xdist_node_collection_finished", "pytest_testnodedown"):
        assert getattr(shard.Report, name).pytest_impl["optionalhook"] is True


def test_the_plan_identity_tells_two_plans_apart() -> None:
    """Two plans of two shards that deal big.py alike (Review 2 of #2201) have different identities; the same plan has
    the same one on every shard."""
    first = {"big.py": 300.0, "a.py": 1.0, "b.py": 1.0}
    second = {"big.py": 300.0, "x.py": 50.0, "a.py": 1.0}
    one, two = shard.deal(first, 2, first, 180.0), shard.deal(second, 2, second, 180.0)
    assert one["big.py"] == two["big.py"] == [1, 2]
    assert shard.plan_id(one, 2) != shard.plan_id(two, 2)
    assert shard.plan_id(one, 2) == shard.plan_id(dict(reversed(list(one.items()))), 2)
    assert shard.plan_id(one, 2) != shard.plan_id(one, 3)


def test_a_file_above_the_split_limit_is_dealt_out_in_pieces() -> None:
    seconds = {"big.py": 250.0, "mid.py": 100.0, "small.py": 30.0}
    # without a limit, or with none above it, `deal` places whole files as `assign` does
    for limit in (None, 250.0, 1000.0):
        assert shard.deal(seconds, 3, seconds, limit) == {
            name: [number] for name, number in shard.assign(seconds, 3, seconds).items()
        }
    # big.py in two pieces of 125: one to shard 1, one to shard 2; mid.py to shard 3; small.py to shard 3 (100 < 125)
    assert shard.deal(seconds, 3, seconds, 180.0) == {"big.py": [1, 2], "mid.py": [3], "small.py": [3]}
    # fewer shards than pieces: pieces share a shard, nothing is lost
    assert shard.deal({"big.py": 1000.0}, 2, {"big.py": 1000.0}, 180.0) == {"big.py": [1, 2, 1, 2, 1, 2]}


@pytest.mark.parametrize("value", ["0", "-1", "x", "nan", "inf", "0.999", "1e-309"])
def test_an_invalid_split_limit_stops_the_run(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Review 2 of #2201 at 16fd001e: a denormal limit (`1e-309`) passed and overflowed `deal`; a limit below
    `MIN_SPLIT` stops the run."""
    monkeypatch.setenv(shard.SPLIT_VARIABLE, value)
    with pytest.raises(shard.ShardError, match=shard.SPLIT_VARIABLE):
        shard.split_limit()


def test_every_accepted_split_limit_and_seconds_can_be_dealt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2201 at 16fd001e: `pieces(1e30, 180)` was a count of 28 digits, and `deal` builds one entry per
    piece. The smallest limit and the most seconds a table holds deal at most `MAX_PIECES` pieces of a file; the cap
    holds for any quotient, also infinity."""
    monkeypatch.setenv(shard.SPLIT_VARIABLE, "1")
    assert shard.split_limit() == shard.MIN_SPLIT
    assert shard.pieces(shard.MAX_SECONDS, shard.MIN_SPLIT) == shard.MAX_PIECES
    assert shard.pieces(1e30, 180.0) == shard.MAX_PIECES
    assert shard.pieces(1e300, 1e-309) == shard.MAX_PIECES
    assert shard.pieces(shard.MAX_PIECES * 2.0 - 1.0, 2.0) == shard.MAX_PIECES  # the cap rounds up as before
    dealt = shard.deal(["a.py"], 3, {"a.py": shard.MAX_SECONDS}, shard.MIN_SPLIT)
    assert len(dealt["a.py"]) == shard.MAX_PIECES
    assert sorted(set(dealt["a.py"])) == [1, 2, 3]


@pytest.mark.parametrize("count", [2, 3, 4])
def test_the_pieces_of_a_split_file_are_disjoint_and_together_the_file(
    monkeypatch: pytest.MonkeyPatch, suite: Path, count: int
) -> None:
    """A listed file above `SPLIT_VARIABLE` is collected by the shards of its pieces only, each keeps every
    `len(pieces)`-th of its tests, and the shards stay the whole suite, every test on exactly one."""
    table = shard.SECONDS_FILE
    table.write_text(json.dumps({"files": {"a/test_one.py": 300, "b/test_four.py": 20}}), encoding="utf-8")
    monkeypatch.setenv(shard.SPLIT_VARIABLE, "180")
    paths = [suite / name for name in SUITE]
    dealt = shard.deal(SUITE, count, shard.load_seconds(table), 180.0)
    assert len(dealt["a/test_one.py"]) == 2
    seen: list[str] = []
    for index in range(1, count + 1):
        monkeypatch.setenv(shard.VARIABLE, f"{index}/{count}")
        config = SuiteConfig(suite, ["a", "b"])
        shard.pytest_configure(config)
        assert getattr(config, shard.SPLIT) == {"a/test_one.py": dealt["a/test_one.py"]}
        assert getattr(config, shard.PLAN) == shard.plan_id(dealt, count)  # one plan, the same on every shard
        found = collect(config, paths)
        collected = {item.nodeid.split("::")[0] for item in found}
        assert ("a/test_one.py" in collected) == (index in dealt["a/test_one.py"])
        shard.pytest_collection_modifyitems(config, found)
        seen.extend(item.nodeid for item in found)
        # of the split file each shard of a piece keeps the tests of its piece, in turn by collection order
        kept = [int(item.nodeid.rsplit("_", 1)[1]) for item in found if item.nodeid.startswith("a/test_one.py")]
        pieces = dealt["a/test_one.py"]
        assert kept == [n for n in range(3) if pieces[n % len(pieces)] == index]
    assert sorted(seen) == sorted(f"{name}::test_{n}" for name in SUITE for n in range(3))


def test_ignore_collect_of_a_split_file(suite: Path) -> None:
    config = SuiteConfig(suite, ["a", "b"])
    setattr(config, shard.LISTED, (2, {"b/test_four.py": 1}))
    setattr(config, shard.SPLIT, {"a/test_one.py": [1, 2]})
    assert shard.pytest_ignore_collect(suite / "a" / "test_one.py", config) is None  # shard 2 holds a piece
    setattr(config, shard.LISTED, (3, {"b/test_four.py": 1}))
    assert shard.pytest_ignore_collect(suite / "a" / "test_one.py", config) is True  # shard 3 holds none


def test_the_shards_split_as_the_plan_counts() -> None:
    """The job `runner` sets `SPLIT_VARIABLE` to the plan's `SHARD_SECONDS`, so a shard splits exactly the files the
    plan counted in pieces; the jobs `realhub` and `timing` run no shard and set none."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "platform-runner.yml").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("affected_tests_for_split", ROOT / "scripts" / "affected_tests.py")
    assert spec is not None
    assert spec.loader is not None
    affected = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = affected
    spec.loader.exec_module(affected)
    assert float(workflow["jobs"]["runner"]["env"][shard.SPLIT_VARIABLE]) == affected.SHARD_SECONDS
    for job in ("realhub", "timing"):
        assert shard.SPLIT_VARIABLE not in workflow["jobs"][job]["env"]
        assert shard.VARIABLE not in workflow["jobs"][job]["env"]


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
    report.pytest_runtest_logreport(logged("test_a.py::x", 2.0))
    report.pytest_sessionfinish(**finished())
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

    collected(report, "tests/test_a.py::x", "tests/test_a.py::y", "tests/test_b.py::z")
    report.pytest_runtest_logreport(logged("tests/test_a.py::x", 1.25))
    report.pytest_runtest_logreport(logged("tests/test_a.py::y", 2.0))
    assert not path.exists()  # nothing finished yet
    report.pytest_runtest_logreport(logged("tests/test_b.py::z", 0.5))
    # test_a.py finished: a run killed now still leaves it
    assert written() == {"shard": "2/12", "files": {"tests/test_a.py": 3.2}}
    report.pytest_sessionfinish(**finished())
    assert written() == {"shard": "2/12", "files": {"tests/test_a.py": 3.2, "tests/test_b.py": 0.5}, "complete": True}


class PluginManager:
    def __init__(self) -> None:
        self.registered: list[tuple[object, str]] = []

    def register(self, plugin: object, name: str) -> None:
        self.registered.append((plugin, name))


@pytest.mark.parametrize(
    ("report", "worker", "registered", "value"),
    [("", False, 0, "3/12"), ("r.json", True, 0, "3/12"), ("r.json", False, 1, "3/12"), ("r.json", False, 1, "")],
)
def test_only_the_controlling_process_reports(
    monkeypatch: pytest.MonkeyPatch, report: str, worker: bool, registered: int, value: str
) -> None:
    monkeypatch.setenv(shard.REPORT_VARIABLE, report)
    # without the shard variable nothing is listed and the report names no shard
    if value:
        monkeypatch.setenv(shard.VARIABLE, value)
    else:
        monkeypatch.delenv(shard.VARIABLE, raising=False)
    # a rootdir without the table: nothing is listed before collection
    config = SimpleNamespace(pluginmanager=PluginManager(), rootpath=ROOT)
    if worker:
        config.workerinput = {}
    shard.pytest_configure(config)
    assert len(config.pluginmanager.registered) == registered
    if registered:
        plugin, name = config.pluginmanager.registered[0]
        assert name == "pytest_shard_report"
        assert isinstance(plugin, shard.Report)
        assert plugin.shard == value
    assert not hasattr(config, shard.LISTED)


class SuiteConfig:
    """The parts of a pytest config the listing reads, for a suite whose table lies in its rootdir."""

    def __init__(self, root: Path, args: list[str], invoked: Path | None = None) -> None:
        self.rootpath = root
        self.args = args
        self.invocation_params = SimpleNamespace(dir=invoked or root)
        self.pluginmanager = PluginManager()
        self.deselected: list[Any] = []
        self.hook = SimpleNamespace(pytest_deselected=lambda *, items: self.deselected.extend(items))

    def getini(self, name: str) -> list[str]:
        assert name == "python_files"
        return ["test_*.py", "*_test.py"]


SUITE = ["a/test_one.py", "a/deep/test_two.py", "a/deep/three_test.py", "b/test_four.py", "b/test_five.py"]


@pytest.fixture
def suite(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A suite in `tmp_path` whose table (`SECONDS_FILE`) lies in its rootdir, as `tests/platform` with its table."""
    root = tmp_path / "suite"
    for name in [*SUITE, "a/helper.py", "a/conftest.py"]:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("", encoding="utf-8")
    (tmp_path / "test_outside.py").write_text("", encoding="utf-8")
    table = root / "seconds.json"
    table.write_text(json.dumps({"files": {"a/test_one.py": 30, "b/test_four.py": 20}}), encoding="utf-8")
    monkeypatch.setattr(shard, "SECONDS_FILE", table)
    monkeypatch.delenv(shard.REPORT_VARIABLE, raising=False)
    # the job `runner` sets it for its own run; a test sets it where it means to
    monkeypatch.delenv(shard.SPLIT_VARIABLE, raising=False)
    return root


def test_the_listing_names_the_test_files_below_the_arguments(suite: Path) -> None:
    # directories, a file with a test id, a file outside the rootdir and a path that does not exist
    config = SuiteConfig(suite, ["a", "b/test_four.py::test_x", "../test_outside.py", "missing.py", "a/helper.py"])
    assert shard.listed_files(config) == [
        "a/deep/test_two.py",
        "a/deep/three_test.py",
        "a/test_one.py",
        "b/test_four.py",
    ]
    # relative to the directory pytest was started in, named relative to the rootdir
    assert shard.listed_files(SuiteConfig(suite, ["b"], invoked=suite / "a")) == []
    assert shard.listed_files(SuiteConfig(suite, ["../b"], invoked=suite / "a")) == ["b/test_five.py", "b/test_four.py"]
    assert shard.listed_files(SuiteConfig(suite, [str(suite)])) == sorted(SUITE)


def test_a_suite_whose_table_lies_elsewhere_lists_nothing(suite: Path, tmp_path: Path) -> None:
    assert shard.listed_files(SuiteConfig(tmp_path, ["suite"])) is None


def collect(config: SuiteConfig, paths: list[Path]) -> list[Any]:
    """What pytest would collect of `paths`: three tests of every file `pytest_ignore_collect` leaves."""
    found = [path for path in paths if not shard.pytest_ignore_collect(path, config)]
    return [
        SimpleNamespace(nodeid=f"{path.relative_to(config.rootpath).as_posix()}::test_{n}")
        for path in found
        for n in range(3)
    ]


@pytest.mark.parametrize("count", [1, 2, 3, 7])
def test_a_shard_collects_only_its_listed_files_and_the_shards_stay_the_whole_suite(
    monkeypatch: pytest.MonkeyPatch, suite: Path, count: int
) -> None:
    # `extra/test_new.py` was not listed (an argument outside the listing, for example), so every shard collects it
    (suite / "extra").mkdir()
    (suite / "extra" / "test_new.py").write_text("", encoding="utf-8")
    paths = [suite / name for name in [*SUITE, "extra/test_new.py"]]
    expected = shard.assign(SUITE, count, shard.load_seconds(shard.SECONDS_FILE))
    seen: list[str] = []
    for index in range(1, count + 1):
        monkeypatch.setenv(shard.VARIABLE, f"{index}/{count}")
        config = SuiteConfig(suite, ["a", "b"])
        shard.pytest_configure(config)
        assert getattr(config, shard.LISTED) == (index, expected)
        found = collect(config, paths)
        # nothing of another shard's listed files is collected, so nothing of them is deselected either
        assert {item.nodeid.split("::")[0] for item in found} == {
            name for name, number in expected.items() if number == index
        } | {"extra/test_new.py"}
        shard.pytest_collection_modifyitems(config, found)
        seen.extend(item.nodeid for item in found)
        assert {item.nodeid.split("::")[0] for item in config.deselected} <= {"extra/test_new.py"}
    # disjoint and together the whole suite, the unlisted file on exactly one shard
    assert sorted(seen) == sorted(f"{name}::test_{n}" for name in [*SUITE, "extra/test_new.py"] for n in range(3))


def test_the_platform_listing_is_the_list_the_plan_counts_the_shards_of() -> None:
    """`scripts/affected_tests.py` computes the shard count of the whole suite from its own list of the test files of
    `tests/platform`; the plugin deals out exactly those files, so each shard holds the seconds the plan computed."""
    spec = importlib.util.spec_from_file_location("affected_tests_for_shard", ROOT / "scripts" / "affected_tests.py")
    assert spec is not None
    assert spec.loader is not None
    affected = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = affected
    spec.loader.exec_module(affected)
    platform = ROOT / "tests" / "platform"
    listed = shard.listed_files(SuiteConfig(platform, ["tests/platform"], invoked=ROOT))
    assert listed is not None
    assert len(listed) > 1000
    assert listed == sorted(affected._shard_files(ROOT, ["tests/platform"]))
    # the files of the job `realhub` are the plan's, never a shard's
    realhub = [name for name in affected._test_files(ROOT, ["tests/platform"]) if name.startswith(shard.REALHUB)]
    assert realhub
    assert not set(realhub) & set(listed)


def test_the_listing_leaves_out_the_files_of_the_job_realhub(suite: Path) -> None:
    """The shards `--ignore` tests/platform/tool/realhub and run none of its files, so no shard is dealt one: the
    shards hold the seconds the plan counted without them."""
    for name in ("tool/realhub/test_real.py", "tool/test_tool.py"):
        (suite / name).parent.mkdir(parents=True, exist_ok=True)
        (suite / name).write_text("", encoding="utf-8")
    assert shard.REALHUB == "tool/realhub/"
    assert shard.listed_files(SuiteConfig(suite, ["tool"])) == ["tool/test_tool.py"]
    assert shard.listed_files(SuiteConfig(suite, ["tool/realhub/test_real.py"])) == []


def test_ignore_collect_leaves_everything_else_to_pytest(suite: Path, tmp_path: Path) -> None:
    config = SuiteConfig(suite, ["a", "b"])
    # without a listing (no shard, or a suite whose table lies elsewhere) nothing is skipped
    assert shard.pytest_ignore_collect(suite / "a" / "test_one.py", config) is None
    setattr(config, shard.LISTED, (1, {"a/test_one.py": 1, "b/test_four.py": 2}))
    assert shard.pytest_ignore_collect(suite / "a" / "test_one.py", config) is None  # its own file
    assert shard.pytest_ignore_collect(suite / "b" / "test_four.py", config) is True  # another shard's file
    assert shard.pytest_ignore_collect(suite / "b", config) is None  # a directory: its conftest still loads
    assert shard.pytest_ignore_collect(suite / "b" / "test_five.py", config) is None  # not listed
    assert shard.pytest_ignore_collect(tmp_path / "test_outside.py", config) is None  # outside the rootdir


RELEASE = ROOT / "tests" / "platform" / "release"


def test_the_platform_shards_do_not_collect_each_others_files() -> None:
    """The real plugin in a real pytest run of a directory of `tests/platform` with at least two test files and two
    shards: each shard collects only its own files, so its summary names no deselected test, each shard holds at least
    one file, and both shards together hold every file. The directory's number of files is its own (#2230 added a
    third), so the test needs only enough of them for both shards."""
    files = sorted(path.relative_to(ROOT / "tests" / "platform").as_posix() for path in RELEASE.rglob("test_*.py"))
    assert len(files) >= 2, files
    found: dict[str, set[str]] = {}
    for index in (1, 2):
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "tests/platform/pytest.ini",
                "--confcutdir=tests/platform",
                "--import-mode=importlib",
                "-p",
                "pytest_shard",
                "-p",
                "no:cacheprovider",
                "--collect-only",
                "-q",
                RELEASE.relative_to(ROOT).as_posix(),
            ],
            cwd=ROOT,
            env={**os.environ, "PYTHONPATH": "scripts", shard.VARIABLE: f"{index}/2", shard.REPORT_VARIABLE: ""},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        assert "deselected" not in done.stdout
        found[str(index)] = {line.split("::")[0] for line in done.stdout.splitlines() if "::" in line}
    assert found["1"], found
    assert found["2"], found
    assert found["1"].isdisjoint(found["2"])
    assert found["1"] | found["2"] == set(files)
