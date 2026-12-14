"""What the reader computes at write time (ADR-1137 sections 3, 5 and 7): the shared derivation (`pulls.derive`),
the reader's own facts for it (`pulls.rules`) and the frame `pulls` (`pulls.frames`)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.pulls import derive, frames, rules
from agent_hub.pulls.derive import Facts
from agent_hub.pulls.rules import ReviewComment, RunState
from agent_hub.stream.publish import Audience, MemoryPublisher, set_publisher

HEAD = "4c1f0e6a9b2d3c5e7f8091a2b3c4d5e6f7a8b9c0"
OLD = "0123456789abcdef0123456789abcdef01234567"
AT = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
READY = Facts(
    state="open",
    draft=False,
    title="01a273cf - Hub pulls: the reader",
    labels=(),
    base="develop",
    head="feat/reader",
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
def test_githubs_rollup_state_for_the_reconciliations_comparison(rollup: str | None, ci: str) -> None:
    assert rules.ci_of(rollup) == ci


@pytest.mark.parametrize(
    ("results", "state", "counts"),
    [
        ([], "none", {}),
        (["success", "neutral", "skipped"], "success", {"success": 1, "neutral": 1, "skipped": 1}),
        (["success", None], "pending", {"success": 1, "pending": 1}),
        (["success", "stale"], "pending", {"success": 1, "stale": 1}),
        (["success", None, "timed_out"], "failure", {"success": 1, "pending": 1, "timed_out": 1}),
        (["error"], "failure", {"error": 1}),
    ],
)
def test_the_ci_rollup_of_a_head(results: list[str | None], state: str, counts: dict[str, int]) -> None:
    assert derive.rollup(results) == (state, counts)


def test_the_counting_base() -> None:
    assert derive.counting_base(("develop", "main"), "main") == "develop"
    assert derive.counting_base(("main",), "main") == "main"
    assert derive.counting_base(("main",), None) is None


def test_the_newest_review_of_each_run_counts() -> None:
    comments = [
        ReviewComment(10, 1, OLD, "no_defect", AT),
        ReviewComment(11, 1, HEAD, "defects", AT + timedelta(minutes=1)),
        ReviewComment(9, 1, HEAD, "no_defect", AT + timedelta(minutes=1)),
        ReviewComment(12, 2, HEAD, "no_defect", AT),
    ]
    assert rules.reviews(comments) == (RunState(3, "defects", HEAD), RunState(1, "no_defect", HEAD))
    assert rules.reviews([]) == (RunState(), RunState())


def test_one_review_authors_match_without_case() -> None:
    assert rules.one_review("Dev-One", ("dev-one", "other"))
    assert not rules.one_review("dev-two", ("dev-one",))
    assert not rules.one_review("dev-one", ())


def test_merge_ready_needs_every_fact() -> None:
    ready = derive.derive(READY, "develop")
    assert (ready.merge_ready, ready.pull_class, ready.counted, ready.release) == (True, "merge_ready", True, False)
    assert ready.columns() == {
        "class": "merge_ready",
        "counted": True,
        "merge_ready": True,
        "release": False,
        "review1_on_head": True,
        "review2_on_head": True,
    }
    for change in (
        {"state": "merged"},
        {"draft": True},
        {"mergeable": "conflict"},
        {"mergeable": None},
        {"mergeable_current": False},
        {"ci": "pending"},
        {"ci": "none"},
        {"review1_result": "defects"},
        {"review1_head_sha": OLD},
        {"review2_result": None},
        {"review2_result": "invalid"},
        {"review2_head_sha": OLD},
    ):
        assert not derive.derive(replace(READY, **change), "develop").merge_ready, change
    # the one-review waiver: Review 1 alone suffices, never without it
    alone = replace(READY, review2_result=None, review2_head_sha=None)
    assert derive.derive(alone, "develop", one_review=True).merge_ready
    assert not derive.derive(replace(alone, review1_result=None), "develop", one_review=True).merge_ready


def test_counted_and_release() -> None:
    assert not derive.derive(replace(READY, base="main"), "develop").counted
    assert not derive.derive(READY, None).counted
    release = derive.derive(replace(READY, head="develop", base="staging"), "develop")
    assert (release.release, release.counted, release.pull_class) == (True, False, "release")


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"head": "staging", "draft": True}, "release"),
        ({"title": "Superseded by #3", "draft": True}, "superseded"),
        ({"labels": ("SUPERSEDED",)}, "superseded"),
        ({"draft": True, "mergeable": "conflict"}, "draft"),
        ({"mergeable": "conflict", "ci": "failure"}, "conflict"),
        ({"ci": "failure"}, "red"),
        ({}, "merge_ready"),
        ({"ci": "pending"}, "waiting"),
        ({"review2_result": "defects"}, "waiting"),
    ],
)
def test_the_first_class_that_applies(change: dict[str, object], expected: str) -> None:
    assert derive.derive(replace(READY, **change), "develop").pull_class == expected  # type: ignore[arg-type]


@pytest.fixture
def published() -> Iterator[MemoryPublisher]:
    found = MemoryPublisher()
    previous = set_publisher(found)
    try:
        yield found
    finally:
        set_publisher(previous)


def test_the_frame_pulls_once_per_organization(published: MemoryPublisher) -> None:
    first, second = UUID(int=2), UUID(int=1)
    assert frames.send([first, str(second), first]) == [second, first]
    assert [(item.audience, item.frame, item.data) for item in published.items()] == [
        (Audience("org", second), "pulls", {"org_id": str(second)}),
        (Audience("org", first), "pulls", {"org_id": str(first)}),
    ]
    assert frames.send([]) == []
