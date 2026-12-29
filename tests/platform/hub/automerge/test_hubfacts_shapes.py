"""The shapes of the builds that `warm` asks ahead (`hubfacts.learn`, `hubfacts.SHAPES`, ADR-2939): bounded by
`SHAPES_MAX` repositories, cleared whole when a new one would pass the bound, and holding of a list read page by page
only its first page, so no later page of the head's statuses is ever asked before the page above it was answered
(`hubfacts._ahead`, merge blocker of Review 2 of #3884)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_hub.automerge import hubfacts

HEAD, MERGE, NUMBER = "a" * 40, "b" * 40, 7
PULL = {"head": {"sha": HEAD, "ref": "feature"}, "merge_commit_sha": MERGE}


def page(number: int | str) -> tuple[tuple[str, Any], ...]:
    return hubfacts._asked({"per_page": hubfacts.PAGE, "page": number})


def asks(repo: str) -> list[hubfacts.Ask]:
    """The reads of a build of the repository's pull request as `AppRead` notes them: the pull request, its files and
    three pages of the head's statuses, the pages as `_newest_own` asks them (and one page named as text)."""
    statuses = f"/repos/{repo}/commits/{HEAD}/statuses"
    return [
        hubfacts.Ask("one", f"/repos/{repo}/pulls/{NUMBER}"),
        hubfacts.Ask("list", f"/repos/{repo}/pulls/{NUMBER}/files", (), None, hubfacts.FILE_PAGES),
        hubfacts.Ask("one", statuses, page(1)),
        hubfacts.Ask("one", statuses, page(2)),
        hubfacts.Ask("one", statuses, page("3")),
    ]


def shape(repo: str) -> tuple[hubfacts.Ask, ...]:
    """What `learn` keeps of `asks`: the head and the number as placeholders, no page after the first."""
    return (
        hubfacts.Ask("one", f"/repos/{repo}/pulls/{{number}}"),
        hubfacts.Ask("list", f"/repos/{repo}/pulls/{{number}}/files", (), None, hubfacts.FILE_PAGES),
        hubfacts.Ask("one", f"/repos/{repo}/commits/{{head}}/statuses", page(1)),
    )


class Recorded:
    """A read as `warm` uses it, recording each request by its path and page."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, Any]] = []

    async def get(self, path: str, params: Any = None) -> Any:
        self.asked.append((path, (params or {}).get("page")))
        return PULL if path.endswith(f"/pulls/{NUMBER}") else []

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> Any:
        self.asked.append((path, None))
        return []


def warmed(repo: str) -> list[tuple[str, Any]]:
    read = Recorded()
    asyncio.run(hubfacts.warm(read, repo, NUMBER))  # type: ignore[arg-type]
    return read.asked


def test_the_shapes_are_cleared_at_their_bound_and_keep_only_first_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository already kept takes its new shape in place, a new one at the bound clears all before it is kept;
    every shape, the one kept after the clearing too, holds the first page of the head's statuses alone."""
    monkeypatch.setattr(hubfacts, "SHAPES", {})
    monkeypatch.setattr(hubfacts, "SHAPES_MAX", 3)
    first = [f"o/r{index}" for index in range(3)]
    for repo in first:
        hubfacts.learn(repo, NUMBER, PULL, asks(repo))
    assert {repo: shape(repo) for repo in first} == hubfacts.SHAPES
    hubfacts.learn("o/r1", NUMBER, PULL, asks("o/r1"))  # kept already: nothing is cleared
    assert sorted(hubfacts.SHAPES) == first
    hubfacts.learn("o/new", NUMBER, PULL, asks("o/new"))
    assert {"o/new": shape("o/new")} == hubfacts.SHAPES


def test_warm_never_asks_a_status_page_after_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """`warm` asks what the shape holds: the pull request, its files and the first page of the head's statuses, never a
    later page, before and after the shapes were cleared; a repository whose shape the clearing dropped asks only the
    pull request, which costs the build nothing but the time of its reads one after the other."""
    monkeypatch.setattr(hubfacts, "SHAPES", {})
    monkeypatch.setattr(hubfacts, "SHAPES_MAX", 1)
    hubfacts.learn("o/old", NUMBER, PULL, asks("o/old"))
    pull, statuses = "/repos/o/old/pulls/7", f"/repos/o/old/commits/{HEAD}/statuses"
    # the pull request once to fill the shape's placeholders, once as the shape's own first read
    expected = [(pull, None), (pull, None), (f"{pull}/files", None), (statuses, 1)]
    assert sorted(warmed("o/old"), key=str) == sorted(expected, key=str)
    hubfacts.learn("o/new", NUMBER, PULL, asks("o/new"))
    assert warmed("o/old") == [(pull, None)]
    found = warmed("o/new")
    assert [number for path, number in found if path.endswith("/statuses")] == [1]
