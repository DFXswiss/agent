"""Parity of the backbone's call `text.wording` (`agent_hub.automerge.rules.text_read`, ADR-1316 P5 piece 4) with the
device's original (`agent_runner.github.automerge.text_keeps` over `agent_runner.github.pull_text`): the device reads a
double of GitHub, the hub reads the same answers through a double of the backbone's `read.GitHubRead`, and both must
give the same fact `wording` - for every `CONTRIBUTING.md`, pull request and file list of `test_text_parity.py`, the
places GitHub keeps `CONTRIBUTING.md`, answers out of form and reads that fail. A `read.HOLDING` code is the one place
they differ on purpose: the hub re-raises it, the device read a failing value."""

from __future__ import annotations

import asyncio
import base64
import itertools
from typing import Any

import pytest

from agent_hub.automerge.rules import text, text_read
from agent_hub.pulls.github_app import GitHubAppError
from agent_runner.github.client import GitHubError
from tests.platform.hub.automerge.rules import device_original as device

from .fake_github import FakeGitHub
from .test_text_parity import CONTRIBUTING_TEXTS, GOOD, PULLS, TITLE, entry

CODES = {"invalid_response": "invalid_answer"}
"""The device client's kinds that the hub's App client names otherwise."""


class Fake(FakeGitHub):
    """`FakeGitHub` whose paged lists may fail too (an exception in place of the list)."""

    async def items(
        self, path: str, *, key: str | None = None, max_pages: int = 100, query: dict[str, str] | None = None
    ) -> list[Any]:
        found: Any = self.lists.get(path, [])
        if isinstance(found, Exception):
            raise found
        return list(found)


class Read:
    """The backbone's `read.GitHubRead` over the answers of a `Fake` (a `GitHubError` is a `GitHubAppError` of the
    same code, with its status)."""

    def __init__(self, fake: Fake) -> None:
        self.fake = fake
        self.asked: list[str] = []
        """Every path `get` was asked for, in order."""

    @staticmethod
    def _error(error: GitHubError) -> GitHubAppError:
        return GitHubAppError(CODES.get(error.kind, error.kind), error.status)

    async def get(self, path: str, params: Any = None) -> Any:
        self.asked.append(path)
        try:
            return (await self.fake.request("GET", path)).data
        except GitHubError as error:
            raise self._error(error) from None

    async def items(self, path: str, *, key: str | None = None, params: Any = None, max_pages: int = 10) -> list[Any]:
        try:
            return await self.fake.items(path)
        except GitHubError as error:
            raise self._error(error) from None

    async def file(self, repo: str, path: str, ref: str) -> str | None:  # `wording` reads no file
        raise AssertionError(path)


def contents(text_: str) -> dict[str, Any]:
    return {"encoding": "base64", "content": base64.b64encode(text_.encode()).decode("ascii")}


def world(contributing: Any, files: Any, *, path: str = "CONTRIBUTING.md", listing: Any = None) -> Fake:
    """GitHub with `contributing` at `path`; the listing of `.github` names the file there, as GitHub's does (`listing`
    replaces it; a world without a file under `.github` has no such directory unless `listing` gives one)."""
    answers: dict[str, Any] = {}
    if contributing is not None:
        answers[f"/repos/o/r/contents/{path}"] = contributing
        if path.startswith(".github/"):
            answers["/repos/o/r/contents/.github"] = [{"name": path.split("/")[1], "type": "file"}]
    if listing is not None:
        answers["/repos/o/r/contents/.github"] = listing
    return Fake(answers=answers, lists={"/repos/o/r/pulls/1/files": files})


def agree(fake: Fake, pull: dict[str, Any]) -> bool:
    expected = asyncio.run(device.text_keeps(fake, "o/r", 1, pull))  # type: ignore[arg-type]
    found, _both = asyncio.run(text.wording(Read(fake), "o/r", 1, pull))
    assert found == expected, (pull, fake.answers, fake.lists)
    return found


FILE_LISTS: list[Any] = [[entry("a.md")], [entry("a.py")], ["x"], [], GitHubError("invalid_response")]


@pytest.mark.parametrize("contributing", CONTRIBUTING_TEXTS)
def test_the_wording_agrees(contributing: str | None) -> None:
    found = None if contributing is None else contents(contributing)
    for pull, files in itertools.product([*PULLS, {"title": TITLE, "body": GOOD, "changed_files": "x"}], FILE_LISTS):
        for path in ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", "docs/CONTRIBUTING.md"):
            agree(world(found, files, path=path), {**pull, "base": pull.get("base", {"ref": "develop"})})
        agree(world(found, files), {key: value for key, value in pull.items() if key != "base"})


def test_a_good_text_keeps_the_rule() -> None:
    contributing = contents(CONTRIBUTING_TEXTS[2] or "")
    assert agree(world(contributing, [entry("a.py")]), {"title": TITLE, "body": GOOD, "changed_files": 1}) is True
    assert agree(world(contributing, [entry("a.py")]), {"title": "x", "body": GOOD, "changed_files": 1}) is False


@pytest.mark.parametrize(
    "answer",
    [
        {"encoding": "base64"},
        {"content": 5},
        "not an object",
        {"content": "!!!not base64"},
        {"content": base64.b64encode(b"\xff\xfe no utf-8").decode("ascii")},
        GitHubError("unreachable"),
        GitHubError("server_error", status=502),
    ],
)
def test_an_odd_contributing_answer_agrees(answer: Any) -> None:
    agree(world(answer, [entry("a.py")]), {"title": TITLE, "body": GOOD, "changed_files": 1, "base": {"ref": "x"}})


HIDDEN = "/repos/o/r/contents/.github/CONTRIBUTING.md"
UNTOLD: list[Any] = [
    GitHubError("server_error", status=502),  # a listing that fails otherwise: the file is asked as before
    GitHubError("unreachable"),
    {"name": ".github", "type": "file"},  # no directory listing
    [{"name": f"f{index}", "type": "file"} for index in range(1000)],  # a listing that may be cut
    ["CONTRIBUTING.md"],  # entries that are no objects
    [{"name": 5, "type": "file"}],  # an entry whose name is no string
    [{"type": "file"}, {"name": "README.md", "type": "file"}],  # an entry without a name
]
"""Listings that do not tell whether `.github/CONTRIBUTING.md` exists: `_named` asks the file as before."""


@pytest.mark.parametrize("listing", UNTOLD)
def test_a_listing_that_does_not_tell_asks_the_file_as_before(listing: Any) -> None:
    """The file under `.github` is asked and binds: `contributing` names its path, and a title its rule refuses is
    refused by hub and device alike (skipping the file would judge it under no rule, which lets it pass)."""
    contributing = contents(CONTRIBUTING_TEXTS[2] or "")
    for path in (".github/CONTRIBUTING.md", "CONTRIBUTING.md"):
        fake = world(contributing, [entry("a.py")], path=path, listing=listing)
        found = asyncio.run(text_read.contributing(Read(fake), "o/r", "x"))
        assert found is not None
        assert found[1] == path
        agree(fake, {"title": TITLE, "body": GOOD, "changed_files": 1, "base": {"ref": "x"}})
        assert agree(fake, {"title": "x", "body": GOOD, "changed_files": 1, "base": {"ref": "x"}}) is False


def test_a_listing_below_githubs_limit_without_the_name_skips_the_file() -> None:
    """999 entries are a whole listing: without `CONTRIBUTING.md` among them the path is not asked."""
    contributing = contents(CONTRIBUTING_TEXTS[2] or "")
    listing = [{"name": f"f{index}", "type": "file"} for index in range(999)]
    read = Read(world(contributing, [entry("a.py")], listing=listing))
    assert asyncio.run(text_read.contributing(read, "o/r", "x")) is not None
    assert HIDDEN not in read.asked
    assert read.asked[0] == "/repos/o/r/contents/.github"


def test_the_name_in_the_listing_is_compared_as_github_compares_a_path() -> None:
    """GitHub's contents API compares a path with its case: a `.github/contributing.md` is not the file asked."""
    contributing = contents(CONTRIBUTING_TEXTS[2] or "")
    fake = world(contributing, [entry("a.py")], listing=[{"name": "contributing.md", "type": "file"}])
    fake.answers["/repos/o/r/contents/.github/contributing.md"] = contents("other")
    assert agree(fake, {"title": TITLE, "body": GOOD, "changed_files": 1}) is True
    read = Read(fake)
    assert asyncio.run(text_read.contributing(read, "o/r", "x")) is not None
    assert HIDDEN not in read.asked


@pytest.mark.parametrize("held", ["contributing", "files"])
def test_a_held_read_is_raised(held: str) -> None:
    contributing = contents(CONTRIBUTING_TEXTS[2] or "")
    fake = world(GitHubError("rate_limited") if held == "contributing" else contributing, GitHubError("rate_limited"))
    pull = {"title": TITLE, "body": GOOD, "changed_files": 1}
    assert asyncio.run(device.text_keeps(fake, "o/r", 1, pull)) is False  # type: ignore[arg-type]
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(text.wording(Read(fake), "o/r", 1, pull))
    assert raised.value.code == "rate_limited"


def test_a_file_list_that_fails_otherwise_holds_the_wording() -> None:
    """Only a list cut at the page cap (an answer out of form without a status) is no list; any other failure of the
    read fails it, and the fact is false, as on the device; it says nothing of the summary blocks."""
    fake = world(contents(CONTRIBUTING_TEXTS[2] or ""), GitHubError("invalid_response", status=500))
    with pytest.raises(GitHubAppError):
        asyncio.run(text_read.files(Read(fake), "o/r", 1, 1))
    pull = {"title": TITLE, "body": GOOD, "changed_files": 1}
    assert agree(fake, pull) is False
    assert asyncio.run(text.wording(Read(fake), "o/r", 1, pull)) == (False, True)


@pytest.mark.parametrize("label", ["DE:\n", "**DE:** "])
def test_a_missing_german_block_is_its_own_fact_and_leaves_the_wording(label: str) -> None:
    """ADR-702, amendment of 2026-12-26: `GOOD` has only `EN:`, which holds Ready (`summary_both`), never the merge
    (`wording`); a text that breaks another rule as well fails both facts, and one with both blocks keeps both."""
    fake = world(contents(CONTRIBUTING_TEXTS[2] or ""), [entry("a.py")])

    def facts(body: str) -> tuple[bool, bool]:
        return asyncio.run(text.wording(Read(fake), "o/r", 1, {"title": TITLE, "body": body, "changed_files": 1}))

    assert facts(GOOD) == (True, False)
    assert facts("EN:\nOnly a summary.") == (False, False)
    assert facts("") == (False, False)
    assert facts(GOOD[GOOD.index("## Production impact") :]) == (True, False)
    assert facts(GOOD.replace("\n\n## Production impact", "\n\nDE:\n\n## Production impact", 1)) == (True, False)
    both = GOOD.replace(
        "\n\n## Production impact", f"\n\n{label}Der Hub lehnt solche Texte ab.\n\n## Production impact", 1
    )
    assert facts(both) == (True, True)
    # a text that reports review results holds the merge, and Ready as well while a block is missing beside it
    reports = "The hub refuses texts that break the rule."
    assert facts(GOOD.replace(reports, "Review 1: no defects.")) == (False, False)
    assert facts(both.replace(reports, "Review 1: no defects.")) == (False, True)
    # so does a text whose labels are misplaced, also one that reports review results before them
    for early in ("Early.\n\n", "Review 1: no defects.\n\n"):
        assert facts(early + GOOD) == (False, False)
        assert facts(early + both) == (False, True)
    # and one with an unclosed <details>
    assert facts(GOOD + "\n<details>\n") == (False, False)
    assert facts(both + "\n<details>\n") == (False, True)
    # a block without a word is missing
    assert facts(both.replace("Der Hub lehnt solche Texte ab.", "<span></span>")) == (True, False)


@pytest.mark.parametrize(
    ("body", "both"),
    [
        ("EN:\nReview 1: no defects.\n\nDE:\nEins.\n", False),
        ("EN:\nOne.\n\nDE:\n", False),
        ("", False),
        ("EN:\nOne.\n\nDE:\nEins.\n", True),
    ],
)
def test_a_repository_that_requires_only_the_summary_holds_no_merge(body: str, both: bool) -> None:
    """ADR-702, amendment of 2026-12-26: there no text holds a merge (`wording`), and a broken one holds Ready."""
    fake = world(contents(CONTRIBUTING_TEXTS[4] or ""), [entry("a.py")])
    pull = {"title": "A title", "body": body, "changed_files": 1}
    assert agree(fake, pull) is True
    assert asyncio.run(text.wording(Read(fake), "o/r", 1, pull)) == (True, both)
