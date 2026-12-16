"""`scripts/new_migration.py`: create, convert and restamp migrations with IDs (ADR-504 section 2).

The tool works on a small repository in `tmp_path` with the two series of this repository; the base branch is a
function given to `main`, and `git_base_files` is tested once on a real git repository.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 3, 10, 15, 30, tzinfo=UTC)
ID = 20261203101530


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("new_migration", REPO_ROOT / "scripts" / "new_migration.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL = _script()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "migrations.json").write_text(
        json.dumps({"series": [{"name": "runner", "dir": "runner/m"}, {"name": "hub", "dir": "hub/m"}]}),
        encoding="utf-8",
    )
    for directory in ("runner/m", "hub/m"):
        (tmp_path / directory).mkdir(parents=True)
        (tmp_path / directory / "0001_base.sql").write_text("SELECT 1;\n", encoding="utf-8")
    return tmp_path


def _base(names: dict[str, set[str]]) -> Callable[[Path, str, str], set[str]]:
    def files(_root: Path, base: str, directory: str) -> set[str]:
        assert base == "origin/develop"
        return names.get(directory, set())

    return files


ON_BASE = _base({"runner/m": {"0001_base.sql"}, "hub/m": {"0001_base.sql"}})


def _run(repo: Path, argv: list[str], now: datetime = NOW, base: Callable[..., set[str]] = ON_BASE) -> int:
    result: int = TOOL.main(argv, root=repo, base_files=base, now=lambda: now)
    return result


def _names(repo: Path, directory: str) -> list[str]:
    return sorted(path.name for path in (repo / directory).glob("*.sql"))


def test_create_writes_the_header_and_requirements(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(repo, ["hub", "task_links", "--purpose", "links between tasks", "--requires", "0001_base"]) == 0
    target = repo / "hub" / "m" / f"{ID}_task_links.sql"
    assert target.read_text(encoding="utf-8") == (f"-- {ID}_task_links: links between tasks\n-- requires: 0001_base\n")
    assert capsys.readouterr().out == f"hub/m/{ID}_task_links.sql\n"


def test_ids_are_unique_across_series_and_follow_the_newest(repo: Path) -> None:
    assert _run(repo, ["hub", "a", "--purpose", "a"]) == 0
    # the same second in the other series, and a clock that is behind: one above the highest ID of every series
    assert _run(repo, ["runner", "b", "--purpose", "b"]) == 0
    assert _run(repo, ["runner", "c", "--purpose", "c"], now=NOW - timedelta(days=1)) == 0
    assert _names(repo, "hub/m") == ["0001_base.sql", f"{ID}_a.sql"]
    assert _names(repo, "runner/m") == ["0001_base.sql", f"{ID + 1}_b.sql", f"{ID + 2}_c.sql"]
    # the ID is the UTC time, whatever the zone of the clock
    zurich = datetime(2026, 12, 4, 1, 0, 0, tzinfo=timezone(timedelta(hours=1)))
    assert _run(repo, ["hub", "d", "--purpose", "d"], now=zurich) == 0
    assert "20261204000000_d.sql" in _names(repo, "hub/m")


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["other", "x", "--purpose", "p"], "unknown series other; declared: hub, runner"),
        (["hub", "Bad", "--purpose", "p"], "the name must be 1 to 64 of a-z, 0-9 and _"),
        (["hub", "x" * 65, "--purpose", "p"], "the name must be 1 to 64 of a-z, 0-9 and _"),
        (["hub", "x", "--purpose", " "], "the purpose is one non-empty line"),
        (["hub", "x", "--purpose", "a\nb"], "the purpose is one non-empty line"),
        (["hub", "x", "--purpose", "p", "--requires", "0009_missing"], "the series would break the rule requires"),
        (
            ["hub", "x", "--purpose", "p", "--requires", "0001_base extra"],
            "--requires takes one stem <version>_<name>, not '0001_base extra'",
        ),
        (
            ["hub", "x", "--purpose", "p", "--requires", "0001_base\nDROP TABLE x;"],
            "--requires takes one stem <version>_<name>, not '0001_base\\nDROP TABLE x;'",
        ),
    ],
)
def test_create_refuses(repo: Path, capsys: pytest.CaptureFixture[str], argv: list[str], message: str) -> None:
    assert _run(repo, argv) == 1
    assert capsys.readouterr().err.startswith(f"new_migration: {message}")
    assert _names(repo, "hub/m") == ["0001_base.sql"]


OUTSIDE = "-- transaction: none\nCREATE INDEX CONCURRENTLY a ON b (c);\n"


def test_a_migration_outside_a_transaction_only_in_the_hub_series(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """As `scripts/check_migrations.py`: rule `transaction` refuses such a file in the runner's series, for a new file
    and for a restamp, and the hub's series takes it."""
    (repo / "runner" / "m" / f"{ID - 5}_outside.sql").write_text(OUTSIDE, encoding="utf-8")
    assert _run(repo, ["runner", "x", "--purpose", "p"]) == 1
    assert capsys.readouterr().err.startswith("new_migration: the series would break the rule transaction")
    assert _run(repo, ["--restamp", str(repo / "runner" / "m" / f"{ID - 5}_outside.sql")]) == 1
    assert capsys.readouterr().err.startswith("new_migration: the series would break the rule transaction")
    (repo / "runner" / "m" / f"{ID - 5}_outside.sql").unlink()
    (repo / "hub" / "m" / f"{ID - 5}_outside.sql").write_text(OUTSIDE, encoding="utf-8")
    assert _run(repo, ["hub", "x", "--purpose", "p"]) == 0
    assert _run(repo, ["--restamp", str(repo / "hub" / "m" / f"{ID - 5}_outside.sql")]) == 0
    assert frozenset({"hub"}) == TOOL.OUTSIDE_SERIES


def test_a_missing_declaration_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, ["hub", "x", "--purpose", "p"]) == 1
    assert capsys.readouterr().err == "new_migration: .agent/migrations.json is missing or malformed\n"


def test_convert_keeps_the_bytes_and_the_order(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    runner = repo / "runner" / "m"
    (runner / "0002_second.sql").write_bytes(b"SELECT 2;\n")
    (runner / "0003_third.sql").write_bytes(b"SELECT 3;\n")
    (repo / "hub" / "m" / f"{ID + 9}_hub_id.sql").write_text("SELECT 9;\n", encoding="utf-8")
    assert _run(repo, ["--convert", str(runner / "0003_third.sql"), str(runner / "0002_second.sql")]) == 0
    assert _names(repo, "runner/m") == ["0001_base.sql", f"{ID + 10}_second.sql", f"{ID + 11}_third.sql"]
    assert (runner / f"{ID + 10}_second.sql").read_bytes() == b"SELECT 2;\n"
    assert capsys.readouterr().out == (
        f"runner/m/0002_second.sql -> runner/m/{ID + 10}_second.sql\n"
        f"runner/m/0003_third.sql -> runner/m/{ID + 11}_third.sql\n"
    )


def test_convert_takes_paths_relative_to_the_working_directory(
    repo: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "runner" / "m" / "0002_a.sql").write_text("SELECT 2;\n", encoding="utf-8")
    (repo / "runner" / "m" / "0003_b.sql").write_text("SELECT 3;\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert _run(repo, ["--convert", "runner/m/0002_a.sql", "runner/m/0003_b.sql"]) == 0
    assert _names(repo, "runner/m") == ["0001_base.sql", f"{ID}_a.sql", f"{ID + 1}_b.sql"]
    assert capsys.readouterr().out.splitlines()[0] == f"runner/m/0002_a.sql -> runner/m/{ID}_a.sql"


@pytest.mark.parametrize(
    ("files", "message"),
    [
        (["runner/m/0001_base.sql"], "0001_base.sql is on origin/develop; a migration of the base is never renamed"),
        (["runner/m/0002_x.sql", "hub/m/0002_y.sql"], "the files must belong to one series"),
        (["runner/m/0009_none.sql"], "0009_none.sql does not exist"),
        (["elsewhere/0002_x.sql"], "0002_x.sql is not in the directory of a declared series"),
        ([f"runner/m/{ID}_done.sql"], f"{ID}_done.sql already has an ID"),
        (["runner/m/0002_x.sql"], "the series would break the rule gap: 0003_y"),
        (["runner/m/0002_x.sql", "runner/m/../m/0002_x.sql"], "a file is named twice"),
    ],
)
def test_convert_refuses(repo: Path, capsys: pytest.CaptureFixture[str], files: list[str], message: str) -> None:
    (repo / "runner" / "m" / "0002_x.sql").write_text("SELECT 2;\n", encoding="utf-8")
    (repo / "runner" / "m" / "0003_y.sql").write_text("SELECT 3;\n", encoding="utf-8")
    (repo / "runner" / "m" / f"{ID}_done.sql").write_text("SELECT 4;\n", encoding="utf-8")
    (repo / "hub" / "m" / "0002_y.sql").write_text("SELECT 2;\n", encoding="utf-8")
    (repo / "elsewhere").mkdir()
    (repo / "elsewhere" / "0002_x.sql").write_text("SELECT 2;\n", encoding="utf-8")
    assert _run(repo, ["--convert", *(str(repo / name) for name in files)]) == 1
    assert capsys.readouterr().err == f"new_migration: {message}\n"


def test_restamp_moves_the_migration_and_the_later_ones_of_the_branch(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = repo / "runner" / "m"
    (runner / f"{ID}_merged.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (runner / f"{ID - 3}_older_own.sql").write_text("SELECT 2;\n", encoding="utf-8")
    (runner / f"{ID + 1}_mine.sql").write_text("SELECT 3;\n", encoding="utf-8")
    (runner / f"{ID + 2}_builds_on_mine.sql").write_text(f"-- requires: {ID + 1}_mine\nSELECT 4;\n", encoding="utf-8")
    base = _base({"runner/m": {"0001_base.sql", f"{ID}_merged.sql"}})
    assert _run(repo, ["--restamp", str(runner / f"{ID + 1}_mine.sql")], now=NOW, base=base) == 0
    assert _names(repo, "runner/m") == [
        "0001_base.sql",
        f"{ID - 3}_older_own.sql",
        f"{ID}_merged.sql",
        f"{ID + 3}_mine.sql",
        f"{ID + 4}_builds_on_mine.sql",
    ]
    # the requirement between the moved files follows the move; a moved file without a requirement keeps its bytes
    assert (runner / f"{ID + 4}_builds_on_mine.sql").read_text(encoding="utf-8") == (
        f"-- requires: {ID + 3}_mine\nSELECT 4;\n"
    )
    assert (runner / f"{ID + 3}_mine.sql").read_text(encoding="utf-8") == "SELECT 3;\n"
    assert capsys.readouterr().out.splitlines() == [
        f"runner/m/{ID + 1}_mine.sql -> runner/m/{ID + 3}_mine.sql",
        f"runner/m/{ID + 2}_builds_on_mine.sql -> runner/m/{ID + 4}_builds_on_mine.sql",
    ]


def test_rewrite_requirements_touches_only_moved_stems() -> None:
    text = "-- x: y\n-- requires: 0001_a\n  --requires:   20261203101530_b\nSELECT 1;\n"
    assert TOOL.rewrite_requirements(text, {"20261203101530_b": "20261203101540_b"}) == (
        "-- x: y\n-- requires: 0001_a\n  --requires:   20261203101540_b\nSELECT 1;\n"
    )


def test_convert_keeps_bytes_even_with_a_requirement(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # A conversion keeps the bytes (ADR-504 section 2); a requirement on a converted sibling cannot follow and refuses.
    runner = repo / "runner" / "m"
    (runner / "0002_a.sql").write_text("SELECT 1;\n", encoding="utf-8")
    (runner / "0003_b.sql").write_text("-- requires: 0002_a\nSELECT 2;\n", encoding="utf-8")
    assert _run(repo, ["--convert", str(runner / "0002_a.sql"), str(runner / "0003_b.sql")]) == 1
    assert capsys.readouterr().err == "new_migration: the series would break the rule requires: 20261203101531_b\n"
    assert _names(repo, "runner/m") == ["0001_base.sql", "0002_a.sql", "0003_b.sql"]


def test_restamp_refuses_a_numbered_migration_and_a_file_of_the_base(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = repo / "runner" / "m"
    (runner / "0002_numbered.sql").write_text("SELECT 2;\n", encoding="utf-8")
    assert _run(repo, ["--restamp", str(runner / "0002_numbered.sql")]) == 1
    assert capsys.readouterr().err == "new_migration: 0002_numbered.sql has no ID; convert it first\n"
    assert _run(repo, ["--restamp", str(runner / "0001_base.sql")]) == 1
    assert "is on origin/develop" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["hub"],
        ["hub", "x", "--convert", "a.sql"],
        ["--convert", "a.sql", "--restamp", "b.sql"],
    ],
)
def test_exactly_one_mode(repo: Path, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        _run(repo, argv)
    assert caught.value.code == 2


def test_git_base_files_reads_the_tree_of_a_ref(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "0001_a.sql").write_text("SELECT 1;\n", encoding="utf-8")
    git("add", "m")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "base")
    (tmp_path / "m" / "0002_b.sql").write_text("SELECT 2;\n", encoding="utf-8")
    assert TOOL.git_base_files(tmp_path, "main", "m") == {"0001_a.sql"}
    with pytest.raises(TOOL.ToolError, match="cannot read m on nowhere"):
        TOOL.git_base_files(tmp_path, "nowhere", "m")


# -- --restamp --repair (ADR-504 sections 6 and 7) -------------------------------------------------------------------


def _repair(repo: Path, argv: list[str], base: dict[str, set[str]], order: dict[str, int], now: datetime = NOW) -> int:
    def merge_order(_root: Path, ref: str, _directory: str) -> dict[str, int]:
        assert ref == "origin/develop"
        return order

    result: int = TOOL.main(argv, root=repo, base_files=_base(base), base_order=merge_order, now=lambda: now)
    return result


def _write(directory: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8")


def test_repair_of_a_duplicate_number_moves_the_unreleased_files_in_merge_order(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The night of #507/#514: runner 0002 three times; 0002_golden keeps it, 0002_cordon and 0002_moved move with the
    later 0003 and 0004 in the order the base merged them, to the numbers above the files that stay."""
    runner = repo / "runner" / "m"
    files = {
        "0002_golden.sql": "SELECT 'golden';\n",
        "0002_cordon.sql": "SELECT 'cordon';\n",
        "0002_moved.sql": "SELECT 'moved';\n",
        "0003_findings.sql": "SELECT 'findings';\n",
        "0004_turn.sql": "-- requires: 0003_findings\nSELECT 'turn';\n",
    }
    _write(runner, files)
    (runner / "released.txt").write_text("# seed 1\n# a comment\n\n0001_base 1\n", encoding="utf-8")
    on_base = {"runner/m": {"0001_base.sql", *files}}
    order = {
        "0001_base.sql": 1,
        "0002_cordon.sql": 2,
        "0002_golden.sql": 3,
        "0002_moved.sql": 4,
        "0003_findings.sql": 5,
    }
    argv = ["--restamp", str(runner / "0002_moved.sql"), str(runner / "0002_cordon.sql"), "--repair"]
    assert _repair(repo, argv, on_base, order) == 1  # 0004_turn requires 0003_findings, which keeps its bytes
    assert "the series would break the rule requires" in capsys.readouterr().err
    (runner / "0004_turn.sql").write_text("SELECT 'turn';\n", encoding="utf-8")
    assert _repair(repo, argv, on_base, order) == 0
    assert capsys.readouterr().out.splitlines() == [
        "runner/m/0002_cordon.sql -> runner/m/0003_cordon.sql",
        "runner/m/0002_moved.sql -> runner/m/0004_moved.sql",
        "runner/m/0003_findings.sql -> runner/m/0005_findings.sql",
        "runner/m/0004_turn.sql -> runner/m/0006_turn.sql",
    ]
    assert _names(repo, "runner/m") == [
        "0001_base.sql",
        "0002_golden.sql",
        "0003_cordon.sql",
        "0004_moved.sql",
        "0005_findings.sql",
        "0006_turn.sql",
    ]
    assert (runner / "0003_cordon.sql").read_text(encoding="utf-8") == files["0002_cordon.sql"]  # bytes kept


def test_repair_keeps_released_files_and_moves_the_branchs_own_last(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#495: the released 0002_enrollment keeps 0002, the released 0003 stays; the unreleased ones move above."""
    runner = repo / "runner" / "m"
    _write(
        runner,
        {
            "0002_enrollment.sql": "SELECT 1;\n",
            "0002_queue.sql": "SELECT 2;\n",
            "0003_released.sql": "SELECT 3;\n",
            "0004_pr_missing.sql": "SELECT 4;\n",
            "0005_mine.sql": "SELECT 5;\n",  # the branch's own, not on the base
        },
    )
    (runner / "released.txt").write_text(
        "# seed 2\n0001_base 1\n0002_enrollment 2\n0003_released 2\n", encoding="utf-8"
    )
    on_base = {
        "runner/m": {
            "0001_base.sql",
            "0002_enrollment.sql",
            "0002_queue.sql",
            "0003_released.sql",
            "0004_pr_missing.sql",
        }
    }
    order = {"0004_pr_missing.sql": 1, "0002_queue.sql": 2}
    assert _repair(repo, ["--restamp", str(runner / "0002_queue.sql"), "--repair"], on_base, order) == 0
    # 0004_pr_missing, merged before 0002_queue, keeps its number; nothing is renamed onto itself
    assert capsys.readouterr().out.splitlines() == [
        "runner/m/0002_queue.sql -> runner/m/0005_queue.sql",
        "runner/m/0005_mine.sql -> runner/m/0006_mine.sql",
    ]
    assert (runner / "0003_released.sql").is_file()


def test_repair_of_an_id_shared_by_two_series_restamps_with_the_later_ones(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner, hub = repo / "runner" / "m", repo / "hub" / "m"
    early = ID - 100
    _write(hub, {f"{early}_links.sql": "SELECT 'hub';\n"})
    _write(
        runner, {f"{early}_links.sql": "SELECT 'runner';\n", f"{early + 5}_later.sql": f"-- requires: {early}_links\n"}
    )
    (runner / "released.txt").write_text("# seed 1\n0001_base 1\n", encoding="utf-8")
    on_base = {
        "runner/m": {"0001_base.sql", f"{early}_links.sql", f"{early + 5}_later.sql"},
        "hub/m": {"0001_base.sql", f"{early}_links.sql"},
    }
    assert _repair(repo, ["--restamp", str(runner / f"{early}_links.sql"), "--repair"], on_base, {}) == 0
    assert _names(repo, "runner/m") == ["0001_base.sql", f"{ID}_links.sql", f"{ID + 1}_later.sql"]
    # a moved ID migration's requirement follows the move
    assert (runner / f"{ID + 1}_later.sql").read_text(encoding="utf-8") == f"-- requires: {ID}_links\n"
    assert capsys.readouterr().out.count(" -> ") == 2


@pytest.mark.parametrize(
    ("named", "released", "message"),
    [
        (
            ["0005_own.sql"],
            "0001_base 1\n",
            "0005_own.sql is not on origin/develop; --repair moves migrations of the base",
        ),
        (["0003_single.sql"], "0001_base 1\n", "0003_single.sql: no other migration on origin/develop has its version"),
        (["0002_b.sql"], "0001_base 1\n0002_b 2\n", "0002_b.sql is listed in released.txt"),
        (["0002_b.sql"], "0001_base\n", "released.txt of m has a line that is not <stem> <release>: '0001_base'"),
        (["0002_b.sql"], None, "released.txt of m cannot be read"),
        (["0009_gone.sql"], "0001_base 1\n", "0009_gone.sql does not exist"),
        (["0002_b.sql", f"{ID}_x.sql"], "0001_base 1\n", "the files mix numbered migrations and migrations with IDs"),
        (["0002_b.sql", "../../hub/m/0001_base.sql"], "0001_base 1\n", "the files must belong to one series"),
        (["0002_b.sql", "../m/0002_b.sql"], "0001_base 1\n", "a file is named twice"),
        # 0004_released stays above 0003_single, which moves: the numbers that stay would have a gap
        (["0002_b.sql"], "0001_base 1\n0004_released 2\n", "the numbers that stay are not 1, 2, ... without a gap"),
    ],
)
def test_repair_refuses(
    repo: Path, capsys: pytest.CaptureFixture[str], named: list[str], released: str | None, message: str
) -> None:
    runner = repo / "runner" / "m"
    files = {
        "0002_a.sql": "a",
        "0002_b.sql": "b",
        "0003_single.sql": "s",
        "0004_released.sql": "r",
        "0005_own.sql": "o",
    }
    _write(runner, files)
    _write(runner, {f"{ID}_x.sql": "x"})
    (repo / "hub" / "m" / f"{ID}_x.sql").write_text("x", encoding="utf-8")
    if released is not None:
        (runner / "released.txt").write_text(released, encoding="utf-8")
    on_base = {
        "runner/m": {
            "0001_base.sql",
            "0002_a.sql",
            "0002_b.sql",
            "0003_single.sql",
            "0004_released.sql",
            f"{ID}_x.sql",
        },
        "hub/m": {"0001_base.sql", f"{ID}_x.sql"},
    }
    argv = ["--restamp", *(str(runner / name) for name in named), "--repair"]
    assert _repair(repo, argv, on_base, {}) == 1
    assert capsys.readouterr().err.startswith(f"new_migration: {message}")


@pytest.mark.parametrize("argv", [["--repair"], ["--restamp", "a.sql", "b.sql"], ["hub", "x", "--repair"]])
def test_repair_goes_with_restamp(repo: Path, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        _run(repo, argv)
    assert caught.value.code == 2


def test_git_merge_order_reads_when_the_base_added_each_file(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (tmp_path / "m").mkdir()
    for name in ("0001_b.sql", "0001_a.sql"):
        (tmp_path / "m" / name).write_text("SELECT 1;\n", encoding="utf-8")
        git("add", "m")
        git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", name)
    assert TOOL.git_merge_order(tmp_path, "main", "m") == {"0001_b.sql": 1, "0001_a.sql": 2}
    with pytest.raises(TOOL.ToolError, match="cannot read the history of m on nowhere"):
        TOOL.git_merge_order(tmp_path, "nowhere", "m")


def test_git_merge_order_follows_the_merges_not_the_commit_times(tmp_path: Path) -> None:
    """`0002_old` is committed first on branch `a`, `0002_new` later on branch `b`; `b` is merged first: the order is
    the merge order (ADR-504 section 6), not the time of the commits."""

    def git(*args: str, when: str = "2026-12-03T10:00:00Z") -> None:
        env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, env=env)

    user = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    git("init", "-q", "-b", "main")
    (tmp_path / "m").mkdir()
    (tmp_path / "m" / "0001_a.sql").write_text("SELECT 1;\n", encoding="utf-8")
    git("add", "m")
    git(*user, "commit", "-q", "-m", "base")
    for branch, name, when in (
        ("a", "0002_old.sql", "2026-12-03T11:00:00Z"),
        ("b", "0002_new.sql", "2026-12-03T12:00:00Z"),
    ):
        git("checkout", "-q", "-b", branch, "main")
        (tmp_path / "m" / name).write_text("SELECT 2;\n", encoding="utf-8")
        git("add", "m")
        git(*user, "commit", "-q", "-m", name, when=when)
    git("checkout", "-q", "main")
    git(*user, "merge", "-q", "--no-ff", "-m", "merge b", "b", when="2026-12-03T13:00:00Z")
    git(*user, "merge", "-q", "--no-ff", "-m", "merge a", "a", when="2026-12-03T14:00:00Z")
    assert TOOL.git_merge_order(tmp_path, "main", "m") == {"0001_a.sql": 1, "0002_new.sql": 2, "0002_old.sql": 3}
