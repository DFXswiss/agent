"""U-HUB-review-carry without PostgreSQL (ADR-2930): `agent_hub.pulls.own_change` decides whether the own change of a
pull request is the same at two of its heads. Every difference it does not know makes the review lapse."""

from __future__ import annotations

import pytest

from agent_hub.pulls import lists, own_change
from agent_hub.pulls.own_change import Difference, Entries, Entry, File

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
        (code(), code(CODE.replace("+c", "+e")), ("src/a.py",)),
        (code(), code(CODE.replace("+c", "+ c")), ("src/a.py",)),  # whitespace counts
        (code(), code(CODE.replace(" d", " other")), ("src/a.py",)),  # the context changed
        (code(), code(status="added"), ("src/a.py",)),
        (code(None, status="renamed", previous="x"), code(None, status="renamed", previous="y"), ("src/a.py",)),
        (code(None, status="renamed", previous="x"), code(None, status="renamed", previous="x"), ()),
    ],
)
def test_a_file_is_the_same_by_its_patch(before: File, after: File, changed: tuple[str, ...]) -> None:
    assert difference([before], [after]) == Difference(changed, (), ())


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
        assert difference([before], [after], NEW).changed == (name,)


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


@pytest.mark.parametrize("name", ["src/a.py", sorted(own_change.LISTS)[0]])
def test_a_link_is_the_same_only_by_its_content(name: str) -> None:
    """GitHub answers the text of the file a link names, so the rows and lines of a link prove nothing."""
    link = "120000"
    same: Entries = ((link, "1"), (link, "2"), (link, "1"), (link, "2"))
    other: Entries = ((link, "1"), (link, "1"), (link, "1"), (link, "2"))
    file = code(name=name)
    assert difference([file], [file], same) == Difference((), (), ())
    assert difference([file], [file], other) == Difference((name,), (), ())
    assert difference([], [file], other) == Difference((name,), (), ())


def test_a_list_is_left_to_its_rows_in_every_repository() -> None:
    assert {path for paths in (*lists.PATHS.values(), lists.DEFAULT) for path in paths.values()} == own_change.LISTS
    for name in own_change.LISTS:
        before, after = code(name=name), code(CODE.replace("+c", "+e"), name)
        assert difference([before], [after]) == Difference((), (name,), ())
        assert difference([before], []) == Difference((), (name,), ())  # the base brought every row
        assert difference([], [after]) == Difference((), (name,), ())
        run: Entries = (("100644", "1"), ("100644", "1"), ("100644", "1"), ("100755", "1"))
        assert difference([], [code(None, name)], run) == Difference((name,), (), ())  # its mode is no row
        assert difference([before], [], run) == Difference((name,), (), ())
        assert difference([], [code(name=name, status="added")]).changed == (name,)
        assert difference([before], [before]) == Difference((), (), ())


def test_an_entry_both_removed_is_no_change() -> None:
    """The reviewed change removed an entry no row needs any more, and so did the base before the merge of it."""
    for name in own_change.LISTS:
        entry = code(name=f"{name.removesuffix('.csv')}/20261227T080000Z-0011aabb.csv", status="removed")
        assert difference([entry], []) == Difference((), (), ())
        assert difference([], [entry]) == Difference((entry.name,), (), ())
        added = code(name=entry.name, status="added")
        assert difference([added], []) == Difference((entry.name,), (), ())
    other = code(name="docs/other/20261227T080000Z-0011aabb.csv", status="removed")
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
        (rows(run("b", 1)), OWN, False),  # develop removed the row the pull request renewed
        (BASE, rows(run("a", 10, "fail"), run("b", 1)), False),  # a row of neither side
        (BASE, rows(run("a", 10), run("a", 10), run("b", 1)), False),  # a row twice
        (BASE.replace("cpu_cores", "cores"), OWN, False),  # another header
        ("", OWN, False),
        (BASE, 'a,"', False),
    ],
)
def test_a_list_is_the_same_when_it_holds_both_sides(new: str, head: str, kept: bool) -> None:
    assert own_change.rows_kept(BASE, OWN, new, head) is kept


def test_a_list_without_a_readable_time_proves_nothing() -> None:
    bad = rows("a,soon,1.000,1,pass,", run("b", 1))
    assert not own_change.rows_kept(BASE, bad, rows(run("a", 5), run("b", 1)), bad)
    plain = "test,result\na,pass\n"
    assert not own_change.rows_kept(plain, plain, plain, plain)
    never = rows("a,0,0,0,,", run("b", 1))
    assert own_change.rows_kept(never, OWN, never, OWN)
