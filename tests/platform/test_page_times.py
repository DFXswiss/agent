"""`scripts/page_times.py`: the list of the page times judges the in-app visit of each held page of the volume gate at
the maximum of its own row, which no test judges any more (ADR-3753)."""

from __future__ import annotations

import importlib.util
import io
import re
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
MAX = pages.times.DEFAULT_MAX_MS
HEADER = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
BUDGET = """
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
DESKTOP = "volume route:/community visit"
PHONE = "volume-mobile route:/community visit"
ROWS = [DESKTOP, PHONE, "volume route:/o/:org/topics visit", "volume-mobile route:/o/:org/topics visit"]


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


def maxima(path: Path) -> dict[str, tuple[str, str]]:
    return {name: (row.max_ms, row.max_reason) for name, row in pages.read(path).items()}


def visit(project: str, ms: float, at: str = "16:00", page: str = "route:/community") -> str:
    return f"PAGE-TIME 2026-12-27T{at}:00.000Z {project} {page} visit={ms:g}"


def measured(files: tuple[Path, Path]) -> None:
    """Give every row a fresh value within its maximum."""
    assert run(files, "--pages") == 0
    held = ("route:/community", "route:/o/:org/topics")
    lines = [visit(project, 40, page=page) for page in held for project in pages.PROJECTS]
    assert run(files, stdin="\n".join(lines)) == 0


def test_the_pages_come_from_the_page_budget() -> None:
    held = pages.held_pages(BUDGET)
    assert held == ["route:/community", "route:/o/:org/topics"]
    assert pages.names(held) == ROWS


def test_the_list_of_the_repository_holds_every_held_page_with_a_maximum_that_passes() -> None:
    wanted = pages.names(pages.held_pages(pages.BUDGET.read_text(encoding="utf-8")))
    held = pages.read(pages.FILE)
    assert set(ROWS) <= set(wanted)
    # the list has exactly the rows of the held pages (`--pages`)
    assert set(held) == set(wanted)
    assert {name: pages.maximum_problem(name, held) for name in held} == dict.fromkeys(held, "")


def test_the_volume_gate_reads_the_maxima_of_the_repository_and_holds_no_copy_of_one() -> None:
    """The web test of `maximum.ts` gets its texts handed over, so the files of the repository are held here to what
    `maximum.ts` expects of them: its header, a row of its form for every maximum, and the line of the default."""
    gate = {name: pages.BUDGET.with_name(name).read_text(encoding="utf-8") for name in ("page-budget.ts", "maximum.ts")}
    copy = re.compile(rf"(?<![\d_.])(50|100|400|{MAX:g})(?![\d_])")
    assert {name: copy.findall(text) for name, text in gate.items()} == {"page-budget.ts": [], "maximum.ts": []}
    expected = gate["maximum.ts"]
    assert f"const HEADER = '{HEADER.strip()}';" in expected
    row = r'^([^,"]+),[^,]*,[^,]*,[^,]*,([0-9.]+),'
    assert f"const ROW = /{row}/;" in expected
    for path in (pages.FILE, pages.times.FILE):
        header, *lines = path.read_text(encoding="utf-8").splitlines()
        assert f"{header}\n" == HEADER
        assert [line for line in lines if line and not re.match(row, line)] == [], path.name
    default = r"^DEFAULT_MAX_MS = ([0-9.]+)$"
    assert f"/{default}/m.exec(source)" in expected
    source = (ROOT / "scripts" / "list_entries.py").read_text(encoding="utf-8")
    assert [float(value) for value in re.findall(default, source, re.MULTILINE)] == [MAX]


@pytest.mark.parametrize(
    "text",
    [
        BUDGET.replace("export const HELD", "const HELD"),
        BUDGET.replace("'route:/community',", "'other',").replace("['route:/o/:org/topics'", "['x'"),
    ],
)
def test_a_page_budget_without_pages_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="holds no page in HELD"):
        pages.held_pages(text)


def test_pages_gives_every_held_page_and_project_its_row_with_the_default(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    path.write_text(
        f"{HEADER}volume route:/gone visit,0,0,,500,\n\n{DESKTOP},41,2026-12-27T16:00:00.000Z,,300,\n",
        encoding="utf-8",
    )
    assert run(files, "--pages") == 0
    # in the order of the list: the page, then the project
    assert list(rows(path)) == ROWS
    assert rows(path)[DESKTOP] == ("41", "2026-12-27T16:00:00.000Z", "")
    assert rows(path)[PHONE] == ("0", "0", "")
    assert maxima(path) == {name: ("300" if name == DESKTOP else f"{MAX:g}", "") for name in ROWS}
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
            f"  {visit('volume', 41)}",
            visit("volume", 30, "16:01"),
            visit("volume-mobile", MAX + 1, "16:02"),
            "PAGE-TIME 2026-12-27T16:03:00.000Z volume-mobile route:/community visit=-",
            visit("volume", 10, "16:03", "route:/not/held"),
            "PAGE-TIME not-a-time volume route:/community visit=10",
            "PAGE-TIME 2026-12-27T16:03:00.000Z volume",
        ]
    )
    assert run(files, stdin=log) == 0
    assert rows(path)[DESKTOP] == ("41", "2026-12-27T16:01:00.000Z", "")
    assert rows(path)[PHONE] == (f"{MAX + 1:g}", "2026-12-27T16:02:00.000Z", "")
    err = capsys.readouterr().err
    assert "2 rows entered, 2 PAGE-TIME lines skipped" in err
    assert "left out, no held page: volume route:/not/held visit" in err
    assert f"over its maximum: {PHONE}: {MAX + 1:g} ms > {MAX:g} ms" in err
    assert f"{DESKTOP}:" not in err
    # an older line changes nothing, and a zero is a measurement, never the row of one that never ran
    assert run(files, stdin=visit("volume", 0, "15:00")) == 0
    assert rows(path)[DESKTOP] == ("41", "2026-12-27T16:01:00.000Z", "")
    assert run(files, stdin=visit("volume", 0, "17:00")) == 0
    assert rows(path)[DESKTOP] == ("0.0", "2026-12-27T17:00:00.000Z", "")


def test_each_row_is_judged_by_its_own_maximum_and_no_measurement_changes_it(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    measured(files)
    assert run(files, "--maximum", DESKTOP, "60") == 0
    assert run(files, "--maximum", PHONE, "800", "the phone draws the whole log") == 0
    capsys.readouterr()
    assert run(files, stdin="\n".join([visit("volume", 60.4, "16:05"), visit("volume-mobile", 800, "16:05")])) == 0
    err = capsys.readouterr().err
    assert f"over its maximum: {DESKTOP}: 60.4 ms > 60 ms" in err
    assert PHONE not in err
    assert maxima(path)[DESKTOP] == ("60", "")
    assert maxima(path)[PHONE] == ("800", "the phone draws the whole log")
    assert run(files, "--check") == 1
    assert capsys.readouterr().out == f"page times: not passed\n- {DESKTOP}: 60.4 ms > 60 ms\n"
    assert run(files, stdin=visit("volume", 60, "16:10")) == 0
    assert run(files, "--check") == 0


def test_a_maximum_above_the_default_needs_a_reason_and_one_up_to_it_none(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    measured(files)
    before = path.read_text(encoding="utf-8")
    refused = [
        (PHONE, f"{MAX + 1:g}"),
        (PHONE, f"{MAX + 1:g}", " "),
        (PHONE, "0"),
        (PHONE, "soon"),
        ("volume route:/x visit", "300"),
        (PHONE,),
        (PHONE, "600", "a reason", "more"),
    ]
    for values in refused:
        assert run(files, "--maximum", *values) == 2, values
        assert "nothing was written" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == before
    assert run(files, "--maximum", PHONE, f"{MAX + 1:g}", "it draws the whole log") == 0
    assert run(files, "--maximum", PHONE, f"{MAX:g}") == 0
    assert maxima(path)[PHONE] == (f"{MAX:g}", "")


def test_the_maximum_of_the_phone_is_never_below_the_desktop_nor_its_floor(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    measured(files)
    capsys.readouterr()
    assert run(files, "--maximum", PHONE, f"{MAX - 1:g}") == 2
    assert f"{PHONE}: maximum of {MAX - 1:g} ms, the phone needs at least {MAX:g} ms" in capsys.readouterr().err
    # the desktop never passes the phone: the phone is raised first
    assert run(files, "--maximum", DESKTOP, "700", "a reason") == 2
    assert f"{PHONE}: maximum of {MAX:g} ms, the phone needs at least 700 ms" in capsys.readouterr().err
    assert run(files, "--maximum", PHONE, "700", "a reason") == 0
    assert run(files, "--maximum", DESKTOP, "700", "a reason") == 0
    # below the floor also beside a faster desktop
    assert run(files, "--maximum", DESKTOP, "100") == 0
    assert run(files, "--maximum", PHONE, f"{pages.PHONE_FLOOR_MS:g}") == 0
    assert run(files, "--maximum", PHONE, f"{pages.PHONE_FLOOR_MS - 1:g}") == 2
    # a list written by hand is judged the same way, without the row of the desktop at the floor alone
    held = pages.read(path)
    held[PHONE] = held[PHONE]._replace(max_ms="50")
    assert pages.maximum_problem(PHONE, held) == "maximum of 50 ms, the phone needs at least 400 ms"
    assert pages.maximum_problem(PHONE, {PHONE: held[PHONE]}) == pages.maximum_problem(PHONE, held)
    assert pages.maximum_problem(DESKTOP, held) == ""


def test_check_fails_on_a_row_without_a_maximum_or_a_reason_also_when_it_is_ignored(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    measured(files)
    text = path.read_text(encoding="utf-8")
    capsys.readouterr()
    full = f"{DESKTOP},40,2026-12-27T16:00:00.000Z,,{MAX:g},"
    assert full in text
    for changed, message in (
        (full.replace(f",,{MAX:g},", ",,,"), "without maximum"),
        (full.replace(f",,{MAX:g},", ",2027-01-10T00:00:00Z,,"), "without maximum"),
        (full.replace(f",,{MAX:g},", ",,x,"), "without maximum"),
    ):
        path.write_text(text.replace(full, changed), encoding="utf-8")
        assert run(files, "--check") == 1
        assert f"- {DESKTOP}: {message}\n" in capsys.readouterr().out
    phone = f"{PHONE},40,2026-12-27T16:00:00.000Z,,{MAX:g},"
    path.write_text(text.replace(phone, phone.replace(f",,{MAX:g},", ",,900,")), encoding="utf-8")
    assert run(files, "--check") == 1
    assert f"- {PHONE}: over {MAX:g} ms without reason\n" in capsys.readouterr().out
    # a list from before the maxima has none at all
    old = "endpoint,duration_ms,measured_at,ignored_until\n" + "\n".join(
        f"{name},40,2026-12-27T16:00:00.000Z," for name in ROWS
    )
    path.write_text(old + "\n", encoding="utf-8")
    assert run(files, "--check") == 1
    assert capsys.readouterr().out.count("without maximum") == len(ROWS)


@pytest.mark.parametrize(
    ("fixed", "message"),
    [
        (",", "without maximum"),
        ("x,why", "without maximum"),
        ("900,", f"over {MAX:g} ms without reason"),
        ("900,it draws the whole log", ""),
        (f"{MAX:g},", ""),
    ],
)
def test_check_holds_a_row_of_no_held_page_to_its_maximum_as_well(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str], fixed: str, message: str
) -> None:
    """No measurement is due for it, but the maximum of every row of the list is judged."""
    path, _ = files
    measured(files)
    other = "volume route:/gone visit"
    with path.open("a", encoding="utf-8") as file:
        file.write(f"\n{other},0,0,,{fixed}\n")
    capsys.readouterr()
    assert run(files, "--check") == (1 if message else 0)
    said = f"page times: not passed\n- {other}: {message}\n" if message else "page times: passed\n"
    assert capsys.readouterr().out == said


def test_a_value_within_its_maximum_takes_the_ignore_back_and_a_slower_one_keeps_it(files: tuple[Path, Path]) -> None:
    path, _ = files
    assert run(files, "--pages") == 0
    slow = [visit("volume", MAX + 20), visit("volume-mobile", MAX + 20)]
    assert run(files, stdin="\n".join(slow)) == 0
    for name in (DESKTOP, PHONE):
        assert run(files, "--ignore", name, "2027-01-10T00:00:00Z") == 0
    lines = [visit("volume", 99, "16:05"), visit("volume-mobile", MAX + 1, "16:05")]
    assert run(files, stdin="\n".join(lines)) == 0
    assert rows(path)[DESKTOP] == ("99", "2026-12-27T16:05:00.000Z", "")
    assert rows(path)[PHONE] == (f"{MAX + 1:g}", "2026-12-27T16:05:00.000Z", "2027-01-10T00:00:00Z")
    assert run(files, "--unignore", PHONE) == 0
    assert rows(path)[PHONE][2] == ""


def test_an_ignore_is_refused_for_an_unknown_row_or_a_time_too_far(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(files, "--pages") == 0
    assert run(files, "--ignore", "volume route:/x visit", "2027-01-10T00:00:00Z") == 2
    assert "no row volume route:/x visit; nothing was written" in capsys.readouterr().err
    assert run(files, "--ignore", DESKTOP, "2027-03-01T00:00:00Z") == 2
    assert run(files, "--ignore", DESKTOP, "2027-01-10T00:00:00Z") == 0
    assert "ignored until 2027-01-10T00:00:00Z" in capsys.readouterr().out


def test_check_judges_every_row_at_its_maximum_and_its_age(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    assert run(files, "--check") == 1
    assert f"- without row: {DESKTOP}" in capsys.readouterr().out
    assert run(files, "--pages") == 0
    fresh = [visit(project, MAX, page=page) for page in pages.held_pages(BUDGET) for project in pages.PROJECTS]
    assert run(files, stdin="\n".join(fresh)) == 0
    capsys.readouterr()
    assert run(files, "--check") == 0
    assert capsys.readouterr().out == "page times: passed\n"
    assert run(files, "--check", now=datetime(2026, 12, 30, 16, 0, 1, tzinfo=UTC)) == 1
    assert "not within the last 72 hours" in capsys.readouterr().out
    assert run(files, "--check", now=datetime(2026, 12, 27, 15, 0, tzinfo=UTC)) == 1  # a time in the future
    capsys.readouterr()
    # as measured and unrounded: a fraction over the maximum is over it
    over = f"{PHONE}: {MAX + 0.4:g} ms > {MAX:g} ms"
    assert run(files, stdin=visit("volume-mobile", MAX + 0.4, "16:30")) == 0
    assert f"over its maximum: {over}" in capsys.readouterr().err
    assert run(files, "--check") == 1
    assert f"- {over}" in capsys.readouterr().out
    assert run(files, "--ignore", PHONE, "2027-01-10T00:00:00Z") == 0
    capsys.readouterr()
    assert run(files, "--check") == 0
    assert f"- ignored until 2027-01-10T00:00:00.000Z: {over}" in capsys.readouterr().out
    # an unreadable ignore does not hold the row
    text = path.read_text(encoding="utf-8").replace("2027-01-10T00:00:00Z", "soon", 1)
    path.write_text(text, encoding="utf-8")
    assert run(files, "--check") == 1
    assert f"- {over}; with an unreadable ignored_until" in capsys.readouterr().out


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
    assert (f"- without row: {DESKTOP}" in out) == bool(changed)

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


def test_an_ignored_row_within_its_maximum_is_named_without_a_verdict(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(files, "--pages") == 0
    assert run(files, stdin=visit("volume", 6)) == 0
    assert run(files, "--ignore", DESKTOP, "2027-01-10T00:00:00Z") == 0
    capsys.readouterr()
    assert run(files, "--check") == 1
    out = capsys.readouterr().out
    assert f"- ignored until 2027-01-10T00:00:00.000Z: {DESKTOP}\n" in out
    assert f"- {PHONE}: never measured" in out


def test_a_list_of_another_shape_is_refused_and_left_alone(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path, _ = files
    path.write_text("page,ms\n", encoding="utf-8")
    assert run(files, stdin=visit("volume", 1)) == 2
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
