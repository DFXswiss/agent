"""U-HUB-review-carry without PostgreSQL (ADR-2930): `agent_hub.pulls.own_change` decides whether the own change of a
pull request is the same at two of its heads. Every difference it does not know makes the review lapse."""

from __future__ import annotations

import pytest

from agent_hub.pulls import own_change
from agent_hub.pulls.own_change import File

HEADER = "test,last_run,duration_seconds,cpu_cores,result,ignored_until"
CODE = "@@ -1,3 +1,3 @@ def one():\n a\n-b\n+c\n d"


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
        (code("", status="renamed", previous="x"), code("", status="renamed", previous="y"), ("src/a.py",)),
        (code("", status="renamed", previous="x"), code("", status="renamed", previous="x"), ()),
    ],
)
def test_a_file_is_the_same_by_its_patch_alone(before: File, after: File, changed: tuple[str, ...]) -> None:
    found = own_change.difference([before], [after])
    assert (found.changed, found.unpatched, found.kept) == (changed, frozenset(), ())


def test_a_file_more_or_less_is_another_change() -> None:
    one, two = code(), code(name="src/b.py")
    assert own_change.difference([one], [one, two]).changed == ("src/b.py",)
    assert own_change.difference([one, two], [two]).changed == ("src/a.py",)
    assert own_change.difference([one, two], [two, one]).changed == ()


def test_a_file_without_a_patch_is_the_same_only_by_its_contents() -> None:
    found = own_change.difference([code(None)], [code(None)])
    assert (found.changed, found.unpatched) == (("src/a.py",), frozenset({"src/a.py"}))
    assert own_change.difference([code(None)], [code(None, status="added")]).unpatched == frozenset()
    assert own_change.same_contents("1", "2", "1", "2")
    assert own_change.same_contents(None, "2", None, "2")
    assert not own_change.same_contents("1", "2", "1", "3")
    assert not own_change.same_contents("1", "2", "3", "2")


def markdown(*lines: str) -> File:
    return code("\n".join(("@@ -1,2 +1,3 @@", *lines)), "docs/a.md")


@pytest.mark.parametrize(
    ("after", "same"),
    [
        ((" - one", " - theirs", "+- own", " - end"), True),  # develop added an entry at the same place
        ((" - one", "+- own", " - theirs"), True),
        ((" - other", "+- own", " - another"), False),  # neither neighbour is the same: it moved
        ((" - one", "+- own", "+- more", " - end"), False),
        ((" - one", "+- changed", " - end"), False),
        ((" - one", " - end"), False),
    ],
)
def test_a_markdown_file_is_the_same_by_its_own_lines_in_their_place(after: tuple[str, ...], same: bool) -> None:
    before = markdown(" - one", "+- own", " - end")
    found = own_change.difference([before], [markdown(*after)])
    assert (found.changed == (), found.kept == ("docs/a.md",)) == (same, same)
    # the same lines in a code file are no list
    assert own_change.difference([code(before.patch)], [code(markdown(*after).patch)]).changed == ("src/a.py",)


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
