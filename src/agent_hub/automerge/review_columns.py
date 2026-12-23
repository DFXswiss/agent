"""Review 1 and Review 2 from the review columns of `hub.core_pull` (docs/platform/pull-request-records.md, "The record
decides", switch `records_decide`).

While the switch is on, the review columns of a pull request of a listed coordinated core repository are written only
from the kept review rows - those of the review records (`agent_hub.records.store.decide_review`) and those of the
comments the reader parsed before the switch - and the reader parses no review comment into them any more. The kept
facts of a head (`agent_hub.automerge.hubfacts`) still carry the reviews the guard parsed from the comments; every
assessment that decides by the kept facts takes Review 1 and Review 2 from the columns instead (`words`, `reviews_of`):
the hub's flow (`agent_hub.prflow.facts.FactsAssessor`), the stored decision (`agent_hub.evaluation.decide`), the merge
executor's assessor (`agent_hub.mergepolicy.engine.HubAssessor`) and auto-merge's decision of a task link
(`agent_hub.automerge.store`, through `hubfacts.facts_of`). The rest of the facts stays as built.

Only a review of exactly the head counts, and nothing stands for a missing Review 2: `one_review_authors` waives no
Review 2 for a merge (ADR-1153, `agent_hub.automerge.conditions`); the Ready rule's waiver of a listed author stays
where it is (`prflow.facts.fork_approval_allowed`, the kept fact `one_review_author`).

`COLUMNS` are the columns each of them reads in its own statement by the pull request's key (`p` the pull request), in
the order `words` takes them. `bind` keeps the switch for the parts that have no switches of their own at hand
(auto-merge's decision), set at the hub's start (`agent_hub.app`); `records` reads it, from memory.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from agent_hub.automerge.conditions import Facts
from agent_hub.features import RECORDS_DECIDE

COLUMNS = "p.review1_result, p.review1_on_head, p.review2_result, p.review2_on_head"
"""The four columns `words` takes, in its order."""
COUNT = 4

_BOUND = [False]
"""The switch `records_decide` of this process (`bind`)."""


def bind(switches: Any) -> None:
    """Keep the switch `records_decide` of the hub's features (`records`); at the hub's start and in tests."""
    _BOUND[0] = bool(switches.enabled(RECORDS_DECIDE))


def records() -> bool:
    """Whether the switch `records_decide` is on in this process (`bind`); no statement."""
    return _BOUND[0]


def _kept(result: object, on_head: object) -> str:
    """A run of the review columns as a review fact: `clean` or `defects` of exactly the head, else `missing`."""
    if on_head is not True:
        return "missing"
    return "clean" if result == "no_defect" else "defects" if result == "defects" else "missing"


def words(columns: Sequence[Any]) -> tuple[str, str]:
    """Review 1 and Review 2 of the review columns (`COLUMNS`) in the words of the facts: `clean` or `defects` of
    exactly the head, else `missing`. No waiver: a missing Review 2 stays missing."""
    result1, on_head1, result2, on_head2 = columns
    return _kept(result1, on_head1), _kept(result2, on_head2)


def reviews_of(facts: Facts, columns: Sequence[Any]) -> Facts:
    """`facts` with Review 1 and Review 2 taken from the review columns (`words`): the record decides, not the comment
    the build read."""
    first, second = words(columns)
    return replace(facts, review1=first, review2=second)
