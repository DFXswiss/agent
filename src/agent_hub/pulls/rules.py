"""What the reader adds to the shared write-time derivation (ADR-1137 sections 3 and 5).

The derived fields themselves (the CI rollup, the class, `counted`, `merge_ready`, `release`, `on_head`) are computed
by `agent_hub.pulls.derive`, the one module the reader and the webhook routing share; this module holds only the
facts the reader reads for it:

- `reviews`: per run the count of A38 review comments and the newest one's result and head;
- `one_review`: the one-review waiver - the author is listed in `one_review_authors` of the repository's
  `.github/pr-guard.json` on its default branch (matched without case, as the guard does);
- `ci_of`: GitHub's own `statusCheckRollup.state` as a CI state, which the reconciliation compares with the stored
  one to find a head whose checks changed (the stored state is `derive.rollup` of its checks).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from agent_hub.pulls.a38_reviews import Result

_ROLLUP = {
    "SUCCESS": "success",
    "FAILURE": "failure",
    "ERROR": "failure",
    "PENDING": "pending",
    "EXPECTED": "pending",
}


def ci_of(rollup: str | None) -> str:
    """GitHub's rollup state as a CI state; `none` without checks (or for a state GitHub adds later)."""
    return "none" if rollup is None else _ROLLUP.get(rollup, "none")


@dataclass(frozen=True)
class ReviewComment:
    """One A38 review comment of a pull request as the reader keeps it."""

    comment_id: int
    run: int
    head: str | None
    result: Result
    at: datetime


@dataclass(frozen=True)
class RunState:
    """`review1` or `review2` of a pull request row: the count, and the newest comment's result and head."""

    count: int = 0
    result: Result | None = None
    head: str | None = None


def reviews(comments: Sequence[ReviewComment]) -> tuple[RunState, RunState]:
    """Review 1 and Review 2 of a pull request: the count and the newest comment of each run."""
    states: list[RunState] = []
    for run in (1, 2):
        found = [comment for comment in comments if comment.run == run]
        if not found:
            states.append(RunState())
            continue
        newest = max(found, key=lambda comment: (comment.at, comment.comment_id))
        states.append(RunState(len(found), newest.result, newest.head))
    return states[0], states[1]


def one_review(author: str, one_review_authors: Sequence[str]) -> bool:
    """The author is listed in `one_review_authors` of the repository's default branch (without case)."""
    folded = author.casefold()
    return any(name.casefold() == folded for name in one_review_authors)
