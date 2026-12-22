"""The runs of a core pull request count a Review 2 only of the policy's model (`agent_hub.pulls.store.counted_review`).

Review 1 of #1947 on e1d3b14: a clean Review 2 of another model than the approval policy requires for the base made the
head `merge_ready` in the overview (`derive.derive` on `review2_result`), although the guard and auto-merge refuse it
(`review_rule=review2_model`, ADR-1153 decision 3). The reader now leaves such a Review 2 out of the runs, as the
coordinator does (`coordinator.store.reviews_of`), and keeps every comment with its model in `hub.core_review`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge.rules import policy
from agent_hub.coordinator import texts
from agent_hub.pulls import store
from agent_hub.pulls.a38_reviews import Review

AT = datetime(2026, 12, 21, 18, 0, tzinfo=UTC)
HEAD = "a" * 40


def test_the_model_is_the_policy_s() -> None:
    model = store.review2_model("DFXswiss/agent", "develop")
    assert model is not None
    assert model == texts.review2_model("DFXswiss/agent", "develop")
    assert store.review2_model(None, "develop") is None  # a repository without a name
    assert store.review2_model("invented-org/invented-repo", "develop") is None  # not served by the policy
    assert store.review2_model("DFXswiss/agent", "main") is None  # a base without a Review 2 model


def test_a_policy_that_does_not_load_names_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> Any:
        raise policy.PolicyInvalid("out of form")

    monkeypatch.setattr(policy, "load", broken)
    assert store.review2_model("DFXswiss/agent", "develop") is None


def test_only_a_newest_review_2_of_the_model_counts_for_the_runs() -> None:
    """The newest Review 2 counts only when it is invalid or of the policy's model; no older one stands in for it, as
    the guard and auto-merge choose it (Review 1 of #1947 on c8a6164)."""
    model = "model-a"
    other = Review(2, HEAD, "no_defect", 0, "model-b")
    unnamed = Review(2, HEAD, "no_defect", 0)  # a block whose lanes name no model alike
    own = Review(2, HEAD, "defects", 1, model)
    invalid = Review(2, None, "invalid", None)
    assert not store.counted_review(other, model)
    assert not store.counted_review(unnamed, model)
    assert store.counted_review(own, model)
    assert store.counted_review(invalid, model)
    assert all(store.counted_review(review, None) for review in (other, unnamed, own, invalid))  # no model: as before
    first = Review(1, HEAD, "no_defect", 0)
    comment = SimpleNamespace
    older, newer = comment(at=AT, comment_id=2), comment(at=AT + timedelta(minutes=1), comment_id=3)
    assert store.newest_review2([(comment(at=AT, comment_id=1), first)]) is None  # Review 1 only
    assert store.newest_review2([(older, own), (newer, other)]) is other  # an older one of the model does not count
    assert store.newest_review2([(newer, own), (older, other)]) is own
    tie = comment(at=AT, comment_id=4)  # the same time: the higher comment ID is the newer, as `rules.reviews` takes it
    assert store.newest_review2([(tie, own), (older, other)]) is own
