"""U-HUB-automerge: a pull request whose whole change is result rows of test runs needs no review (CONTRIBUTING.md,
"A merge never waives Review 2 or any fix"; `agent_hub.pulls.result_rows`).

Which lists of changed files are result rows alone, and that the facts of such a head hold neither the light checks,
Ready nor the merge for a review nobody recorded, while every other condition and every other head stay as they were.

Red on the old state: no such exemption; `review1` held the head until a review record of it existed."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import hubfacts, review_columns
from agent_hub.automerge.conditions import Conditions, dispatch_wanted, ready_wanted, without_review
from agent_hub.pulls import lists, result_rows
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.automerge import test_hubfacts_backend as world
from tests.platform.hub.automerge.test_conditions import NONE, NOW, broken, missing
from tests.platform.hub.automerge.test_hubfacts_build import NUMBER
from tests.platform.hub.automerge.test_hubfacts_lifecycle import BUILT, HEAD

rules, controller = world.rules, world.controller
"""The stand-ins of the rule modules and of the CI controller's account for the real build (`test_hubfacts_backend`)."""

REPO = "DFXswiss/agent"
LIST = "docs/platform/test-results.csv"
ENTRY = "docs/platform/test-results/01a2ce43-unit.csv"


def _files(*names: str) -> list[dict[str, Any]]:
    return [{"filename": name, "status": "modified"} for name in names]


ROOT = Path(__file__).resolve().parents[4]
MERGED = re.compile(r"is merged (into `develop` directly|once)|Ready and the merge need no review")
"""The sentences of the rule texts that say when a pull request of result rows alone is merged."""


@pytest.mark.parametrize("path", ["CONTRIBUTING.md", "REVIEW.md", "docs/a38.md"])
def test_the_rule_texts_keep_the_check_of_the_rows_for_a_merge_of_result_rows_alone(path: str) -> None:
    """Only the reviews are waived: each sentence that says when such a pull request is merged names the check
    `heavy test rows`, in itself or in the two lines after it, since that check is no light check and can be red while
    the light checks are green.

    Red on the old state: "merged once its light checks pass", which reads as a merge past a red row."""
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    said = [at for at, line in enumerate(lines) if "result rows" in line and MERGED.search(line)]
    assert said, path
    for at in said:
        assert "`heavy test rows`" in "\n".join(lines[at : at + 3]), (path, at + 1)


def test_the_kept_fact_counts_only_for_the_base_it_was_built_for() -> None:
    """The statement asks the base of the facts as well as their head (`result_rows.KEPT`); the scenes of the light
    checks show what it decides (tests/platform/hub/cicontrol/test_controller.py).

    Red on the old state: the head alone, so a pull request moved to another base kept the fact."""
    assert "f.base_ref = p.base" in result_rows.KEPT


def test_the_rule_names_the_list_of_test_runs_the_hub_keeps() -> None:
    """The exempt path of each repository is its own list of test runs, so the rule and the reader cannot drift."""
    for repo, path in result_rows.RULED.items():
        assert lists.PATHS[repo][lists.TESTS] == path


@pytest.mark.parametrize(
    "files",
    [
        _files(LIST),
        _files(ENTRY),
        _files(LIST, ENTRY, "docs/platform/test-results/sub/b.csv"),
        [{"filename": ENTRY, "status": "added"}, {"filename": LIST, "status": "removed"}],
        [{"filename": ENTRY, "status": "renamed", "previous_filename": "docs/platform/test-results/old.csv"}],
    ],
)
def test_result_rows_alone(files: list[dict[str, Any]]) -> None:
    assert result_rows.alone(files, REPO) is True
    assert result_rows.alone(files, REPO.lower()) is True


@pytest.mark.parametrize(
    "files",
    [
        None,  # a list that may be cut or did not read
        [],  # no change at all
        _files(LIST, "src/agent_hub/app.py"),
        _files(LIST, "tests/platform/test_a.py"),
        _files(LIST, "docs/platform/a38.md"),
        _files("docs/platform/measurements/response-times.csv"),  # the other list is no result row of a test run
        _files("docs/platform/test-results.csv.bak"),
        _files("docs/platform/test-results"),
        _files("docs/platform/test-results/"),
        _files("Docs/platform/test-results.csv"),
        _files("x/docs/platform/test-results.csv"),
        [{"status": "modified"}],  # an entry without its name
        [{"filename": ENTRY, "status": "renamed"}],  # a rename without its old name
        [{"filename": ENTRY, "status": "renamed", "previous_filename": "src/a.py"}],
        [{"filename": ENTRY, "status": "modified", "previous_filename": "src/a.py"}],
    ],
)
def test_anything_else_is_not_result_rows_alone(files: list[dict[str, Any]] | None) -> None:
    assert result_rows.alone(files, REPO) is False


def test_a_repository_without_the_rule_is_never_exempt() -> None:
    assert result_rows.alone(_files("docs/test-results.csv"), "DFXswiss/app") is False
    assert result_rows.alone(_files(LIST), "DFXswiss/app") is False


def _built(repo: str, files: list[dict[str, Any]] | None, counted: int | None = None) -> dict[str, Any]:
    """The facts the real build (`hubfacts.build`) keeps of a finished head of `repo` whose changed files GitHub lists
    as `files` (None: the list does not read) and counts as `counted` (default: as many as it lists)."""
    read = world.finished(repo, files=[])
    path = f"/repos/{repo}/pulls/{NUMBER}"
    read.answers[f"{path}/files"] = GitHubAppError("unavailable", 502) if files is None else files
    read.answers[path]["changed_files"] = len(files or ()) if counted is None else counted
    return world.build(read, repo, noticing=())


@pytest.mark.parametrize(
    "files",
    [
        _files(LIST),
        _files(LIST, ENTRY),
        [{"filename": ENTRY, "status": "renamed", "previous_filename": "docs/platform/test-results/old.csv"}],
    ],
    ids=["the list", "the list and an entry", "an entry renamed within the folder"],
)
def test_the_build_keeps_the_fact_for_a_file_list_of_result_rows_alone(
    rules: world.JudgedRules, files: list[dict[str, Any]]
) -> None:
    """`hubfacts.build` with a file list of DFXswiss/agent: the kept facts carry `rows_only` exactly `True`, and the
    facts every decision reads of them say so (`hubfacts.facts_of`).

    Red without the line of the build that keeps the fact: nothing else in the build names it."""
    built = _built(REPO, files)
    assert built[result_rows.KEY] is True
    found = hubfacts.facts_of(hubfacts.Kept(UUID(int=1), NUMBER, HEAD, built, True, ()), Conditions())
    assert found.rows_only is True


@pytest.mark.parametrize(
    ("repo", "files", "counted"),
    [
        (REPO, _files(LIST, "src/agent_hub/app.py"), None),
        (REPO, _files("src/agent_hub/app.py"), None),
        (REPO, _files("docs/platform/measurements/response-times.csv"), None),
        (REPO, [{"filename": ENTRY, "status": "renamed", "previous_filename": "src/a.py"}], None),
        (REPO, [], 0),  # no change at all
        (REPO, _files(LIST), 2),  # GitHub counts more files than it lists: the list is cut
        (REPO, None, 1),  # the list does not read
        ("DFXswiss/other", _files(LIST), None),  # a repository without the rule
    ],
    ids=["rows and code", "code", "the other list", "renamed from code", "no file", "cut", "unread", "no rule"],
)
def test_the_build_leaves_the_fact_out_for_every_other_pull_request(
    rules: world.JudgedRules, repo: str, files: list[dict[str, Any]] | None, counted: int | None
) -> None:
    """The fact is written only while it holds, so the facts and the facts key of every other head stay as they were:
    the key is absent, not false, and the facts every decision reads say `rows_only` false."""
    built = _built(repo, files, counted)
    assert result_rows.KEY not in built
    found = hubfacts.facts_of(hubfacts.Kept(UUID(int=1), NUMBER, HEAD, built, True, ()), Conditions())
    assert found.rows_only is False


@pytest.mark.parametrize("review1", ["missing", None, "clean"])
@pytest.mark.parametrize("review2", ["missing", "waived", "clean"])
def test_result_rows_wait_for_no_review(review1: str | None, review2: str) -> None:
    """Neither the merge, Ready nor the start of the light checks waits for a review nobody recorded."""
    read = broken(review1=review1, review2=review2, rows_only=True)
    facts = without_review(read)
    assert (facts.review1, facts.review2) == ("clean", "clean")
    assert missing(facts) is None
    draft = replace(facts, draft=True, checks="none", guard="missing", mergeable=False)
    assert ready_wanted(draft, NONE, NOW, missing(draft)) is True
    waiting = replace(facts, light_missing=True, checks="none")
    assert dispatch_wanted(waiting, missing(waiting)) is True


def test_a_recorded_defect_still_holds_result_rows() -> None:
    first = without_review(broken(review1="defects", review2="missing", rows_only=True))
    assert (first.review1, first.review2, missing(first)) == ("defects", "clean", "review1")
    second = without_review(broken(review1="missing", review2="defects", rows_only=True))
    assert (second.review1, second.review2, missing(second)) == ("clean", "defects", "review2")
    assert missing(second, Conditions(review2_after=True)) == "review2"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"draft": True}, "draft"),
        ({"draft_hold": "held"}, "draft_hold"),
        ({"checks": "failure"}, "checks"),
        ({"checks": "pending"}, "checks"),
        ({"mergeable": False}, "not_mergeable"),
        ({"wording": False}, "pr_text"),
        ({"from_admin": False}, "not_admin"),
        ({"change_class": "none"}, "not_eligible"),
        ({"no_change_yet": True}, "no_change_yet"),
        ({"base_listed": False}, "base_not_allowed"),
    ],
)
def test_every_other_condition_holds_result_rows_as_any_head(changes: dict[str, Any], reason: str) -> None:
    facts = without_review(broken(review1="missing", review2="missing", rows_only=True, **changes))
    assert missing(facts) == reason


@pytest.mark.parametrize("flag", [False, None, "true", 1])
def test_every_other_head_keeps_its_reviews(flag: object) -> None:
    """Only exactly `True` exempts: a head with anything else is answered as it came."""
    read = broken(review1="missing", review2="missing", rows_only=flag)
    assert without_review(read) is read
    assert missing(read) == "review1"
    assert missing(broken(review2="missing", rows_only=flag)) == "review2"


@pytest.mark.parametrize("records", [False, True])
def test_the_kept_fact_decides_whatever_source_the_reviews_have(records: bool) -> None:
    """`hubfacts.facts_of`: the comments the build parsed and the review columns both read as reviewed for a head of
    result rows alone, and as before for every other head; the fact is part of the facts key."""
    unreviewed = {**BUILT, "review1": "missing", "review2": "missing"}
    plain = hubfacts.Kept(UUID(int=1), 7, HEAD, dict(unreviewed), True, (), reviews=None)
    rows = replace(plain, facts={**unreviewed, result_rows.KEY: True})
    before = hubfacts.facts_of(plain, Conditions(), records=records)
    found = hubfacts.facts_of(rows, Conditions(), records=records)
    assert (before.review1, before.review2, before.rows_only) == ("missing", "missing", False)
    assert (found.review1, found.review2, found.rows_only) == ("clean", "clean", True)
    assert found.facts_key != before.facts_key
    assert missing(found) == missing(hubfacts.facts_of(replace(plain, facts=dict(BUILT)), Conditions()))


def test_the_review_columns_leave_result_rows_reviewed_and_keep_a_defect() -> None:
    """`review_columns.reviews_of`, which every assessment of the kept facts passes while the records decide."""
    facts = broken(review1="clean", review2="clean", rows_only=True)
    none = (None, False, None, False, None, None, None)
    found = review_columns.reviews_of(facts, none)
    assert (found.review1, found.review2) == ("clean", "clean")
    blocked = ("defects", True, None, False, None, None, None)
    held = review_columns.reviews_of(facts, blocked)
    assert (held.review1, held.review2) == ("defects", "clean")
    other = review_columns.reviews_of(replace(facts, rows_only=False), none)
    assert (other.review1, other.review2) == ("missing", "missing")
