"""`scripts/response_times_touched.py` finds the endpoints whose handler, or code the handler calls itself, a change
changes, and `scripts/measure_response_time.py` finds the tests of one endpoint and enters its measurement alone."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import logging
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
HEADER = "endpoint,duration_ms,measured_at,ignored_until\n"
FULL = "endpoint,duration_ms,measured_at,ignored_until,max_ms,max_reason\n"
OLD, NEW = "2026-12-24T08:00:00.000Z", "2026-12-24T12:00:00.000Z"
MIDDLE = "2026-12-24T10:00:00.000Z"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"{name}_under_test", ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


touched = load("response_times_touched")
measure = load("measure_response_time")

ROUTES = "src/hub/routes.py"
STORE = "src/hub/store.py"
DEEP = "src/hub/deep.py"
NEAR = "src/hub/near/by.py"
TREE = {
    ROUTES: '''import asyncio

from hub.passed_on import helper as named

from . import store
from .near.by import beside


def one() -> None:
    """The first."""
    store.read(1)


async def two() -> None:
    await asyncio.to_thread(store.listed, 1)


def three() -> None:
    named()


def four() -> None:
    unknown.call()
    beside()
''',
    "src/hub/__init__.py": "",
    "src/hub/near/__init__.py": "",
    NEAR: """from ..deep import other


def beside() -> int:
    return 5


def five() -> int:
    return other()
""",
    "src/hub/passed_on.py": "from hub.deep import helper\n",
    STORE: """from hub import deep


def read(number: int) -> int:
    return deep.inner(number)


def listed(number: int) -> int:
    return number
""",
    DEEP: """def inner(number: int) -> int:
    return number


def helper() -> int:
    return 1


def other() -> int:
    return 3
""",
}
SERVED = {f"GET /{name}": touched.Place(ROUTES, name) for name in ("one", "two", "three", "four")}
SERVED["GET /five"] = touched.Place(NEAR, "five")


def files(tmp_path: Path) -> Path:
    for path, text in TREE.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("path", "before", "after", "expected"),
    [
        (ROUTES, "store.read(1)", "store.read(2)", ["GET /one"]),  # the handler itself
        (STORE, "deep.inner(number)", "deep.inner(0)", ["GET /one"]),  # what it calls, one step
        (STORE, "    return number\n", "    return 0\n", ["GET /two"]),  # what it hands to a call
        (DEEP, "return 1", "return 2", ["GET /three"]),  # a name another module passes on
        (NEAR, "return 5", "return 6", ["GET /four"]),  # a relative import
        (DEEP, "return 3", "return 4", ["GET /five"]),  # one of the package above
        (DEEP, "return number", "return 0", []),  # two steps away
        (ROUTES, '"""The first."""', '"""Changed."""', []),  # a docstring
        (ROUTES, "    store.read(1)", "    # said\n    store.read(1)", []),  # a comment
    ],
)
def test_an_endpoint_is_touched_by_its_handler_and_one_step(
    tmp_path: Path, path: str, before: str, after: str, expected: list[str]
) -> None:
    root = files(tmp_path)
    assert before in TREE[path]
    base = touched.Files(root, {path: TREE[path].replace(before, after)})
    assert touched.touched(SERVED, touched.Files(root), base, [path]).touched == expected


def test_a_new_file_and_a_new_endpoint_are_touched(tmp_path: Path) -> None:
    root = files(tmp_path)
    head = touched.Files(root)
    new = touched.touched(SERVED, head, touched.Files(root, {STORE: None}), [STORE])
    assert new.touched == ["GET /one", "GET /two"]
    assert touched.touched(SERVED, head, head, [], ["GET /four", "GET /elsewhere"]).touched == ["GET /four"]


def test_shared_code_is_named_and_touches_nothing(tmp_path: Path) -> None:
    root = files(tmp_path)
    served = {f"GET /{number}": touched.Place(ROUTES, "one") for number in range(touched.SHARED + 1)}
    base = touched.Files(root, {STORE: TREE[STORE].replace("deep.inner(number)", "0")})
    report = touched.touched(served, touched.Files(root), base, [STORE])
    assert report == touched.Report([], {touched.Place(STORE, "read"): touched.SHARED + 1})
    text = touched.written(report, touched.Rows([], {}, {}, {}))
    assert text.startswith(
        "Response times: 0 touched endpoints, 0 not measured again, 0 ignored\nChanged shared code (more than 10 "
    )
    assert text.endswith(f"- {STORE} read: 11 endpoints")


def test_only_a_newer_measurement_than_the_base_has_counts() -> None:
    rows = touched.times.read(f"{HEADER}GET /a,1.0,{NEW}\nGET /b,1.0,{OLD}\nGET /c,0,0\nGET /d,1.0,{OLD}\n")
    before = touched.times.read(f"{HEADER}GET /a,1.0,{OLD}\nGET /b,1.0,{OLD}\nGET /c,0,0\nGET /d,0,0\n")
    report = touched.Report(["GET /a", "GET /b", "GET /c", "GET /d", "GET /e"], {})
    assert touched.missing(report, rows, before) == ["GET /b", "GET /c", "GET /e"]


def test_every_endpoint_of_the_hub_has_a_handler_the_check_finds() -> None:
    served = touched.handlers()
    assert served.keys() == touched.times.endpoints()
    here = touched.Files(ROOT)
    # a handler made by a function (`make.<locals>.page`) or by the framework is no function at the top of a file
    lost = {
        place for place in served.values() if "." not in place.name and place.name not in here.functions(place.path)
    }
    assert lost == set()


def git(root: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def test_the_check_compares_with_the_base_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = files(tmp_path)
    routes = root / touched.times.ROUTES
    routes.mkdir(parents=True)
    head = "| Method | Path | Auth | Kind | State |\n|---|---|---|---|---|\n"
    for name in ("one", "two", "three"):
        (routes / f"GET_{name}.md").write_text(head + f"| GET | `/{name}` | anon | plain | not measured |\n", "utf-8")
    file = root / touched.times.FILE.relative_to(touched.times.ROOT)
    file.parent.mkdir(parents=True)
    file.write_text(f"{HEADER}GET /one,1.0,{OLD}\nGET /three,0,0\nGET /two,0,0\n", "utf-8")
    monkeypatch.setattr(touched, "handlers", lambda: SERVED)
    assert touched.main([], root) == 2
    assert "not judged" in capsys.readouterr().err
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "base")
    git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    assert touched.main([], root) == 0
    (root / ROUTES).write_text(TREE[ROUTES].replace("read(1)", "read(2)"), "utf-8")
    (routes / "GET_four.md").write_text(head + "| GET | `/four` | anon | plain | not measured |\n", "utf-8")
    capsys.readouterr()
    assert touched.main(["--list"], root) == 0
    assert capsys.readouterr().out == "GET /four\nGET /one\n"
    assert touched.main([], root) == 1
    out = capsys.readouterr().out
    assert "- GET /one: NOT MEASURED AGAIN" in out
    assert '  python scripts/measure_response_time.py "GET /four"' in out
    file.write_text(f"{HEADER}GET /four,500.1,{NEW}\nGET /one,1.0,{NEW}\nGET /three,0,0\nGET /two,0,0\n", "utf-8")
    assert touched.main(["--base", "HEAD"], root) == 0
    assert "- GET /four: measured again, 500.1 ms, over its maximum" in capsys.readouterr().out


def test_a_measurement_of_the_branch_counts_after_the_base_was_taken_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The base measured the same endpoint later, so its row stays in the merge (ADR-2930)."""
    root = files(tmp_path)
    (root / touched.times.ROUTES).mkdir(parents=True)
    (root / touched.times.ROUTES / "GET_one.md").write_text("", "utf-8")
    file = root / touched.times.FILE.relative_to(touched.times.ROOT)
    file.parent.mkdir(parents=True)
    monkeypatch.setattr(touched, "handlers", lambda: SERVED)

    def enter(at: str, message: str, duration: str = "1.0") -> None:
        file.write_text(f"{HEADER}GET /one,{duration},{at}\nGET /two,0,0\n", "utf-8")
        git(root, "add", ".")
        git(root, "commit", "-q", "--allow-empty", "-m", message)

    def take_in(at: str) -> int:
        """Merge the base, with the row measured at `at` in the result."""
        git(root, "merge", "-q", "--no-commit", "-s", "ours", "base")
        enter(at, "merge")
        code: int = touched.main(["--base", "base"], root)
        return code

    mine, later = "2026-12-24T10:00:00.000Z", "2026-12-24T14:00:00.000Z"
    git(root, "init", "-q", "-b", "base")
    enter(OLD, "base")
    git(root, "checkout", "-q", "-b", "own")
    (root / ROUTES).write_text(TREE[ROUTES].replace("read(1)", "read(2)"), "utf-8")
    enter(OLD, "the change, not measured yet")
    git(root, "branch", "unmeasured")
    enter(mine, "measured")
    git(root, "branch", "measured")
    git(root, "checkout", "-q", "base")
    enter(NEW, "the base measures it later")

    git(root, "checkout", "-q", "own")
    assert take_in(NEW) == 0
    assert "- GET /one: measured again\n" in capsys.readouterr().out
    git(root, "checkout", "-q", "base")
    enter(later, "and again")
    git(root, "checkout", "-q", "own")
    assert take_in(later) == 0  # a second take-in

    git(root, "checkout", "-q", "measured")
    assert take_in(OLD) == 1  # an older row than the branch's took its place
    git(root, "checkout", "-q", "-b", "slow", "unmeasured")
    enter(mine, "measured, over its maximum", "650.0")
    capsys.readouterr()
    assert take_in(later) == 0
    assert "- GET /one: measured again, 650.0 ms, over its maximum\n" in capsys.readouterr().out
    git(root, "checkout", "-q", "-b", "copied", "unmeasured")
    enter(NEW, "a row of the base, copied")
    assert take_in(later) == 1
    git(root, "checkout", "-q", "unmeasured")
    assert take_in(later) == 1  # the row of the base alone is no measurement of the branch


class Listed(NamedTuple):
    """A repository on its branch `base`, whose list has a folder of entries beside it (ADR-3245)."""

    root: Path
    file: Path
    enter: Callable[[str, str], None]
    """Enter a duration of `GET /one` measured at a time."""
    commit: Callable[[], None]


@pytest.fixture
def listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Listed:
    times = touched.times
    root = files(tmp_path)
    (root / times.ROUTES).mkdir(parents=True)
    (root / times.ROUTES / "GET_one.md").write_text("", "utf-8")
    file = root / times.FILE.relative_to(times.ROOT)
    times.entries.folder(file).mkdir(parents=True)
    (times.entries.folder(file) / "README.md").write_text("What these files are.\n", "utf-8")
    file.write_text(f"{HEADER}GET /one,1.0,{OLD}\nGET /two,0,0\n", "utf-8")
    monkeypatch.setattr(touched, "handlers", lambda: SERVED)

    def enter(at: str, duration: str) -> None:
        moment = datetime.fromisoformat(at)
        rows = times.held_in(file) | {"GET /one": times.Row("GET /one", duration, moment)}
        times.save(file, list(rows.values()), moment + timedelta(minutes=1))

    def commit() -> None:
        git(root, "add", ".")
        git(root, "commit", "-q", "--allow-empty", "-m", "state")

    git(root, "init", "-q", "-b", "base")
    commit()
    return Listed(root, file, enter, commit)


def test_a_measurement_in_a_folder_of_entries_counts(listed: Listed, capsys: pytest.CaptureFixture[str]) -> None:
    """The branch measured what it added, also when the base measured the same endpoint later and was taken in."""
    times, (root, file, enter, commit) = touched.times, listed
    git(root, "checkout", "-q", "-b", "own")
    (root / ROUTES).write_text(TREE[ROUTES].replace("read(1)", "read(2)"), "utf-8")
    commit()
    git(root, "branch", "unmeasured")
    assert touched.main(["--base", "base"], root) == 1
    times.ignore(file, "GET /one", "2027-01-10T00:00:00Z", datetime.fromisoformat("2026-12-24T09:00:00Z"))
    assert touched.entered(root, "base", ["GET /one"]) == {}  # it repeats the measurement of its row
    git(root, "clean", "-fdq")
    enter("2026-12-24T10:00:00.000Z", "650.0")
    assert touched.entered(root, "base", ["GET /two"]) == {}
    assert touched.main(["--base", "base"], root) == 0  # not committed yet
    commit()
    assert touched.main(["--base", "base"], root) == 0
    git(root, "checkout", "-q", "base")
    enter(NEW, "2.0")
    commit()
    for branch, code in (("own", 0), ("unmeasured", 1)):
        git(root, "checkout", "-q", branch)
        git(root, "merge", "-q", "-m", "take the base in", "base")
        assert times.held_in(file)["GET /one"].duration_ms == "2.0"
        capsys.readouterr()
        assert touched.main(["--base", "base"], root) == code
        out = capsys.readouterr().out
        assert ("- GET /one: measured again, 650.0 ms, over its maximum\n" in out) == (code == 0)


@pytest.mark.parametrize("committed", [True, False])
def test_a_slow_value_ignored_before_its_commit_stays_the_one_of_the_branch(listed: Listed, committed: bool) -> None:
    """Whatever was fast before and after it, and also before the entry is committed."""
    times, (root, file, enter, commit) = touched.times, listed
    enter(NEW, "2.0")
    commit()
    git(root, "checkout", "-q", "-b", "ignored", "base~1")
    (root / ROUTES).write_text(TREE[ROUTES].replace("read(1)", "read(2)"), "utf-8")
    enter("2026-12-24T09:00:00.000Z", "3.0")
    commit()
    enter("2026-12-24T10:00:00.000Z", "650.0")
    times.ignore(file, "GET /one", "2027-01-10T00:00:00Z", datetime.fromisoformat("2026-12-24T10:02:00Z"))
    if committed:
        commit()
    git(root, "merge", "-q", "-m", "take the base in", "base")
    assert times.held_in(file)["GET /one"].duration_ms == "2.0"
    assert touched.entered(root, "base", ["GET /one"])["GET /one"].duration_ms == "650.0"


@pytest.mark.parametrize("committed", [True, False])
def test_a_slow_value_of_the_base_the_branch_only_ignored_is_none_of_the_branch(
    listed: Listed, committed: bool
) -> None:
    """Also when the base measured again since and removed the entry of its slow value."""
    times, (root, file, enter, commit) = touched.times, listed
    folder = times.entries.folder(file)
    enter("2026-12-24T09:00:00.000Z", "650.0")
    commit()
    old = set(folder.glob("*.csv"))
    enter(NEW, "2.0")
    assert not old & set(folder.glob("*.csv"))
    commit()
    git(root, "checkout", "-q", "-b", "own", "base~1")
    times.ignore(file, "GET /one", "2027-01-10T00:00:00Z", datetime.fromisoformat("2026-12-24T10:02:00Z"))
    git(root, "merge", "-q", "-m", "take the base in", "base")
    if committed:
        commit()
    assert touched.entered(root, "base", ["GET /one"]) == {}


@pytest.mark.parametrize("in_file", [False, True])
def test_a_value_of_the_base_whose_clock_was_ahead_is_none_of_the_branch(
    listed: Listed, monkeypatch: pytest.MonkeyPatch, in_file: bool
) -> None:
    """Its commit is older than the measurement, by less than the clocks may lie apart (`CLOCKS`)."""
    times, (root, file, enter, commit) = touched.times, listed
    at, text = "2026-12-24T10:01:00.500Z", file.read_text("utf-8")
    row = text.replace(f"GET /one,1.0,{OLD}", f"GET /one,650.0,{at}")
    git(root, "branch", "own")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-12-24T10:00:00+00:00")
    if in_file:
        file.write_text(row, "utf-8")
    else:
        enter(at, "650.0")
    commit()
    monkeypatch.delenv("GIT_COMMITTER_DATE")
    if in_file:
        git(root, "checkout", "-q", "own")
        file.write_text(row, "utf-8")
        commit()
    else:
        git(root, "checkout", "-q", "-B", "own", "base")
        times.ignore(file, "GET /one", "2027-01-10T00:00:00Z", datetime.fromisoformat("2026-12-24T10:02:00Z"))
    assert touched.renewed(root, "base", ["GET /one"]) == {}


@pytest.mark.parametrize("place", ["folder", "entry"])
def test_an_entry_whose_place_something_else_took_is_read_from_its_commit(listed: Listed, place: str) -> None:
    """A file in place of the folder holds no entries, and those the branch had count as removed ones."""
    times, (root, file, enter, commit) = touched.times, listed
    enter("2026-12-24T09:00:00.000Z", "3.0")
    commit()
    folder = times.entries.folder(file)
    [entry] = folder.glob("*.csv")
    text = entry.read_text("utf-8")
    if place == "folder":
        shutil.rmtree(folder)
        folder.write_text("no folder\n", "utf-8")
        assert times.held_in(file)["GET /one"].duration_ms == "1.0"
        assert touched.entered(root, "base~1", ["GET /one"])["GET /one"].duration_ms == "3.0"
    else:
        entry.unlink()
        entry.mkdir()
    ask, name = touched.asked(root), file.relative_to(root)
    assert times.entries_at(ask, root, name, "HEAD", times.with_entries) == {entry.name: text}


@pytest.mark.parametrize("committed", [False, True])
def test_an_entry_changed_in_place_is_read_from_its_commit(listed: Listed, *, committed: bool) -> None:
    """Red on the old state: the entry of the base was read from the branch, so what the branch wrote into it, such as
    a longer `ignored_until`, was compared with itself and looked like the base's own."""
    times, (root, file, enter, commit) = touched.times, listed
    enter("2026-12-24T09:00:00.000Z", "650.0")
    times.ignore(file, "GET /one", "2026-12-26T00:00:00Z", datetime.fromisoformat("2026-12-24T09:01:00Z"))
    commit()
    before, held = times.entries.held(file), times.held_in(file)
    for entry in times.entries.folder(file).glob("*.csv"):
        text = entry.read_text("utf-8")
        entry.write_text(text.replace("2026-12-26T00:00:00Z", "2027-01-20T00:00:00Z"), "utf-8")
    assert times.held_in(file) != held
    if committed:
        git(root, "checkout", "-q", "-b", "own")
        commit()
    assert times.entries_at(touched.asked(root), root, file.relative_to(root), "base", times.with_entries) == before


@pytest.mark.parametrize("call", ["removes", "replaces"])
def test_an_entry_a_call_changes_while_it_is_read_is_the_one_of_its_commit(
    listed: Listed, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    """Replaced it is red on the old state: the content was compared in one read and its text came from a second."""
    times, (root, file, enter, commit) = touched.times, listed
    enter("2026-12-24T09:00:00.000Z", "3.0")
    commit()
    [entry] = times.entries.folder(file).glob("*.csv")
    text, read = entry.read_text("utf-8"), Path.read_bytes

    def changed(path: Path) -> bytes:
        if path == entry and call == "removes":
            path.unlink(missing_ok=True)
        data = read(path)
        if path == entry:
            path.write_text(text.replace("3.0", "4.0"), "utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", changed)
    ask, name = touched.asked(root), file.relative_to(root)
    assert times.entries_at(ask, root, name, "HEAD", times.with_entries) == {entry.name: text}


def test_a_value_of_production_the_base_holds_in_a_row_that_came_back_is_no_measurement(listed: Listed) -> None:
    """The base is read with its own values of production, like the checkout: else the row would look renewed."""
    times, (root, file, enter, commit) = touched.times, listed
    for name, until in (("20261224T100000Z", "gone"), ("20261224T110000Z", "new")):
        entry = times.entries.folder(file) / f"{name}-0011aabb.csv"
        entry.write_text(f"0011aabb,{OLD if until == 'gone' else '0'},0,{until},GET /one\n", "utf-8")
    file.with_name(times.PRODUCTION).write_text(f"{HEADER}GET /one,1.0,{OLD}\n", "utf-8")
    commit()
    git(root, "checkout", "-q", "-b", "own")
    (root / ROUTES).write_text(TREE[ROUTES].replace("read(1)", "read(2)"), "utf-8")
    commit()
    assert times.held_in(file)["GET /one"].duration_ms == "1.0"
    assert touched.main(["--base", "base"], root) == 1
    enter("2026-12-24T12:00:00.000Z", "2.0")
    assert touched.main(["--base", "base"], root) == 0


@pytest.mark.parametrize("name", ["20261224T100000Z-0011aabb.csv", "results.csv"])
def test_a_wrong_file_of_the_base_holds_the_branch_only_until_it_is_removed(listed: Listed, name: str) -> None:
    """One that is no text, also in the list the branch is compared with."""
    times, (root, file, _enter, commit) = touched.times, listed
    wrong = times.entries.folder(file) / name
    wrong.write_bytes(b"\xff\xfe\n")
    commit()
    git(root, "checkout", "-q", "-b", "own")
    with pytest.raises(ValueError, match="utf-8"):
        touched.rows_of_base(root, "base", file.read_text("utf-8"))
    wrong.unlink()
    commit()
    assert touched.rows_of_base(root, "base", file.read_text("utf-8")) == times.held_in(file)


def test_an_entry_with_an_unreadable_value_holds_the_branch_only_until_it_is_removed(listed: Listed) -> None:
    """Also when the commit that removes it ignores a row, which is compared with the list before that commit."""
    times, (root, file, enter, commit) = touched.times, listed
    git(root, "checkout", "-q", "-b", "own")
    (root / ROUTES).write_text(TREE[ROUTES].replace("read(1)", "read(2)"), "utf-8")
    enter("2026-12-24T09:00:00.000Z", "3.0")
    commit()
    wrong = times.entries.folder(file) / "20261224T100000Z-0011aabb.csv"
    wrong.write_text("0011aabb,2026-12-24T10:00:00.000Z,slow,,GET /one\n", "utf-8")
    commit()
    with pytest.raises(ValueError, match="an entry holds a value of another form"):
        times.held_in(file)
    wrong.unlink()
    times.ignore(file, "GET /one", "2027-01-10T00:00:00Z", datetime.fromisoformat("2026-12-24T10:02:00Z"))
    commit()
    assert touched.renewed(root, "base", ["GET /one"])["GET /one"].duration_ms == "3.0"


def test_an_ignored_row_is_named_and_holds_nothing_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / touched.times.FILE.relative_to(touched.times.ROOT)
    file.parent.mkdir(parents=True)
    (tmp_path / touched.times.ROUTES).mkdir(parents=True)
    (tmp_path / touched.times.ROUTES / "GET_a.md").write_text("", "utf-8")
    file.write_text(f"{HEADER}GET /a,0,0\nGET /b,0,0\n", "utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-q", "-m", "base")
    report = touched.Report(["GET /a"], {})
    monkeypatch.setattr(touched, "handlers", dict)
    monkeypatch.setattr(touched, "touched", lambda *_: report)
    now = datetime.now(UTC)

    def judged(until: datetime | str, name: str = "a", row: str = "0,0") -> tuple[int, str]:
        until = until if isinstance(until, str) else f"{until:{touched.times.UNTIL}}"
        rows = {"a": "0,0,", "b": "0,0,"} | {name: f"{row},{until}"}
        file.write_text(HEADER + "".join(f"GET /{key},{value}\n" for key, value in rows.items()), "utf-8")
        return touched.main(["--base", "HEAD"], tmp_path), capsys.readouterr().out

    day = timedelta(days=1)
    until = f"{now + 7 * day:{touched.times.UNTIL}}"
    assert judged(until) == (
        0,
        "Response times: 1 touched endpoints, 1 not measured again, 1 ignored\n"
        f"- GET /a: NOT MEASURED AGAIN, ignored until {until}\n",
    )
    assert (
        f"- GET /a: measured again, 900.0 ms, over its maximum, ignored until {until}\n"
        in judged(until, row=f"900.0,{NEW}")[1]
    )
    assert judged("")[0] == judged(now - day)[0] == 1
    for value, words in ((now + 31 * day, "ignored for over 30 days"), ("soon", "with an unreadable ignored_until")):
        for name in ("a", "b"):  # of a row the change does not touch as well
            code, text = judged(value, name, f"1.0,{NEW}")
            assert (code, f"- GET /{name}: {words}\n" in text) == (1, True)


HUB_TEST = """import pytest

PATH = "/v1/things"

MARK


def call(client, thing):
    return client.get(f"/v1/things/{thing}/parts?all=1")


class TestThings:
    def test_through_a_helper(self, client):
        assert call(client, 1)

    def test_other(self, client):
        assert client.post("/v1/other")


def test_constant(client):
    assert client.post(PATH)
""".replace("MARK", "pytestmark = pytest.mark.timing")
"""The mark is put in here: at the start of a line, `scripts/affected_tests.py` would count this file as timing."""


def test_the_tests_of_an_endpoint_the_timed_ones_first(tmp_path: Path) -> None:
    directory = tmp_path / measure.TESTS
    directory.mkdir(parents=True)
    (directory / "test_b.py").write_text(HUB_TEST, "utf-8")
    (directory / "test_a.py").write_text('def test_plain(client):\n    client.get("/v1/things/7/parts")\n', "utf-8")
    (directory / "test_c.py").write_text('def test_none(client):\n    client.get("/v2")\n', "utf-8")
    (tmp_path / measure.VOLUME).mkdir()  # a scene needs the machine alone: only `--volume` runs it
    (tmp_path / measure.VOLUME / "test_scene.py").write_text(HUB_TEST, "utf-8")
    here = "tests/platform/hub"
    assert measure.candidates("GET /v1/things/{thing}/parts", tmp_path) == [
        f"{here}/test_b.py::TestThings::test_through_a_helper",
        f"{here}/test_a.py::test_plain",
    ]
    assert measure.candidates("POST /v1/things", tmp_path) == [f"{here}/test_b.py::test_constant"]
    assert measure.candidates("GET /v1/thing", tmp_path) == []


def test_an_endpoint_with_a_line_is_measured_by_its_line_alone(tmp_path: Path) -> None:
    directory = tmp_path / measure.TESTS
    (directory / "calls").mkdir(parents=True)
    (directory / "test_b.py").write_text(HUB_TEST, "utf-8")
    line = 'def test_of(endpoint):\n    return "test_line[1]" if endpoint == "POST /v1/things" else None\n'
    (tmp_path / measure.LINES).write_text(line, "utf-8")
    assert measure.candidates("POST /v1/things", tmp_path) == [f"{measure.CALLS}test_line[1]"]
    assert measure.candidates("POST /v1/other", tmp_path) == [
        "tests/platform/hub/test_b.py::TestThings::test_other",
    ]


def test_every_line_belongs_to_an_endpoint_of_the_hub() -> None:
    """And runs the test of its own endpoint: no line is left behind when a route goes."""
    lines = measure.loaded(measure.ROOT / measure.LINES)
    named = [*lines.CALLS, *lines.PAGES]
    assert set(named) <= measure.times.endpoints()
    assert len(named) == len(set(named))
    for endpoint in lines.CALLS:
        assert measure.line_of(endpoint) == f"{measure.CALLS}test_the_call_is_answered[{endpoint}]"
    assert {measure.line_of(endpoint) for endpoint in lines.PAGES} == {f"{measure.CALLS}test_the_pages_are_answered"}


def test_without_the_packages_of_the_tests_the_run_names_what_to_install(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def loaded(file: Path) -> ModuleType:
        raise ModuleNotFoundError("No module named 'agent_hub'")

    monkeypatch.setattr(measure, "loaded", loaded)
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["GET /a", "--dry-run"]) == 2
    assert "pip install -e '.[platform,platform-test]'" in capsys.readouterr().err


@contextlib.contextmanager
def no_server() -> Iterator[str]:
    yield "postgresql://none"


def request(at: str, route: str, ms: str) -> str:
    judged = f"ms={ms} max_ms=500 budget=ok"
    return f"{at} hub.request method=GET route={route} kind=plain status=200 {judged} statements=1 db_ms=1.0"


def marked(line: str) -> str:
    """A line as `slowest` gives it: marked as one of a measuring run of the volume scenes."""
    mark: str = measure.times.VOLUME_MARK
    return line + mark


@pytest.mark.parametrize(
    "case",
    [
        (0, False, "7.5", ""),
        (1, False, "620.0", ", over its maximum of 500 ms"),
        (0, True, "7.5", ""),  # an earlier test failed before it got an answer
    ],
)
def test_the_first_test_that_reaches_the_endpoint_decides_and_only_its_row_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[int, bool, str, str],
) -> None:
    code, red, ms, over = case
    file = tmp_path / "times.csv"
    file.write_text(f"{HEADER}GET /a,0,0\nGET /b,0,0\n", "utf-8")
    ran: list[str] = []

    def run_test(test: str, postgres: str, log: Path) -> int:
        ran.append(test)
        if test == "second":
            log.write_text(request(NEW, "/a", ms) + "\n" + request(NEW, "/b", "1.0") + "\n", "utf-8")
            return code
        return 1 if red and test == "first" else 0

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first", "second", "third"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a", "GET /b"})
    assert measure.main(["GET /a", "--file", str(file)]) == (1 if red else code)
    assert ran == ["first", "second"]
    assert file.read_text("utf-8") == f"{HEADER}GET /a,{ms},{NEW},\nGET /b,0,0,\n"
    said = capsys.readouterr()
    assert said.err.splitlines() == [f"the test failed: {test}" for test in (["first"] * red + ["second"] * code)]
    assert said.out == (f"GET /a: {ms} ms{over}, measured {NEW} in second\n" + request(NEW, "/a", ms) + "\n")


@pytest.mark.parametrize("failing", ["", "start", "stop"])
def test_the_server_is_stopped_and_its_directory_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failing: str
) -> None:
    """A start that fails is no measurement and is stopped as well; a stop that fails never takes a measurement back."""
    calls: list[str] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        calls.append(command[-1])
        return subprocess.CompletedProcess(command, int(command[-1] == failing), stderr=b"why")

    monkeypatch.setattr(measure, "programs", lambda: tmp_path)
    monkeypatch.setattr(measure.subprocess, "run", run)
    monkeypatch.setattr(measure.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(measure.times.tempfile, "tempdir", str(tmp_path))
    if failing == "start":
        with pytest.raises(measure.Unmeasured, match="why"), measure.server():
            pytest.fail("the server did not start")
    else:
        with measure.server() as address:
            assert address.startswith("postgresql://postgres@127.0.0.1:")
    assert calls == ["--locale=C", "start", "stop"]
    assert list(tmp_path.iterdir()) == []
    assert ("the server was not stopped" in capsys.readouterr().err) == (failing == "stop")


def test_the_newest_answer_of_a_test_is_entered_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A test may first time what it compares the endpoint with; such a slower answer is no call of the endpoint."""
    file = tmp_path / "times.csv"

    def run_test(test: str, postgres: str, log: Path) -> int:
        log.write_text(request(OLD, "/a", "900.0") + "\n" + request(NEW, "/a", "7.5") + "\n", "utf-8")
        return 0

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["GET /a", "--file", str(file)]) == 0
    assert file.read_text("utf-8") == f"{FULL}GET /a,7.5,{NEW},,500,\n"  # a new file has every column
    assert not file.with_name(measure.times.COUNTS).exists()
    assert capsys.readouterr().out.endswith(request(NEW, "/a", "7.5") + "\n")


def figure(at: str, work: str, ms: str) -> str:
    return f"{at} hub.measured work={work} ms={ms} kind=work"


def test_work_is_measured_by_its_test_alone_and_its_slowest_figure_is_entered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`measured-work.csv` beside the file names the one test of the work; a test that measures it several times gives
    the slowest figure, since the maximum holds for each; an answer of a route in it is no figure of the work."""
    file = tmp_path / "times.csv"
    file.write_text(f"{HEADER}GET /a,0,0\nWORK x.y,0,0\n", "utf-8")
    file.with_name(measure.times.WORK_FILE).write_text("work,test\nx.y,tests/x.py::test_x\n", "utf-8")
    ran: list[str] = []

    def run_test(test: str, postgres: str, log: Path) -> int:
        ran.append(test)
        lines = (figure(OLD, "x.y", "620.5"), request(NEW, "/a", "900.0"), figure(NEW, "x.y", "7.5"))
        log.write_text("\n".join(lines) + "\n", "utf-8")
        return 0

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: pytest.fail("a route's tests were asked"))
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["WORK x.y", "--file", str(file)]) == 0
    assert ran == ["tests/x.py::test_x"]
    assert file.read_text("utf-8") == f"{HEADER}GET /a,0,0,\nWORK x.y,620.5,{OLD},\n"
    said = capsys.readouterr().out.splitlines()
    head = f"WORK x.y: 620.5 ms, over its maximum of 500 ms, measured {OLD} in tests/x.py::test_x"
    assert said == [head, figure(OLD, "x.y", "620.5")]
    monkeypatch.setattr(measure, "run_test", lambda test, postgres, log: 0)
    assert measure.main(["WORK x.y", "--file", str(file)]) == 2
    assert "WORK x.y: not measured: its test wrote no line `hub.measured work=x.y`" in capsys.readouterr().err
    assert measure.main(["WORK z", "--file", str(file)]) == 2
    assert "no work of docs/platform/measurements/measured-work.csv" in capsys.readouterr().err


def test_the_measuring_run_of_the_hub_takes_the_line_of_measured_work() -> None:
    """`.agent/measuring.json` picks the last line of the output and its milliseconds (ADR-2852), `hub.measured` too."""
    part = json.loads((measure.ROOT / ".agent/measuring.json").read_text(encoding="utf-8"))["lists"]["response-times"]
    line = figure(NEW, "x.y", "620.5")
    assert re.match(part["line"], line)
    found = re.search(part["milliseconds"], line)
    assert found is not None
    assert float(found.group(1)) == 620.5


def test_what_was_not_measured_is_said_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "times.csv"
    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", lambda test, postgres, log: 0)
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    monkeypatch.setattr(measure, "candidates", lambda endpoint: [])
    assert measure.main(["GET /none", "--file", str(file)]) == 2
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first"])
    assert measure.main(["GET /a", "--dry-run"]) == 0
    assert capsys.readouterr().out == "first\n"
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    assert f"no successful answer in the 1 tests that name it: add a line to {measure.LINES}" in capsys.readouterr().err
    assert not file.exists()


def test_a_measurement_older_than_the_row_is_not_said_to_be_entered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "times.csv"
    file.write_text(f"{HEADER}GET /a,1.0,{NEW}\n", "utf-8")

    def run_test(test: str, postgres: str, log: Path) -> int:
        log.write_text(request(OLD, "/a", "2.0") + "\n", "utf-8")
        return 0

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    said = capsys.readouterr()
    assert (said.out, "already holds" in said.err) == ("", True)
    assert file.read_text("utf-8") == f"{HEADER}GET /a,1.0,{NEW},\n"


def test_a_line_whose_call_fails_is_no_measurement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An answer the hub gave while the state was prepared is not the call of the line."""
    file = tmp_path / "times.csv"

    def run_test(test: str, postgres: str, log: Path) -> int:
        log.write_text(request(NEW, "/a", "1.0") + "\n", "utf-8")
        return 1

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: [f"{measure.CALLS}test_the_call_is_answered[GET /a]"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    assert "was not answered as the line says" in capsys.readouterr().err
    assert not file.exists()


def test_a_measurement_that_cannot_be_entered_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A wrong clock's row is replaced; a row as new, a file of another form and one nobody can write end with 2."""

    def run_test(test: str, postgres: str, log: Path) -> int:
        log.write_text(request(NEW, "/a", "7.5") + "\n", "utf-8")
        return 0

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    file = tmp_path / "times.csv"
    entered = f"{HEADER}GET /a,7.5,{NEW},\n"
    file.write_text(f"{HEADER}GET /a,1.0,2999-01-01T00:00:00.000Z,\n", "utf-8")
    assert measure.main(["GET /a", "--file", str(file)]) == 0
    assert file.read_text("utf-8") == entered
    capsys.readouterr()
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    said = capsys.readouterr()
    assert (said.out, file.read_text("utf-8")) == ("", entered)
    assert "GET /a: not measured: the file already holds" in said.err
    file.write_text("another form\n", "utf-8")
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    assert measure.main(["GET /a", "--file", str(tmp_path)]) == 2
    huge = f"{HEADER}GET /a,{'1' * 200_000},{OLD},\n"  # a field over the limit of the CSV reader
    file.write_text(huge, "utf-8")
    assert measure.main(["GET /a", "--file", str(file)]) == 2
    assert file.read_text("utf-8") == huge
    assert capsys.readouterr().err.count("GET /a: not measured: ") == 3


def test_a_directory_that_stays_never_takes_an_entered_measurement_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The directories of the list, the log and the server are removed after the row was entered."""

    def run_test(test: str, postgres: str, log: Path) -> int:
        log.write_text(request(NEW, "/a", "7.5") + "\n", "utf-8")
        return 0

    def rmtree(directory: str) -> None:
        raise OSError("busy")

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        if command[-1] == "stop":
            raise OSError("no such program")
        return subprocess.CompletedProcess(command, 0, stderr=b"")

    monkeypatch.setattr(measure, "programs", lambda: tmp_path)
    monkeypatch.setattr(measure.subprocess, "run", run)
    monkeypatch.setattr(measure.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(measure.times.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(measure.times.shutil, "rmtree", rmtree)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    file = tmp_path / "times.csv"
    file.write_text(f"{HEADER}GET /a,0,0,\n", "utf-8")
    assert measure.main(["GET /a", "--file", str(file)]) == 0
    said = capsys.readouterr()
    assert file.read_text("utf-8") == f"{HEADER}GET /a,7.5,{NEW},\n"
    assert said.out.startswith("GET /a: 7.5 ms")
    assert (said.err.count("was not removed: busy"), "the server was not stopped" in said.err) == (3, True)


def test_a_machine_without_the_user_postgres_measures_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The server refuses to run as root, so root hands its directory to that user."""

    def chown(*_: object) -> None:
        raise LookupError("no such user: 'postgres'")

    monkeypatch.setattr(measure, "programs", lambda: tmp_path)
    monkeypatch.setattr(measure.os, "geteuid", lambda: 0)
    monkeypatch.setattr(measure.shutil, "chown", chown)
    monkeypatch.setattr(measure, "candidates", lambda endpoint: ["first"])
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["GET /a", "--file", str(tmp_path / "times.csv")]) == 2
    assert "GET /a: not measured: no such user" in capsys.readouterr().err


@pytest.mark.parametrize("code", [0, 1])
def test_the_volume_scenes_enter_the_slowest_request_of_every_route_they_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], code: int
) -> None:
    """One measuring run of the scenes; a scene that failed (an overrun is judged there) ends the run with 1, after the
    rows were entered, a production value over its maximum stays unless the scene was slower, a value over its maximum
    goes into `volume-values.csv`, and a request of no route is left out and named."""
    file = tmp_path / "times.csv"
    file.write_text(f"{HEADER}GET /a,0,0\nGET /b,0,0\nGET /c,800.0,{OLD}\n", "utf-8")
    values = "endpoint,duration_ms,measured_at\n"
    file.with_name(measure.times.PRODUCTION).write_text(f"{values}GET /c,800.0,{OLD}\n", "utf-8")
    ran: list[tuple[list[str], tuple[str, ...]]] = []
    slow, fast, gone = request(OLD, "/a", "620.0"), request(NEW, "/b", "1.0"), request(NEW, "/gone", "2.0")

    def run_test(test: list[str], postgres: str, log: Path, options: tuple[str, ...] = ()) -> int:
        ran.append((test, options))
        lines = [request(OLD, "/a", "7.5"), slow, request(NEW, "/a", "7.5"), fast, request(NEW, "/c", "9.0"), gone]
        log.write_text("\n".join(lines) + "\n", "utf-8")
        return code

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a", "GET /b", "GET /c"})
    monkeypatch.setattr(measure.times, "lasts", lambda row, now: True)  # the value of production is young
    assert measure.main(["--volume", "--file", str(file)]) == code
    assert ran == [([str(measure.VOLUME)], measure.VOLUME_OPTIONS)]
    assert file.read_text("utf-8") == f"{HEADER}GET /a,620.0,{NEW},\nGET /b,1.0,{NEW},\nGET /c,800.0,{OLD},\n"
    said = capsys.readouterr()
    kept = "production value kept: GET /c: 800.0 ms, test VM 9.0 ms"
    # the slowest request of /a with the time of its newest one, up to which its row was judged
    given = [marked(request(NEW, "/a", "620.0")), marked(fast), marked(request(NEW, "/c", "9.0")), marked(gone)]
    assert said.out == "\n".join([kept, *given]) + "\n"
    assert "over 500 ms: GET /a: 1 of 3 requests, the slowest 620.0 ms" in said.err
    assert "left out, no route of the hub: GET /gone" in said.err
    assert ("the scenes failed (pytest ended with 1)" in said.err) == bool(code)
    volume = file.with_name(measure.times.VOLUME_VALUES).read_text("utf-8")
    assert volume == f"{values}GET /a,620.0,{NEW}\n"


def test_a_request_the_hub_flags_over_its_maximum_puts_its_row_over_it_also_rounded_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The hub writes 500.04 ms as `ms=500.0 max_ms=500 budget=over`: the row is over its maximum, in the list, in
    `volume-values.csv` and fed again from standard output; `ms=500.0 max_ms=500 budget=ok` stays within it."""
    file = tmp_path / "times.csv"
    file.write_text(f"{HEADER}GET /a,0,0\nGET /b,0,0\n", "utf-8")
    values = "endpoint,duration_ms,measured_at\n"
    file.with_name(measure.times.PRODUCTION).write_text(values, "utf-8")
    flagged = request(NEW, "/a", "500.0").replace("budget=ok", "budget=over")
    log = [request(OLD, "/a", "500.0"), flagged, request(NEW, "/b", "500.0")]

    def run_test(test: list[str], postgres: str, log_file: Path, options: tuple[str, ...] = ()) -> int:
        log_file.write_text("\n".join(log) + "\n", "utf-8")
        return 1

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a", "GET /b"})
    assert measure.main(["--volume", "--file", str(file)]) == 1
    rows = f"{HEADER}GET /a,500.01,{NEW},\nGET /b,500.0,{NEW},\n"
    assert file.read_text("utf-8") == rows
    volume = file.with_name(measure.times.VOLUME_VALUES).read_text("utf-8")
    assert volume == f"{values}GET /a,500.01,{NEW}\n"
    said = capsys.readouterr()
    assert said.out == f"{marked(flagged)}\n{marked(request(NEW, '/b', '500.0'))}\n"
    assert "over 500 ms: GET /a: 1 of 2 requests, the slowest 500.01 ms" in said.err
    assert "GET /b:" not in said.err
    again = tmp_path / "again" / "times.csv"
    again.parent.mkdir()
    again.write_text(f"{HEADER}GET /a,0,0\nGET /b,0,0\n", "utf-8")
    again.with_name(measure.times.PRODUCTION).write_text(values, "utf-8")
    assert measure.times.main(["--keep-production", "--file", str(again)], io.StringIO(said.out)) == 0
    assert again.read_text("utf-8") == rows
    assert again.with_name(measure.times.VOLUME_VALUES).read_text("utf-8") == volume


def test_the_lines_of_the_volume_scenes_fed_again_give_the_rows_the_run_entered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Standard output carries the end of the window the run judged: fed again with `--keep-production` into the list
    as it was, a slow request older than the row still replaces it, as the run's own entry did."""
    held = f"{HEADER}GET /a,7.5,{MIDDLE},\n"
    values = "endpoint,duration_ms,measured_at\n"
    file, again = tmp_path / "times.csv", tmp_path / "again" / "times.csv"
    again.parent.mkdir()
    for each in (file, again):
        each.write_text(held, "utf-8")
        each.with_name(measure.times.PRODUCTION).write_text(values, "utf-8")

    def run_test(test: list[str], postgres: str, log: Path, options: tuple[str, ...] = ()) -> int:
        log.write_text(f"{request(OLD, '/a', '650.0')}\n{request(NEW, '/a', '3.0')}\n", "utf-8")
        return 1

    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", run_test)
    monkeypatch.setattr(measure.times, "endpoints", lambda: {"GET /a"})
    assert measure.main(["--volume", "--file", str(file)]) == 1
    entered = f"{HEADER}GET /a,650.0,{NEW},\n"
    assert file.read_text("utf-8") == entered
    out = capsys.readouterr().out
    assert out == f"{marked(request(NEW, '/a', '650.0'))}\n"
    assert measure.times.main(["--keep-production", "--file", str(again)], io.StringIO(out)) == 0
    assert again.read_text("utf-8") == entered
    # the volume mark carries the value into `volume-values.csv` of the other checkout too, so a later measurement on
    # a small database keeps the row there as it does in the run's own checkout
    volume = file.with_name(measure.times.VOLUME_VALUES).read_text("utf-8")
    assert volume == f"{values}GET /a,650.0,{NEW}\n"
    assert again.with_name(measure.times.VOLUME_VALUES).read_text("utf-8") == volume
    small = io.StringIO(request("2026-12-24T13:00:00.000Z", "/a", "3.0"))
    night = datetime(2026, 12, 24, 13, tzinfo=UTC)
    assert measure.times.main(["--keep-production", "--file", str(again)], small, night) == 0
    assert again.read_text("utf-8") == entered
    assert "volume value kept: GET /a: 650.0 ms, test VM 3.0 ms" in capsys.readouterr().out


def test_the_slowest_lines_leave_out_a_line_that_does_not_parse() -> None:
    """`slowest`: a `hub.request` line without a timestamp, or with a duration that is no number, beside valid ones is
    skipped, and the valid ones still give their route's slowest request with the time of its newest one."""
    lines = [
        request(OLD, "/a", "40.0"),
        "hub.request method=GET route=/a kind=plain status=200 ms=900.0 budget=ok statements=1 db_ms=1.0",
        request(NEW, "/a", "x"),
        request(NEW, "/b", "-1"),
        "noise",
        request(MIDDLE, "/a", "5.0"),
    ]
    assert measure.slowest(lines) == [marked(request(MIDDLE, "/a", "40.0"))]
    assert measure.slowest(["noise", request(NEW, "/b", "x")]) == []


def test_the_slowest_lines_fed_again_keep_one_volume_mark_and_their_value() -> None:
    """`slowest` is idempotent: its own output, each line already marked `scene=volume`, fed through it again gives
    the same lines, each with exactly one mark and the same duration, for requests and measured work alike."""
    lines = [
        request(OLD, "/a", "40.0"),
        request(NEW, "/a", "5.0"),
        figure(MIDDLE, "x.y", "12.5"),
        request(MIDDLE, "/b", "7.0"),
    ]
    once = measure.slowest(lines)
    assert once == [
        marked(request(NEW, "/a", "40.0")),
        marked(request(MIDDLE, "/b", "7.0")),
        marked(figure(MIDDLE, "x.y", "12.5")),
    ]
    twice = measure.slowest(once)
    assert twice == once
    assert measure.slowest(twice) == once
    for line in twice:
        assert line.count(measure.times.VOLUME_MARK) == 1
    assert [measure.times.measurement(line).duration_ms for line in twice] == ["40.0", "7.0", "12.5"]


def test_the_scenes_run_as_one_pytest_of_the_tests_marked_volume_with_the_recorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command `--volume` builds: the recorder, `-m volume -n 0`, then every scene as its own argument; one test of
    a single endpoint stays one argument, also with a space in its ID."""
    seen: list[tuple[list[str], dict[str, str]]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        env = kwargs["env"]
        assert isinstance(env, dict)
        seen.append((command, env))
        return subprocess.CompletedProcess(command, 3)

    monkeypatch.setattr(measure.subprocess, "run", run)
    log = tmp_path / "log"
    scenes = [f"{measure.VOLUME}/test_boards_at_volume.py", f"{measure.VOLUME}/test_task_counts_at_volume.py"]
    assert measure.run_test(scenes, "postgresql://x", log, measure.VOLUME_OPTIONS) == 3
    single = f"{measure.CALLS}test_the_call_is_answered[GET /a]"
    assert measure.run_test(single, "postgresql://x", log) == 3
    (volume, env), (alone, _) = seen
    start = [sys.executable, "-m", "pytest", "-c", "tests/platform/pytest.ini", "--confcutdir=tests/platform", "-q"]
    recorder = ["-p", "no:cacheprovider", "-p", measure.RECORDER]
    assert volume == [*start, *recorder, "-m", "volume", "-n", "0", *scenes]
    assert alone == [*start, *recorder, single]
    assert (env[measure.POSTGRES], env["AGENT_RESPONSE_TIMES_LOG"]) == ("postgresql://x", str(log))


def test_the_volume_scenes_are_named_and_nothing_else_is_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "times.csv"
    scene = f"{measure.VOLUME}/test_boards_at_volume.py::test_boards"
    assert measure.main(["--volume", scene, "--dry-run"]) == 0
    assert measure.main(["--volume", "--dry-run"]) == 0
    assert capsys.readouterr().out == f"{scene}\n{measure.VOLUME}\n"
    assert measure.main(["--volume", "tests/platform/hub/calls", "--file", str(file)]) == 2
    assert "the volume scenes: not measured: no scene of" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        measure.main(["GET /a", "--volume"])
    with pytest.raises(SystemExit):
        measure.main([])
    monkeypatch.setattr(measure, "server", no_server)
    monkeypatch.setattr(measure, "run_test", lambda test, postgres, log, options=(): 5)
    assert measure.main(["--volume", "--file", str(file)]) == 2
    assert "answered no request with success (pytest ended with 5)" in capsys.readouterr().err
    assert not file.exists()


def test_the_recorder_writes_only_successful_answers_in_the_form_the_file_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "log"
    monkeypatch.setenv("AGENT_RESPONSE_TIMES_LOG", str(log))
    recorder = load("response_times_recorder")
    logger = logging.getLogger("agent_hub.timing")
    before = (logger.level, list(logger.handlers))
    try:
        recorder.pytest_configure()
        for route, status in (("/a", 200), ("/b", 404), ("/c", 101)):
            logger.info(
                "hub.request method=GET route=%s kind=plain status=%d ms=1.5 budget=ok statements=1 db_ms=1.0",
                route,
                status,
            )
        from tests.platform.hub import measured  # noqa: PLC0415 - the hub's package only for this test

        measured.measured("x.y", 0.0125, "a figure of work that is no route")  # as a test of the hub writes it
        logger.info("hub.slow method=GET route=/a ms=2000.0")  # no line of a measurement
    finally:
        logger.setLevel(before[0])
        logger.handlers[:] = before[1]
    found, skipped = measure.times.newest(log.read_text("utf-8").splitlines())
    assert (sorted(found), skipped) == (["GET /a", "GET /c", "WORK x.y"], 0)
    assert found["WORK x.y"].duration_ms == "12.5"  # unrounded (`measured.py`)
