"""U-HUB-review-carry without PostgreSQL (ADR-2930): `agent_hub.pulls.own_change` decides whether the own change of a
pull request is the same at two of its heads. Every difference it does not know makes the review lapse."""

from __future__ import annotations

import hashlib
from collections.abc import Callable

import pytest

from agent_hub.pulls import lists, own_change
from agent_hub.pulls.own_change import Difference, Entries, Entry, File
from tests.platform.hub.pulls.github_double import blob_id
from tests.platform.hub.pulls.markdown_merges import MERGES

CODE = "@@ -1,3 +1,3 @@ def one():\n a\n-b\n+c\n d"


def places(old_base: str | None, reviewed: str | None, new_base: str | None, head: str | None) -> Entries:
    """The entries of a file by its contents, each a plain file."""

    def entry(content: str | None) -> Entry | None:
        return None if content is None else ("100644", content)

    return entry(old_base), entry(reviewed), entry(new_base), entry(head)


SAME = places("1", "2", "1", "2")


def difference(before: list[File], after: list[File], found: Entries = SAME) -> Difference:
    return own_change.difference(before, after, {file.name: found for file in own_change.common(before, after)})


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
    assert difference([before], [after]) == Difference((), (), (), (after,))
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
        found = difference([before], [after], NEW)
        assert (*found.merged, *found.markdown) == (after,)  # its texts decide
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


TWO = CODE + "\n@@ -9,2 +9,3 @@\n x\n+new\n y"
LAST = "@@ -1,2 +1,2 @@\n a\n-b"
NONE = "\\ No newline at end of file"
ACCENT = "\N{LATIN SMALL LETTER E WITH ACUTE}"


@pytest.mark.parametrize(
    ("patch", "base", "head"),
    [
        (CODE, "a\nb\nd\n", "a\nc\nd\n"),
        (TWO, "a\nb\nd\nx\ny\n", "a\nc\nd\nx\nnew\ny\n"),
        (TWO + "\n" + NONE, "a\nb\nd\nx\ny", "a\nc\nd\nx\nnew\ny"),
        (f"{LAST}\n+c", "a\nb\n", "a\nc\n"),
        (f"{LAST}\n{NONE}\n+c\n{NONE}", "a\nb", "a\nc"),
        (f"{LAST}\n{NONE}\n+b", "a\nb", "a\nb\n"),
        (f"{LAST}\n+b\n{NONE}", "a\nb\n", "a\nb"),
        (f"{LAST}\r\n+c {ACCENT}\r", "a\nb\r\n", f"a\nc {ACCENT}\r\n"),
        (LAST, "a\nb\n", "a\n"),
    ],
    ids=["one", "two", "context end", "last line", "no end", "end added", "end removed", "carriage return", "removed"],
)
def test_a_patch_is_certain_only_while_it_makes_the_blob_of_both_heads(patch: str, base: str, head: str) -> None:
    def certain(patch: str, old: str | None, new: str | None) -> bool:
        """The base branch added a line at the top."""
        before, after = f"one\n{base}", f"top\none\n{base}"
        found = places(blob_id(before), old and blob_id(old), blob_id(after), new and blob_id(new))
        return own_change.certain(code(patch), before, after, found)

    old, new = f"one\n{head}", f"top\none\n{head}"
    assert certain(patch, old, new)
    assert certain(patch + "\n", old, new)  # as Git prints it
    for wrong in ((old + "more", new), (old, new + "more"), (None, new), (old, None)):
        assert not certain(patch, *wrong)


FIRST, SECOND = "@@ -2,2 +2,3 @@\n a\n+x\n b", "@@ -9,2 +10,3 @@\n d\n+y\n e"


@pytest.mark.parametrize(
    ("whole", "wrong", "base", "head"),
    [
        (f"{FIRST}\n{NONE}", FIRST, "a\nb", "a\nx\nb"),
        (f"{FIRST}\n{SECOND}", f"{SECOND}\n{FIRST}", "a\nb\nd\ne\n", "a\nx\nb\nd\ny\ne\n"),
    ],
    ids=["cut before the mark of the missing line feed", "hunks in another order"],
)
def test_a_patch_that_cannot_be_applied_is_not_certain(whole: str, wrong: str, base: str, head: str) -> None:
    """Each hunk has its one place (`placed`), but not as a whole line or not after the hunk before it."""
    before, after = f"one\n{base}", f"top\none\n{base}"
    found = places(blob_id(before), blob_id(f"one\n{head}"), blob_id(after), blob_id(f"top\none\n{head}"))
    assert own_change.certain(code(whole), before, after, found)
    assert own_change.placed(code(wrong), before, after)
    assert not own_change.certain(code(wrong), before, after, found)


def test_a_patch_is_certain_in_a_repository_of_longer_blob_ids() -> None:
    def longer(text: str) -> str:
        return hashlib.sha256(b"blob %d\0" % len(text) + text.encode()).hexdigest()

    base, head = "a\nb\nd\n", "a\nc\nd\n"
    assert own_change.certain(code(), base, base, places(None, longer(head), None, longer(head)))
    assert not own_change.certain(code(), base, base, places(None, longer(head), None, longer(base)))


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


def test_every_csv_file_is_no_change_whatever_its_rows_say() -> None:
    """Whatever its path is called: the lists of every repository, their entries, and any other CSV file."""
    named = {path for paths in (*lists.PATHS.values(), lists.DEFAULT) for path in paths.values()}
    entry = "docs/platform/test-results/20261227T080000Z-0011aabb.csv"
    for name in (*sorted(named), entry, "docs/platform/measurements/production-values.csv", "Any.CSV"):
        before, after = code(name=name), code(CODE.replace("+c", "+e"), name)
        kept = Difference((), (name,), ())
        assert difference([before], [after], places("1", "2", "3", "4")) == kept
        assert difference([before], [before]) == Difference((), (), ())
        for status, found in (
            ("added", places(None, None, None, "1")),
            ("removed", places("1", "1", "1", None)),
            ("modified", places("1", "1", "1", "2")),
        ):
            assert difference([], [code(None, name, status)], found) == kept  # only the new head changes it
        for status, found in (
            ("added", places(None, "1", None, None)),
            ("removed", places("1", None, "1", "1")),
            ("modified", places("1", "2", "3", "3")),
        ):
            assert difference([code(None, name, status)], [], found) == kept  # only the reviewed head changed it
        assert difference([], [code(name=name), code()], places("1", "1", "1", "2")).changed == ("src/a.py",)
    for name in ("src/csv.py", "a.csv.py", "csv"):
        assert not own_change.is_list(code(name=name))


FILE, PROGRAM, LINK, MODULE = "100644", "100755", "120000", "160000"


@pytest.mark.parametrize(
    ("modes", "kept"),
    [
        ((FILE, FILE, FILE, PROGRAM), False),
        ((FILE, FILE, FILE, FILE), True),
        ((FILE, FILE, PROGRAM, PROGRAM), False),  # a program is no data, whoever made it one
        ((FILE, FILE, PROGRAM, FILE), False),
        ((FILE, PROGRAM, FILE, PROGRAM), False),
        ((FILE, PROGRAM, FILE, FILE), False),
        ((PROGRAM, PROGRAM, PROGRAM, PROGRAM), False),
        ((None, None, None, FILE), True),
        ((None, None, None, PROGRAM), False),
        ((None, None, PROGRAM, PROGRAM), False),
        ((None, PROGRAM, None, FILE), False),
        ((FILE, FILE, FILE, None), True),
        ((None, None, None, LINK), False),
        ((FILE, FILE, FILE, MODULE), False),
        ((LINK, LINK, LINK, FILE), False),
        ((LINK, LINK, LINK, None), False),
    ],
)
def test_a_csv_file_is_free_only_as_a_plain_data_file(modes: tuple[str | None, ...], kept: bool) -> None:
    one, two, three, four = (None if mode is None else (mode, str(at)) for at, mode in enumerate(modes))
    name = "docs/a.csv"
    found = difference([], [code(None, name)], (one, two, three, four))
    assert found == (Difference((), (name,), ()) if kept else Difference((name,), (), ()))


def test_a_program_named_like_a_csv_file_is_judged_as_every_file() -> None:
    name = "docs/a.csv"
    same: Entries = ((PROGRAM, "1"), (PROGRAM, "2"), (PROGRAM, "1"), (PROGRAM, "2"))
    assert difference([code(name=name)], [code(name=name)], same) == Difference((), (), ())
    merged: Entries = ((PROGRAM, "1"), (PROGRAM, "2"), (PROGRAM, "3"), (PROGRAM, "4"))
    other = code(CODE.replace("+c", "+e"), name)
    assert difference([code(name=name)], [other], merged).merged == (other,)


def test_a_rename_only_one_change_names_hides_no_path() -> None:
    """`x.md` was in conflict and `important.py` was moved over it: the merge removed the program."""
    before, after = [code(name="x.md")], [File("x.md", "renamed", "important.py")]
    first, second = own_change.plain(before, after), own_change.plain(after, before)
    assert second == (File("important.py", "removed", moved=True), File("x.md", "added"))
    asked = tuple(File(name, own_change.OPEN) for name in ("x.md", "important.py"))
    assert own_change.common(first, second) == asked
    assert difference(list(first), list(second), places("1", "2", None, "3")).changed == ("important.py",)
    # the same rename in both is one file, another one is two
    both = File("b.py", "renamed", "a.py", CODE)
    assert own_change.plain([both], [both]) == (both,)
    assert [file.name for file in own_change.plain([both], [File("b.py", "renamed", "c.py")])] == ["a.py", "b.py"]


def test_the_earlier_name_of_a_file_the_pull_request_renamed_is_in_no_conflict() -> None:
    first, second = own_change.plain([File("b.md", "renamed", "a.md")]), (code(name="a.md"),)
    found = {"a.md": places("1", None, "2", "3"), "b.md": places(None, "1", None, "1")}
    assert own_change.difference(first, second, found).changed == ("a.md",)
    removed = (File("a.md", "removed"),)
    assert own_change.difference(removed, second, found).markdown == (File("a.md", own_change.OPEN),)


def test_a_name_that_stands_twice_proves_nothing() -> None:
    assert difference([code()], [code(), code()]).changed == ("src/a.py",)


def test_a_rename_from_or_to_a_csv_file_is_one_file_removed_and_one_added() -> None:
    def renamed(previous: str, name: str, status: str = "renamed") -> tuple[File, ...]:
        return own_change.plain([File(name, status, previous, CODE)])

    assert renamed("x.py", "x.csv") == (File("x.py", "removed", moved=True), File("x.csv", "added"))
    assert difference([], [*renamed("x.py", "x.csv")], places(None, None, None, "1")).changed == ("x.py",)
    assert difference([], [*renamed("x.csv", "x.py")], places("1", "1", "1", None)).changed == ("x.py",)
    assert difference([], [*renamed("a.csv", "b.csv")], places(None, None, None, "1")).lists == ("a.csv", "b.csv")
    assert renamed("x.py", "x.csv", "copied") == (File("x.csv", "added"),)
    lists_moved = File("b.csv", "renamed", "a.csv", CODE)
    assert len(own_change.plain([lists_moved], [lists_moved])) == 2  # also one both changes name


def test_a_markdown_file_is_left_to_its_conflict() -> None:
    name = "docs/a.md"
    one, two = code(name=name), code(CODE.replace("+c", "+e"), name)
    asked = File(name, own_change.OPEN)
    assert difference([one], [two], NEW) == Difference((), (), (), (), (two,))
    assert difference([one], [], places("1", "2", "3", "3")).markdown == (asked,)
    assert difference([one], [code(None, name, "added")], places("1", "2", None, "2")).markdown == (asked,)
    added = code(name=name, status="added")
    assert difference([added], [code(None, name, "added")], places(None, "1", None, "2")).markdown[0].name == name
    link: Entries = ((LINK, "1"), (LINK, "2"), (LINK, "3"), (LINK, "4"))
    assert difference([one], [], link).changed == (name,)
    program: Entries = ((FILE, "1"), (FILE, "2"), (FILE, "3"), (PROGRAM, "4"))
    assert difference([one], [], program).changed == (name,)
    assert difference([code(name="docs/a.MD")], [], NEW).markdown == (File("docs/a.MD", own_change.OPEN),)
    for other in ("docs/a.txt", "docs/a.mdx"):
        assert difference([code(name=other)], [], NEW).changed == (other,)
    assert not own_change.is_markdown(File("a.md", "renamed", "a.txt"))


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


# ------------------------------------------------------------------------------------- the conflict of a Markdown file


@pytest.mark.parametrize(
    ("old", "own", "new", "conflict"),
    [
        (BEFORE, MINE, BEFORE.replace("two", "two base"), True),
        (BEFORE, MINE, BEFORE.replace("three", "three base"), True),  # side by side, as in Git
        (BEFORE, MINE, BEFORE.replace("four", "four base"), False),
        (BEFORE, BEFORE + "own\n", BEFORE + "base\n", True),  # both added at the end
        (BEFORE, MINE, MINE, False),  # the same change
        (BEFORE, MINE, BEFORE, False),
        (BEFORE, BEFORE, MINE, False),
        (None, MINE, BEFORE, True),  # both added it
        (None, MINE, None, False),
        (None, MINE, MINE, False),
        (BEFORE, None, MINE, True),  # one side removed it, the other changed it
        (BEFORE, MINE, None, True),
        (BEFORE, None, BEFORE, False),
        (BEFORE, BEFORE, None, False),
        (BEFORE, None, None, False),
        ("", "own\n", "base\n", True),
        (BEFORE, MINE, BEFORE.replace("two", "two base") + "new\n" * own_change.MAX_EDITS, True),
        ("a\0\n\nb\n", "a\0 own\n\nb\n", "a\0\n\nb base\n", True),  # binary, which Git never merges
        ("", "own\n", "", False),
        (None, "", "base\n", False),  # both added it, one of them empty
        # a blank line stands between the two changes: no proof of the merge, but Git merges it, so no conflict either
        ("one\n\ntwo\n\n", "one own\n\ntwo\n\n", "one\n\ntwo base\n\n", False),
    ],
)
def test_a_file_is_in_conflict_only_where_both_sides_changed_the_same_place(
    old: str | None, own: str | None, new: str | None, conflict: bool
) -> None:
    assert own_change.conflicted(old, own, new) is conflict


@pytest.mark.parametrize("name", MERGES)
def test_blank_and_repeated_lines_are_matched_as_git_matches_them(name: str) -> None:
    old, own, new, conflict = MERGES[name]
    assert own_change.conflicted(old, own, new) is own_change.conflicted(old, new, own) is conflict


def test_a_part_whose_common_lines_all_stand_often_is_compared_the_classic_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both sides wrote every paragraph anew and left the blank lines alone, which stand between every two changes."""
    old = "".join(f"p{number}\n\n" for number in range(own_change.MAX_CHAIN + 6))
    own, new = old.replace("p", "own "), old.replace("p", "base ")
    assert own_change.conflicted(old, own, new) is True
    odd = "".join(f"own {number}\n\n" if number % 2 else f"p{number}\n\n" for number in range(own_change.MAX_CHAIN + 6))
    assert own_change.conflicted(old, odd, old.replace("p0\n", "base\n")) is False
    # two lines that stand often, in another order: a shortest diff has to be looked for
    old, own = "".join(f"\n---\n{at}\n" for at in range(70)), "".join(f"---\n\nown {at}\n" for at in range(70))
    assert own_change.conflicted(old, own, old.replace("---\n5\n", "---\nbase\n")) is True
    monkeypatch.setattr(own_change, "MAX_COST", 1)
    assert own_change.conflicted(old, own, old.replace("---\n5\n", "---\nbase\n")) is False


def test_a_comparison_that_costs_too_much_tells_no_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    assert own_change.conflicted(BEFORE, MINE, MINE.replace("own", "base")) is True
    monkeypatch.setattr(own_change, "MAX_WORK", 10)
    assert own_change.conflicted(BEFORE, MINE, MINE.replace("own", "base")) is False


class Whole(str):
    """A text nobody may take apart."""

    __slots__ = ()

    def split(self, *given: object, **more: object) -> list[str]:
        raise AssertionError("split before its lines were counted")


def test_a_text_of_too_many_lines_is_never_taken_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(own_change, "MAX_LINES", 5)
    most, more = "1\n2\n3\n4\n", Whole("1\n2\n3\n4\n5\n")
    assert own_change.conflicted(most, "own\n" + most[2:], "base\n" + most[2:])
    assert not own_change.conflicted(more, "own\n", "base\n")
    assert not own_change.automatic(more, "own\n", "base\n", "own\n")
    assert not own_change.placed(code(), more, "text")
    assert not own_change.placed(code(more), "text", "text")
    assert not own_change.merged_by_default(code(name="a.md"), [more])
    monkeypatch.setattr(own_change, "MAX_LINES", 100)
    monkeypatch.setattr(own_change, "MAX_WORK", 5)  # the lines count as steps as well
    assert not own_change.automatic(more, "own\n", "base\n", "own\n")


def blocks(count: int) -> tuple[File, str, str, Entries]:
    """A file of `count` hunks whose patch the base branch moved one line down."""
    old = "first\n" + "".join(f"a{at}\nb{at}\nc{at}\n" for at in range(count))
    patch = "\n".join(f"@@ -1 +1 @@\n a{at}\n-b{at}\n+own{at}\n c{at}" for at in range(count))
    heads = [blob_id(text.replace("b", "own")) for text in (old, "top\n" + old)]
    found = places(None, heads[0], None, heads[1])
    return code(patch), old, "top\n" + old, found


def test_every_question_ends_within_its_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each hunk, each pass of the shortest diffs, each merge and each line of an attribute file takes from the steps;
    with one step less than the question needs it has no answer, and nothing more is taken from the comparison."""
    file, old, new, found = blocks(40)
    own, base = old.replace("b7\n", "own\n"), "top\n" + old
    named = ["*.py text\n" * 50]
    questions: dict[str, Callable[[list[int]], bool]] = {
        "certain": lambda total: own_change.certain(file, old, new, found, total),
        "placed": lambda total: own_change.placed(file, old, new, total),
        "automatic": lambda total: own_change.automatic(old, own, base, "top\n" + own, total),
        "clean": lambda total: own_change.clean(old, own, base, "top\n" + own, total),
        "conflicted": lambda total: own_change.conflicted(old, own, old.replace("b7\n", "base\n"), total),
        "attributes": lambda total: own_change.merged_by_default(code(name="a.md"), named, total),
    }
    for name, question in questions.items():
        total = own_change.budget()
        assert question(total) is True, name
        needed = own_change.MAX_TOTAL_WORK - total[0]
        assert needed > 0, name
        for left, answer in ((needed, True), (needed - 1, False), (0, False)):
            total = [left]
            assert question(total) is answer, (name, left)
            assert total == [0], (name, left)
        with monkeypatch.context() as patch:
            patch.setattr(own_change, "MAX_WORK", needed - 1)
            total = own_change.budget()
            assert question(total) is False, name
            assert total == [own_change.MAX_TOTAL_WORK - needed + 1], name
    # each hunk is looked for in the whole text, so twice the hunks take four times the steps
    spent = []
    for count in (40, 80):
        total = own_change.budget()
        file, old, new, found = blocks(count)
        assert own_change.certain(file, old, new, found, total)
        spent.append(own_change.MAX_TOTAL_WORK - total[0])
    assert spent[1] > 3 * spent[0]


def test_a_large_change_costs_no_more_than_its_steps() -> None:
    """Thousands of hunks in a long file, a file of equal lines and one with a new text: each is given up."""
    file, old, new, found = blocks(20_000)
    total = own_change.budget()
    assert not own_change.certain(file, old, new, found, total)
    assert total == [own_change.MAX_TOTAL_WORK - own_change.MAX_WORK]
    equal = "x\n" * 100_000
    part = code("@@ -1 +1 @@\n" + " x\n" * 1000 + "-y\n+z")
    assert not own_change.placed(part, equal + "y\n", equal + "y\nq\n", total)
    assert total == [own_change.MAX_TOTAL_WORK - 2 * own_change.MAX_WORK]


def test_a_conflict_resolves_no_file_once_the_steps_of_the_comparison_are_gone() -> None:
    texts = [BEFORE, MINE, MINE.replace("own", "base"), "resolved\n"]
    assert own_change.resolved(code(name="a.md"), texts, NEW, own_change.budget()) == own_change.CONFLICT
    assert own_change.resolved(code(name="a.md"), texts, NEW, [0]) is None


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("", True),
        ("* text=auto eol=lf\n", True),
        ("*.png binary\n*.lock merge=ours\n/other.md merge=union\n", True),
        ("# *.md merge=union\n", True),
        ("docs/ merge=union\n", True),  # Git matches no directory
        ("*.md merge=union\n", False),
        ("\ufeff*.md merge=union", False),
        (" \t*.md\ttext\t merge=union\r\n", False),
        ("*.md -merge\n", False),
        ("*.md !merge\n", False),
        ("*.md merge\n", False),
        ("*.MD merge=union\n", False),  # as where names of any letter case are the same
        ("*.md binary\n", False),
        ("* merge=union\n", False),
        ("docs/** merge=union\n", False),
        ("/docs/a.md merge=union\n", False),
        ("a.md merge=union\n", False),
        ("*.[mM][dD] merge=union\n", False),
        ("a\\.md merge=union\n", False),
        ('"docs/a.md" merge=union\n', False),
        ('"other.md" merge=union\n', False),  # not read, so not told
        ("[attr]joined merge=union\n", False),
        ("[attr]joined diff\n*.png joined\n", True),
        ("[attr]joined diff\n*.md joined\n", False),
        ("*.md mergex=union text\n", True),
    ],
)
def test_only_attributes_that_name_no_merge_leave_git_its_default_one(text: str, kept: bool) -> None:
    assert own_change.merged_by_default(code(name="docs/a.md"), [text]) is kept
    assert own_change.merged_by_default(code(name="docs/a.md"), ["* text\n", text]) is kept
    assert own_change.merged_by_default(code(None, "docs/b.md", "renamed", "docs/a.md"), [text]) is kept


def test_the_attributes_of_a_file_lie_in_each_directory_above_it() -> None:
    assert own_change.attribute_files(code(name="a.md")) == (".gitattributes",)
    names = own_change.attribute_files(code(None, "docs/x/b.md", "renamed", "old/a.md"))
    assert names == (".gitattributes", "docs/.gitattributes", "docs/x/.gitattributes", "old/.gitattributes")


@pytest.mark.parametrize(
    ("old", "own", "new"),
    [
        # newer versions compare a moved change once more and merge these, older ones find a conflict
        ("b\nb\nc\nc\nb\nb\na\n", "b\nb\na\n\n\n\nc\nc\nb\nb\nb\na\n", "b\nb\nc\nc\nb\nc\nc\nb\nb\na\n"),
        ("\n\na\n", "\na\n\na\n", "\n\n"),
        # so for the same change on both sides beside another one: its parts are cut otherwise and touch each other
        (
            "keep\nb\na\nc\n\nkeep one\nkeep two\n",
            "keep\nnew\na\nb\nc\nkeep one\nkeep two\n",
            "x\nc\nkeep\nnew\na\nb\nc\nkeep one\nkeep two\n",
        ),
        # the other way round
        ("\n\n\n\n", "\n\na\n\n\n\n", "\n\na\n"),
    ],
)
def test_where_the_versions_of_git_differ_there_is_no_conflict(old: str, own: str, new: str) -> None:
    assert own_change.conflicted(old, own, new) is False


def slow(kind: str, lines: int) -> tuple[str, str, str]:
    """A text of `lines` lines and both sides, in conflict, whose comparison passes many lines again and again."""
    if kind == "often among others":
        old, own, new = (
            "".join("x\n" if at % 5 == 0 else f"{side} {at}\n" for at in range(lines)) for side in ("old", "own", "new")
        )
        return old, own, new
    own = "".join("x\ny\nx\n" if at % 400 == 0 else "x\n" for at in range(lines))
    old = "x\n" * lines
    return f"top\n{old}end\n", f"top\n{own}end own\n", f"top\n{old}x\nend new\n"


@pytest.mark.parametrize("kind", ["often among others", "changes among equal lines"])
def test_every_step_of_a_comparison_counts(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    """The lines a change is moved over and those looked at around a line that stands often count as well: a large text
    of the kind is given up, and a small one is not."""
    assert own_change.conflicted(*slow(kind, 4000)) is True
    monkeypatch.setattr(own_change, "MAX_WORK", own_change.MAX_WORK // 50)
    assert own_change.conflicted(*slow(kind, 4000)) is False


@pytest.mark.parametrize("part", ["_slide", "_kept"])
def test_the_moves_and_the_lines_set_aside_are_bound_by_themselves(part: str) -> None:
    kind = "often among others" if part == "_kept" else "changes among equal lines"
    old, own, _ = (text.splitlines(keepends=True) for text in slow(kind, 4000))
    work = [2_000]
    if part == "_kept":
        own_change._kept((old, [False] * (len(old) + 1)), own, 0, 0, work)
        assert -200 < work[0] < 0
        return
    marks = own_change._histogram(old, own, [own_change.MAX_WORK])
    assert marks is not None
    assert own_change._slide((own, marks[1]), (old, marks[0]), False, work) is False
    assert -1000 < work[0] < 0


def test_a_conflict_resolves_a_markdown_file_alone() -> None:
    texts = (BEFORE, MINE, BEFORE.replace("two", "two base"), "resolved in any way\n")
    assert own_change.resolved(code(name="a.md"), texts, NEW) == own_change.CONFLICT
    assert own_change.resolved(code(None, "b.md", "renamed", "a.md"), texts, NEW) == own_change.CONFLICT
    assert own_change.resolved(code(), texts, NEW) is None
    program: Entries = ((PROGRAM, "1"), (PROGRAM, "2"), (PROGRAM, "3"), (PROGRAM, "4"))
    assert own_change.resolved(code(name="a.md"), texts, program) is None
    clean = (BEFORE, MINE, BEFORE.replace("four", "four base"), MINE.replace("four", "four base"))
    for name in ("a.md", "a.py"):
        assert own_change.resolved(code(name=name), clean, NEW) == own_change.AUTOMATIC
        assert own_change.resolved(code(name=name), (*clean[:3], clean[3] + "by hand\n"), NEW) is None
    renamed = code(None, "b.py", "renamed", "a.py")
    assert own_change.resolved(renamed, clean, NEW) == own_change.AUTOMATIC  # Git follows the file to its new name
    assert own_change.resolved(renamed, (*clean[:3], clean[3] + "by hand\n"), NEW) is None


# ----------------------------------------------------------------------------------------- the clean merge Git makes


@pytest.mark.parametrize("name", [name for name, merge in MERGES.items() if not merge[3]])
def test_a_clean_merge_between_repeated_lines_is_git_s_own(name: str) -> None:
    """No line between the two changes stands only once, so `automatic` cannot tell; Git's merge holds both sides."""
    merged = {
        "paragraphs beside each other": "one\n\ntwo base\n\nown\n\nthree own\n\nbase\n\n",
        "a paragraph above and one below": "one\n\nown\n\ntwo\n\nbase\n\nthree\n\n",
    }[name]
    old, own, new, _conflict = MERGES[name]
    assert own_change.clean(old, own, new, merged)
    assert own_change.clean(old, new, own, merged)
    for head in (merged + "by hand\n", merged[:-1], merged.replace("one", "ONE"), own, new, old, ""):
        assert not own_change.clean(old, own, new, head)


def test_a_clean_merge_has_no_bound_of_changed_lines() -> None:
    more = "new\n" * (own_change.MAX_EDITS + 1)
    assert not own_change.automatic(BEFORE, MINE, BEFORE + more, MINE + more)
    assert own_change.clean(BEFORE, MINE, BEFORE + more, MINE + more)
    assert not own_change.clean(BEFORE, MINE, BEFORE + more, MINE + more + "by hand\n")


def test_a_conflict_or_a_binary_text_is_no_clean_merge() -> None:
    theirs = BEFORE.replace("two", "two base")
    for head in (MINE, theirs, BEFORE, MINE.replace("two own", "two own\ntwo base"), ""):
        assert not own_change.clean(BEFORE, MINE, theirs, head)
    apart = BEFORE.replace("four", "four base")
    merged = MINE.replace("four", "four base")
    assert own_change.clean(BEFORE, MINE, apart, merged)
    old, own, new, head = (text + "\0\n" for text in (BEFORE, MINE, apart, merged))
    assert not own_change.clean(old, own, new, head)


def test_the_same_change_on_both_sides_leaves_nothing_of_it() -> None:
    """Only the reviewed head names the file: the new one holds it as the base branch does."""
    assert difference([code()], [], places("1", "2", "2", "2")) == Difference((), (), ())
    assert difference([code(status="added")], [], places(None, "2", "2", "2")) == Difference((), (), ())
    assert difference([code(status="removed")], [], places("1", None, None, None)) == Difference((), (), ())
    # the base branch made more of it: only the merge of the texts says whether that holds the reviewed change
    [asked] = difference([code()], [], places("1", "2", "3", "3")).merged
    both = MINE.replace("four", "four base")
    assert own_change.resolved(asked, (BEFORE, MINE, both, both), NEW) == own_change.AUTOMATIC
    dropped = BEFORE.replace("four", "four base")
    assert own_change.resolved(asked, (BEFORE, MINE, dropped, dropped), NEW) is None


@pytest.mark.parametrize(
    "found",
    [
        places("1", "2", "1", "1"),  # the merge dropped it, and the base branch never changed the file
        places("1", "2", "3", "1"),  # both are gone
        places("1", "2", None, None),  # the base branch removed the file
        places("1", None, "3", "3"),  # the pull request had removed it
        places(None, "2", "3", "3"),  # both added it
    ],
)
def test_a_change_the_new_head_lost_is_another_change(found: Entries) -> None:
    assert difference([code()], [], found).changed == ("src/a.py",)
    assert difference([], [code()], places("1", "1", "1", "2")).changed == ("src/a.py",)


def test_a_mode_the_same_on_both_sides_or_of_one_side_is_their_merge() -> None:
    def judged(*modes: str) -> tuple[str, ...]:
        one, two, three, four = ((mode, str(at)) for at, mode in enumerate(modes))
        return difference([code()], [code()], (one, two, three, four)).changed

    for modes in (
        (FILE, FILE, PROGRAM, PROGRAM),
        (FILE, PROGRAM, FILE, PROGRAM),
        (FILE, PROGRAM, PROGRAM, PROGRAM),
        (PROGRAM, FILE, PROGRAM, FILE),
    ):
        assert judged(*modes) == ()
    for modes in (
        (FILE, FILE, PROGRAM, FILE),
        (FILE, PROGRAM, FILE, FILE),
        (FILE, PROGRAM, PROGRAM, FILE),
        (FILE, FILE, FILE, PROGRAM),
    ):
        assert judged(*modes) == ("src/a.py",)


def test_a_renamed_file_takes_the_change_of_the_base_in() -> None:
    pure = code(None, "b.py", "renamed", "a.py")
    assert difference([pure], [pure], places("1", "1", "3", "3")) == Difference((), (), ())
    for lost in (places("1", "1", "3", "1"), places("1", "1", "3", "4"), places("1", "2", "3", "4")):
        assert difference([pure], [pure], lost).changed == ("b.py",)
    before, after = (code(patch, "b.py", "renamed", "a.py") for patch in (CODE, CODE.replace(" d", " other")))
    assert difference([before], [after], NEW) == Difference((), (), (), (after,))
