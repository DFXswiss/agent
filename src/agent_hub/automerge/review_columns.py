"""Review 1 and Review 2 from the review columns of `hub.core_pull` (docs/platform/pull-request-records.md, "The record
decides", switch `records_decide`).

While the switch is on, the review columns of a pull request of a listed coordinated core repository are written only
from the kept review rows - those of the review records (`agent_hub.records.store.decide_review`) and those of the
comments the reader parsed before the switch - and the reader parses no review comment into them any more. The kept
facts of a head (`agent_hub.automerge.hubfacts`) still carry the reviews the guard parsed from the comments; every
assessment that decides by the kept facts takes Review 1 and Review 2 from the columns instead (`reviews_of`): the hub's
flow (`agent_hub.prflow.facts.FactsAssessor`), the stored decision (`agent_hub.evaluation.decide`) and the merge
executor's assessor (`agent_hub.mergepolicy.engine.HubAssessor`). The rest of the facts stays as built.

`COLUMNS` are the columns each of them reads in its own statement by the pull request's key (`p` the pull request,
`r` its repository), in the order `reviews_of` takes them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from agent_hub.automerge.conditions import Facts

COLUMNS = "p.review1_result, p.review1_on_head, p.review2_result, p.review2_on_head, p.author, r.one_review_authors"
"""The six columns `reviews_of` takes, in its order."""
COUNT = 6


def _kept(result: object, on_head: object) -> str:
    """A run of the review columns as a review fact: `clean` or `defects` of exactly the head, else `missing`."""
    if on_head is not True:
        return "missing"
    return "clean" if result == "no_defect" else "defects" if result == "defects" else "missing"


def reviews_of(facts: Facts, columns: Sequence[Any]) -> Facts:
    """`facts` with Review 1 and Review 2 taken from the review columns (`COLUMNS`): the record decides, not the
    comment the build read. A Review 2 of the author of the one-review waiver counts as clean once Review 1 is
    (`hub.core_repo.one_review_authors`, as the reader derives `merge_ready`); a waiver list the reader has not read
    yet waives nothing."""
    result1, on_head1, result2, on_head2, author, authors = columns
    first, second = _kept(result1, on_head1), _kept(result2, on_head2)
    waived = authors is not None and str(author).lower() in {str(login).lower() for login in authors}
    if waived and first == "clean" and second == "missing":
        second = "clean"
    return replace(facts, review1=first, review2=second)
