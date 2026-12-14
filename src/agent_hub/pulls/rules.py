"""What the reader computes at write time (ADR-1137 sections 3 and 5, ADR-1035 section 6 as amended).

Pure functions over GitHub's facts and the hub's stored state, no I/O:

- `ci_of`: the CI state of a head from GitHub's `statusCheckRollup.state` (`success`, `failure`, `pending`, `none`);
  `ci_counts`: the counts per conclusion of its check runs and commit statuses (a run not completed counts as
  `pending`, a status by its state).
- `release`: the head branch is `develop` or `staging`; `counted`: no release pull request, into `develop`, or into
  the default branch of a repository without a listed `develop`.
- `reviews`: per run the count of A38 review comments, the newest one's result and head, and whether that head is the
  pull request's current head (`on_head`).
- `merge_ready`: open, not a draft, `mergeable` `clean` for the current head and base, CI `success`, and Review 1 and
  Review 2 without defect on the current head, or Review 1 alone where the repository's `one_review_authors` lists the
  author (matched without case, as the guard does).
- `class_of`: the first that applies of `release`, `superseded`, `draft`, `conflict`, `red`, `merge_ready`, `waiting`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from agent_hub.pulls.a38_reviews import Result

Ci = Literal["success", "failure", "pending", "none"]
Mergeable = Literal["clean", "conflict"]
RELEASE_HEADS = frozenset({"develop", "staging"})
DEVELOP = "develop"
SUPERSEDED = "supersed"
_ROLLUP: dict[str, Ci] = {
    "SUCCESS": "success",
    "FAILURE": "failure",
    "ERROR": "failure",
    "PENDING": "pending",
    "EXPECTED": "pending",
}


def ci_of(rollup: str | None) -> Ci:
    """The CI of a head from GitHub's rollup state; `none` without checks (or a state GitHub adds later)."""
    return "none" if rollup is None else _ROLLUP.get(rollup, "none")


def ci_counts(outcomes: Iterable[str]) -> dict[str, int]:
    """The count per outcome (a conclusion, `pending`, or a status's state), in order of the outcome's name."""
    return dict(sorted(Counter(outcomes).items()))


def release(head: str) -> bool:
    return head in RELEASE_HEADS


def counted(head: str, base: str, *, default_branch: str | None, listed: Sequence[str]) -> bool:
    """ADR-1035 section 6: no release pull request, into `develop`, or into the default branch without `develop`."""
    if release(head):
        return False
    if DEVELOP in listed:
        return base == DEVELOP
    return default_branch is not None and base == default_branch


def superseded(title: str, labels: Sequence[str]) -> bool:
    return any(SUPERSEDED in text.casefold() for text in (title, *labels))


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
    """`review1` or `review2` of a pull request row."""

    count: int = 0
    result: Result | None = None
    head: str | None = None
    on_head: bool = False

    @property
    def no_defect_on_head(self) -> bool:
        return self.result == "no_defect" and self.on_head


def reviews(comments: Sequence[ReviewComment], head_sha: str) -> tuple[RunState, RunState]:
    """Review 1 and Review 2 of a pull request: the count and the newest comment of each run."""
    states: list[RunState] = []
    for run in (1, 2):
        found = [comment for comment in comments if comment.run == run]
        if not found:
            states.append(RunState())
            continue
        newest = max(found, key=lambda comment: (comment.at, comment.comment_id))
        states.append(RunState(len(found), newest.result, newest.head, newest.head == head_sha))
    return states[0], states[1]


def one_review(author: str, one_review_authors: Sequence[str]) -> bool:
    """The author is listed in `one_review_authors` of the repository's default branch (without case)."""
    folded = author.casefold()
    return any(name.casefold() == folded for name in one_review_authors)


@dataclass(frozen=True)
class Facts:
    """What `merge_ready` and the class read of one pull request."""

    state: str
    draft: bool
    head: str
    title: str
    labels: tuple[str, ...]
    mergeable: Mergeable | None
    mergeable_current: bool
    ci: Ci
    review1: RunState
    review2: RunState
    waived: bool
    """The author is in `one_review_authors`: Review 1 alone suffices."""


def merge_ready(facts: Facts) -> bool:
    """ADR-1137 section 5 (module docstring)."""
    reviewed = facts.review1.no_defect_on_head and (facts.waived or facts.review2.no_defect_on_head)
    return (
        facts.state == "open"
        and not facts.draft
        and facts.mergeable == "clean"
        and facts.mergeable_current
        and facts.ci == "success"
        and reviewed
    )


def class_of(facts: Facts) -> str:
    """The first class of ADR-1035 section 6 (as amended by ADR-1137 section 5) that applies."""
    classes = (
        ("release", release(facts.head)),
        ("superseded", superseded(facts.title, facts.labels)),
        ("draft", facts.draft),
        ("conflict", facts.mergeable == "conflict"),
        ("red", facts.ci == "failure"),
        ("merge_ready", merge_ready(facts)),
    )
    return next((name for name, applies in classes if applies), "waiting")
