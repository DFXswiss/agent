"""What the reader computes at write time (ADR-1137 section 5, ADR-1035 section 6 as amended; `pulls.rules`)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.pulls import rules
from agent_hub.pulls.rules import Facts, ReviewComment, RunState

HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
OLD = "0123456789abcdef0123456789abcdef01234567"
AT = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
CLEAN = RunState(1, "no_defect", HEAD, True)
READY = Facts(
    state="open",
    draft=False,
    head="feat/reader",
    title="01a273cf - Hub pulls: the reader",
    labels=(),
    mergeable="clean",
    mergeable_current=True,
    ci="success",
    review1=CLEAN,
    review2=CLEAN,
    waived=False,
)


@pytest.mark.parametrize(
    ("rollup", "ci"),
    [
        ("SUCCESS", "success"),
        ("FAILURE", "failure"),
        ("ERROR", "failure"),
        ("PENDING", "pending"),
        ("EXPECTED", "pending"),
        (None, "none"),
        ("SOMETHING_NEW", "none"),
    ],
)
def test_the_ci_of_a_head_is_githubs_rollup(rollup: str | None, ci: str) -> None:
    assert rules.ci_of(rollup) == ci


def test_the_counts_per_outcome() -> None:
    assert rules.ci_counts(["success", "failure", "success", "pending"]) == {"failure": 1, "pending": 1, "success": 2}
    assert rules.ci_counts([]) == {}


def test_release_and_counted() -> None:
    assert rules.release("develop")
    assert rules.release("staging")
    assert not rules.release("main")
    assert not rules.release("feat/x")
    listed = ("develop", "staging", "main")
    assert rules.counted("feat/x", "develop", default_branch="main", listed=listed)
    assert not rules.counted("feat/x", "main", default_branch="main", listed=listed)
    assert not rules.counted("develop", "staging", default_branch="main", listed=listed)
    # a repository without develop counts the pull requests into its default branch
    assert rules.counted("feat/x", "main", default_branch="main", listed=("main",))
    assert not rules.counted("feat/x", "other", default_branch="main", listed=("main",))
    assert not rules.counted("feat/x", "main", default_branch=None, listed=("main",))


def test_superseded_by_title_or_label_without_case() -> None:
    assert rules.superseded("Superseded by #12", ())
    assert rules.superseded("Fix", ("SUPERSEDED",))
    assert not rules.superseded("Fix", ("bug",))


def test_the_newest_review_of_each_run_counts() -> None:
    comments = [
        ReviewComment(10, 1, OLD, "no_defect", AT),
        ReviewComment(11, 1, HEAD, "defects", AT + timedelta(minutes=1)),
        ReviewComment(9, 1, HEAD, "no_defect", AT + timedelta(minutes=1)),
        ReviewComment(12, 2, HEAD, "no_defect", AT),
    ]
    first, second = rules.reviews(comments, HEAD)
    assert first == RunState(3, "defects", HEAD, True)
    assert second == RunState(1, "no_defect", HEAD, True)
    assert not first.no_defect_on_head
    assert second.no_defect_on_head
    assert rules.reviews([], HEAD) == (RunState(), RunState())
    assert rules.reviews([ReviewComment(1, 2, OLD, "no_defect", AT)], HEAD)[1] == RunState(1, "no_defect", OLD, False)


def test_one_review_authors_match_without_case() -> None:
    assert rules.one_review("Dev-One", ("dev-one", "other"))
    assert not rules.one_review("dev-two", ("dev-one",))
    assert not rules.one_review("dev-one", ())


def test_merge_ready_needs_every_fact() -> None:
    assert rules.merge_ready(READY)
    assert rules.class_of(READY) == "merge_ready"
    for change in (
        {"state": "merged"},
        {"draft": True},
        {"mergeable": "conflict"},
        {"mergeable": None},
        {"mergeable_current": False},
        {"ci": "pending"},
        {"ci": "none"},
        {"review1": RunState(1, "defects", HEAD, True)},
        {"review1": RunState(1, "no_defect", OLD, False)},
        {"review2": RunState()},
        {"review2": RunState(1, "invalid", HEAD, True)},
    ):
        assert not rules.merge_ready(replace(READY, **change)), change
    # the one-review waiver: Review 1 alone suffices
    assert rules.merge_ready(replace(READY, review2=RunState(), waived=True))
    assert not rules.merge_ready(replace(READY, review1=RunState(), waived=True))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"head": "develop", "draft": True}, "release"),
        ({"head": "staging"}, "release"),
        ({"title": "Superseded by #3", "draft": True}, "superseded"),
        ({"labels": ("superseded",)}, "superseded"),
        ({"draft": True, "mergeable": "conflict"}, "draft"),
        ({"mergeable": "conflict", "ci": "failure"}, "conflict"),
        ({"ci": "failure"}, "red"),
        ({}, "merge_ready"),
        ({"ci": "pending"}, "waiting"),
        ({"mergeable": None}, "waiting"),
        ({"review2": RunState(1, "defects", HEAD, True)}, "waiting"),
    ],
)
def test_the_first_class_that_applies(change: dict[str, object], expected: str) -> None:
    assert rules.class_of(replace(READY, **change)) == expected  # type: ignore[arg-type]
