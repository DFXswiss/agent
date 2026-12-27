"""U-HUB-review-carry without PostgreSQL (ADR-2930): `agent_hub.pulls.own_change` decides whether the own change of a
pull request is the same at two of its heads. Every difference it does not know makes the review lapse."""

from __future__ import annotations

import importlib.util
import itertools
import random
import sys
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.pulls import list_entries, lists, own_change
from agent_hub.pulls.own_change import Difference, Entries, Entry, File
from tests.platform.conftest import REPO_ROOT

HEADER = "test,last_run,duration_seconds,cpu_cores,result,ignored_until"
CODE = "@@ -1,3 +1,3 @@ def one():\n a\n-b\n+c\n d"


def places(old_base: str | None, reviewed: str | None, new_base: str | None, head: str | None) -> Entries:
    """The entries of a file by its contents, each a plain file."""

    def entry(content: str | None) -> Entry | None:
        return None if content is None else ("100644", content)

    return entry(old_base), entry(reviewed), entry(new_base), entry(head)


SAME = places("1", "2", "1", "2")


def difference(before: list[File], after: list[File], found: Entries = SAME) -> Difference:
    return own_change.difference(before, after, {file.name: found for file in own_change.common(before, after)})


def rows(*lines: str) -> str:
    return "\n\n".join((HEADER, *lines)) + "\n"


def run(name: str, day: int, result: str = "pass") -> str:
    return f"{name},2026-12-{day:02d}T10:00:00Z,1.000,1,{result},"


def code(
    patch: str | None = CODE, name: str = "src/a.py", status: str = "modified", previous: str | None = None
) -> File:
    return File(name, status, previous, patch)


@pytest.mark.parametrize(
    ("before", "after", "changed"),
    [
        (code(), code(CODE.replace("@@ -1,3 +1,3 @@ def one():", "@@ -9,3 +12,3 @@ def two():")), ()),  # it moved
        (code(), code(status="added"), ("src/a.py",)),
        (code(None, status="renamed", previous="x"), code(None, status="renamed", previous="y"), ("src/a.py",)),
        (code(None, status="renamed", previous="x"), code(None, status="renamed", previous="x"), ()),
    ],
)
def test_a_file_is_the_same_by_its_patch(before: File, after: File, changed: tuple[str, ...]) -> None:
    assert difference([before], [after]) == Difference(changed, (), ())


@pytest.mark.parametrize(("old", "new"), [("+c", "+e"), ("+c", "+ c"), (" d", " other")])
def test_a_file_with_another_patch_is_left_to_its_automatic_merge(old: str, new: str) -> None:
    """Another line, an indentation or another context: whether both sides alone made it, only the texts say."""
    before, after = code(), code(CODE.replace(old, new))
    assert difference([before], [after]) == Difference((), (), (), ("src/a.py",))
    added = [code(file.patch, status="added") for file in (before, after)]
    assert difference([added[0]], [added[1]]).changed == ("src/a.py",)  # the base has no text to merge


def test_a_file_more_or_less_is_another_change() -> None:
    one, two = code(), code(name="src/b.py")
    assert difference([one], [one, two]).changed == ("src/b.py",)
    assert difference([one, two], [two]).changed == ("src/a.py",)
    assert difference([one, two], [two, one]).changed == ()
    assert own_change.difference([one], [one], {}).changed == ("src/a.py",)  # nobody read what it holds


def test_a_file_without_a_patch_is_the_same_only_by_its_contents() -> None:
    for file in (code(None), code(None, status="renamed", previous="x")):
        assert difference([file], [file]).changed == ()
        assert difference([file], [file], places("1", "2", "1", "3")).changed == ("src/a.py",)
        assert difference([file], [file], places("1", "2", "3", "2")).changed == ("src/a.py",)
        assert difference([file], [code(None, status="added")]).changed == ("src/a.py",)
    added = code(None, status="added")
    assert difference([added], [added], places(None, "2", None, "2")).changed == ()


@pytest.mark.parametrize(
    "modes", [("100644", "100644", "100644", "100755"), ("100644", "100644", "100755", "100644")], ids=["head", "base"]
)
def test_another_mode_is_another_change_although_the_patch_is_the_same(modes: tuple[str, ...]) -> None:
    one, two, three, four = modes
    found: Entries = ((one, "1"), (two, "2"), (three, "1"), (four, "2"))
    assert difference([code()], [code()], found).changed == ("src/a.py",)
    kept: Entries = (("100644", "1"), ("100755", "2"), ("100644", "3"), ("100755", "4"))
    assert difference([code()], [code()], kept).changed == ()


OLD, NEW = places("1", "2", "1", "2"), places("1", "2", "3", "4")
"""The base branch did not change the file, and it did."""


def test_where_the_base_changed_the_file_too_the_place_of_the_patch_is_left_to_judge() -> None:
    moved = code(CODE.replace("@@ -1,3 +1,3 @@", "@@ -9,3 +9,3 @@"))
    assert difference([code()], [moved], OLD) == Difference((), (), ())
    assert difference([code()], [moved], NEW) == Difference((), (), (moved,))
    # the lines of a conflict that keeps both sides are another change, in a Markdown file as in any other
    for name in ("src/a.py", "docs/a.md"):
        before = code("@@ -1,2 +1,3 @@\n - one\n+- own\n - end", name)
        after = code("@@ -1,3 +1,4 @@\n - one\n - theirs\n+- own\n - end", name)
        assert difference([before], [after], NEW).merged == (name,)
        assert not own_change.automatic(
            "- one\n- end\n", "- one\n- own\n- end\n", "- one\n- theirs\n- end\n", "- one\n- theirs\n- own\n- end\n"
        )


@pytest.mark.parametrize(
    ("base", "placed"),
    [
        ("x\na\nb\nd\ny", True),
        ("new\nx\na\nb\nd\ny\nnew", True),
        ("x\na\nb\nd\na\nb\nd\ny", False),  # two places look the same: the merge may have taken the other one
        ("x\na\nb\nother\nd\ny", False),
        ("", False),
    ],
)
def test_a_patch_has_a_place_only_where_its_old_lines_stand_once(base: str, placed: bool) -> None:
    assert own_change.placed(code(), base, base) is placed
    assert own_change.placed(code(), "x\na\nb\nd\ny", base) is placed
    assert own_change.placed(code(), base, "x\na\nb\nd\ny") is placed


@pytest.mark.parametrize(
    ("new", "stays"),
    [
        ("top\na\nb\nd\n}\n}\nend", True),
        ("new\ntop\na\nb\nd\n}\n}\nend\nmore\n}", True),
        ("top\nnew\na\nb\nd\n}\n}\nend", False),  # develop changed a line beside it
        ("top\na\nb\nd\n}\nnew\n}\nend", False),  # before a line that stands only once
        ("end\ntop\na\nb\nd\n}\n}", False),  # what stood below stands above
        ("top\na\ntheirs\nd\n}\n}\na\nb\nd\nend", False),  # develop changed the place, the same lines came new below
        ("top\n}\n}\nend\na\nb\nd", False),  # it moved
        ("a\nb\nd\ntop\n}\n}\nend", False),
        ("top\na\ntheirs\nd\n# copy\na\nb\nd\n}\n}\nend", False),  # develop changed the place, a copy came right below
        ("top\na\nb\nd\n# copy\na\ntheirs\nd\n}\n}\nend", False),  # or right above
    ],
)
def test_the_place_of_a_patch_stays_between_the_same_lines(new: str, stays: bool) -> None:
    old = "top\na\nb\nd\n}\n}\nend"
    assert own_change.placed(code(), old, new) is stays
    assert own_change.placed(code(), new, old) is stays


def test_a_change_moved_by_hand_into_a_copy_of_its_block_is_another_change() -> None:
    """The base branch changes the reviewed setting and appends a section with a copy of the old block: Git names a
    conflict, and a resolution may put the reviewed change into the copy. Its patch is the reviewed one."""
    block = ["policy:", "  a: 1", "  b: 2", "  mode: loose", "  c: 3", "  d: 4", "  e: 5"]
    patch = "@@ -1,7 +1,7 @@\n" + "\n".join(
        f"-{line}\n+  mode: strict" if "mode" in line else f" {line}" for line in block
    )
    old = "\n".join(block)
    theirs = old.replace("loose", "off")
    for copy in (f"{theirs}\n{old}", f"{theirs}\n\n# B\n{old}", f"{old}\n\n# B\n{theirs}"):
        assert not own_change.placed(code(patch), old, copy)
        assert not own_change.placed(code(patch), f"# A\n{old}\n# end", f"# A\n{copy}\n# end")
    assert own_change.placed(code(patch), f"# A\n{old}\n# end", f"# A\n{old}\n# end\n\n# B\nother: 1\n")


def test_sections_told_apart_only_by_signs_are_two_places() -> None:
    """The base branch changes the setting of one section and gives another one the old value: the reviewed change of
    the first fits the second as well, and nothing but separators and a wildcard stands between them."""

    def text(admin: str, other: str) -> str:
        block = "#\n##\n###\nmode={}\n###\n##\n#\n"
        return "[admin]\n" + block.format(admin) + "[*]\n" + block.format(other)

    patch = code("@@ -2,7 +2,7 @@\n #\n ##\n ###\n-mode=1\n+mode=2\n ###\n ##\n #")
    assert not own_change.placed(patch, text("1", "3"), text("4", "1"))
    assert own_change.placed(patch, text("1", "3"), text("1", "4"))


def test_a_line_between_closing_brackets_keeps_its_block() -> None:
    """The base branch adds a line to the reviewed block and appends another block nested the same way: the added line
    fits between the closing brackets of the new block alone."""
    guests, admins = (f"{name}\n(\n{{\n[\n{name} member\n]\n}}\n)\n" for name in ("guests", "admins"))
    patch = code("@@ -6,3 +6,4 @@\n ]\n }\n+root\n )")
    for changed in ("]\nX\n}\n)", "]\n}\nX\n)", "X\n]\n}\n)"):
        assert not own_change.placed(patch, guests, guests.replace("]\n}\n)", changed) + admins)
    assert own_change.placed(patch, guests + "end\n", "X\n" + guests + "end\n")


def test_a_place_a_shortest_diff_puts_elsewhere_is_not_certain() -> None:
    """The base branch reverses the lines around the reviewed block, starts a new section before it and gives the first
    one its setting: the block and the lines beside it are untouched, but a shorter diff finds it in the first one."""
    lines = [f"# {number}" for number in range(1, 21)]
    block = ["#begin", "#a", "#b", "#c", "mode=1", "#d", "#e", "#f", "#end"]
    patch = code("@@ -23,7 +23,7 @@\n #a\n #b\n #c\n-mode=1\n+mode=2\n #d\n #e\n #f")
    old = "\n".join(["[admin]", *lines[::-1], *block, *lines])
    new = "\n".join(["[admin]", "mode=1", *lines, "[guest]", *block, *lines[::-1]])
    assert own_change.placed(patch, old, old)
    assert not own_change.placed(patch, old, new)


def test_a_file_the_base_changed_too_much_has_no_certain_place() -> None:
    old = "top\na\nb\nd\nend"
    for more, certain in ((own_change.MAX_EDITS, True), (own_change.MAX_EDITS + 1, False)):
        assert own_change.placed(code(), old, "new\n" * more + old) is certain


def test_every_hunk_of_a_patch_needs_its_place() -> None:
    two = code(CODE + "\n@@ -9,2 +9,3 @@\n x\n+new\n y\n\\ No newline at end of file")
    once, twice = "a\nb\nd\nx\ny", "a\nb\nd\nx\ny\nx\ny"
    assert own_change.placed(two, once, once)
    assert not own_change.placed(two, once, twice)
    assert not own_change.placed(code("@@ -0,0 +1 @@\n+new"), "text", "text")  # it names no line of the base
    assert not own_change.placed(code(None), once, once)


@pytest.mark.parametrize("name", ["src/a.py", "docs/any/list.csv"])
def test_a_link_is_the_same_only_by_its_content(name: str) -> None:
    """GitHub answers the text of the file a link names, so the rows and lines of a link prove nothing."""
    link = "120000"
    same: Entries = ((link, "1"), (link, "2"), (link, "1"), (link, "2"))
    other: Entries = ((link, "1"), (link, "1"), (link, "1"), (link, "2"))
    file = code(name=name)
    assert difference([file], [file], same) == Difference((), (), ())
    assert difference([file], [file], other) == Difference((name,), (), ())
    assert difference([], [file], other) == Difference((name,), (), ())


def test_every_csv_file_is_left_to_its_rows() -> None:
    """Whatever its path is called: the lists of every repository, and any other CSV file."""
    named = {path for paths in (*lists.PATHS.values(), lists.DEFAULT) for path in paths.values()}
    for name in (*sorted(named), "docs/platform/measurements/production-values.csv", "Any.CSV"):
        before, after = code(name=name), code(CODE.replace("+c", "+e"), name)
        assert difference([before], [after]) == Difference((), (name,), ())
        assert difference([before], []) == Difference((), (name,), ())  # the base brought every row
        assert difference([], [after]) == Difference((), (name,), ())
        run: Entries = (("100644", "1"), ("100644", "1"), ("100644", "1"), ("100755", "1"))
        assert difference([], [code(None, name)], run) == Difference((name,), (), ())  # its mode is no row
        assert difference([before], [], run) == Difference((name,), (), ())
        assert difference([], [code(name=name, status="added")]).changed == (name,)
        assert difference([before], [before]) == Difference((), (), ())
    moved = File("new.csv", "renamed", "old.csv", CODE)
    assert not own_change.is_list(moved)  # it has no one name to read its rows by
    assert not own_change.is_list(code(name="src/csv.py"))


def test_an_entry_both_removed_is_no_change() -> None:
    """The reviewed change removed an entry no row needs any more, and so did the base before the merge of it."""
    end = "20261227T080000Z-0011aabb.csv"
    assert own_change.ENTRY.pattern.endswith("/" + list_entries.FILE.pattern.replace("(", "").replace(")", ""))
    for folder in ("docs/test-results", "docs/platform/measurements/response-times"):
        entry = code(name=f"{folder}/{end}", status="removed")
        assert own_change.is_entry(entry.name)
        assert difference([entry], []) == Difference((), (), (), removed=(entry.name,))  # the caller looks at the base
        assert difference([], [entry]) == Difference((entry.name,), (), ())
        added = code(name=entry.name, status="added")
        assert difference([added], []) == Difference((entry.name,), (), ())
    for name in ("docs/test-results/README.md", f"src/{end}", end):
        other = code(name=name, status="removed")
        assert difference([other], []) == Difference((other.name,), (), ())


BASE, OWN = rows(run("a", 1), run("b", 1)), rows(run("a", 10), run("b", 1))
"""The reviewed head renewed the row `a`."""


@pytest.mark.parametrize(
    ("new", "head", "kept"),
    [
        (rows(run("a", 1), run("b", 12)), rows(run("a", 10), run("b", 12)), True),  # both sides
        (rows(run("a", 1), run("b", 12)), rows(run("a", 10), run("b", 1)), False),  # develop's row reverted
        (rows(run("a", 1), run("b", 12)), rows(run("a", 1), run("b", 12)), False),  # the own row lost
        (rows(run("a", 20), run("b", 1)), rows(run("a", 20), run("b", 1)), True),  # both ran it: the newer one stays
        (rows(run("a", 20), run("b", 1)), OWN, False),  # the older one stays
        (rows(run("a", 5), run("b", 1)), OWN, True),
        (rows(run("a", 1), run("b", 1), run("c", 3)), rows(run("a", 10), run("b", 1), run("c", 3)), True),
        (rows(run("a", 1), run("b", 1), run("c", 3)), OWN, False),  # develop's new row lost
        (rows(run("b", 1)), OWN, True),  # develop removed the row the pull request renewed: no script decides it
        (BASE, rows(run("a", 10, "fail"), run("b", 1)), False),  # a row of neither side
        (BASE, rows(run("a", 10), run("a", 10), run("b", 1)), False),  # a row twice
        (BASE.replace("cpu_cores", "cores"), OWN, False),  # another header
        ("", OWN, False),
        (BASE, 'a,"', False),
    ],
)
def test_a_list_is_the_same_when_it_holds_both_sides(new: str, head: str, kept: bool) -> None:
    assert own_change.rows_kept(BASE, OWN, new, head) is kept


def test_of_a_row_both_sides_changed_none_stands_beside_a_time_that_does_not_read() -> None:
    bad = rows("a,soon,1.000,1,pass,", run("b", 1))
    other = rows(run("a", 5), run("b", 1))
    for head in (bad, other, BASE, rows(run("a", 6), run("b", 1))):
        assert not own_change.rows_kept(BASE, bad, other, head)  # nobody can tell which of the two is the newer one
    assert own_change.rows_kept(BASE, bad, BASE, bad)  # one side alone changed it
    never = rows("a,0,0,0,,", run("b", 1))
    assert own_change.rows_kept(never, OWN, never, OWN)


# ---------------------------------------------------------------------------------- the automatic merge of a file

BEFORE = "one\ntwo\nthree\nfour\nfive\n"
MINE = BEFORE.replace("two", "two own")


@pytest.mark.parametrize(
    ("theirs", "head", "kept"),
    [
        (BEFORE.replace("four", "four base"), "one\ntwo own\nthree\nfour base\nfive\n", True),
        ("top\n" + BEFORE + "end\n", "top\n" + MINE + "end\n", True),
        (MINE, MINE, True),  # both sides made the same change
        (BEFORE.replace("four", "four base"), "one\ntwo own\nthree\nfour base\nfive\nby hand\n", False),
        (BEFORE.replace("four", "four base"), MINE, False),  # the change of the base is lost
        (BEFORE.replace("four", "four base"), BEFORE.replace("four", "four base"), False),  # the own one is
        (BEFORE.replace("two", "two base"), MINE, False),  # a conflict, resolved for one side
        (BEFORE.replace("two", "two base"), "one\ntwo own\ntwo base\nthree\nfour\nfive\n", False),  # for both
        (BEFORE.replace("three", "three base"), "one\ntwo own\nthree base\nfour\nfive\n", False),  # line by line
        (BEFORE.replace("four", "four base"), "one\ntwo own\nthree\nfour base\nfive", False),  # the last line feed
        ("", MINE, False),
    ],
)
def test_a_file_both_sides_changed_is_the_automatic_merge_or_another_change(theirs: str, head: str, kept: bool) -> None:
    assert own_change.automatic(BEFORE, MINE, theirs, head) is kept


def test_lines_that_repeat_prove_no_merge() -> None:
    """Between the two changes stand only blank lines and lines that stand twice, so a merge may match either."""
    for between in ("\n", "}\n"):
        old = f"one\n{between}two\nend\n{between}"
        merged = old.replace("one", "one own").replace("two", "two base")
        assert not own_change.automatic(old, old.replace("one", "one own"), old.replace("two", "two base"), merged)
    sure = "one\nbetween\ntwo\n"
    merged = "one own\nbetween\ntwo base\n"
    assert own_change.automatic(sure, sure.replace("one", "one own"), sure.replace("two", "two base"), merged)


def test_a_side_with_too_many_changed_lines_proves_no_merge() -> None:
    for more, kept in ((own_change.MAX_EDITS, True), (own_change.MAX_EDITS + 1, False)):
        assert own_change.automatic(BEFORE, MINE, BEFORE + "new\n" * more, MINE + "new\n" * more) is kept


# ------------------------------------------------------------------------------ the rows as the scripts resolve them


def script(name: str) -> Any:
    """A script of the repository as a module."""
    spec = importlib.util.spec_from_file_location(f"{name}_of_own_change", REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


UNTILS = ("", "", "2027-01-03T00:00:00Z", "2027-01-10T00:00:00Z")
LATEST = datetime(2027, 1, 1, tzinfo=UTC)


def conflict(mine: str, old: str, base: str) -> str:
    """The list as a merge that shows the common ancestor leaves it, every line in the conflict."""
    return f"<<<<<<< own\n{mine}||||||| ancestor\n{old}=======\n{base}>>>>>>> develop\n"


def sides(rng: random.Random, header: str, line: Any, names: tuple[str, ...]) -> tuple[str, str, str]:
    """The list of the ancestor, the own side and the base: each side renews a row, sets its time or leaves it."""
    old = {
        name: [f"2026-12-{rng.randint(1, 5):02d}T10:00:00Z", rng.random() < 0.5, rng.choice(UNTILS)] for name in names
    }
    made = [old]
    for _ in range(2):
        side = {name: list(row) for name, row in old.items()}
        for row in side.values():
            if rng.random() < 0.6:
                row[:2] = [f"2026-12-{rng.randint(6, 9):02d}T10:00:00Z", rng.random() < 0.5]
            if rng.random() < 0.4:
                row[2] = rng.choice(UNTILS)
        made.append(side)
    texts = ["\n\n".join([header, *(line(name, *row) for name, row in side.items())]) + "\n" for side in made]
    return texts[0], texts[1], texts[2]


@pytest.mark.parametrize("name", ["last_test_results", "response_times"])
def test_a_list_is_kept_exactly_as_its_script_resolves_the_conflict(name: str) -> None:
    """Both scripts of `--resolve`: what they make of a conflict keeps the review, and a row changed after it, or the
    whole row of one side where they mix both, does not."""
    module, rng, names = script(name), random.Random(2930), ("GET /v1/a", "GET /v1/b", "GET /v1/c")
    seen = set()

    def test_line(row: str, at: str, good: bool, until: str) -> str:
        return f"{row},{at},1.000,1,{'pass' if good else 'fail'},{until}"

    def time_line(row: str, at: str, good: bool, until: str) -> str:
        return f"{row},{'20.0' if good else '120.0'},{at.replace('Z', '.000Z')},{until}"

    results = name == "last_test_results"
    for _ in range(300):
        header = HEADER if results else ",".join(module.HEADER)
        old, own, new = sides(rng, header, test_line if results else time_line, names)
        text = conflict(own, old, new)
        found = module.resolved(text, names, LATEST) if results else module.resolved(text, names)
        head = module.text_of(found)
        assert own_change.rows_kept(old, own, new, head), text
        for side in (own, new):
            kept = own_change.rows_kept(old, own, new, side)
            assert kept is (own_change._table(side) == own_change._table(head)), text
            seen.add(kept)
        other = head.replace(",20.0,", ",21.0,").replace(",120.0,", ",121.0,").replace(",1.000,", ",2.000,")
        assert not own_change.rows_kept(old, own, new, other)
    assert seen == {True, False}


def test_a_list_with_both_rows_of_a_conflict_or_without_its_header_first_is_another_change() -> None:
    """The new head has no say in how it is judged: the older pass beside the newer failure hides the failure."""
    old, own, new = (
        rows(run("a", day, result), run("b", 1)) for day, result in ((1, "pass"), (10, "pass"), (12, "fail"))
    )
    assert own_change.rows_kept(old, own, new, new)
    both = rows(run("a", 12, "fail"), run("a", 10), run("b", 1))
    header, *lines = own.splitlines(keepends=True)
    for head in (both, "".join([lines[0], header, *lines[1:]]), "".join(lines), own):
        assert not own_change.rows_kept(old, own, new, head), head


def counts(requests: int, over: int, day: int) -> str:
    return f"endpoint,requests,over_100_ms,measured_at\nGET /v1/a,{requests},{over},2026-12-{day:02d}T10:00:00Z\n"


def test_counts_of_requests_keep_the_newer_one_and_of_one_time_either() -> None:
    """Of one time the script asks the list of measurements beside the counts, which this file does not name."""
    old, own = counts(2, 0, 1), counts(5, 1, 4)
    cases = {counts(3, 0, 5): (False, True), counts(3, 0, 3): (True, False), counts(9, 0, 4): (True, True)}
    for new, kept in cases.items():
        assert tuple(own_change.rows_kept(old, own, new, head) for head in (own, new)) == kept
        assert not own_change.rows_kept(old, own, new, old)


def test_counts_of_requests_have_no_time_they_are_ignored_until() -> None:
    """Their script refuses a value more, also an empty one, and the column."""
    old, own, new = counts(2, 0, 1), counts(5, 1, 4), counts(3, 0, 5)
    header, row = new.splitlines()
    for head in (f"{header}\n{row},\n", f"{header},ignored_until\n{row},\n", f"{header},ignored_until\n{row}\n"):
        assert not own_change.rows_kept(old, own, new, head), head


def measured(duration: str, day: str, until: str = "") -> str:
    return f"endpoint,duration_ms,measured_at,ignored_until\nGET /v1/a,{duration},{day}T10:00:00.000Z,{until}\n"


def test_a_time_without_milliseconds_is_the_same_time_as_one_with_them() -> None:
    """As the script reads and writes them: the slower one stays, with its time in milliseconds."""
    module = script("response_times")
    old, own, new = (
        measured(duration, "2026-12-04").replace(".000Z", fraction)
        for duration, fraction in (("1", ".000Z"), ("150", "Z"), ("20", ".000Z"))
    )
    for mine, theirs in ((own, new), (new, own), (old, new), (new, old)):
        head = module.text_of(module.resolved(conflict(mine, old, theirs), ("GET /v1/a",)))
        assert own_change.rows_kept(old, mine, theirs, head), (mine, theirs)
        assert not own_change.rows_kept(old, mine, theirs, old)
    assert not own_change.rows_kept(old, own, new, new)
    assert own_change.rows_kept(old, own, old, own.replace("T10:00:00Z", "T10:00:00.000Z"))
    zone = own.replace("T10:00:00Z", "T11:00:00+01:00")  # the same time in a form the script does not write
    assert not own_change.rows_kept(old, own, old, zone)


@pytest.mark.parametrize("fraction", [".0011Z", ".5Z", "+00:00"])
def test_of_two_measurements_none_stands_beside_a_time_of_another_form(fraction: str) -> None:
    old, new = measured("1", "2026-12-01"), measured("20", "2026-12-04")
    own = measured("150", "2026-12-04").replace(".000Z", fraction)
    for mine, theirs in ((own, new), (new, own)):
        assert not any(own_change.rows_kept(old, mine, theirs, head) for head in (old, own, new))
    assert own_change.rows_kept(old, own, old, own)  # one side alone changed it


@pytest.mark.parametrize(("duration", "day"), [("20", "2026-11-04"), ("5", "2026-12-01"), ("20", "2099-01-01")])
def test_a_measurement_set_back_stands_as_the_platform_or_the_script_merges_it(duration: str, day: str) -> None:
    """The platform's merge keeps the only side that measured, the script the newer row (ADR-2930)."""
    module = script("response_times")
    old, own = measured("20", "2026-12-01"), measured(duration, day)
    new = measured("20", "2026-12-01", "2027-01-02T00:00:00Z")
    for mine, theirs in ((own, new), (new, own)):
        head = module.text_of(module.resolved(conflict(mine, old, theirs), ("GET /v1/a",)))
        assert own_change.rows_kept(old, mine, theirs, own)
        assert own_change.rows_kept(old, mine, theirs, head)
        assert not own_change.rows_kept(old, mine, theirs, old)


TIMES_HEADER = "endpoint,duration_ms,measured_at,ignored_until"


def measurements(*lines: str) -> str:
    """A list of measurements of the endpoints /a, /b and so on."""
    named = (f"GET /{name},{line}" for name, line in zip("abc", lines, strict=False))
    return "\n".join([TIMES_HEADER, *named]) + "\n"


SLOW, BACK = "150,2026-12-02T10:00:00.000Z", "5,2026-12-01T10:00:00.000Z"
IGNORED = "2027-01-02T00:00:00Z"


@pytest.mark.parametrize(
    ("before", "mine", "theirs"),
    [
        ("20,2026-12-01T10:00:00Z,", "20,2026-12-01T10:00:00Z,", "20,2026-12-01T10:00:00Z,"),
        ("1,2026-12-01T10:00:00.000Z,", "2,2026-12-03T10:00:00.000Z,", "3,2026-12-04T10:00:00.000Z,"),
        ("1,2026-12-01T10:00:00.000Z,soon", "1,2026-12-01T10:00:00.000Z,soon", "1,2026-12-01T10:00:00.000Z,soon"),
    ],
    ids=["a time without milliseconds", "a row both sides measured", "an odd ignored_until"],
)
def test_a_measurement_set_back_stands_only_in_a_list_the_platform_merges(before: str, mine: str, theirs: str) -> None:
    """The platform merges a list as a whole or not at all, so one row it leaves to the script leaves it every row."""
    from agent_runner.github import merge_lists  # noqa: PLC0415 - the hub does not import the runner

    old, own = measurements(f"{SLOW},", before), measurements(f"{BACK},", mine)
    new, back = measurements(f"{SLOW},{IGNORED}", theirs), measurements(f"{BACK},", theirs)
    for one, two in ((own, new), (new, own)):
        assert merge_lists.merge(old.encode(), one.encode(), two.encode()) is None
        assert not own_change.rows_kept(old, one, two, back)


def test_a_list_is_never_the_result_of_the_platform_and_of_the_script_in_one() -> None:
    """Of two rows set back either both are, as the platform merges them, or none is, as the script does."""
    old = measurements(f"{SLOW},", f"{SLOW},")
    own, new = measurements(f"{BACK},", f"{BACK},"), measurements(f"{SLOW},{IGNORED}", f"{SLOW},{IGNORED}")
    for one, two in ((own, new), (new, own)):
        assert own_change.rows_kept(old, one, two, own)
        assert own_change.rows_kept(old, one, two, new)
        assert not own_change.rows_kept(old, one, two, measurements(f"{BACK},", f"{SLOW},{IGNORED}"))


def test_a_measurement_set_back_never_stands_beside_a_row_one_side_removed_and_the_other_renewed() -> None:
    """The platform leaves such a list to a person, so the row set back is the script's: the newer measurement."""
    from agent_runner.github import merge_lists  # noqa: PLC0415 - the hub does not import the runner

    old = measurements(f"{SLOW},", "1,2026-12-01T10:00:00.000Z,")
    own, new = measurements(f"{BACK},"), measurements(f"{SLOW},{IGNORED}", "2,2026-12-04T10:00:00.000Z,")
    for one, two in ((own, new), (new, own)):
        assert merge_lists.merge(old.encode(), one.encode(), two.encode()) is None
        assert not own_change.rows_kept(old, one, two, own)
        assert own_change.rows_kept(old, one, two, new)
        assert own_change.rows_kept(old, one, two, measurements(f"{SLOW},{IGNORED}"))


@pytest.mark.parametrize("change", ["\r\n", "blank", "quoted"])
def test_a_list_the_platform_does_not_read_is_left_to_the_script(change: str) -> None:
    old, new = measurements(f"{SLOW},"), measurements(f"{SLOW},{IGNORED}")
    own = measurements(f"{BACK},")
    assert own_change.rows_kept(old, own, new, own)
    if change == "blank":
        own = "\n" + own
    else:
        own = own.replace("\n", change) if change == "\r\n" else own.replace("endpoint,", '"endpoint",', 1)
    assert not own_change.rows_kept(old, own, new, own)


def test_a_duration_that_is_no_number_stands_where_one_side_alone_changed_the_row() -> None:
    old, own = measured("5", "2026-12-01"), measured("soon", "2026-12-02", "2027-01-02T00:00:00Z")
    for sides_ in ((own, old), (old, own)):
        assert own_change.rows_kept(old, *sides_, own)
        assert not own_change.rows_kept(old, *sides_, old)


def test_a_time_only_written_with_milliseconds_hides_no_slower_measurement() -> None:
    """The platform merges no list with a time without them, so the script decides: the slower one of the same time."""
    old = measured("150", "2026-12-01").replace(".000Z", "Z")
    own, new = measured("150", "2026-12-01"), measured("20", "2026-12-01")
    for mine, theirs in ((own, new), (new, own)):
        assert own_change.rows_kept(old, mine, theirs, own)
        assert not own_change.rows_kept(old, mine, theirs, new)


def test_only_a_list_the_scripts_write_may_leave_the_last_value_out_or_have_it_more() -> None:
    """Another file with a time and a result is compared row by row in full, with or without that column."""
    row = "a,2026-12-01T10:00:00Z,{}\n"
    old, own, new = ("id,last_run,result\n" + row.format(result) for result in ("old", "mine", "base"))
    assert own_change.rows_kept(old, own, new, own)
    assert not own_change.rows_kept(old, own, new, own.replace("mine", "mine,"))
    old, own, new = (text.replace("result\n", "result,ignored_until\n") for text in (old, own, new))
    assert own_change.rows_kept(old, own, new, own)
    assert not own_change.rows_kept(old, own, new, own.replace("mine", "mine,"))


def test_a_list_the_scripts_do_not_write_has_neither_its_shorter_rows_nor_its_times() -> None:
    """Only the whole header tells such a list: the name of the first column is a part of it."""
    row = "a,{},2026-12-01T10:00:00.00{}Z\n"
    old, own, new = ("id,duration_ms,measured_at\n" + row.format(at, at) for at in (1, 2, 3))
    assert own_change.rows_kept(old, own, new, new)
    for head in (new.replace(".003Z", ".003Z,"), new.replace(".003Z", ".003999Z")):
        assert not own_change.rows_kept(old, own, new, head), head


def test_only_the_lists_the_scripts_write_are_judged_by_the_clock() -> None:
    """In every other file a row only one side changed is its own, also one with a time ahead."""
    old = "id,last_run,result\nid,2025-01-01T00:00:00Z,pass\nb,2025-01-01T00:00:00Z,pass\n"
    own, new = old.replace("id,2025", "id,2099"), old.replace("b,2025", "b,2024")
    assert own_change.rows_kept(old, own, new, own.replace("b,2025", "b,2024"))
    for head in (own, new):
        assert not own_change.rows_kept(old, own, new, head), head


@pytest.mark.parametrize(
    "time", ["2026-12-05Z10:00:00.000Z", "2026-12-05 10:00:00.000Z", "20261205T100000Z", "2026-W49-6"]
)
def test_a_time_the_script_does_not_write_is_a_row_of_neither_side(time: str) -> None:
    old, own, new = measured("1", "2026-12-01"), measured("2", "2026-12-01"), measured("1", "2026-12-05")
    assert own_change.rows_kept(old, own, new, new)
    assert not own_change.rows_kept(old, own, new, new.replace("2026-12-05T10:00:00.000Z", time))


def test_no_side_stands_where_a_time_only_the_scripts_read_may_be_the_newer_one() -> None:
    """The scripts take a space for the `T`; the older run or faster measurement must not keep the reviews."""
    runs = [rows(run("a", day, result)) for day, result in ((1, "pass"), (10, "pass"), (12, "fail"))]
    times = [measured(duration, f"2026-12-{day}") for duration, day in (("1", "01"), ("5", "04"), ("150", "05"))]
    for old, own, newer in (runs, times):
        new = newer.replace("T10:", " 10:")
        for mine, theirs in ((own, new), (new, own)):
            assert not any(own_change.rows_kept(old, mine, theirs, head) for head in (old, own, new))
        assert own_change.rows_kept(old, old, new, new)  # one side alone changed it


@pytest.mark.parametrize("time", ["2099-01-01 00:00:00Z", "2099-01-01T00:00:00+00:00", "2099-01-01T00:00:00.5Z"])
def test_a_run_of_another_form_never_wins_against_a_row_the_other_side_only_ignored(time: str) -> None:
    old = rows(run("a", 1, "fail"))
    own, new = rows(f"a,{time},1.000,1,pass,"), rows(run("a", 1, "fail") + "2027-01-01T00:00:00Z")
    for mine, theirs in ((own, new), (new, own)):
        assert not any(own_change.rows_kept(old, mine, theirs, head) for head in (old, own, new))


def test_runs_whose_times_are_text_for_their_script_are_not_compared_as_times() -> None:
    """The script keeps the failure, whose text is the later one, although the passed run is the later one in time."""
    old, own = rows(run("a", 1)), rows("a,2026-12-02T09:00:00-05:00,1.000,1,pass,")
    new = rows("a,2026-12-02T10:00:00Z,1.000,1,fail,")
    assert not any(own_change.rows_kept(old, own, new, head) for head in (own, new))


def test_a_run_of_the_first_year_is_a_run_and_an_empty_time_is_none() -> None:
    """Only `0` says that a run was never made: nothing else lets a run ahead of the clock hide a failure."""
    from agent_runner.github import merge_lists  # noqa: PLC0415 - the hub does not import the runner

    old, own = rows(run("a", 1)), rows("a,2099-01-01T00:00:00Z,1.000,1,pass,")
    first, empty = (rows(f"a,{time},1.000,1,fail,") for time in ("0001-01-01T00:00:00Z", ""))
    merged = merge_lists.merge(old.encode(), own.encode(), first.encode())
    assert merged is not None
    assert own_change.rows_kept(old, own, first, merged.decode())
    for mine, theirs in ((own, first), (first, own)):
        assert own_change.rows_kept(old, mine, theirs, first)
        assert not own_change.rows_kept(old, mine, theirs, own)
    assert not any(own_change.rows_kept(old, own, empty, head) for head in (own, empty))


@pytest.mark.parametrize("values", ["nan,2026-12-05", "-1,2026-12-05", "soon,2026-12-05", "0,2026-12-05"])
def test_of_two_measurements_none_stands_beside_one_the_script_does_not_read(values: str) -> None:
    duration, day = values.split(",")
    old, own, new = measured("1", "2026-12-01"), measured("20", "2026-12-04"), measured(duration, day)
    for mine, theirs in ((own, new), (new, own)):
        assert not any(own_change.rows_kept(old, mine, theirs, head) for head in (old, own, new))


def test_the_form_of_a_run_is_the_one_of_its_script() -> None:
    assert script("last_test_results").TIME_FORM.pattern == own_change.RUN_TIME.pattern


def test_of_two_equal_measurements_of_one_time_the_one_of_the_base_stays() -> None:
    module = script("response_times")
    old, new = measured("1", "2026-12-01"), measured("20", "2026-12-04")
    own = measured("20.0", "2026-12-04", "2027-01-02T00:00:00Z")
    head = module.text_of(module.resolved(conflict(own, old, new), ("GET /v1/a",)))
    assert own_change.rows_kept(old, own, new, head)
    assert not own_change.rows_kept(old, own, new, own)


def test_a_run_one_side_renamed_and_the_other_renewed_is_never_there_twice() -> None:
    old, own = rows(run("a", 1), run("b", 1)), rows(run("c", 1), run("b", 1))
    new = rows(run("a", 12, "fail"), run("b", 1))
    both = rows(run("a", 12, "fail"), run("b", 1), run("c", 1))
    for mine, theirs in ((own, new), (new, own)):
        assert own_change.rows_kept(old, mine, theirs, own)
        assert not own_change.rows_kept(old, mine, theirs, both)
        assert not own_change.rows_kept(old, mine, theirs, new)


def test_measurements_of_a_wrong_clock_or_without_a_number() -> None:
    """Cases the platform leaves to a person: a time ahead gives way to a real one, and beside a duration that is no
    number neither row stands."""
    old, own, ahead = measured("1", "2026-12-01"), measured("5", "2026-12-04"), measured("9", "2099-12-05")
    for sides_ in ((own, ahead), (ahead, own)):
        assert own_change.rows_kept(old, *sides_, own)
        assert not own_change.rows_kept(old, *sides_, ahead)
    ignored, unread = measured("5", "2026-12-04", "2027-01-02T00:00:00Z"), measured("x", "2026-12-05")
    for head in (ignored, unread, measured("x", "2026-12-05", "2027-01-02T00:00:00Z")):
        assert not own_change.rows_kept(old, ignored, unread, head)
    for unread in ("x", "nan"):  # of one time nobody can tell the slower one
        same = measured("7", "2026-12-04"), measured(unread, "2026-12-04")
        assert not any(own_change.rows_kept(old, *same, head) for head in same)


def test_a_run_named_like_the_header_is_a_row_like_every_other() -> None:
    old, own, new = (rows(run("test", day, result)) for day, result in ((1, "pass"), (10, "pass"), (12, "fail")))
    assert own_change.rows_kept(old, own, new, new)
    for head in (own, rows(run("test", 12, "fail"), run("test", 10))):
        assert not own_change.rows_kept(old, own, new, head), head


@pytest.mark.parametrize("change", ["\n{}", "\r\n{}", "crlf"])
def test_a_blank_first_line_or_a_carriage_return_of_neither_side_is_another_change(change: str) -> None:
    old, own, new = (rows(run("a", day), run("b", 1)) for day in (1, 10, 12))
    head = new.replace("\n", "\r\n") if change == "crlf" else change.format(new)
    assert not own_change.rows_kept(old, own, new, head)
    assert own_change.rows_kept(old, own, head, head)  # the base has it itself


def test_a_row_one_side_removed_is_gone_only_while_the_other_left_it() -> None:
    base, own = rows(run("a", 1), run("b", 1)), rows(run("b", 1))
    assert own_change.rows_kept(base, own, base, own)
    assert not own_change.rows_kept(base, own, base, base)
    renewed = rows(run("a", 5), run("b", 1))
    assert all(own_change.rows_kept(base, own, renewed, head) for head in (own, renewed))  # no script decides it
    assert not own_change.rows_kept(base, own, renewed, base)


VALUES = "path,limit\n/a,1\n/b,1\n"
TWICE = "path,run,limit\na,1,5\na,2,5\nb,1,5\n"
"""A row is named by its first two columns."""
SPREAD = 'path,note\n/a,"one\ntwo\nthree"\n'
MIXED = SPREAD.replace("one", "own").replace("three", "base")
"""A value over three lines, and what an automatic merge makes of a change in its first and one in its last."""
COUNTED = "kind,limit\na,1\na,1\nb,2\n"
"""A row stands there twice."""


@pytest.mark.parametrize(
    ("old", "own", "new", "head", "kept"),
    [
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("a,1", "a,3"), VALUES.replace("a,1", "a,2"), True),
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("a,1", "a,3"), VALUES.replace("a,1", "a,3"), True),
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("a,1", "a,3"), VALUES.replace("a,1", "a,4"), False),
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("a,1", "a,3"), VALUES, False),
        # the row only develop changed is lost, and so is the own one
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("b,1", "b,3"), VALUES.replace("a,1", "a,2"), False),
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("b,1", "b,3"), VALUES.replace("b,1", "b,3"), False),
        # both added a row at the end, in either order
        (VALUES, VALUES + "/c,1\n", VALUES + "/d,1\n", VALUES + "/d,1\n/c,1\n", True),
        (VALUES, VALUES + "/c,1\n", VALUES + "/d,1\n", VALUES + "/d,1\n/c,1\n/e,1\n", False),
        (TWICE, TWICE.replace("2,5", "2,6"), TWICE.replace("2,5", "2,7"), TWICE.replace("2,5", "2,7"), True),
        (TWICE, TWICE.replace("2,5", "2,6"), TWICE.replace("2,5", "2,7"), TWICE.replace("2,5", "2,8"), False),
        (COUNTED, COUNTED + "a,1\n", COUNTED + "c,1\n", COUNTED + "a,1\nc,1\n", True),
        (COUNTED, COUNTED + "a,1\n", COUNTED + "c,1\n", COUNTED + "a,1\n", False),
        (COUNTED, COUNTED + "a,1\n", "kind,limit\na,1\nb,2\n", COUNTED + "a,1\n", True),  # both changed the count
        (COUNTED, COUNTED + "a,1\n", "kind,limit\na,1\nb,2\n", COUNTED, False),
        # both rows of the conflict left in: no longer name makes two rows of them, whatever the file
        (VALUES, VALUES.replace("a,1", "a,2"), VALUES.replace("a,1", "a,3"), "path,limit\n/a,2\n/a,3\n/b,1\n", False),
        (VALUES, VALUES + "/c,1\n", VALUES + "/d,1\n", "/c,1\n/d,1\n" + VALUES, False),  # the header not first
        (VALUES, VALUES + "/c,1\n", VALUES + "/d,1\n", "", False),
        # a first row one side or both changed: nobody can tell a header from a row
        (VALUES, VALUES.replace("path", "own"), VALUES.replace("path", "base"), VALUES.replace("path", "own"), False),
        (
            VALUES,
            VALUES.replace("path", "own"),
            VALUES.replace("path", "base"),
            "own,limit\nbase,limit\n/a,1\n/b,1\n",
            False,
        ),
        ("/b,1\n", "/a,1\n/b,2\n", "/b,3\n", "/a,1\n/b,2\n", False),
        ("/a,1\n/b,1\n", "/c,1\n/b,1\n", "/a,2\n/b,1\n", "/a,2\n/b,1\n", False),
        ("a,1,5\na,2,5\n", "a,1,6\na,2,5\n", "a,1,7\na,2,5\n", "a,1,6\na,2,5\n", False),
        ("path,1\npath,2\n", "path,1\npath,3\n", "path,1\npath,4\n", "path,1\npath,3\npath,4\n", False),
        ("a,1\nb,1\nc,1\n", "b,1\na,1\nc,1\n", "a,2\nb,1\nc,1\n", "c,1\nb,1\na,2\n", False),
        ("a,1\nb,1\nc,1\n", "b,1\nc,1\n", "a,1\nb,2\nc,1\n", "b,2\nc,1\n", False),
        ("a,1\nb,1\n", "id,v\na,1\nb,1\n", "a,2\nb,1\n", "id,v\na,2\nb,1\n", False),
        # one nobody changed stays first, in a file without a header as well
        ("a,1\nb,1\n", "a,1\nb,1\nc,1\n", "a,1\nb,2\n", "a,1\nb,2\nc,1\n", True),
        ("a,1\nb,1\n", "a,1\nb,1\nc,1\n", "a,1\nb,2\n", "b,2\na,1\nc,1\n", False),
        ("a,1\nb,1\n", "a,1\nb,1\nc,1\n", "a,1\nb,2\n", "a,2\nb,2\nc,1\n", False),
        # a row one side renamed and the other one changed: never both
        (VALUES, VALUES.replace("/a", "/c"), VALUES.replace("a,1", "a,3"), "path,limit\n/a,3\n/b,1\n/c,1\n", False),
        (VALUES, VALUES.replace("a,1", "a,3"), VALUES.replace("/a", "/c"), "path,limit\n/a,3\n/b,1\n/c,1\n", False),
        (VALUES, VALUES.replace("/a", "/c"), VALUES.replace("a,1", "a,3"), VALUES.replace("/a", "/c"), True),
        # both sides gave the same row another name, or one that is told apart only by its value: nobody can tell
        (VALUES, VALUES.replace("/a", "/c"), VALUES.replace("/a", "/d"), "path,limit\n/c,1\n/d,1\n/b,1\n", False),
        (VALUES, VALUES.replace("/a", "/c"), VALUES.replace("/a", "/c"), VALUES.replace("/a", "/c"), True),
        (
            COUNTED,
            COUNTED.replace("b,2", "b,3"),
            COUNTED.replace("b,2", "b,4"),
            COUNTED.replace("b,2", "b,3") + "b,4\n",
            False,
        ),
        ("k,v\na,1\na,2\n", "k,v\na,1\na,3\n", "k,v\na,1\na,4\n", "k,v\na,1\na,3\na,4\n", False),
        # also in a file with a row twice
        (VALUES, VALUES.replace("limit", "max"), VALUES + "/c,1\n", "path,max\n/a,1\n/b,1\n/c,1\n", False),
        (VALUES, VALUES.replace("limit", "max"), VALUES + "/c,1\n", "/a,1\npath,max\n/b,1\n/c,1\n", False),
        (COUNTED, COUNTED.replace("limit", "max"), COUNTED + "c,1\n", "kind,max\na,1\na,1\nb,2\nc,1\n", False),
        (COUNTED, COUNTED.replace("limit", "max"), COUNTED + "c,1\n", "a,1\nkind,max\na,1\nb,2\nc,1\n", False),
        # the lines of a value that merge by themselves are no row of either side
        (SPREAD, SPREAD.replace("one", "own"), SPREAD.replace("three", "base"), SPREAD.replace("one", "own"), True),
        (SPREAD, SPREAD.replace("one", "own"), SPREAD.replace("three", "base"), MIXED, False),
        # one that does not read is judged as every other text
        ('x,"\ny\nz\n', 'x,"\nown\nz\n', 'x,"\ny\nz\nend\n', 'x,"\nown\nz\nend\n', True),
        ('x,"\ny\nz\n', 'x,"\nown\nz\n', 'x,"\nbase\nz\n', 'x,"\nown\nz\n', False),
    ],
)
def test_any_other_csv_file_holds_a_row_of_either_side_and_none_by_hand(
    old: str, own: str, new: str, head: str, kept: bool
) -> None:
    assert own_change.rows_kept(old, own, new, head) is kept


def test_a_first_row_like_the_others_counts_for_the_name_of_a_row() -> None:
    """In a file without a header only its first row may show that one column does not name a row."""
    old = "eu,2025,10\nus,2025,20\n"
    own, new = old + "ch,2025,30\n", old + "eu,2026,11\nch,2026,31\n"
    assert own_change.rows_kept(old, own, new, own + "eu,2026,11\nch,2026,31\n")
    for head in (own + "eu,2026,11\n", new, own):
        assert not own_change.rows_kept(old, own, new, head), head


def test_two_rows_of_one_name_both_sides_added_get_a_new_review() -> None:
    """Nobody can tell whether it is one row or two, so none of them may be lost."""
    old = "variant,run,ms\nx,1,5\n"
    own, new = old + "y,1,5\n", old + "y,2,6\n"
    for head in (own, new, own + "y,2,6\n"):
        assert not own_change.rows_kept(old, own, new, head), head
    assert own_change.rows_kept(old, own, own, own)


MADE = {
    "test": (
        ("2026-12-24T10:00:00Z,1.000,1,pass", "2027-01-02T00:00:00Z"),
        ("2026-12-25T10:00:00Z,2.000,1,fail", "2027-01-03T00:00:00Z"),
        ("0,0,,", "2027-01-04T00:00:00Z"),
        ("2099-12-25T10:00:00Z,3.000,1,pass", "2027-01-05T00:00:00Z"),
    ),
    "endpoint": (
        ("12.5,2026-12-24T10:00:00.000Z", "2027-01-02T00:00:00Z"),
        ("140.2,2026-12-25T10:00:00.000Z", "2027-01-03T00:00:00Z"),
        ("0,0", "2027-01-04T00:00:00Z"),
        ("9.5,2099-12-25T10:00:00.000Z", "2027-01-05T00:00:00Z"),
    ),
}
"""The values of a row for each kind of list, each with the time it is ignored until in half of the cases: a good and a
bad result, one that never was and one of a wrong clock."""


def listed(header: tuple[str, ...], full: bool, row: tuple[str, str] | None, other: str) -> str:
    """A list with the column `ignored_until` in every line, or only in the row that has a time."""
    lines = [",".join(header if full else header[:-1])]
    for name, (values, until) in (*([] if row is None else [("a", row)]), ("b", (other, ""))):
        lines.append(f"{name},{values}" + (f",{until}" if full or until else ""))
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("kind", list(MADE))
def test_the_hub_keeps_every_list_the_platform_merges_as_it_merges_it(kind: str) -> None:
    """`merge_lists.FORMS` is the one definition of the kinds of lists: for each of them, over every triple of rows,
    ignored or not, and with the column `ignored_until` in some of the sides, what the platform writes keeps the review,
    and another value, time or header in it does not."""
    from agent_runner.github import merge_lists  # noqa: PLC0415 - the hub does not import the runner

    forms = {form.header[0]: form for form in merge_lists.FORMS}
    assert forms.keys() == MADE.keys()
    header, other = forms[kind].header, MADE[kind][0][0]
    values = [None, *((row, until) for row, date in MADE[kind] for until in ("", date))]
    merges = 0
    for triple in itertools.product(values, repeat=3):
        for full in itertools.product((True, False), repeat=3):
            old, own, new = (listed(header, has, row, other) for row, has in zip(triple, full, strict=True))
            found = merge_lists.merge(old.encode(), own.encode(), new.encode())
            if found is None:
                continue
            merges += 1
            head = found.decode()
            first, *lines = head.splitlines()
            wrong = [head.replace("\nb,", "\nc,")]
            wrong.append("\n".join([",".join(header[:-1] if any(full[1:]) else header), *lines]) + "\n")
            if lines[0].startswith("a,"):
                cells = [*lines[0].split(","), ""][: len(header)]
                changed = ",".join([*cells[:-1], "" if cells[-1] else "2027-02-01T00:00:00Z"])
                wrong.append("\n".join([first, changed, *lines[1:]]) + "\n")
            assert own_change.rows_kept(old, own, new, head), (triple, full)
            for text in wrong:
                assert not own_change.rows_kept(old, own, new, text), (triple, full, text)
    assert merges > 2000


def test_the_automatic_merge_is_one_of_two_changes_with_a_line_between_them() -> None:
    """Every pair of one changed line on each side of a text without repeated lines."""
    lines = [f"line {number}\n" for number in range(6)]
    for mine, theirs in itertools.product(range(6), repeat=2):
        texts = [list(lines) for _ in range(3)]
        texts[0][mine] = texts[2][mine] = "own\n"
        texts[1][theirs] = texts[2][theirs] = "base\n"
        own, new, head = ("".join(text) for text in texts)
        assert own_change.automatic("".join(lines), own, new, head) is (abs(mine - theirs) > 1)
