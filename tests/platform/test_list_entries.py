"""`scripts/list_entries.py` (ADR-3245): two branches that renew rows of a list merge without a conflict, in either
order, and the newer run of a row stays. The merges are those of git in small repositories, and
the scripts enter the rows."""

from __future__ import annotations

import csv
import functools
import hashlib
import importlib.util
import io
import itertools
import json
import re
import secrets
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_hub.pulls import lists as hub_lists

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 24, 8, tzinfo=UTC)
UNTIL = "2027-01-10T00:00:00Z"
LONGEST = "a name as long as the longest one of the two lists has, " + "x" * 14


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"{name}_with_entries", ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


entries = load("list_entries")
results = load("last_test_results")
times = load("response_times")
TESTS, TIMES = entries.TESTS, entries.TIMES


def git(root: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", "-C", str(root), *who, *args], check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout.strip()


def at(minutes: float) -> datetime:
    return START + timedelta(minutes=minutes)


def ran(minutes: float, result: str = "pass", until: str = "") -> tuple[str, ...]:
    return (f"{at(minutes):%Y-%m-%dT%H:%M:%SZ}", "1.000", "4", result, until)


class List:
    """A list with its folder in a repository, entered into as the scripts do."""

    form: Any
    rows = ("a", "b", LONGEST)
    fixed: tuple[str, ...] = ()
    """What a row of the file has after the values of the form."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.file = root / "docs" / "list.csv"
        folder = self.file.with_suffix("")
        folder.mkdir(parents=True)
        (folder / "README.md").write_text("What these files are.\n", encoding="utf-8")
        self.first()
        git(root, "init", "-q", "--template=", "-b", "develop")
        self.commit()

    def first(self) -> None:
        raise NotImplementedError

    def renew(self, name: str, minutes: float, *, bad: bool = False) -> None:
        raise NotImplementedError

    def ignore(self, name: str, until: str, minutes: float) -> None:
        raise NotImplementedError

    def held(self) -> dict[str, tuple[str, ...]]:
        raise NotImplementedError

    def commit(self) -> None:
        git(self.root, "add", "--all")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "state")

    def branch(self, name: str, *steps: Callable[[], None]) -> None:
        """A branch from develop with these steps, a commit each."""
        git(self.root, "checkout", "-q", "-b", name, "develop")
        for step in steps:
            step()
            self.commit()

    def merged(self, *branches: str) -> dict[str, tuple[str, ...]]:
        """The rows after develop took these branches one after the other, as their squashed merges."""
        git(self.root, "checkout", "-q", "-B", "result", "develop")
        for name in branches:
            git(self.root, "merge", "-q", "--squash", name)
            self.commit()
        return self.held()

    def time(self, name: str) -> datetime | None:
        found: datetime | None = entries.moment(self.held()[name][self.form.time])
        return found


class Tests(List):
    form = TESTS
    __test__ = False

    def first(self) -> None:
        rows = {name: results.Run(*ran(0)) for name in self.rows}
        self.file.write_text(results.text_of(rows), encoding="utf-8")

    def _definition(self) -> Any:
        class Named:
            def __init__(self, name: str) -> None:
                self.name = name

        class Definition:
            runs = tuple(Named(name) for name in self.rows)

        return Definition()

    def renew(self, name: str, minutes: float, *, bad: bool = False) -> None:
        run = results.Run(*ran(minutes, "fail" if bad else "pass"))
        results.enter(self.file, {name: run}, self._definition(), at(minutes + 1))

    def ignore(self, name: str, until: str, minutes: float) -> None:
        results.ignore(self.file, name, until, at(minutes))

    def held(self) -> dict[str, tuple[str, ...]]:
        return {name: tuple(run) for name, run in results.held(self.file).items()}


class Times(List):
    form = TIMES
    fixed = ("500", "")

    def first(self) -> None:
        rows = [times.Row(name, "5.0", at(0), "", *self.fixed) for name in sorted(self.rows)]
        self.file.write_text(times.text_of(rows), encoding="utf-8")

    def renew(self, name: str, minutes: float, *, bad: bool = False) -> None:
        rows = times.held_in(self.file)
        row = times.Row(name, "650.0" if bad else "7.0", at(minutes), rows[name].ignored_until if bad else "")
        times.save(self.file, list((rows | {name: row}).values()), at(minutes + 1))

    def ignore(self, name: str, until: str, minutes: float) -> None:
        times.ignore(self.file, name, until, at(minutes))

    def held(self) -> dict[str, tuple[str, ...]]:
        rows: dict[str, tuple[str, ...]] = times.values_of(times.held_in(self.file).values())
        return rows


@pytest.fixture(params=[Tests, Times], ids=["test runs", "response times"])
def made(request: pytest.FixtureRequest, tmp_path: Path) -> List:
    found: List = request.param(tmp_path)
    return found


ORDERS = pytest.mark.parametrize("order", [("one", "two"), ("two", "one")], ids="-".join)


@ORDERS
def test_two_branches_that_renew_different_rows_merge(made: List, order: tuple[str, str]) -> None:
    before = made.held()
    made.branch("one", lambda: made.renew("a", 10))
    made.branch("two", lambda: made.renew("b", 20))
    after = made.merged(*order)
    assert (made.time("a"), made.time("b")) == (at(10), at(20))
    assert after[LONGEST] == before[LONGEST]


@ORDERS
@pytest.mark.parametrize("name", ["a", LONGEST], ids=["short", "longest"])
def test_two_branches_that_renew_the_same_row_merge_and_the_newer_run_stays(
    made: List, order: tuple[str, str], name: str
) -> None:
    """Also when both of them remove the entry their own one supersedes (module docstring of the script)."""
    git(made.root, "checkout", "-q", "develop")
    made.renew(name, 5)
    made.commit()
    old = entries.held(made.file).keys()
    assert len(old) == 1
    made.branch("one", lambda: made.renew(name, 10, bad=True))
    assert not old & entries.held(made.file).keys()
    made.branch("two", lambda: made.renew(name, 20), lambda: made.renew("b", 21))
    assert not old & entries.held(made.file).keys()
    made.merged(*order)
    assert made.time(name) == at(20)
    made.renew("b", 30)  # the next one tidies what the merges left
    assert len(entries.held(made.file)) == 2


@ORDERS
def test_a_failure_that_is_newer_stays_and_an_ignored_time_with_it(made: List, order: tuple[str, str]) -> None:
    made.branch("one", lambda: made.renew("a", 10, bad=True), lambda: made.ignore("a", UNTIL, 11))
    made.branch("two", lambda: made.renew("a", 5))
    assert made.merged(*order)["a"][-1] == UNTIL
    assert made.time("a") == at(10)


@ORDERS
def test_a_newer_good_run_takes_the_ignored_time_back(made: List, order: tuple[str, str]) -> None:
    made.branch("one", lambda: made.renew("a", 10, bad=True), lambda: made.ignore("a", UNTIL, 11))
    made.branch("two", lambda: made.renew("a", 20))
    assert made.merged(*order)["a"][-1] == ""


@ORDERS
def test_an_older_good_run_takes_no_ignored_time_from_a_newer_failure(made: List, order: tuple[str, str]) -> None:
    """As on 2026-12-27: the row was ignored, one branch passed it, and another one saw it fail again after that."""
    made.ignore("a", UNTIL, 1)
    made.commit()
    made.branch("one", lambda: made.renew("a", 10))
    made.branch("two", lambda: made.renew("a", 20, bad=True))
    assert made.merged(*order)["a"][-1] == UNTIL
    assert made.time("a") == at(20)


# What git takes for a renamed file (module docstring of the script).


def pieces(own: str, shared: Collection[int] = (), quote: int = 0) -> Callable[[int], str]:
    """A `secrets.token_hex` for the random characters of the entry `own`, the same run after run. The writer takes
    those of all lines of an entry at once and gives each line its pieces of them in turn. The piece `n` of them, a
    piece of its line for git unless it is the first one there, is the one of every entry for `n` in `shared`; `quote`
    is 1 for a line that starts with a quote, where each piece of the line starts one character earlier."""

    def token(count: int) -> str:
        def of(name: str) -> str:
            return "".join(hashlib.sha256(f"{name} {number}".encode()).hexdigest() for number in range(count // 32))

        found, common = of(own), of("")
        for start in (64 * number - quote for number in shared if 0 < number < count // 32):
            found = found[:start] + common[start : start + 64] + found[start + 64 :]
        return found

    return token


def as_before(name: str, content: str) -> str:
    """The entry `name` as a writer from before the random characters wrote it."""
    return re.sub(rf'^("?{name[-12:-4]})[0-9a-f]*', r"\1", content, flags=re.MULTILINE)


def cut(content: str) -> list[bytes]:
    """The pieces git compares the entry `content` by: each a line, or 64 bytes of one."""
    found = re.findall(rb"[^\n]*\n|[^\n]+", content.encode())
    return [line[start : start + 64] for line in found for start in range(0, len(line), 64)]


def random_of(old: str, new: str) -> list[bytes]:
    """The pieces of nothing but random characters that both of two entries have."""
    return [piece for piece in cut(old) if re.fullmatch(rb"[0-9a-f]{64}", piece) and piece in cut(new)]


COLLIDING = {"Tests": ("a0a0a0a0", "b1b1b1b1", "ea6d94a2"), "Times": ("a0a0a0a0", "b1b1b1b1", "3ac5ae7a")}
"""Marks of the three entries of the test below with which, before the random characters, the line of the newer
failure had git's hash of the line its branch removed: one pair in about 108,000 has."""


@ORDERS
def test_a_new_entry_whose_line_had_the_hash_of_a_removed_one_merges(
    made: List, order: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The test above with such marks, as a light check met them by chance on 2027-01-02. Red on the old state: git took
    the entry one branch removed for the new one of the other, renamed, and the merge stopped with `CONFLICT
    (rename/delete)`."""
    given, last = iter(COLLIDING[type(made).__name__]), [""]

    def token(count: int) -> str:
        if count != 4:
            return pieces(last[0])(count)
        last[0] = next(given)
        return last[0]

    monkeypatch.setattr(secrets, "token_hex", token)
    made.ignore("a", UNTIL, 1)
    made.commit()
    made.branch("one", lambda: made.renew("a", 10))
    made.branch("two", lambda: made.renew("a", 20, bad=True))
    assert next(given, None) is None  # each of the three entries got its mark
    assert made.merged(*order)["a"][-1] == UNTIL
    assert made.time("a") == at(20)


def merge_of(root: Path, old: str, new: str) -> str:
    """What git says when a branch that removed the entry `old` takes one in that removed it too and added `new`;
    nothing for a merge without a conflict."""
    return merge_of_all(root, {file(1): old}, {file(2, "1" * 8): new})


def merge_of_all(root: Path, old: Mapping[str, str], new: Mapping[str, str]) -> str:
    """The same for a branch that removed all the entries `old` and one that did so too and added those of `new`."""
    folder = root / "docs" / "list"
    folder.mkdir(parents=True)
    for name, content in old.items():
        (folder / name).write_text(content, encoding="utf-8")
    git(root, "init", "-q", "--template=", "-b", "develop")
    for branch in ("develop", "one", "two"):
        if branch != "develop":
            git(root, "checkout", "-q", "-b", branch, "develop")
            for name in old:
                (folder / name).unlink()
        if branch == "two":
            for name, content in new.items():
                (folder / name).write_text(content, encoding="utf-8")
        git(root, "add", "--all")
        git(root, "commit", "-q", "-m", "state")
    git(root, "checkout", "-q", "one")
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(
        ["git", "-C", str(root), *who, "merge", "-q", "--squash", "two"], check=False, capture_output=True, text=True
    )
    return done.stdout + done.stderr if done.returncode else ""


LONG_STATEMENT = "506.2 ms: SELECT " + ", ".join(f"column_{number}" for number in range(22))
SAME: dict[str, tuple[Any, dict[str, tuple[str, ...]], str, tuple[int, int]]] = {
    "a test run": (TESTS, {"a": ran(5, "fail", UNTIL)}, "", (1, 2)),
    "the longest name": (TIMES, {LONGEST: ("650.0", "2026-12-24T08:05:00.000Z", UNTIL)}, "", (1, 2)),
    "a long statement": (TESTS, {"a": ran(5, "fail", UNTIL)}, LONG_STATEMENT, (1, 2)),
    # three pieces of random characters a line: the second piece of the first line and of the second one
    "three rows": (TESTS, dict.fromkeys("abc", ran(5, "fail", UNTIL)), "", (1, 4)),
}


@pytest.mark.parametrize("case", SAME)
def test_git_takes_no_new_entry_for_a_removed_one_with_two_pieces_and_every_value_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Two pieces that git counts as equal by their hash are here equal, and so is every value of every row: the most
    that two such chances at once and the same rows can give, and still less than half of the entry."""
    form, rows, why, same = SAME[case]

    def entry(mark: str, shared: Collection[int]) -> str:
        plain: str = entries.text_of(form, mark, rows, dict.fromkeys(rows, why))
        monkeypatch.setattr(secrets, "token_hex", pieces(mark, shared, int(plain.startswith('"'))))
        found: str = entries.salted(mark, plain)
        return found

    old, new = entry("0" * 8, same), entry("1" * 8, same)
    assert old != new
    assert entries.read(form, file(1), old) == entries.read(form, file(2), new) == rows
    # what the test stands on: without its random characters the entry is not apart, with them each line has its own,
    # and the two entries do have two pieces of them in common, and every piece behind them
    for mark, content in (("0" * 8, old), ("1" * 8, new)):
        assert not entries.apart(mark, as_before(file(1, mark), content))
        assert entries.apart(mark, content)
        firsts = [line[0] for line in csv.reader(io.StringIO(content), strict=True)]
        assert len(firsts) == len(rows)
        assert all(len(first.partition(" ")[0]) >= 64 for first in firsts)
        assert len({first.partition(" ")[0][8:] for first in firsts}) == len(rows)
    assert len(random_of(old, new)) == 2
    # (all but the piece that the last random character of a quoted field starts)
    values = [piece for piece in cut(old) if not re.match(rb'"?[0-9a-f]{8}|[0-9a-f] ', piece)]
    assert len(values) >= len(rows)
    assert all(piece in cut(new) for piece in values)
    assert merge_of(tmp_path / "two pieces", old, new) == ""
    if len(rows) == 1 and not why:
        # the test sees a rename: with every piece but the first one the same, git does take the new entry for the old
        every = range(1, 99)
        found = merge_of(tmp_path / "every piece", entry("0" * 8, every), entry("1" * 8, every))
        assert "CONFLICT (rename/delete)" in found


def test_a_new_entry_is_apart_from_every_other_file(made: List) -> None:
    """What another entry can repeat and its two largest pieces with random characters are less than half of it, and
    an entry of one line from before them is less than half as large, so git never takes the two for one file."""
    made.renew("a", 10)
    made.renew(LONGEST, 11, bad=True)
    made.ignore("b", UNTIL, 12)
    found = entries.held(made.file)
    assert len(found) == 3
    for name, content in found.items():
        mark, old = name[-12:-4], as_before(name, content)
        assert content.startswith(mark)
        assert entries.apart(mark, content)
        assert not entries.apart(mark, old)
        assert 2 * len(old) < len(content)
        assert entries.read(made.form, name, old) == entries.read(made.form, name, content)
    many = text(TESTS, **dict.fromkeys("abcdefg", ran(5)))
    assert entries.apart(MARK, many)  # seven pieces with the mark
    assert entries.salted(MARK, many) == many


@pytest.mark.parametrize("count", [200, 2000])
def test_a_large_batch_is_entries_every_reader_takes_and_git_keeps_apart(tmp_path: Path, count: int) -> None:
    """Many rows of 900 bytes each, renewed at once. Red on the old state: the random characters of the whole entry
    stood behind the mark of its first line, over 154,000 of them for 200 such rows, and a CSV reader takes no field
    above 131,072 characters, so the writer itself refused the entry it had made. Red as well with the characters in
    every line of one entry for all rows: so many pieces meet those of another file by chance that git took the entry
    for a removed one of the same rows, renamed."""
    size = 900
    run = ("7.0", "2027-01-02T11:00:00.000Z", "")
    rows = {f"GET /{number:04}/".ljust(size - 40, "x"): run for number in range(count)}
    plain = text(TIMES, **rows)
    assert {len(line.encode()) for line in plain.splitlines(keepends=True)} == {size}
    assert not entries.apart(MARK, plain)

    def written(place: str) -> tuple[str, dict[str, str]]:
        listed = tmp_path / place / "list.csv"
        entries.folder(listed).mkdir(parents=True)
        listed.write_text(",".join(TIMES.header) + "\n", encoding="utf-8")
        entries.write(TIMES, listed, {}, rows, datetime(2027, 1, 2, 12, tzinfo=UTC))
        found: dict[str, str] = entries.held(listed)
        return listed.read_text(encoding="utf-8"), found

    base, held = written("new")
    # the rows of each entry are at most 65,536 bytes, so 72 of these rows, and no entry is larger than 160,000 bytes
    assert len(held) == -(-count // 72)
    assert csv.field_size_limit() == 131072
    for name, content in held.items():
        mark, before = name[-12:-4], as_before(name, content)
        assert before.replace(mark, MARK) in plain
        assert len(before) <= 65536 < 2 * len(before) < len(content) < 160000 or name == max(held)
        # no field comes near what a CSV reader takes, and each line has its own random characters
        firsts = [line[0] for line in csv.reader(io.StringIO(content), strict=True)]
        assert len({first[8:] for first in firsts}) == len(firsts) == len(before) // size
        assert {len(first) for first in firsts} == {len(firsts[0])}
        assert max(len(field) for line in csv.reader(io.StringIO(content), strict=True) for field in line) < 2 * size
        assert not entries.apart(mark, before)
        assert entries.apart(mark, content)
    # every reader takes them, each with the same rows
    read: dict[str, tuple[str, ...]] = {}
    for name, content in held.items():
        read |= entries.read(TIMES, name, content)
    assert read == rows
    assert entries.merged(TIMES, {}, held).rows == rows
    assert entries.rows_in(TIMES, entries.merged_text(TIMES, base, held)) == rows
    of_hub = hub_lists.read(hub_lists.TIMES, base, held, "", cut=False)
    assert {row.entry: (f"{row.duration:.1f}", f"{row.at:%Y-%m-%dT%H:%M:%S.000Z}", "") for row in of_hub} == rows
    assert entries.lines(TIMES, held).keys() == rows.keys()
    assert entries.repairs(TIMES, held) == {}
    assert entries.superseded(TIMES, {}, held) == []
    # and git takes none of them for another file, also not for entries with the same rows that both branches removed
    old = {file(number, f"{number:08x}"): content for number, content in enumerate(written("old")[1].values())}
    assert merge_of_all(tmp_path / "the same rows", old, held) == ""


NOON = datetime(2027, 1, 2, 12, tzinfo=UTC)


def test_the_entries_of_a_large_call_have_the_time_of_the_call(tmp_path: Path) -> None:
    """A reader takes the time of an entry from its name. Red on the old state: the second entry of the call that took
    1,200 endpoints away was named one second later, so the measurement the list file got half a second after the
    call, for an endpoint that had come back, counted as older than its removal and was gone."""
    place = tmp_path / "list.csv"
    names = [f"GET /v1/an/endpoint/with/a/long/path/{number:04}" for number in range(1200)]
    base = dict.fromkeys(names, ("5.0", "2027-01-02T11:00:00.000Z", ""))
    entries.write(TIMES, place, base, {}, NOON)
    gone = entries.held(place)
    assert len(gone) == 2
    assert entries.merged(TIMES, base, gone).rows == {}
    measured = ("650.0", "2027-01-02T12:00:00.500Z", "")
    for name in (names[0], names[-1]):  # one of each entry
        assert name in entries.read(TIMES, *(min if name == names[0] else max)(gone.items()))
        others = entries.merged(TIMES, base, entries.held(place)).rows
        entries.write(TIMES, place, base, others | {name: TIMES.never}, NOON)  # it comes back without a run
        found = entries.merged(TIMES, base | {name: measured}, entries.held(place)).rows
        assert found[name] == measured
    assert {name[:-12] for name in gone} == {"20270102T120000Z-"}


def test_a_call_that_brings_a_row_back_and_takes_another_away_has_one_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such a call wrote two entries before the large ones did, the second one a second later. Red on the old state:
    the run the list file got within that second for the row that went, after it had come back, was gone. The marks
    keep the order of the two entries, also when chance gives them the other way round or the same one twice."""
    place = tmp_path / "list.csv"
    base = {"a": ran(0), "b": ran(0)}
    entries.write(TESTS, place, base, {"a": ran(0)}, at(1))
    real, marks = secrets.token_hex, iter(["bbbbbbbb", "bbbbbbbb", "aaaaaaaa"])
    monkeypatch.setattr(secrets, "token_hex", lambda count: next(marks) if count == 4 else real(count))
    entries.write(TESTS, place, base, {"b": ran(2)}, at(3))  # b comes back with a run, and a goes
    monkeypatch.undo()
    held = entries.held(place)
    assert len(held) == 3
    assert entries.merged(TESTS, base, held).rows == {"b": ran(2)}
    entries.write(TESTS, place, base, {"a": TESTS.never, "b": ran(2)}, at(4))
    run = ("2026-12-24T08:03:00.500Z", "1.000", "4", "pass", "")
    assert entries.merged(TESTS, base | {"a": run}, entries.held(place)).rows == {"a": run, "b": ran(2)}
    assert next(marks, None) is None
    back, lines = (f"{at(3):%Y%m%dT%H%M%SZ}-{mark}.csv" for mark in ("aaaaaaaa", "bbbbbbbb"))
    assert sorted(held)[-2:] == [back, lines]
    assert entries.read(TESTS, back, held[back]) == {"b": (*TESTS.never[:-1], entries.NEW)}
    assert entries.read(TESTS, lines, held[lines]).keys() == {"a", "b"}


def test_a_salted_entry_of_several_short_rows_is_tidied_away(tmp_path: Path) -> None:
    """Each of its lines is long by its random characters alone, and without them all of them are short."""
    place = tmp_path / "list.csv"
    entries.write(TESTS, place, {}, dict.fromkeys("abc", ran(5)), at(6))
    [(name, content)] = entries.held(place).items()
    lines = content.splitlines(keepends=True)
    assert len(lines) == 3
    assert all(len(line) >= entries.PIECES for line in lines)
    assert all(len(line) < entries.PIECES for line in as_before(name, content).splitlines(keepends=True))
    assert entries.superseded(TESTS, {}, {name: content}) == []
    entries.write(TESTS, place, {}, dict.fromkeys("abc", ran(7)), at(8))
    [(newer, _content)] = entries.held(place).items()
    assert newer > name


SAME_START = ("a0a0a0a0", "b1b127a0")
"""Two marks with which the first 64 bytes of the rows below, the same in every row of an entry, have one hash."""


def test_rows_that_start_alike_are_one_piece_for_git(tmp_path: Path) -> None:
    """git adds up the bytes of all pieces with one hash. Ten rows whose first 64 bytes are the same are so one piece
    of 640 of 700 bytes, and one chance of 108,000 was enough again. Red on the old state: such an entry counted as
    apart without random characters, each of these pieces on its own."""
    rows = {"x" * 20 + f"{number:05}": ran(5) for number in range(10)}
    plain = [entries.text_of(TESTS, mark, rows) for mark in SAME_START]
    for content in plain:
        assert {len(line) for line in content.splitlines(keepends=True)} == {70}
        assert len({line[:64] for line in content.splitlines()}) == 1
    assert "CONFLICT (rename/delete)" in merge_of(tmp_path / "without", *plain)
    found = [entries.salted(mark, content) for mark, content in zip(SAME_START, plain, strict=True)]
    for mark, before, content in zip(SAME_START, plain, found, strict=True):
        assert not entries.apart(mark, before)
        assert entries.apart(mark, content)
        assert entries.read(TESTS, file(1), content) == rows
        assert len({line[:64] for line in content.splitlines()}) == len(rows)
    assert merge_of(tmp_path / "with", *found) == ""


def test_the_second_line_of_a_name_has_no_mark(tmp_path: Path) -> None:
    """A name of two lines is one row of two lines in the file. Its second line is what another entry can repeat, also
    when it starts like a line with random characters, and it gets none. Red on the old state: that line counted as
    one of the entry alone."""
    mark = "0a1b2c3d"
    second = mark + "ab" * 188
    rows = {f"n\n{second}": ran(5)}
    plain: str = entries.text_of(TESTS, mark, rows)
    assert plain.splitlines()[1] == second + '"'
    assert not entries.apart(mark, plain)  # 386 bytes of 433 may stand in another entry
    found: str = entries.salted(mark, plain)
    assert entries.apart(mark, found)
    first, last = found.splitlines()
    assert last == second + '"'
    assert len(first) - len(plain.splitlines()[0]) > len(last)
    assert entries.read(TESTS, file(1), found) == rows
    # and through the writer, with a second line of any length
    place = tmp_path / "list.csv"
    more = {"a\nb": ran(5), "c\n" + "d" * 300: ran(6)}
    entries.write(TESTS, place, {}, more, at(7))
    [(name, content)] = entries.held(place).items()
    assert entries.apart(name[-12:-4], content)
    assert len(content.splitlines()) == 4
    assert entries.read(TESTS, name, content) == more
    assert entries.merged(TESTS, {}, {name: content}).rows == more
    assert entries.rows_in(TESTS, entries.merged_text(TESTS, ",".join(TESTS.header) + "\n", {name: content})) == more


def test_a_line_gets_no_more_random_characters_than_a_reader_takes(tmp_path: Path) -> None:
    """One line of 30,000 bytes: the writer ends, and its field of random characters is a quarter of what a CSV reader
    takes, although the entry would need more of them to be apart."""
    place = tmp_path / "list.csv"
    rows = {"x" * 29960: ("7.0", "2027-01-02T11:00:00.000Z", "")}
    assert len(text(TIMES, **rows)) == 30000
    entries.write(TIMES, place, {}, rows, NOON)
    [(name, content)] = entries.held(place).items()
    [fields] = csv.reader(io.StringIO(content), strict=True)
    assert len(fields[0]) == entries.SALTED * entries.PIECE == 32768
    assert csv.field_size_limit() == 4 * 32768
    assert not entries.apart(name[-12:-4], content)
    assert entries.read(TIMES, name, content) == rows
    assert entries.merged(TIMES, {}, {name: content}).rows == rows


def test_a_line_longer_than_an_entry_may_be_stands_alone(tmp_path: Path) -> None:
    """Three lines of 70,000 bytes are three entries of one line, all with the time of the call."""
    place = tmp_path / "list.csv"
    rows = {letter + "x" * 69959: ("7.0", "2027-01-02T11:00:00.000Z", "") for letter in "abc"}
    assert len(text(TIMES, **rows)) == 3 * 70000 > 3 * entries.ENTRY
    entries.write(TIMES, place, {}, rows, NOON)
    held = entries.held(place)
    assert len(held) == 3
    assert {name[:-12] for name in held} == {"20270102T120000Z-"}
    for (name, content), row in zip(sorted(held.items()), sorted(rows), strict=True):
        [fields] = csv.reader(io.StringIO(content), strict=True)
        assert len(fields[0]) == 32768
        assert entries.read(TIMES, name, content) == {row: rows[row]}
    assert entries.merged(TIMES, {}, held).rows == rows


def test_an_ignored_time_stays_until_it_is_taken_back(made: List) -> None:
    made.ignore("a", UNTIL, 10)
    assert made.held()["a"][-1] == UNTIL
    made.renew("a", 20, bad=True)
    assert made.held()["a"][-1] == UNTIL
    made.ignore("a", "", 30)
    assert (made.held()["a"][-1], made.time("a")) == ("", at(20))
    assert len(entries.held(made.file)) <= 2


def test_the_ignored_time_of_the_list_file_holds_when_it_is_taken_back_and_set_again(made: List) -> None:
    made.renew("a", 2, bad=True)
    made.ignore("a", UNTIL, 3)
    files = entries.held(made.file)
    folded_text = entries.merged_text(made.form, made.file.read_text(encoding="utf-8"), files)
    made.file.write_text(folded_text, encoding="utf-8")
    for name in files:
        (entries.folder(made.file) / name).unlink()
    # each of the two calls also gives a line to another row, so that its entry stays
    folded = made.held()
    other = {"b": (*folded["b"][:-1], UNTIL)}
    entries.write(made.form, made.file, folded, folded | {"a": (*folded["a"][:-1], "")} | other, at(5))
    assert made.held()["a"][-1] == ""
    made.ignore("a", UNTIL, 6)
    assert made.held()["a"][-1] == UNTIL
    assert len(entries.held(made.file)) == 2
    # once no entry says something else, the one that repeats the list file goes
    made.renew("b", 7)
    made.renew("b", 9)
    assert made.held()["a"][-1] == UNTIL
    assert len(entries.held(made.file)) == 1


def test_many_branches_with_the_same_row_merge_in_any_order(made: List) -> None:
    names = [f"branch-{number}" for number in range(4)]
    for number, name in enumerate(names, 1):
        steps = [lambda n=number: made.renew("a", n), lambda n=number: made.renew(LONGEST, n + 10)]
        made.branch(name, *steps)
    assert made.merged(*names) == made.merged(*reversed(names)) == made.merged(*names[2:], *names[:2])
    assert (made.time("a"), made.time(LONGEST)) == (at(4), at(14))


def test_the_list_file_itself_never_changes(made: List) -> None:
    before = made.file.read_bytes()
    made.renew("a", 10)
    made.ignore("b", UNTIL, 11)
    assert made.file.read_bytes() == before
    assert not git(made.root, "diff", "--name-only")


# A reader beside a writer.


def test_a_reader_during_a_call_sees_each_row_as_it_was_or_as_it_is(
    made: List, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = made.held()
    made.renew("a", 4)
    entries.write(made.form, made.file, base, {name: row for name, row in made.held().items() if name != "b"}, at(6))
    seen: list[dict[str, tuple[str, ...]]] = []

    def watched(name: str) -> None:
        real = getattr(Path, name)

        def step(path: Path, *args: Any, **named: Any) -> Any:
            if name == "write_text":  # half of it is there
                real(path, args[0][:20], **named)
                seen.append(made.held())
            done = real(path, *args, **named)
            seen.append(made.held())
            return done

        monkeypatch.setattr(Path, name, step)

    def run(minutes: float) -> tuple[str, ...]:
        return ran(minutes) if made.form is TESTS else ("7.0", ran(minutes)[0].replace("Z", ".000Z"), "")

    for name in ("write_text", "replace", "unlink"):
        watched(name)
    # a newer run, an older one in its place, and a row that comes back
    for minutes, rows in ((40, {"a": run(20)}), (50, {"a": run(10)}), (60, {"a": run(30), "b": run(30)})):
        before = made.held()
        entries.write(made.form, made.file, base, before | rows, at(minutes))
        after = made.held()
        assert after == before | rows
        assert len(seen) > 2
        for found in seen:
            for name in made.rows:
                assert found.get(name) in (before.get(name), after.get(name))
        seen.clear()


@pytest.mark.parametrize("step", ["read_text", "glob"])
def test_a_reader_starts_again_when_a_call_replaces_an_entry(
    made: List, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    made.renew("a", 5)
    old = entries.held(made.file).keys()
    real = getattr(Path, step)
    replaced: list[Path] = []

    def meanwhile(path: Path, *args: Any, **named: Any) -> Any:
        found = list(real(path, *args, **named)) if step == "glob" else None
        if not replaced and entries.folder(made.file) in (path, path.parent):
            replaced.append(path)
            made.renew("a", 20)
        return real(path, *args, **named) if found is None else found

    monkeypatch.setattr(Path, step, meanwhile)
    assert made.time("a") == at(20)
    assert replaced
    assert not old & entries.held(made.file).keys()


def test_an_entry_that_can_never_be_read_is_an_error(made: List) -> None:
    (entries.folder(made.file) / file(1)).symlink_to("nowhere")
    with pytest.raises(ValueError, match="cannot be read"):
        entries.held(made.file)


# The merge of the entries by itself.


MARK = "0" * 8


def text(form: Any, **rows: tuple[str, ...]) -> str:
    found: str = entries.text_of(form, MARK, rows)
    return found


def file(minutes: float, end: str = "00000000") -> str:
    return f"{at(minutes):%Y%m%dT%H%M%SZ}-{end}.csv"


def test_a_line_has_the_mark_first_and_the_name_last() -> None:
    line = text(TESTS, a=ran(5, until=UNTIL))
    assert line == f"{MARK},2026-12-24T08:05:00Z,1.000,4,pass,{UNTIL},a\n"
    assert entries.read(TESTS, file(5), line) == {"a": ran(5, until=UNTIL)}
    line = text(TIMES, a=("7.0", "2026-12-24T08:05:00.000Z", ""))
    assert line == f"{MARK},2026-12-24T08:05:00.000Z,7.0,,a\n"
    assert entries.read(TIMES, file(5), line) == {"a": ("7.0", "2026-12-24T08:05:00.000Z", "")}


TASK, OTHER = "01a2b852-4481-792b-b74a-ad21e12f5c24", "01a2b852-49cb-7009-b4e6-05c2d19e5bfe"


def test_a_line_with_a_time_names_the_task_that_repairs_its_row() -> None:
    """In the field every reader of the rows passes over, so one from before ADR-3374 takes the line as well."""
    rows = {"a": ran(5, "fail", UNTIL), "b": ran(5, "fail"), "c": ran(5, "fail", entries.TAKEN_BACK)}
    lines = entries.text_of(TESTS, MARK, rows, dict.fromkeys("abcd", TASK))
    assert [line.split(",")[0] for line in lines.splitlines()] == [f"{MARK} {TASK}", MARK, MARK]
    assert entries.read(TESTS, file(5), lines) == rows
    assert entries.repairs(TESTS, {file(5): lines}) == {("a", UNTIL): TASK}


def test_the_latest_entry_with_a_time_names_its_task() -> None:
    line = {"a": ran(5, "fail", UNTIL)}
    first, plain, other, wrong = (
        entries.text_of(TESTS, MARK, line, {"a": task}) for task in (TASK, "", OTHER, "somebody")
    )
    assert entries.repairs(TESTS, {file(1): plain}) == entries.repairs(TESTS, {file(1): wrong}) == {("a", UNTIL): ""}
    assert entries.repairs(TESTS, {file(1): first, file(2): plain}) == {("a", UNTIL): TASK}
    assert entries.repairs(TESTS, {file(2): other, file(1): first}) == {("a", UNTIL): OTHER}


def test_a_failure_that_repeats_the_time_names_the_task_again_until_it_has_come(tmp_path: Path) -> None:
    made = Tests(tmp_path)
    until = f"{at(60):%Y-%m-%dT%H:%M:%SZ}"
    results.ignore(made.file, LONGEST, until, at(1), TASK)
    (first,) = entries.held(made.file)
    made.renew(LONGEST, 10, bad=True)
    files = entries.held(made.file)
    assert first in files  # git could take its long line for the new one's, so it stays while its time lies ahead
    assert entries.repairs(TESTS, {name: files[name] for name in files if name != first}) == {(LONGEST, until): TASK}
    made.renew(LONGEST, 70, bad=True)
    files = entries.held(made.file)
    assert first not in files
    assert len(files) == 1  # both entries with the task went once its time had come
    assert entries.repairs(TESTS, files) == {(LONGEST, until): ""}
    assert made.held()[LONGEST] == ran(70, "fail", until)


def test_the_reason_of_a_row_is_the_one_of_its_own_run() -> None:
    """Two runs with the same time: an overrun counts for its own alone, whichever file is the later one."""
    older, newer = ran(5, "fail", UNTIL), ran(10, "fail", UNTIL)
    over = entries.text_of(TESTS, MARK, {"a": older}, {"a": OVER})
    task = entries.text_of(TESTS, MARK, {"a": newer, "b": newer}, {"a": TASK})
    for files in ({file(11): task, file(12): over}, {file(11): over, file(12): task}):
        named = entries.lines(TESTS, files)
        assert entries.reason_of(TESTS, named["a"], newer) == TASK
        assert entries.reason_of(TESTS, named["b"], newer) == ""
        assert entries.reason_of(TESTS, named["a"], ran(10, "fail", f"{at(90):%Y-%m-%dT%H:%M:%SZ}")) == ""
    assert entries.reason_of(TESTS, entries.lines(TESTS, {file(11): over})["a"], older) == OVER
    assert entries.reason_of(TESTS, entries.lines(TESTS, {file(11): over})["a"], newer) == ""


def test_a_task_of_another_run_counts_only_where_the_own_run_names_no_reason() -> None:
    """Red on the old state: the later file decided, whichever run it was for."""
    older, newer = ran(5, "fail", UNTIL), ran(10, "fail", UNTIL)
    other = {file(12): entries.text_of(TESTS, MARK, {"a": older}, {"a": OTHER})}
    for why, found in ((TASK, TASK), (OVER, OVER), ("", OTHER)):
        own = {file(11): entries.text_of(TESTS, MARK, {"a": newer}, {"a": why})}
        assert entries.reason_of(TESTS, entries.lines(TESTS, own | other)["a"], newer) == found


@pytest.mark.parametrize("why", ["TASK", "OVER"])
def test_the_script_keeps_the_reason_of_the_run_that_counts(tmp_path: Path, why: str) -> None:
    """A later file names another task for an older run with the same time. Red on the old state: a new failure took
    that task, also in place of an overrun, and naming it for the run that counts wrote nothing."""
    made = Tests(tmp_path)
    until = f"{at(24 * 60):%Y-%m-%dT%H:%M:%SZ}"
    own = {"TASK": TASK, "OVER": OVER}[why]
    texts = {
        file(11): entries.text_of(TESTS, MARK, {"a": ran(10, "fail", until)}, {"a": own}),
        file(12): entries.text_of(TESTS, MARK, {"a": ran(5, "fail", until)}, {"a": OTHER}),
    }
    folder = entries.folder(made.file)

    def reason() -> str:
        found: dict[str, str] = entries.reasons(TESTS, entries.held(made.file), made.held())
        return found["a"]

    def start() -> None:
        for path in folder.glob("*.csv"):
            path.unlink()
        for name, content in texts.items():
            (folder / name).write_text(content, encoding="utf-8")

    start()
    assert reason() == own
    results.ignore(made.file, "a", until, at(13), OTHER)
    assert reason() == OTHER
    start()
    made.renew("a", 20, bad=True)
    kept = why == "TASK"  # an overrun counts for its own run alone
    assert made.held()["a"] == ran(20, "fail", until if kept else "")
    if kept:
        assert reason() == TASK


@pytest.mark.parametrize("why", ["TASK", "OVER"])
def test_an_overrun_ends_with_its_run_when_the_clock_was_ahead(tmp_path: Path, why: str) -> None:
    """The clock was ahead when the run was entered and ignored, and is right again when the row fails anew. Red on the
    old state: the new failure stayed ignored for the overrun of the run before."""
    made = Tests(tmp_path)
    until = f"{at(24 * 60):%Y-%m-%dT%H:%M:%SZ}"
    reason = {"TASK": TASK, "OVER": OVER}[why]
    made.renew("a", 600, bad=True)
    results.ignore(made.file, "a", until, at(601), reason)
    assert made.held()["a"] == ran(600, "fail", until)
    made.renew("a", 20, bad=True)
    kept = why == "TASK"
    assert made.held()["a"] == ran(20, "fail", until if kept else "")
    found = entries.reasons(TESTS, entries.held(made.file), made.held())
    assert found["a"] == (TASK if kept else "")


def other_form(time: str) -> str:
    return time.replace("Z", "+00:00")


@pytest.mark.parametrize("form", [str, other_form])
def test_the_reason_of_a_row_is_found_however_its_times_are_written(form: Callable[[str], str]) -> None:
    """Red on the old state: a run or a time in another form was taken for another one, so the task of an older run
    stood in place of the own one, and an earlier task in place of the latest."""
    older, newer = ran(5, "fail", UNTIL), ran(10, "fail", UNTIL)
    spelled = (form(newer[0]), *newer[1:-1], form(UNTIL))
    files = {
        file(11): entries.text_of(TESTS, MARK, {"a": spelled}, {"a": TASK}),
        file(12): entries.text_of(TESTS, MARK, {"a": older}, {"a": OTHER}),
    }
    assert entries.reasons(TESTS, files, {"a": newer}) == {"a": TASK}
    found = entries.repairs(TESTS, files)
    assert found == {("a", UNTIL): OTHER, ("a", form(UNTIL)): OTHER}


@pytest.mark.parametrize("form", [str, other_form])
def test_an_overrun_holds_its_own_run_alone_however_its_times_are_written(form: Callable[[str], str]) -> None:
    """The CSV file has the failure the entry ignores. Red on the old state: the row counted again."""
    base = {"a": ran(10, "fail")}
    own = (form(base["a"][0]), *base["a"][1:-1], UNTIL)
    files = {file(11): entries.text_of(TESTS, MARK, {"a": own}, {"a": OVER})}
    assert entries.merged(TESTS, base, files).rows["a"] == ran(10, "fail", UNTIL)
    assert entries.merged(TESTS, {"a": ran(20, "fail")}, files).rows["a"] == ran(20, "fail")


def test_a_time_of_the_list_file_in_another_form_is_written_anew(made: List) -> None:
    """The checks read the form with `Z` alone, so the entry that writes it stays, also after another call."""
    content = made.file.read_text(encoding="utf-8")
    [row] = [line for line in content.splitlines() if line.startswith("a,")]
    cells = row.split(",")
    cells[len(made.form.never)] = other_form(UNTIL)
    made.file.write_text(content.replace(row, ",".join(cells)), encoding="utf-8")
    assert made.held()["a"][-1] == other_form(UNTIL)
    made.ignore("a", UNTIL, 10)
    assert made.held()["a"][-1] == UNTIL
    made.renew("b", 20)
    assert made.held()["a"][-1] == UNTIL


@pytest.mark.parametrize("newer", [False, True])
def test_an_overrun_the_list_file_repeats_keeps_its_entry_and_holds_no_newer_failure(
    tmp_path: Path, *, newer: bool
) -> None:
    """The measuring run writes the row with its time into the file, which says no reason. Red on the old state: the
    next call removed the entry with the overrun, and the newer failure stayed ignored."""
    made = Tests(tmp_path)
    made.renew("a", 10, bad=True)
    results.ignore(made.file, "a", UNTIL, at(11), OVER)
    if newer:
        other = {file(21): entries.text_of(TESTS, MARK, {"a": ran(20, "fail")})}
        for name, content in other.items():
            (entries.folder(made.file) / name).write_text(content, encoding="utf-8")
    results.store(made.file, results.file_rows(made.file) | {"a": results.Run(*ran(10, "fail", UNTIL))})
    made.renew("b", 25)
    assert OVER in "".join(entries.held(made.file).values())
    if not newer:
        assert made.held()["a"] == ran(10, "fail", UNTIL)
        made.renew("a", 30, bad=True)
    assert made.held()["a"] == ran(30 if not newer else 20, "fail")


OVER = "506.2 ms: SELECT 1"
LONG_OVER = "506.2 ms: SELECT " + ", ".join(f"column_{number}" for number in range(22))


@ORDERS
def test_a_failure_of_another_branch_never_hides_behind_an_overrun(tmp_path: Path, order: tuple[str, str]) -> None:
    """One branch ignores its run for an overrun, another one saw the row fail later and knows nothing of that."""
    made = Tests(tmp_path)
    made.branch(
        "one", lambda: made.renew("a", 10, bad=True), lambda: results.ignore(made.file, "a", UNTIL, at(11), OVER)
    )
    assert made.held()["a"] == ran(10, "fail", UNTIL)
    made.branch("two", lambda: made.renew("a", 20, bad=True))
    assert made.merged(*order)["a"] == ran(20, "fail")
    results.ignore(made.file, "a", UNTIL, at(30), OVER)  # the same time again, for the newer run
    assert made.held()["a"] == ran(20, "fail", UNTIL)


def test_a_failure_the_measuring_run_folds_never_hides_behind_an_overrun(tmp_path: Path) -> None:
    """Only the CSV file of the measuring run reaches develop, where the entry with the overrun still lies."""
    made = Tests(tmp_path)
    made.renew("a", 10, bad=True)
    results.ignore(made.file, "a", UNTIL, at(11), OVER)
    texts, base = entries.held(made.file), results.file_rows(made.file)
    for folded, found in (
        (ran(20, "fail"), ran(20, "fail")),
        (ran(5, "fail"), ran(10, "fail", UNTIL)),  # an older run changes nothing
    ):
        assert entries.merged(TESTS, base | {"a": folded}, texts).rows["a"] == found
    task = {name: content.replace(OVER, TASK) for name, content in texts.items()}
    assert entries.merged(TESTS, base | {"a": ran(20, "fail")}, task).rows["a"] == ran(20, "fail", UNTIL)


@pytest.mark.parametrize(("days", "kept"), [(2, True), (4, False)])
def test_a_task_named_after_a_long_overrun_keeps_only_a_near_time_for_a_newer_run(
    tmp_path: Path, days: int, kept: bool
) -> None:
    """The long line of the overrun stays beside the one with the task, whose reason is the later one. A task takes over
    no time further ahead than one it may set itself: that would ignore any later failure for up to 30 days."""
    assert timedelta(days=results.IGNORE_DAYS) == entries.TASK_AHEAD
    until = f"{at(12) + timedelta(days=days):%Y-%m-%dT%H:%M:%SZ}"
    made = Tests(tmp_path)
    made.renew("a", 10, bad=True)
    results.ignore(made.file, "a", until, at(11), LONG_OVER)
    results.ignore(made.file, "a", until, at(12), TASK)
    texts, base = entries.held(made.file), results.file_rows(made.file)
    assert len(texts) > 1
    newer = entries.merged(TESTS, base | {"a": ran(20, "fail")}, texts).rows["a"]
    assert newer == ran(20, "fail", until if kept else "")
    made.renew("a", 20, bad=True)  # as the script enters it
    assert made.held()["a"] == newer


@ORDERS
def test_two_branches_that_name_a_long_overrun_again_merge(tmp_path: Path, order: tuple[str, str]) -> None:
    """The time of the old line has come, and git would take the new line with the same statement for the old one."""
    made = Tests(tmp_path)
    git(made.root, "checkout", "-q", "develop")
    made.renew("a", 1, bad=True)
    results.ignore(made.file, "a", f"{at(5):%Y-%m-%dT%H:%M:%SZ}", at(2), LONG_OVER)
    made.commit()
    (old,) = {name for name, content in entries.held(made.file).items() if LONG_OVER in content}
    for name, minutes in (("one", 10), ("two", 20)):
        again = functools.partial(results.ignore, made.file, "a", UNTIL, at(minutes + 1), LONG_OVER)
        made.branch(name, functools.partial(made.renew, "a", minutes, bad=True), again)
        assert old in entries.held(made.file)
    assert made.merged(*order)["a"] == ran(20, "fail", UNTIL)


@pytest.mark.parametrize(
    ("name", "content"),
    [("other.csv", ""), (file(1), "a,b\n"), (file(1), text(TIMES, a=("1", "0", ""))), (file(1), '"')],
)
def test_an_entry_of_another_form_is_refused(name: str, content: str) -> None:
    with pytest.raises(ValueError, match=name):
        entries.merged(TESTS, {}, {name: content})


def test_a_row_twice_in_one_entry_is_refused() -> None:
    line = text(TESTS, a=ran(1))
    with pytest.raises(ValueError, match="no entry of test rows"):
        entries.merged(TESTS, {}, {file(1): line + line})


def test_of_two_runs_of_one_time_the_worse_one_stays() -> None:
    good, bad = {file(2, "0" * 8): text(TESTS, a=ran(1))}, {file(2, "1" * 8): text(TESTS, a=ran(1, "fail"))}
    for files in (good | bad, bad | good):
        assert entries.merged(TESTS, {}, files).rows["a"][3] == "fail"
    moment = "2026-12-24T08:01:00.000Z"
    slow = {file(2, "2" * 8): text(TIMES, a=("90.0", moment, "")), file(2, "3" * 8): text(TIMES, a=("8.0", moment, ""))}
    assert entries.merged(TIMES, {}, slow).rows["a"][0] == "90.0"


def test_a_run_from_a_clock_that_is_ahead_counts_as_none() -> None:
    ahead = {file(1): text(TESTS, a=ran(60))}
    assert entries.merged(TESTS, {"a": ran(0)}, ahead).rows["a"] == ran(0)
    assert entries.merged(TESTS, {}, ahead).rows["a"] == TESTS.never


def test_a_time_taken_back_comes_back_with_a_newer_failure_entered_while_it_was_ignored() -> None:
    """ADR-3245 point 3: the failure repeats the time of its row, and nothing in it says that another branch took it
    back. A failure entered after that says nothing of it."""
    ignored = {file(1): text(TESTS, a=ran(0, "fail", UNTIL))}
    back = {file(30): text(TESTS, a=ran(0, "fail", entries.TAKEN_BACK))}
    assert entries.merged(TESTS, {}, ignored | back).rows["a"] == ran(0, "fail")
    parallel = {file(21): text(TESTS, a=ran(20, "fail", UNTIL))}
    assert entries.merged(TESTS, {}, ignored | back | parallel).rows["a"] == ran(20, "fail", UNTIL)
    later = {file(41): text(TESTS, a=ran(40, "fail"))}
    assert entries.merged(TESTS, {}, ignored | back | later).rows["a"] == ran(40, "fail")


def test_an_older_ignored_time_that_comes_late_holds_a_newer_failure_once_the_pass_between_is_tidied() -> None:
    """ADR-3245 point 5: the list saw no ignored time, so nothing kept the pass."""
    passed, failed = {file(11): text(TESTS, a=ran(10))}, {file(21): text(TESTS, a=ran(20, "fail"))}
    late = {file(2): text(TESTS, a=ran(0, "fail", UNTIL))}
    assert entries.merged(TESTS, {}, passed | failed | late).rows["a"] == ran(20, "fail")
    assert entries.superseded(TESTS, {}, passed | failed) == [file(11)]
    assert entries.merged(TESTS, {}, failed | late).rows["a"] == ran(20, "fail", UNTIL)


@ORDERS
def test_two_branches_that_set_an_ignored_time_again_merge(made: List, order: tuple[str, str]) -> None:
    """Each of them has the line of the entry on develop again; git does not take it for that entry renamed."""
    git(made.root, "checkout", "-q", "develop")
    made.renew("a", 1, bad=True)
    made.ignore("a", UNTIL, 3)
    made.commit()
    (old,) = {name for name, content in entries.held(made.file).items() if UNTIL in content}
    for name, minutes in (("one", 10), ("two", 20)):
        back, again = lambda m=minutes: made.ignore("a", "", m), lambda m=minutes: made.ignore("a", UNTIL, m + 1)
        made.branch(name, back, again)
        assert old not in entries.held(made.file)
    assert made.merged(*order)["a"][-1] == UNTIL


def test_a_row_that_came_back_takes_a_later_run_from_the_list_file(made: List) -> None:
    """The measuring run writes its runs into the CSV file, and only that file reaches develop (ADR-3245 point 7)."""
    form, bad = made.form, {"tests": ran(60, "fail"), "times": ("650.0", ran(60)[0], "")}
    kind = "tests" if form is TESTS else "times"
    base = made.held()
    entries.write(form, made.file, base, {name: row for name, row in base.items() if name != "a"}, at(5))
    assert "a" not in made.held()
    good = ran(10) if form is TESTS else ("7.0", ran(10)[0], "")
    entries.write(form, made.file, base, made.held() | {"a": good}, at(11))
    assert made.time("a") == at(10)
    texts = entries.held(made.file)
    for list_file in (base, base | {"a": bad[kind]}):
        rows = entries.merged(form, list_file, texts).rows
        assert rows["a"] == (good if list_file is base else bad[kind])
        assert rows == made.held() | {"a": rows["a"]}
    # what the line of the row that went says of the time is no run of the branch
    brought = [name for name, _values in times.runs_in(form, texts, lambda _runs: set())]
    assert brought == ["a"]
    # but not without an entry that brought the row back
    first = dict([min(texts.items())])
    for list_file in (base, base | {"a": bad[kind]}):
        assert "a" not in entries.merged(form, list_file, first).rows


@ORDERS
def test_a_row_one_branch_removes_stays_gone_when_another_one_renews_it(made: List, order: tuple[str, str]) -> None:
    form, base = made.form, made.held()

    def enter(rows: dict[str, tuple[str, ...]], minutes: float) -> None:
        entries.write(form, made.file, base, rows, at(minutes))

    made.branch("one", lambda: enter({name: row for name, row in base.items() if name != "a"}, 5))
    made.branch("two", lambda: made.renew("a", 10), lambda: made.ignore("a", UNTIL, 11))
    after = made.merged(*order)
    assert sorted(after) == sorted(set(made.rows) - {"a"})
    # a run of the measuring run, which writes into the CSV file, brings it back as little
    run = ran(20) if form is TESTS else ("7.0", ran(20)[0].replace("Z", ".000Z"), "")
    assert "a" not in entries.merged(form, base | {"a": run}, entries.held(made.file)).rows
    # whoever adds it anew does, with a run, an ignored time alone or nothing
    for minutes, row in ((30, form.never), (40, (*form.never[:-1], UNTIL)), (50, run)):
        enter(after | {"a": row}, minutes)
        assert made.held() == after | {"a": row}
        enter(after, minutes + 1)
        assert made.held() == after


@ORDERS
def test_a_row_that_came_back_takes_the_runs_of_other_branches(made: List, order: tuple[str, str]) -> None:
    form, base = made.form, made.held()
    git(made.root, "checkout", "-q", "develop")
    entries.write(form, made.file, base, {name: row for name, row in base.items() if name != "a"}, at(5))
    entries.write(form, made.file, base, made.held() | {"a": form.never}, at(6))
    made.commit()
    made.branch("one", lambda: made.renew("a", 10))
    made.branch("two", lambda: made.renew("a", 20), lambda: made.renew("a", 30))
    made.merged(*order)
    assert made.time("a") == at(30)


def run_of(form: Any, minutes: float, *, bad: bool = False) -> tuple[str, ...]:
    """A run of a row of this form at that minute, a failure or a value over the maximum for `bad`."""
    if form is TESTS:
        return ran(minutes, "fail" if bad else "pass")
    return ("650.0" if bad else "7.0", times.written(at(minutes)), "")


def clock_ahead(made: List) -> dict[str, tuple[str, ...]]:
    """The rows of the list on develop once its CSV file holds a run of `a` from a clock that was far ahead."""
    git(made.root, "checkout", "-q", "develop")
    if made.form is TESTS:
        runs = {name: results.Run(*ran(10**6 if name == "a" else 0)) for name in made.rows}
        made.file.write_text(results.text_of(runs), encoding="utf-8")
    else:
        rows = [times.Row(name, "5.0", at(10**6 if name == "a" else 0), "", *made.fixed) for name in sorted(made.rows)]
        made.file.write_text(times.text_of(rows), encoding="utf-8")
    made.commit()
    return made.held()


def taken_in(made: List, into: str, taken: str) -> dict[str, str]:
    """The entries after the branch `into` took the branch `taken` in, as git merges them."""
    git(made.root, "checkout", "-q", "-B", "result", into)
    git(made.root, "merge", "-q", "--squash", taken)
    made.commit()
    found: dict[str, str] = entries.held(made.file)
    return found


SECOND = f"{at(30):%Y%m%dT%H%M%SZ}-"
MARKS = {
    "one": ("00000000", "11111111", "22222222", "33333333"),
    "two": ("ffffffff", "44444444", "55555555", "66666666"),
}
"""The marks each branch below gets: one for the entry its call tries first, then those of its three entries."""


@ORDERS
@pytest.mark.parametrize("newer", ["one", "two"])
def test_two_branches_that_correct_a_run_in_the_same_second_keep_the_newer_one(
    made: List, order: tuple[str, str], newer: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CSV file holds a run from a clock that was ahead, which no run replaces, so each branch takes the row away,
    brings it back and gives it its run: three entries with the time of the call. Both do so in the same second, and
    the marks of one branch are all below those of the other. Red on the old state where the newer run has the lower
    marks: the removal of the other branch stood behind it by its name and took it away, the older run counted, and
    the next call removed the entry of the newer one."""
    form, base = made.form, clock_ahead(made)
    runs = {name: run_of(form, 20 if name == newer else 10, bad=name == newer) for name in MARKS}
    real = secrets.token_hex

    def enter(name: str) -> None:
        entries.write(form, made.file, base, base | {"a": runs[name]}, at(30))

    for name, marks in MARKS.items():
        given = iter(marks)
        monkeypatch.setattr(secrets, "token_hex", lambda count, of=given: next(of) if count == 4 else real(count))
        made.branch(name, functools.partial(enter, name))
        assert next(given, None) is None
        assert sorted(one[-12:-4] for one in entries.held(made.file)) == list(marks[1:])
        assert made.held() == base | {"a": runs[name]}
    monkeypatch.undo()
    held = taken_in(made, *order)
    assert len(held) == 6
    assert {name[:-12] for name in held} == {SECOND}
    assert made.held() == base | {"a": runs[newer]}
    (run,) = (name for name, content in held.items() if entries.read(form, name, content)["a"] == runs[newer])
    assert run in entries.merged(form, base, held).used
    assert run not in entries.superseded(form, base, held)
    made.renew("b", 40)  # the next call tidies what the merge left
    assert made.held()["a"] == runs[newer]
    assert run in entries.held(made.file)
    assert len(entries.held(made.file)) == 4


@ORDERS
def test_two_branches_that_write_in_the_same_second_merge_and_read_the_same(made: List, order: tuple[str, str]) -> None:
    """Their entries have one time and marks that say nothing of each other. One branch takes a row away that the
    other one renews, both renew a second one, and a third one had gone and comes back on both."""
    form, base = made.form, made.held()
    git(made.root, "checkout", "-q", "develop")
    entries.write(form, made.file, base, {name: row for name, row in base.items() if name != LONGEST}, at(5))
    made.commit()
    one = {"a": run_of(form, 20, bad=True), LONGEST: run_of(form, 14)}
    two = {"a": run_of(form, 10), "b": run_of(form, 12), LONGEST: run_of(form, 16)}

    def enter(rows: dict[str, tuple[str, ...]]) -> None:
        entries.write(form, made.file, base, rows, at(30))

    for name, rows in (("one", one), ("two", two)):
        made.branch(name, functools.partial(enter, rows))
        assert made.held() == rows
        assert {name[:-12] for name in entries.held(made.file)} >= {SECOND}
    held = taken_in(made, *order)
    assert len([name for name in held if name.startswith(SECOND)]) == 4
    assert made.held() == {"a": run_of(form, 20, bad=True), LONGEST: run_of(form, 16)}
    entries.write(form, made.file, base, made.held() | {"a": run_of(form, 40)}, at(41))
    assert made.held() == {"a": run_of(form, 40), LONGEST: run_of(form, 16)}


def test_of_one_second_a_removal_is_read_before_what_follows_it() -> None:
    """Whatever the marks of the three entries are; the time of an entry decides before that, as it did."""
    lines = {
        "gone": text(TESTS, a=(*TESTS.never[:-1], entries.GONE)),
        "new": text(TESTS, a=(*TESTS.never[:-1], entries.NEW)),
        "run": text(TESTS, a=ran(5)),
    }
    for marks in itertools.permutations("123"):
        files = {file(6, mark * 8): lines[kind] for mark, kind in zip(marks, lines, strict=True)}
        found = entries.merged(TESTS, {"a": ran(0)}, files)
        assert found.rows == {"a": ran(5)}
        assert found.used == files.keys()
    later = {file(6, "1" * 8): lines["run"], file(6, "2" * 8): lines["new"], file(7, "0" * 8): lines["gone"]}
    assert entries.merged(TESTS, {"a": ran(0)}, later).rows == {}
    earlier = {file(5, "f" * 8): lines["gone"], file(6, "1" * 8): lines["run"], file(6, "0" * 8): lines["new"]}
    assert entries.merged(TESTS, {"a": ran(0)}, earlier).rows == {"a": ran(5)}


def test_a_row_that_came_back_without_a_run_holds_its_value_of_production(tmp_path: Path) -> None:
    """As in every script that reads the list (ADR-3245 point 3): the nightly measuring run writes the value into the
    CSV file with its old time, and without that the row would hold no run for good."""
    made = Times(tmp_path)
    base = made.held()
    old = base["a"]
    beside = made.file.with_name(TIMES.production)
    assert TIMES.production == times.PRODUCTION

    def value(ms: str, moment: str, until: str = "") -> None:
        beside.write_text(f"endpoint,duration_ms,measured_at\na,{ms},{moment}{until}\n", encoding="utf-8")

    without = {name: row for name, row in base.items() if name != "a"}
    entries.write(TIMES, made.file, base, without, at(5))
    value(*old[:2])
    assert "a" not in made.held()  # gone is gone, whatever the values of production say
    folder = entries.folder(made.file)
    (folder / file(6)).write_text(text(TIMES, a=(*TIMES.never[:-1], entries.NEW)), encoding="utf-8")
    assert made.held() == base
    assert times.read(times.list_text(made.file)) == times.held_in(made.file)
    value(old[0], old[1].replace(".000Z", "+00:00"), f",{UNTIL}")  # one time in two forms, and no ignore of its own
    assert made.held() == base
    for ms, moment in (("5.1", old[1]), (old[0], ran(1)[0])):
        value(ms, moment)
        assert made.held()["a"] == TIMES.never
    beside.unlink()
    assert made.held()["a"] == TIMES.never
    # an ignored time and a run count as in every other row, and no entry the row needs is tidied away
    value(*old[:2])
    made.ignore("a", UNTIL, 7)
    assert made.held()["a"] == (*old[:2], UNTIL)
    kept = entries.held(made.file)
    assert entries.superseded(TIMES, base, kept, production={"a": old}) == []
    made.renew("a", 10)
    assert made.held()["a"][:2] == ("7.0", times.written(at(10)))
    beside.write_text('"', encoding="utf-8")
    with pytest.raises(ValueError, match="no readable CSV of endpoint rows"):
        made.held()


def test_a_row_of_a_wrong_clock_in_the_list_file_goes_for_good(tmp_path: Path) -> None:
    place, base = tmp_path / "list.csv", {"a": ran(10**6)}
    entries.write(TESTS, place, base, {"a": ran(5)}, at(6))
    assert entries.merged(TESTS, base, entries.held(place)).rows["a"] == ran(5)
    entries.write(TESTS, place, base, {}, at(8))
    assert not entries.merged(TESTS, base, entries.held(place)).rows
    entries.write(TESTS, place, base, {"a": ran(9)}, at(10))
    assert entries.merged(TESTS, base, entries.held(place)).rows["a"] == ran(9)


@pytest.mark.parametrize("value", ["slow", "nan"])
def test_a_duration_that_is_no_number_is_the_worst_and_refused(tmp_path: Path, value: str) -> None:
    moment = "2026-12-24T08:01:00.000Z"
    lines = [text(TIMES, a=(ms, moment, "")) for ms in (value, "9999.0")]
    files = {file(2, str(number) * 8): line for number, line in enumerate(lines)}
    assert entries.merged(TIMES, {}, files).rows["a"][0] == value
    with pytest.raises(ValueError, match="a: an entry holds a value of another form"):
        times.with_entries({}, files)


def test_new_rows_come_and_others_go(tmp_path: Path) -> None:
    place = tmp_path / "list.csv"
    base = {"a": ran(0), "b": ran(0)}

    def write(minutes: float, rows: dict[str, tuple[str, ...]]) -> None:
        entries.write(TESTS, place, base, rows, at(minutes))
        assert entries.merged(TESTS, base, entries.held(place)).rows == rows

    write(1, {"a": ran(0), "c": TESTS.never})
    write(2, {"a": ran(0), "c": ran(2)})
    write(3, {"b": ran(3), "c": ran(2)})  # one that went comes back with a run of its own
    write(4, {"b": ran(3), "c": (*TESTS.never[:-1], UNTIL)})  # a row that loses its run
    write(5, {"b": ran(1), "c": TESTS.never})  # or gets an older one
    before = entries.held(place)
    write(6, {"b": ran(1), "c": TESTS.never})
    assert entries.held(place) == before


def test_a_name_comes_and_goes_with_an_entry_alone(made: List) -> None:
    """So whoever compares the names of a list with its inventory reads the entries as well."""
    before, base = made.file.read_bytes(), made.held()
    rows = {name: row for name, row in base.items() if name != "a"} | {"new": made.form.never}
    entries.write(made.form, made.file, base, rows, at(5))
    assert made.file.read_bytes() == before
    assert sorted(made.held()) == sorted({*made.rows, "new"} - {"a"})


def test_a_call_removes_a_few_files_no_row_needs(tmp_path: Path) -> None:
    place = tmp_path / "list.csv"
    folder = entries.folder(place)
    folder.mkdir()
    for number in range(30):
        (folder / file(number)).write_text(text(TESTS, a=ran(number)), encoding="utf-8")
    entries.write(TESTS, place, {}, {"a": ran(40)}, at(40))
    assert len(entries.held(place)) == 31 - entries.TIDIED
    assert file(0) not in entries.held(place)
    kept = len(entries.held(place))
    long = "x" * entries.PIECES  # git could take such a file for a renamed one (module docstring)
    for minutes in (41, 42, 43, 44):
        entries.write(TESTS, place, {}, {"a": ran(40), long: ran(minutes)}, at(minutes))
    assert len(entries.held(place)) == kept - 20 + 4


def test_every_name_of_the_two_lists_keeps_its_line_short() -> None:
    """Else its entries would be removed by nobody; that is so only while a row with a very long name is ignored."""
    for form, module, path in ((TESTS, results, results.RESULTS), (TIMES, times, times.FILE)):
        rows = module.held(path) if module is results else times.values_of(times.held_in(path).values())
        longest = max(len(text(form, **{name: (*values[:-1], "")}).encode()) for name, values in rows.items())
        assert longest < entries.PIECES


def test_the_csv_text_of_a_list_with_its_entries() -> None:
    header = ",".join(TESTS.header) + "\n"
    old = header + "a,2026-12-24T08:00:00Z,1.000,4,pass\n\nb,1\nc,0,0,,,\nc,0,0,,,\nd,0,0,,,\n"
    assert entries.merged_text(TESTS, old, {}) == old
    found = entries.merged_text(TESTS, old, {file(1): text(TESTS, a=ran(1), b=ran(1))})
    run = ",".join(ran(1))
    assert found == header + f"d,0,0,,,\na,{run}\nb,{run}\nc,0,0,,,\nc,0,0,,,\n"


def test_the_csv_text_of_a_list_keeps_the_columns_no_entry_has() -> None:
    header = ",".join((*TIMES.header, *TIMES.fixed)) + "\n"
    old = header + 'a,0,0,,900,"It waits, long."\nb,0,0,\nc,0,0,,500,\n'
    run = ("7.0", "2026-12-24T09:00:00.000Z", "")
    found = entries.merged_text(TIMES, old, {file(120): text(TIMES, a=run, d=run)})
    line = ",".join(run)
    # a row from before the columns and one only an entry has get them empty
    assert found == header + f'b,0,0,,,\nc,0,0,,500,\na,{line},900,"It waits, long."\nd,{line},,\n'
    assert entries.rows_in(TIMES, old) == dict.fromkeys("abc", ("0", "0", ""))


def test_an_entry_and_a_row_from_before_the_columns_below_the_header_with_them() -> None:
    """The row is one of the list: its newer run and its ignored time stay, as in a list without the columns. Its runs
    are over the default maximum, which judges a row without one, so none of them takes the ignored time back."""
    header = ",".join((*TIMES.header, *TIMES.fixed)) + "\n"
    newer, until = "2026-12-24T11:00:00.000Z", "2027-01-02T00:00:00Z"
    entry = {file(120): text(TIMES, **dict.fromkeys("ab", ("650.0", "2026-12-24T09:00:00.000Z", "")))}
    old = f"a,670.0,{newer},{until}\nb,670.0,2026-12-23T09:00:00.000Z,{until}\nc,0,0\nd,0,0,,500\n"
    rows = f"c,0,0,,,\na,670.0,{newer},{until},,\nb,650.0,2026-12-24T09:00:00.000Z,{until},,\nd,0,0,,500\n"
    assert entries.merged_text(TIMES, header + old, entry) == header + rows  # five fields are none of a row


def test_the_hub_has_the_same_file() -> None:
    """The checks run without the hub's code and the hub without the scripts (module docstring)."""
    copies = [ROOT / "scripts" / "list_entries.py", ROOT / "src" / "agent_hub" / "pulls" / "list_entries.py"]
    assert copies[0].read_bytes() == copies[1].read_bytes()


# The options of the scripts that change the file.


def test_the_list_is_shown_folded_and_given_its_new_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for made, main in (
        (Tests(tmp_path / "tests"), results.main),
        (Times(tmp_path / "times"), times.main),
    ):
        made.renew("a", 10)
        now = at(60)
        rows = {**made.held(), "new": (*made.form.never[:-1], entries.NEW)}
        lines = entries.text_of(made.form, MARK, {"new": rows["new"]})
        (entries.folder(made.file) / file(12)).write_text(lines, encoding="utf-8")
        before = made.file.read_text(encoding="utf-8")

        def call(*option: str, made: List = made, main: Any = main, now: datetime = now) -> int:
            return int(main([*option, "--file", str(made.file)], now=now))

        capsys.readouterr()
        assert call("--show") == 0
        shown = capsys.readouterr().out
        assert made.file.read_text(encoding="utf-8") == before
        assert call("--new") == 0
        added = set(made.file.read_text(encoding="utf-8").splitlines()) - set(before.splitlines())
        assert added == {",".join(("new", *made.form.never, *made.fixed))}
        with_new = made.file.read_text(encoding="utf-8")
        earlier = tmp_path / "before.csv"
        earlier.write_text(shown, encoding="utf-8")
        assert call("--fold", str(earlier)) == 0
        assert made.file.read_text(encoding="utf-8") == with_new  # an entry of another call stays one
        earlier.write_text(shown.splitlines()[0] + "\n", encoding="utf-8")
        assert call("--fold", str(earlier)) == 0  # every row is another one than in a list without any
        assert made.file.read_text(encoding="utf-8") == shown
        assert made.held()["new"] == made.form.never
        assert made.time("a") == at(10)
        made.renew("b", 50)
        earlier.write_text(shown, encoding="utf-8")
        assert call("--fold", str(earlier)) == 0
        changed = set(made.file.read_text(encoding="utf-8").splitlines()) - set(shown.splitlines())
        assert [line.split(",")[0] for line in changed] == ["b"]


def test_the_measuring_run_folds_the_rows_it_entered() -> None:
    """The hub takes over the lines of the files a measuring run changed, never an entry (ADR-2852)."""
    lists = json.loads((ROOT / ".agent" / "measuring.json").read_text(encoding="utf-8"))["lists"]
    setup = (ROOT / "scripts" / "measuring_setup.sh").read_text(encoding="utf-8")
    for name, script in (("test-results", "last_test_results"), ("response-times", "response_times")):
        assert f'python3 scripts/{script}.py --show > "$before" && {{' in lists[name]["enter"]
        assert f'python3 scripts/{script}.py --fold "$before" && exit $code' in lists[name]["enter"]
        assert f"  python3 scripts/{script}.py --new\n" in setup


def test_a_log_is_entered_as_one_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made = Times(tmp_path)
    monkeypatch.setattr(times, "endpoints", lambda *_: list(made.rows))
    line = "2026-12-24T09:00:00.000Z hub.request method=GET route=/a status=200 ms=3.0"
    before = made.file.read_bytes()
    counts = {"a": times.Count("a", 1, 0, at(60))}
    monkeypatch.setattr(times, "fed", lambda _lines, _limits: ({"a": times.Row("a", "3.0", at(60))}, counts, 0))
    assert times.main(["--file", str(made.file)], stdin=io.StringIO(line)) == 0
    assert made.file.read_bytes() == before
    assert [entries.read(TIMES, name, content) for name, content in entries.held(made.file).items()] == [
        {"a": ("3.0", "2026-12-24T09:00:00.000Z", "")}
    ]


@pytest.mark.parametrize("folder", ["docs/platform/test-results", "docs/platform/measurements/response-times"])
def test_git_ignores_no_entry(tmp_path: Path, folder: str) -> None:
    """The Playwright reports lie in folders of the same name, `test-results/`, and those are ignored."""
    assert (ROOT / folder).is_dir()
    git(tmp_path, "init", "-q", "--template=")
    (tmp_path / ".gitignore").write_text((ROOT / ".gitignore").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / folder).mkdir(parents=True)
    (tmp_path / folder / "20261227T080000Z-0a1b2c3d.csv").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "--all")
    assert git(tmp_path, "ls-files", folder) == f"{folder}/20261227T080000Z-0a1b2c3d.csv"
