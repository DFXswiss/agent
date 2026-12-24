"""U-HUB-automerge (ADR-1821 section 7): the kept fact `review_hold` of the release pull request into `main` of
DFXswiss/agent - what GitHub's `blocked` and an uncomputed merge say about the missing review - and that it changes no
other pull request and no decision of auto-merge. The executor's use of it is `hub/release/test_release_hold.py`."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge import release_hold
from agent_hub.pulls.github_app import GitHubAppError

REPO, NUMBER, HEAD = "DFXswiss/agent", 7, "a" * 40
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
REVIEW_RULE = {"type": "pull_request", "parameters": {"required_approving_review_count": 1}}
RULES = f"/repos/{REPO}/rules/branches/main"
REVIEWS = f"/repos/{REPO}/pulls/{NUMBER}/reviews"


class Read:
    def __init__(self, **answers: Any) -> None:
        self.answers = {RULES: answers.get("rules", [REVIEW_RULE]), REVIEWS: answers.get("reviews", [])}
        self.asked: list[str] = []

    async def items(self, path: str, *, max_pages: int = 10) -> Any:
        self.asked.append(path)
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return found


def hold(
    read: Read,
    mergeable: Any = True,
    state: str = "blocked",
    *,
    approvals: int = 0,
    repo: str = REPO,
    base: str = "main",
) -> str | None:
    pull = {"mergeable": mergeable, "mergeable_state": state}
    return asyncio.run(release_hold.hold(read, repo, NUMBER, pull, HEAD, base=base, approvals=approvals, now=NOW))


def approval(**change: Any) -> dict[str, Any]:
    return {"state": "APPROVED", "commit_id": HEAD, "submitted_at": "2026-12-24T11:59:30Z", **change}


def test_only_the_release_pull_request_has_the_fact() -> None:
    read = Read()
    for repo, base in ((REPO, "develop"), (REPO, "staging"), ("DFXswiss/app", "main")):
        assert hold(read, repo=repo, base=base) is None
        assert hold(read, None, "unknown", repo=repo, base=base) is None
    assert read.asked == []


@pytest.mark.parametrize(
    ("mergeable", "state", "wanted"),
    [
        (True, "blocked", release_hold.REVIEW),
        (None, "unknown", release_hold.SETTLING),
        (None, "blocked", release_hold.SETTLING),
        (True, "unknown", release_hold.SETTLING),
        (False, "dirty", None),
        (False, "blocked", None),
        (False, "unknown", None),
        (True, "behind", None),
        (True, "unstable", None),
        (True, "draft", None),
    ],
)
def test_what_github_says_of_the_merge(mergeable: Any, state: str, wanted: str | None) -> None:
    assert hold(Read(), mergeable, state) == wanted


@pytest.mark.parametrize(
    "rules",
    [
        [],
        [{**REVIEW_RULE, "parameters": {"required_approving_review_count": 0}}],
        [REVIEW_RULE, {"parameters": {}}],
        [{"type": "pull_request"}],
        [{"type": "pull_request", "parameters": {"required_approving_review_count": "1"}}],
        ["rule"],
        GitHubAppError("not_found", 404),
    ],
)
def test_rules_that_do_not_ask_for_the_review_alone_hold_nothing(rules: Any) -> None:
    assert hold(Read(rules=rules)) is None


@pytest.mark.parametrize(
    ("kinds", "wanted"),
    [
        (["required_deployments"], "rule_required_deployments"),
        (["workflows", "code_scanning"], "rule_code_scanning"),
        (["Later-Rule 2"], "rule_later_rule__"),
        (["a" * 80], "rule_" + "a" * 35),
    ],
)
@pytest.mark.parametrize("approvals", [0, 1])
def test_an_unknown_rule_is_named(kinds: list[str], wanted: str, approvals: int) -> None:
    """Red on the old state: no value, so the refusal named nothing. The value fits the reason of a merge request."""
    read = Read(rules=[REVIEW_RULE, *({"type": kind} for kind in kinds)])
    assert hold(read, approvals=approvals) == wanted
    assert re.fullmatch(r"[a-z_]{1,40}", wanted)


def test_the_strictest_rule_counts() -> None:
    two = {"type": "pull_request", "parameters": {"required_approving_review_count": 2}}
    assert hold(Read(rules=[two, REVIEW_RULE]), approvals=1) == release_hold.REVIEW
    assert hold(Read(rules=[two, REVIEW_RULE]), approvals=2) is None


@pytest.mark.parametrize(
    ("review", "wanted"),
    [
        (approval(), release_hold.SETTLING),
        (approval(submitted_at="2026-12-24T11:57:59Z"), None),
        (approval(commit_id="b" * 40), None),
        (approval(state="COMMENTED"), None),
        (approval(submitted_at=None), None),
        (approval(submitted_at="2026-12-24T11:59:30"), None),
        ("review", None),
    ],
)
def test_github_gets_a_moment_after_an_approval(review: Any, wanted: str | None) -> None:
    assert timedelta(seconds=30) < timedelta(seconds=release_hold.SETTLE_SECONDS)
    assert hold(Read(reviews=[review]), approvals=1) == wanted


def test_a_budget_that_holds_the_reader_is_raised() -> None:
    with pytest.raises(GitHubAppError):
        hold(Read(rules=GitHubAppError("rate_limited", 403)))
