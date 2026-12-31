"""The CI rollup and the fields computed at write time of a core pull request (ADR-1137 section 5,
`agent_hub.pulls.derive`)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent_hub.pulls import derive, read

HEAD = "a" * 40
OLD = "b" * 40
READY = derive.Facts(
    state="open",
    draft=False,
    title="01a273cf - A change",
    labels=["ci"],
    base="develop",
    head="feature",
    head_sha=HEAD,
    mergeable="clean",
    mergeable_current=True,
    ci="success",
    review1_result="no_defect",
    review1_head_sha=HEAD,
    review2_result="no_defect",
    review2_head_sha=HEAD,
)


@pytest.mark.parametrize(
    ("results", "state", "counts"),
    [
        ([], "none", {}),
        (["success", "skipped", "neutral"], "success", {"success": 1, "skipped": 1, "neutral": 1}),
        (["success", None], "pending", {"success": 1, "pending": 1}),
        (["success", "stale"], "pending", {"success": 1, "stale": 1}),
        ([None, "cancelled"], "failure", {"pending": 1, "cancelled": 1}),
        (["error", "success"], "failure", {"error": 1, "success": 1}),
    ],
)
def test_the_rollup_of_a_head(results: list[str | None], state: str, counts: dict[str, int]) -> None:
    assert derive.rollup(results) == (state, counts)


def test_a_pull_request_with_every_condition_is_merge_ready_and_counted() -> None:
    found = derive.derive(READY, "develop")
    assert found == derive.Derived("merge_ready", True, True, False, True, True)
    assert found.columns() == {
        "class": "merge_ready",
        "counted": True,
        "merge_ready": True,
        "release": False,
        "review1_on_head": True,
        "review2_on_head": True,
    }


@pytest.mark.parametrize(
    ("change", "pull_class", "merge_ready"),
    [
        ({"head": "develop"}, "release", True),
        ({"head": "staging", "draft": True}, "release", False),
        ({"title": "Superseded by #2"}, "superseded", True),
        ({"labels": ["SUPERSEDED"]}, "superseded", True),
        ({"draft": True}, "draft", False),
        ({"mergeable": "conflict"}, "conflict", False),
        ({"ci": "failure"}, "red", False),
        ({"ci": "pending"}, "waiting", False),
        ({"mergeable_current": False}, "waiting", False),
        ({"mergeable": None}, "waiting", False),
        ({"state": "closed"}, "waiting", False),
        ({"review1_result": "defects"}, "waiting", False),
        ({"review1_head_sha": OLD}, "waiting", False),
        ({"review2_result": None}, "waiting", False),
        ({"review2_head_sha": OLD}, "waiting", False),
    ],
)
def test_the_first_class_that_applies(change: dict[str, Any], pull_class: str, merge_ready: bool) -> None:
    found = derive.derive(replace(READY, **change), "develop")
    assert (found.pull_class, found.merge_ready) == (pull_class, merge_ready)
    # the summary looks for the ready ones it counts in these classes alone
    assert not (found.counted and found.merge_ready) or found.pull_class in read.READY_CLASSES


def test_merge_ready_takes_the_reviews_of_every_merge() -> None:
    """One rule (ADR-1153): `merge_ready` needs exactly what the review rule of every merge needs - a Review 1 and a
    Review 2 of the head without defects - so Review 1 alone, the one-review waiver's case, is never ready to merge."""
    alone = replace(READY, review2_result=None, review2_head_sha=None)
    found = derive.derive(alone, "develop")
    assert (found.pull_class, found.merge_ready, found.review2_on_head) == ("waiting", False, False)
    assert derive.reviewed(READY)
    for change in (
        {"review2_result": None, "review2_head_sha": None},
        {"review2_result": "defects"},
        {"review2_head_sha": OLD},
        {"review1_result": None},
        {"review1_head_sha": OLD},
    ):
        assert not derive.reviewed(replace(READY, **change)), change


def test_counted_needs_the_counting_base_and_no_release() -> None:
    assert derive.derive(replace(READY, base="main"), "develop").counted is False
    assert derive.derive(READY, None).counted is False
    assert derive.derive(replace(READY, head="develop", base="staging"), "staging").counted is False
    assert derive.derive(replace(READY, base="main"), "main").counted is True


def test_the_counting_base_is_develop_where_listed_else_the_default_branch() -> None:
    assert derive.counting_base(["main", "develop"], "main") == "develop"
    assert derive.counting_base(["main"], "main") == "main"
    assert derive.counting_base([], None) is None


@pytest.mark.parametrize(
    ("ci", "own", "state"),
    [
        ("success", (), "success"),
        ("none", (), "none"),
        ("none", ("pending",), "pending"),
        ("none", ("success",), "success"),
        ("none", ("success", "failure"), "failure"),
        ("none", ("success", "pending"), "pending"),
        ("success", ("success", "success"), "success"),
        ("success", ("success", "pending"), "pending"),
        ("success", ("failure", "success"), "failure"),
        ("pending", ("error",), "failure"),
        ("failure", ("success",), "failure"),
        ("pending", ("success",), "pending"),
        ("success", ("neutral", "pending"), "pending"),
        ("success", ("pending", "cancelled"), "failure"),
    ],
)
def test_github_s_state_of_a_head_is_the_stored_one_and_the_hub_s_own_entries(
    ci: str, own: tuple[str, ...], state: str
) -> None:
    """ADR-2915, ADR-1661, ADR-3794: the stored CI leaves the hub's own statuses and the shown runs out, GitHub's
    `statusCheckRollup` counts them."""
    assert derive.with_own(ci, own) == state


@pytest.mark.parametrize("name", ["agent/hub", "agent/light-checks"])
def test_the_hub_s_own_statuses_are_no_check(name: str) -> None:
    assert not derive.counts_as_check("status", name)
    assert derive.counts_as_check("check_run", name)  # a check run of that name is somebody's check
    assert derive.counts_as_check("status", "agent/migrations")
    # Review 2 of #3240: a reviewed head without any check stays without one, and is not ready to merge
    state, counts = derive.rollup("success" for kind in ("status",) if derive.counts_as_check(kind, name))
    assert (state, counts) == ("none", {})
    found = derive.derive(replace(READY, ci=state), "develop")
    assert (found.pull_class, found.merge_ready) == ("waiting", False)


def run(github_id: int, conclusion: str | None, workflow: str = "", name: str = "test") -> derive.CheckRow:
    return derive.CheckRow("check_run", workflow, name, github_id, conclusion)


@pytest.mark.parametrize(
    ("ci", "rows", "newest"),
    [
        # a failed run and its re-run that passed; the highest run counts where several supersede it
        ("failure", [run(1, "failure", "CI"), run(9, "success")], 9),
        ("pending", [run(1, None, "CI"), run(9, "success")], 9),
        ("failure", [run(1, "failure"), run(8, "success", "CI"), run(9, "success", "Nightly")], 9),
        ("failure", [run(1, "failure", "CI"), run(9, "success"), run(10, "success", "Nightly")], 9),
        # two failures, each superseded; and one of them superseded by none
        ("failure", [run(1, "failure", "CI"), run(3, "failure", "Nightly"), run(9, "success")], 9),
        ("failure", [run(1, "failure", "CI"), run(9, "success"), run(2, "failure", name="lint")], None),
        # a re-run that failed gives the red CI itself
        ("failure", [run(1, "success", "CI"), run(9, "failure")], None),
        ("failure", [run(1, "failure", "CI"), run(9, "failure")], None),
        # runs of one name in two named workflows supersede each other never, nor does one that contradicts itself
        ("failure", [run(1, "failure", "CI"), run(9, "success", "Nightly")], None),
        ("failure", [run(1, "failure", derive.apart(1)), run(9, "success")], None),
        # no row gives the state (`Stored.miscounted`)
        ("failure", [run(1, None, "CI"), run(9, "success")], None),
        ("failure", [], None),
    ],
)
def test_the_newest_run_that_supersedes_what_stands_behind_the_ci(
    ci: str, rows: list[derive.CheckRow], newest: int | None
) -> None:
    """Review 2 of #4599: the order of the rows says nothing."""
    assert derive.superseded_by(ci, rows) == newest
    assert derive.superseded_by(ci, rows[::-1]) == newest


def test_the_newest_run_that_supersedes_another_one() -> None:
    rows = [run(1, "success", "CI"), run(9, None), run(12, "failure", "Nightly"), run(20, "success", name="lint")]
    assert derive.newest_superseding(rows) == 12, "12 supersedes 9, whose workflow is unknown"
    assert derive.newest_superseding(rows[:2]) == 9
    assert derive.newest_superseding([rows[0], rows[2], rows[3]]) == 0
    assert derive.newest_superseding([]) == 0


def test_the_status_of_a_heavy_check_is_no_check() -> None:
    """ADR-4552: only a status of a context the base's definition names heavy; any other one and a check run count."""
    heavy = frozenset({"agent/coverage"})
    assert not derive.counts_as_check("status", "agent/coverage", heavy)
    assert derive.counts_as_check("status", "agent/coverage")
    assert derive.counts_as_check("check_run", "agent/coverage", heavy)
    for name in ("agent/format", "agent/ci", "heavy test rows"):
        assert derive.counts_as_check("status", name, heavy)
