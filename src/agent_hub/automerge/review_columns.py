"""Review 1 and Review 2 from the review columns of `hub.core_pull` (docs/platform/pull-request-records.md, "The record
decides", switch `records_decide`).

While the switch is on, the review columns of a pull request of a listed coordinated core repository are written only
from the review records of its current head (`agent_hub.pulls.store.recorded_runs`, from
`agent_hub.records.store.decide_review` and the reader's next pass), and the reader parses no review comment into them
any more; the rows of comments parsed before the switch stay as history and authorize nothing. The kept facts of a head
(`agent_hub.automerge.hubfacts`) still carry the reviews the guard parsed from the comments; every assessment that
decides by the kept facts takes Review 1 and Review 2 from the columns instead (`words`, `reviews_of`): the hub's flow
(`agent_hub.prflow.facts.FactsAssessor`), the stored decision (`agent_hub.evaluation.decide`), the merge executor's
assessor (`agent_hub.mergepolicy.engine.HubAssessor`) and auto-merge's decision of a task link
(`agent_hub.automerge.store`, through `hubfacts.facts_of`). The rest of the facts stays as built.

The columns alone are not trusted: until the reader's next pass rewrites them, a row may still hold a run the reader
counted from a comment before the switch. `COLUMNS` therefore reads a run as on the head only while a review record of
exactly that head and run has a review row of the same result (`pull_record_review` and `core_review_record`, two
unique keys per run): a run without such a record reads as `missing`, whatever the columns say.

The one carry is the visual baseline carry of ADR-1525 by the visual review records (`_CARRIED`,
`agent_hub.automerge.visual_carry`): a run without defects of a reviewed head counts for the head while the kept facts
of exactly the head name that reviewed head with the visual record that decided it and that record is still the newest
of the two heads, so a later rejection withdraws it at once.

Apart from that carry only a review of exactly the head counts, and nothing stands for a missing Review 2:
`one_review_authors` waives no Review 2 for a merge (ADR-1153, `agent_hub.automerge.conditions`); the Ready rule's
waiver of a listed author stays where it is (`prflow.facts.fork_approval_allowed`, the kept fact `one_review_author`).

`COLUMNS` are the expressions each of them reads in its own statement by the pull request's key (`p` the pull request),
in the order `words` takes them; only the statements picked while the switch is on read them, the statements of the
switch off are those from before it. `bind` keeps the switch for the parts that have no switches of their own at hand
(auto-merge's decision), set at the hub's start (`agent_hub.app`); `records` reads it, from memory.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from agent_hub.automerge.conditions import Facts
from agent_hub.features import RECORDS_DECIDE

_RECORD_OF_HEAD = (
    " EXISTS (SELECT 1 FROM hub.pull_record x JOIN hub.core_review v ON v.record_id = x.id WHERE x.repo_id = p.repo_id"
    " AND x.number = p.number AND x.head_sha = p.head_sha AND x.kind = 'review'"
)
"""The start of the test whether a review record of exactly the head of `p` carries a run (module docstring)."""
_ON_HEAD1 = "(p.review1_on_head AND" + _RECORD_OF_HEAD + " AND x.run = 1 AND v.result = p.review1_result))"
_ON_HEAD2 = "(p.review2_on_head AND" + _RECORD_OF_HEAD + " AND x.run = 2 AND v.result = p.review2_result))"
_CARRIED = (
    " EXISTS (SELECT 1 FROM hub.core_pull_facts f CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN"
    " jsonb_typeof(f.facts -> 'visual_carried') = 'array' THEN f.facts -> 'visual_carried' ELSE '[]'::jsonb END) c"
    " JOIN hub.pull_record x ON x.repo_id = f.repo_id AND x.number = f.number AND x.head_sha = c ->> 'base'"
    " AND x.kind = 'review' JOIN hub.core_review v ON v.record_id = x.id WHERE f.repo_id = p.repo_id"
    " AND f.number = p.number AND f.head_sha = p.head_sha AND f.failure IS NULL AND v.result = 'no_defect'"
    " AND (SELECT r.id::text FROM hub.pull_record r WHERE r.repo_id = p.repo_id AND r.number = p.number"
    " AND r.head_sha = p.head_sha AND r.kind = 'visual_review' AND r.visual_base_sha = x.head_sha"
    " ORDER BY r.at DESC, r.id DESC LIMIT 1) = c ->> 'record'"
)
"""The start of the test whether the visual baseline carry by the records keeps a run of a reviewed head for the head
of `p` (`agent_hub.automerge.visual_carry`): the kept facts of exactly the head name the reviewed head with the visual
record that decided it, that record is still the newest of the head and the reviewed head, and the review record of
the reviewed head and run has a review row without defects."""
_CARRIED1 = "(" + _CARRIED + " AND x.run = 1))"
_CARRIED2 = "(" + _CARRIED + " AND x.run = 2))"
_RESULT1 = "CASE WHEN " + _ON_HEAD1 + " THEN p.review1_result WHEN " + _CARRIED1 + " THEN 'no_defect'"
_RESULT1 = _RESULT1 + " ELSE p.review1_result END"
_RESULT2 = "CASE WHEN " + _ON_HEAD2 + " THEN p.review2_result WHEN " + _CARRIED2 + " THEN 'no_defect'"
_RESULT2 = _RESULT2 + " ELSE p.review2_result END"
_HELD1 = "(" + _ON_HEAD1 + " OR " + _CARRIED1 + ")"
_HELD2 = "(" + _ON_HEAD2 + " OR " + _CARRIED2 + ")"
COLUMNS = _RESULT1 + ", " + _HELD1 + ", " + _RESULT2 + ", " + _HELD2
"""The four values `words` takes, in its order: each run's result, and its `on_head` only while a review record of
exactly the head and run has a review row of that result, or while the visual baseline carry by the records keeps a
run without defects of a reviewed head for it (`_CARRIED`, ADR-1525)."""
NAMED = (
    _RESULT1
    + " AS review1_result, "
    + _HELD1
    + " AS review1_on_head, "
    + _RESULT2
    + " AS review2_result, "
    + _HELD2
    + " AS review2_on_head"
)
"""`COLUMNS` with the names of the columns, for a subquery whose caller reads them by name
(`agent_hub.automerge.hubfacts`)."""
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
