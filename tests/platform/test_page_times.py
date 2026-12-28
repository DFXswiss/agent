"""`scripts/page_times.py`: the list of the page times judges the in-app visit (100 ms desktop, 400 ms phone) and the
50 ms hub time of the held pages of the volume gate, which no test judges any more (ADR-3753)."""

from __future__ import annotations

import importlib.util
import io
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("page_times_under_test", ROOT / "scripts" / "page_times.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pages = load()

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)
"""The times of the tests lie before the clock of every run: a measurement in the future counts as older."""
BUDGET = """
export const PAGE_BUDGET_MS = 100;
export const HUB_BUDGET_MS = 50;
export const PHONE_FACTOR = 4;
export const HELD: ReadonlyMap<string, string> = new Map([
  [
    'route:/community',
    '[data-testid="community.screen"]',
  ],
  // a comment that names 'route:/not/held'
  ['route:/o/:org/topics', '[data-testid="topics"]'],
]);
const OTHER = ['route:/after'];
"""
ROWS = [
    "volume route:/community visit",
    "volume route:/community hub",
    "volume-mobile route:/community visit",
    "volume-mobile route:/community hub",
    "volume route:/o/:org/topics visit",
    "volume route:/o/:org/topics hub",
    "volume-mobile route:/o/:org/topics visit",
    "volume-mobile route:/o/:org/topics hub",
]


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    budget = tmp_path / "page-budget.ts"
    budget.write_text(BUDGET, encoding="utf-8")
    return tmp_path / "page-times.csv", budget


def run(files: tuple[Path, Path], *argv: str, stdin: str = "", now: datetime = NOW) -> int:
    path, budget = files
    return int(pages.main(["--file", str(path), "--budget", str(budget), *argv], io.StringIO(stdin), now))


def rows(path: Path) -> dict[str, tuple[str, str, str]]:
    return {
        name: (row.duration_ms, pages.times.written(row.measured_at) if row.measured_at else "0", row.ignored_until)
        for name, row in pages.read(path).items()
    }


def test_the_bounds_and_pages_come_from_the_page_budget() -> None:
    held, bounds = pages.budget(BUDGET)
    assert held == ["route:/community", "route:/o/:org/topics"]
    assert bounds == {"visit volume": 100.0, "visit volume-mobile": 400.0, "hub": 50.0}
    assert pages.names(held) == ROWS


def test_the_repository_judges_the_held_pages_at_the_bounds_of_section_12_2a() -> None:
    text = pages.BUDGET.read_text(encoding="utf-8")
    held, bounds = pages.budget(text)
    assert bounds == {"visit volume": 100.0, "visit volume-mobile": 400.0, "hub": 50.0}
    assert {"route:/community", "route:/o/:org/topics"} <= set(held)
    # the list has exactly the rows of the held pages (`--pages`)
    assert set(pages.read(pages.FILE)) == set(pages.names(held))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (BUDGET.replace("export const HELD", "const HELD"), "holds no page in HELD"),
        (BUDGET.replace("'route:/community',", "'other',").replace("['route:/o/:org/topics'", "['x'"), "no page"),
        (BUDGET.replace("HUB_BUDGET_MS = 50", "HUB_BUDGET_MS = x"), "no constant HUB_BUDGET_MS"),
    ],
)
def test_a_page_budget_without_pages_or_bounds_is_refused(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        pages.budget(text)


def test_pages_gives_every_held_page_and_project_its_two_rows(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    path.write_text(
        "endpoint,duration_ms,measured_at,ignored_until\nvolume route:/gone visit,0,0,\n\n"
        "volume route:/community visit,41,2026-12-27T16:00:00.000Z,\n",
        encoding="utf-8",
    )
    assert run(files, "--pages") == 0
    # in the order of the list: the page, then the project, then the kind
    assert list(rows(path)) == sorted(ROWS, key=lambda name: (name.split(" ")[1], *name.split(" ")[::2]))
    assert rows(path)["volume route:/community visit"] == ("41", "2026-12-27T16:00:00.000Z", "")
    assert rows(path)["volume route:/community hub"] == ("0", "0", "")
    assert "removed, no held page: volume route:/gone visit" in capsys.readouterr().err
    assert "\n\n" in path.read_text(encoding="utf-8")


def test_fed_lines_enter_the_slowest_value_with_the_newest_time(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    assert run(files, "--pages") == 0
    log = "\n".join(
        [
            "noise",
            "  PAGE-TIME 2026-12-27T16:00:00.000Z volume route:/community visit=41 hub=9",
            "PAGE-TIME 2026-12-27T16:01:00.000Z volume route:/community visit=30 hub=0",
            "PAGE-TIME 2026-12-27T16:02:00.000Z volume-mobile route:/community visit=412 hub=-",
            "PAGE-TIME 2026-12-27T16:02:00.000Z volume-mobile route:/community visit=- hub=61",
            "PAGE-TIME 2026-12-27T16:03:00.000Z volume route:/not/held visit=10 hub=5",
            "PAGE-TIME not-a-time volume route:/community visit=10 hub=5",
            "PAGE-TIME 2026-12-27T16:03:00.000Z volume",
        ]
    )
    assert run(files, stdin=log) == 0
    got = rows(path)
    assert got["volume route:/community visit"] == ("41", "2026-12-27T16:01:00.000Z", "")
    assert got["volume route:/community hub"] == ("9", "2026-12-27T16:01:00.000Z", "")
    assert got["volume-mobile route:/community visit"] == ("412", "2026-12-27T16:02:00.000Z", "")
    assert got["volume-mobile route:/community hub"] == ("61", "2026-12-27T16:02:00.000Z", "")
    err = capsys.readouterr().err
    assert "4 rows entered, 2 PAGE-TIME lines skipped" in err
    assert "left out, no held page: volume route:/not/held hub" in err
    assert "over its bound: volume-mobile route:/community hub: 61 ms > 50 ms" in err
    assert "over its bound: volume-mobile route:/community visit: 412 ms > 400 ms" in err
    assert "volume route:/community visit:" not in err
    # an older line changes nothing, and a zero is a measurement, never the row of one that never ran
    assert run(files, stdin="PAGE-TIME 2026-12-27T15:00:00.000Z volume route:/community visit=0 hub=0") == 0
    assert rows(path)["volume route:/community visit"] == ("41", "2026-12-27T16:01:00.000Z", "")
    assert run(files, stdin="PAGE-TIME 2026-12-27T17:00:00.000Z volume route:/community visit=0 hub=0") == 0
    assert rows(path)["volume route:/community visit"] == ("0.0", "2026-12-27T17:00:00.000Z", "")


def test_a_known_overrun_of_an_incomplete_visit_enters_and_a_value_within_the_bound_proves_nothing(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """`hub=61+` (`pageTimeLine`): a request of the visit named no hub time, another took 61 ms. The overrun is known
    and enters the row, so an older passing value does not stay; `hub=9+` is no proof that the page keeps the bound and
    renews no row, neither alone nor beside a complete line."""
    path, _ = files
    assert run(files, "--pages") == 0
    passing = "PAGE-TIME 2026-12-27T16:00:00.000Z volume route:/community visit=41 hub=9"
    assert run(files, stdin=passing) == 0
    capsys.readouterr()
    assert run(files, stdin="PAGE-TIME 2026-12-27T16:05:00.000Z volume route:/community visit=40 hub=61+") == 0
    assert rows(path)["volume route:/community hub"] == ("61", "2026-12-27T16:05:00.000Z", "")
    assert rows(path)["volume route:/community visit"] == ("40", "2026-12-27T16:05:00.000Z", "")
    assert "over its bound: volume route:/community hub: 61 ms > 50 ms" in capsys.readouterr().err
    # within the bound, the incomplete value renews nothing: the overrun stays with its time
    assert run(files, stdin="PAGE-TIME 2026-12-27T16:10:00.000Z volume route:/community visit=30 hub=9+") == 0
    assert rows(path)["volume route:/community hub"] == ("61", "2026-12-27T16:05:00.000Z", "")
    assert rows(path)["volume route:/community visit"] == ("30", "2026-12-27T16:10:00.000Z", "")
    # beside a complete line of the same feed it neither adds its time nor its value
    lines = "\n".join(
        [
            "PAGE-TIME 2026-12-27T16:20:00.000Z volume-mobile route:/community visit=300 hub=12",
            "PAGE-TIME 2026-12-27T16:25:00.000Z volume-mobile route:/community visit=310 hub=40+",
            "PAGE-TIME 2026-12-27T16:30:00.000Z volume-mobile route:/community visit=- hub=+",
        ]
    )
    assert run(files, stdin=lines) == 0
    assert rows(path)["volume-mobile route:/community hub"] == ("12", "2026-12-27T16:20:00.000Z", "")
    assert rows(path)["volume-mobile route:/community visit"] == ("310", "2026-12-27T16:25:00.000Z", "")
    assert "0 PAGE-TIME lines skipped" in capsys.readouterr().err
    # a lower bound just over the bound is over it, one at the bound is within it
    _, bounds = pages.budget(BUDGET)
    assert pages.value_of("50.4+", "volume route:/community hub", bounds) == "50.4"
    assert pages.value_of("50+", "volume route:/community hub", bounds) is None
    assert pages.value_of("401+", "volume-mobile route:/community visit", bounds) == "401"
    assert pages.value_of("61+", "other route:/community visit", bounds) == "61"  # no row: left out by `update`
    assert pages.value_of("-", "volume route:/community hub", bounds) is None


def test_a_value_within_its_bound_takes_the_ignore_back_and_a_slower_one_keeps_it(files: tuple[Path, Path]) -> None:
    path, _ = files
    assert run(files, "--pages") == 0
    line = "PAGE-TIME 2026-12-27T16:00:00.000Z volume route:/community visit=120 hub=51"
    assert run(files, stdin=line) == 0
    for name in ("volume route:/community visit", "volume route:/community hub"):
        assert run(files, "--ignore", name, "2027-01-10T00:00:00Z") == 0
    line = "PAGE-TIME 2026-12-27T16:05:00.000Z volume route:/community visit=99 hub=52"
    assert run(files, stdin=line) == 0
    assert rows(path)["volume route:/community visit"] == ("99", "2026-12-27T16:05:00.000Z", "")
    assert rows(path)["volume route:/community hub"] == ("52", "2026-12-27T16:05:00.000Z", "2027-01-10T00:00:00Z")
    assert run(files, "--unignore", "volume route:/community hub") == 0
    assert rows(path)["volume route:/community hub"][2] == ""


def test_an_ignore_is_refused_for_an_unknown_row_or_a_time_too_far(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(files, "--pages") == 0
    assert run(files, "--ignore", "volume route:/x visit", "2027-01-10T00:00:00Z") == 2
    assert "no row volume route:/x visit; nothing was written" in capsys.readouterr().err
    assert run(files, "--ignore", "volume route:/community visit", "2027-03-01T00:00:00Z") == 2
    assert run(files, "--ignore", "volume route:/community visit", "2027-01-10T00:00:00Z") == 0
    assert "ignored until 2027-01-10T00:00:00Z" in capsys.readouterr().out


def test_check_judges_every_row_at_its_bound_and_its_age(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    assert run(files, "--check") == 1
    assert "- without row: volume route:/community visit" in capsys.readouterr().out
    assert run(files, "--pages") == 0
    fresh = "\n".join(
        f"PAGE-TIME 2026-12-27T16:00:00.000Z {project} {page} visit={visit} hub=50"
        for page in ("route:/community", "route:/o/:org/topics")
        for project, visit in (("volume", 100), ("volume-mobile", 400))
    )
    assert run(files, stdin=fresh) == 0
    capsys.readouterr()
    assert run(files, "--check") == 0
    assert capsys.readouterr().out == "page times: passed\n"
    assert run(files, "--check", now=datetime(2026, 12, 30, 16, 0, 1, tzinfo=UTC)) == 1
    assert "not within the last 72 hours" in capsys.readouterr().out
    assert run(files, "--check", now=datetime(2026, 12, 27, 15, 0, tzinfo=UTC)) == 1  # a time in the future
    capsys.readouterr()
    slow = "PAGE-TIME 2026-12-27T16:30:00.000Z volume-mobile route:/community visit=401 hub=51"
    assert run(files, stdin=slow) == 0
    capsys.readouterr()
    assert run(files, "--check") == 1
    out = capsys.readouterr().out
    assert "- volume-mobile route:/community visit: 401 ms > 400 ms" in out
    assert "- volume-mobile route:/community hub: 51 ms > 50 ms" in out
    for name in ("volume-mobile route:/community visit", "volume-mobile route:/community hub"):
        assert run(files, "--ignore", name, "2027-01-10T00:00:00Z") == 0
    capsys.readouterr()
    assert run(files, "--check") == 0
    out = capsys.readouterr().out
    assert "- ignored until 2027-01-10T00:00:00.000Z: volume-mobile route:/community visit: 401 ms > 400 ms" in out
    # a row never measured does not pass; an unreadable ignore does not hold it
    assert run(files, "--pages") == 0
    text = path.read_text(encoding="utf-8").replace("2027-01-10T00:00:00Z", "soon", 1)
    path.write_text(text, encoding="utf-8")
    assert run(files, "--check") == 1
    unreadable = "- volume-mobile route:/community hub: 51 ms > 50 ms; with an unreadable ignored_until"
    assert unreadable in capsys.readouterr().out


def test_a_value_just_over_its_bound_is_over_it_as_measured(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    """The volume gate writes its times unrounded (`pageTimeLine`): 100.4 ms of a visit and 50.4 ms at the hub are over
    100 and 50 ms, and so is 400.4 ms on the phone; a value at its bound is within it."""
    assert run(files, "--pages") == 0
    lines = "\n".join(
        [
            "PAGE-TIME 2026-12-27T16:00:00.000Z volume route:/community visit=100.4 hub=50.4",
            "PAGE-TIME 2026-12-27T16:00:00.000Z volume-mobile route:/community visit=400.4 hub=50",
        ]
    )
    assert run(files, stdin=lines) == 0
    err = capsys.readouterr().err
    assert "over its bound: volume route:/community visit: 100.4 ms > 100 ms" in err
    assert "over its bound: volume route:/community hub: 50.4 ms > 50 ms" in err
    assert "over its bound: volume-mobile route:/community visit: 400.4 ms > 400 ms" in err
    assert "volume-mobile route:/community hub:" not in err
    assert run(files, "--check") == 1
    out = capsys.readouterr().out
    assert "- volume route:/community visit: 100.4 ms > 100 ms" in out
    assert "- volume route:/community hub: 50.4 ms > 50 ms" in out


@pytest.mark.parametrize("changed", [[], ["web/e2e/volume/page-budget.ts"]])
def test_the_guard_of_the_light_check_judges_the_list_when_the_change_touches_it(
    files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    changed: list[str],
) -> None:
    """`--touched` (`scripts/light_consistency.py`): a change of the held pages or of the list must leave the list
    passing; a change of neither passes, and without the history of develop it judges nothing (2)."""
    monkeypatch.setattr(pages, "touched", lambda root: changed)
    assert run(files, "--touched") == (1 if changed else 0)
    out = capsys.readouterr().out
    assert ("- without row: volume route:/community visit" in out) == bool(changed)

    def missing(root: Path) -> list[str]:
        raise OSError("git merge-base failed")

    monkeypatch.setattr(pages, "touched", missing)
    assert run(files, "--touched") == 2
    assert "page times: not judged: git merge-base failed" in capsys.readouterr().err


def test_the_guard_compares_with_the_merge_base_of_develop(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    for name in (*pages.TOUCHING, "other.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("a\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    (tmp_path / "other.txt").write_text("b\n", encoding="utf-8")
    assert pages.touched(tmp_path) == []
    (tmp_path / pages.TOUCHING[1]).write_text("b\n", encoding="utf-8")
    assert pages.touched(tmp_path) == [pages.TOUCHING[1]]
    with pytest.raises(OSError, match="fetch origin/develop first"):
        pages.touched(tmp_path / "no checkout")


def test_an_ignored_row_within_its_bound_is_named_without_a_verdict(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    assert run(files, "--pages") == 0
    assert run(files, "--ignore", "volume route:/community hub", "2027-01-10T00:00:00Z") == 0
    line = "PAGE-TIME 2026-12-27T16:00:00.000Z volume route:/community visit=1 hub=60"
    assert run(files, stdin=line) == 0
    text = path.read_text(encoding="utf-8").replace(",60,", ",6,")
    path.write_text(text, encoding="utf-8")
    capsys.readouterr()
    assert run(files, "--check") == 1
    out = capsys.readouterr().out
    assert "- ignored until 2027-01-10T00:00:00.000Z: volume route:/community hub\n" in out
    assert "- volume-mobile route:/community visit: never measured" in out


def test_a_list_of_another_shape_is_refused_and_left_alone(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    path.write_text("page,ms\n", encoding="utf-8")
    assert run(files, stdin="PAGE-TIME 2026-12-27T16:00:00.000Z volume route:/community visit=1 hub=1") == 2
    assert "nothing was written" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == "page,ms\n"


def test_the_script_runs_alone_with_isolated_python(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, "-I", str(ROOT / "scripts" / "page_times.py"), "--file", str(tmp_path / "x.csv"), "--pages"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "rows without a measurement added" in done.stderr
