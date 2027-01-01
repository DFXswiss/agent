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
unique keys per run): a run without such a record reads as `missing`, whatever the columns say. The other way round a
record of exactly the head that names a merge blocker reads as `defects`, whatever the columns say (`_BLOCKED1`,
`_BLOCKED2`): the columns count a Review 2 only of the policy's model, but a blocker holds whoever recorded it.

A review stays valid at a head that only takes the base branch in (ADR-2930) or changes only CSV files (ADR-3588): the
hub proved that nothing else of the pull request's own change differs, but for Markdown files in conflict, and stored a
record of the review at that head (`agent_hub.pulls.review_carry`). Such a record is a review record of exactly the head
here, and a review of the head itself counts instead of it (`records.lists.DECIDING`).

The other carry is the visual baseline carry of ADR-1525 by the visual review records (`_CARRIED`,
`agent_hub.automerge.visual_carry`): a run without defects of a reviewed head counts for the head while the kept facts
of exactly the head name that reviewed head with the visual record that decided it and that record is still the newest
of the two heads, so a later rejection withdraws it at once. The coordinator reads the same rule (`CARRIED_REVIEWS`).

Apart from these two only a review of exactly the head counts, and nothing stands for a missing Review 2:
`one_review_authors` waives no Review 2 for a merge (ADR-1153, `agent_hub.automerge.conditions`), and none for
the approval of a fork's held runs (`prflow.facts.fork_approval_allowed`). One kind of head owes no review at all: one
whose whole change is result rows of test runs (`agent_hub.pulls.result_rows`, the kept fact of its build), which
`reviews_of` answers as reviewed unless a record of the head names a defect (`conditions.without_review`).

The same records confirm the auto-merge class (`_CLASS1`, `_CLASS2`, `confirmed_class`;
docs/platform/pull-request-records.md, "With the record deciding"): while the switch is on no review comment is
posted, so the class a declared pull request needs from both reviews of the head (ADR-1276, `declared.check`) comes
from the clear `automerge_class` of exactly the review record that decides each run - the record of exactly the head,
or the carried record of the reviewed head while the carry counts the run -, never from a comment. A record without a
class confirms none. The facts build keeps a declared class whose mechanical checks hold as unconfirmed with the class
it owes (`hubfacts.head_class`, the kept fact `class_owed`), and the class holds only when both columns name it.

Auto-merge's draft hold of a person ends the same way (`_RECORD1_AT`, `released`): the newer Review 1 comment of the
head that ended it before is no longer posted, so the build keeps a hold that holds with its time
(`rules.draft_hold.held_since`, the kept fact `draft_held_at`), and every decision ends it when the Review 1 record of
exactly the head is newer than the hold (`rules.draft_hold.released`) - never a carried record.

Kept facts stay fresh for `hubfacts.MAX_AGE_S`, and the switch is bound at each hub's start, so facts a build of the
switch off made (on the first start with the switch, or by a process of a rolling deploy) can still be fresh: a build
of the switch marks its facts (`BUILT`, `mark`), and while the switch is on facts without the mark that may carry a
class a comment confirmed, or no draft hold beside a Review 1 a comment gave, are not fresh (`comment_decided`,
`hubfacts.fresh` with `records`), as stale facts are not: the decision waits for the next build (`hubfacts.REBUILD_S`).
That holds where the records decide, in a listed coordinated repository (`hubfacts.Kept.in_scope`); out of scope the
comments decide, and such facts stay fresh as before.

`COLUMNS` are the expressions each of them reads in its own statement by the pull request's key (`p` the pull request),
in the order `words` and `confirmations` take them; only the statements picked while the switch is on read them, the
statements of the switch off are those from before it. `bind` keeps the switch for the parts that have no switches of
their own at hand (auto-merge's decision and the facts build), set at the hub's start (`agent_hub.app`); `records`
reads it, from memory.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from agent_hub.automerge.conditions import Facts, without_review
from agent_hub.automerge.rules import draft_hold
from agent_hub.features import RECORDS_DECIDE
from agent_hub.records.lists import AUTOMERGE_CLASSES, DECIDING

_RECORD_OF_HEAD = (
    " EXISTS (SELECT 1 FROM hub.pull_record x JOIN hub.core_review v ON v.record_id = x.id WHERE x.repo_id = p.repo_id"
    " AND x.number = p.number AND x.head_sha = p.head_sha AND " + DECIDING
)
"""The start of the test whether the review record that decides a run at exactly the head of `p` carries it (module
docstring)."""
RECORDED = (
    "(SELECT true FROM hub.pull_record x WHERE x.repo_id = p.repo_id AND x.number = p.number"
    " AND x.head_sha = p.head_sha AND x.kind IN ('review', 'carried_review') LIMIT 1) IS NOT NULL"
)
"""A review record of exactly the head of `p` exists, its own or one carried over to it
(docs/platform/pull-request-records.md; at most four rows of the index `pull_record_head`), a scalar probe of that head:
an `EXISTS` beside the other conditions of an `OR` became a hashed subplan that read every review record of the hub
(ADR-1191). The due facts builds take it only while the switch is on (`agent_hub.automerge.hubfacts._RECORDED`,
DFXswiss/agent#2501)."""
_BLOCKED = (
    "(SELECT true FROM hub.pull_record x WHERE x.repo_id = p.repo_id AND x.number = p.number"
    " AND x.head_sha = p.head_sha AND x.kind = 'review' AND x.blockers > 0"
)
_BLOCKED1 = _BLOCKED + " AND x.run = 1) IS NOT NULL"
_BLOCKED2 = _BLOCKED + " AND x.run = 2) IS NOT NULL"
"""The review record of a run at exactly the head of `p` names a merge blocker (one row at most of the unique index
`pull_record_review`, a scalar probe as `RECORDED`): it holds whoever reviewed, also a Review 2 of another model than
the policy's, which the review columns leave out and which would read as `missing`."""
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
CARRIED = _CARRIED1
"""Whether the carry keeps Review 1 without defects for the head of `p` (`agent_hub.automerge.heldchecks`)."""
_CARRIED_UNFAILED = _CARRIED.replace(" AND f.failure IS NULL", "", 1)
"""`_CARRIED` also beside a later build of the same head that failed, for the coordinator alone (`CARRIED_REVIEWS`)."""
CARRIED_REVIEWS = (
    "SELECT y.run, y.result, y.comment_id, y.at, y.model, y.model_read FROM hub.core_pull p CROSS JOIN LATERAL"
    + _CARRIED_UNFAILED.replace(
        " EXISTS (SELECT 1 FROM",
        " (SELECT x.run, v.result, v.comment_id, v.model, v.model_read, v.id,"
        " (SELECT a.at FROM hub.pull_record a WHERE a.id = (c ->> 'record')::uuid) AS at FROM",
        1,
    )
    + " AND ((x.run = 1 AND f.facts -> 'light_missing' = 'false'::jsonb AND NOT ("
    + _BLOCKED1
    + ")) OR (x.run = 2 AND NOT ("
    + _BLOCKED2
    + ")))) y WHERE p.repo_id = %s AND p.number = %s AND p.head_sha = %s ORDER BY y.run, y.at DESC, y.id DESC"
)
"""The review rows the same carry (`_CARRIED_UNFAILED`) keeps for exactly the head named, for the coordinator
(`agent_hub.coordinator.store.review_rows`, whose columns these are), each at the time of the visual record that decided
it; none of a run whose review record of the head names a merge blocker. Narrower than the columns in one point: a
Review 1 only once the light checks of the head have a run, because the platform's CI controller starts them on a review
record of exactly the head alone (docs/platform/pull-request-records.md, "The visual review as a record"). A build that
could not read the workflow runs (`hubfacts.LIGHT_UNREAD`) hides no Review 1: the coordinator only waits on it until the
next build (ADR-1468, amendment of 2026-12-31). Wider in another: a later build of the same head that failed hides
nothing, because the row then still holds the facts of the head's last build that worked. Only the coordinator reads
this statement; every merge reads the columns, which count no carry beside a failed build."""
_RESULT1 = "CASE WHEN " + _BLOCKED1 + " THEN 'defects' WHEN " + _ON_HEAD1 + " THEN p.review1_result"
_RESULT1 = _RESULT1 + " WHEN " + _CARRIED1 + " THEN 'no_defect' ELSE p.review1_result END"
_RESULT2 = "CASE WHEN " + _BLOCKED2 + " THEN 'defects' WHEN " + _ON_HEAD2 + " THEN p.review2_result"
_RESULT2 = _RESULT2 + " WHEN " + _CARRIED2 + " THEN 'no_defect' ELSE p.review2_result END"
_HELD1 = "(" + _BLOCKED1 + " OR " + _ON_HEAD1 + " OR " + _CARRIED1 + ")"
_HELD2 = "(" + _BLOCKED2 + " OR " + _ON_HEAD2 + " OR " + _CARRIED2 + ")"
_OWN_CLASS = (
    "(SELECT x.automerge_class FROM hub.pull_record x JOIN hub.core_review v ON v.record_id = x.id"
    " WHERE x.repo_id = p.repo_id AND x.number = p.number AND x.head_sha = p.head_sha AND " + DECIDING
)
"""The start of the class of the review record at exactly the head of `p` that `_ON_HEAD1` or `_ON_HEAD2` counts: one
row at most per run (`records.lists.DECIDING`, and `core_review_record` by the record); a record carried over has the
class of the review it comes from, whose own change is the same."""
_OWN_CLASS1 = _OWN_CLASS + " AND x.run = 1 AND v.result = p.review1_result)"
_OWN_CLASS2 = _OWN_CLASS + " AND x.run = 2 AND v.result = p.review2_result)"
_ONE_CLASS = (
    "CASE WHEN min(x.automerge_class) = max(x.automerge_class) AND count(*) = count(x.automerge_class)"
    " THEN min(x.automerge_class) END"
)
"""The class every carried review record of a run names, NULL when one of them names none or two name different
classes: deterministic without an order, whatever the number of carried heads."""
_CARRIED_CLASS = _CARRIED.replace(" EXISTS (SELECT 1 FROM", " (SELECT " + _ONE_CLASS + " FROM", 1)
_CARRIED_CLASS1 = "(" + _CARRIED_CLASS + " AND x.run = 1))"
_CARRIED_CLASS2 = "(" + _CARRIED_CLASS + " AND x.run = 2))"
_CLASS1 = "CASE WHEN " + _ON_HEAD1 + " THEN " + _OWN_CLASS1
_CLASS1 = _CLASS1 + " WHEN " + _CARRIED1 + " THEN " + _CARRIED_CLASS1 + " END"
_CLASS2 = "CASE WHEN " + _ON_HEAD2 + " THEN " + _OWN_CLASS2
_CLASS2 = _CLASS2 + " WHEN " + _CARRIED2 + " THEN " + _CARRIED_CLASS2 + " END"
"""The auto-merge class each run's counted record confirms (module docstring): of the record of exactly the head while
it counts the run (`_ON_HEAD1`, `_ON_HEAD2`), else of the carried records while the carry counts it (`_CARRIED1`,
`_CARRIED2`), else NULL - the same records, in the same order, as `_HELD1` and `_HELD2`."""
_REVIEWED_AT = "SELECT COALESCE((SELECT s.at FROM hub.pull_record s WHERE s.id = x.carried_from), x.at)"
_RECORD1_AT = "CASE WHEN p.review1_on_head THEN " + _OWN_CLASS.replace("SELECT x.automerge_class", _REVIEWED_AT, 1)
_RECORD1_AT = _RECORD1_AT + " AND x.run = 1 AND v.result = p.review1_result) END"
"""The time of the review behind the Review 1 record of exactly the head while it counts the run (the test of
`_ON_HEAD1`, one row at most by the same keys), else NULL; never a record of the visual carry: it ends a person's draft
hold as the newer Review 1 comment of the head did (`released`). Of a record carried over it is the time of the review
it comes from (`carried_from`, primary key), so a hold a person set after that review stays."""
COLUMNS = _RESULT1 + ", " + _HELD1 + ", " + _RESULT2 + ", " + _HELD2 + ", " + _CLASS1 + ", " + _CLASS2
COLUMNS = COLUMNS + ", " + _RECORD1_AT
"""The seven values `words`, `confirmations` and `released` take, in their order: each run's result, and its `on_head`
only while a review record of exactly the head and run has a review row of that result or names a merge blocker
(`_BLOCKED1`, `_BLOCKED2`), or while the visual baseline
carry by the records keeps a run without defects of a reviewed head for it (`_CARRIED`, ADR-1525); then the class each
run's counted record confirms (`_CLASS1`, `_CLASS2`); then the time of the Review 1 record of exactly the head
(`_RECORD1_AT`)."""
NAMED = (
    _RESULT1
    + " AS review1_result, "
    + _HELD1
    + " AS review1_on_head, "
    + _RESULT2
    + " AS review2_result, "
    + _HELD2
    + " AS review2_on_head, "
    + _CLASS1
    + " AS review1_class, "
    + _CLASS2
    + " AS review2_class, "
    + _RECORD1_AT
    + " AS review1_at"
)
"""`COLUMNS` with the names of the columns, for a subquery whose caller reads them by name
(`agent_hub.automerge.hubfacts`)."""
COUNT = 7
CLASS_OWED = "class_owed"
"""The kept fact of a build while the switch is on (`hubfacts.head_class`): the declared class whose mechanical checks
hold, kept as `none` with `class_unconfirmed` until both records confirm it (`confirmed_class`)."""
BUILT = "records_built"
"""The kept fact of every build while the switch is on (`mark`): the build read no review comment for the class and the
draft hold, so the decision may take both from the records (`comment_decided`)."""
COMMENT_CLASSES = frozenset({"bugfix", "feature_off"})
"""The classes only a review comment confirmed before the switch (`declared.check`; a declared `tests` never holds,
the class `tests` is the paths')."""
HELD_AT = "draft_held_at"
"""The kept fact of a build while the switch is on (`rules.draft_hold.held_since`): the time a person set the pull
request to draft, for a hold that holds, kept as `held` until the Review 1 record of exactly the head is newer
(`released`)."""

_BOUND = [False]
"""The switch `records_decide` of this process (`bind`)."""


def bind(switches: Any) -> None:
    """Keep the switch `records_decide` of the hub's features (`records`); at the hub's start and in tests."""
    _BOUND[0] = bool(switches.enabled(RECORDS_DECIDE))


def records() -> bool:
    """Whether the switch `records_decide` is on in this process (`bind`); no statement."""
    return _BOUND[0]


def mark() -> dict[str, bool]:
    """The kept fact a build adds while the switch is on (`BUILT`); none while it is off, so a build of the switch off
    keeps exactly the facts from before it."""
    return {BUILT: True} if records() else {}


def comment_decided(facts: object) -> bool:
    """Whether kept facts built without the switch (no `BUILT`) may carry what only a review comment decided: a class
    the comments confirmed (`COMMENT_CLASSES`), or no draft hold that a comment may have ended. Only a counted
    first-run comment that names exactly the head ended a person's hold (`rules.draft_hold.hold_state`), and the build
    kept Review 1 `missing` exactly when no counted first run names the head (`rules.guard_reviews.judged`); so no
    draft hold holds as comment-free only beside a missing Review 1, never by the Ready rule's own reading of the
    timeline (`ready_hold`), which reads incomplete events otherwise (Review 2 of cbf135fb). While the switch is on such
    facts are not fresh (`hubfacts.fresh`): the decision waits for the next build, which reads no comment."""
    if not isinstance(facts, Mapping) or facts.get(BUILT) is True:
        return False
    unheld = facts.get("draft_hold") == "none" and facts.get("review1") != "missing"
    return facts.get("change_class") in COMMENT_CLASSES or unheld


def _kept(result: object, on_head: object) -> str:
    """A run of the review columns as a review fact: `clean` or `defects` of exactly the head, else `missing`."""
    if on_head is not True:
        return "missing"
    return "clean" if result == "no_defect" else "defects" if result == "defects" else "missing"


def words(columns: Sequence[Any]) -> tuple[str, str]:
    """Review 1 and Review 2 of the review columns (`COLUMNS`, its first four values) in the words of the facts:
    `clean` or `defects` of exactly the head, else `missing`. No waiver: a missing Review 2 stays missing."""
    result1, on_head1, result2, on_head2 = tuple(columns)[:4]
    return _kept(result1, on_head1), _kept(result2, on_head2)


def _class(value: object) -> str | None:
    return value if isinstance(value, str) and value in AUTOMERGE_CLASSES else None


def confirmations(columns: Sequence[Any]) -> tuple[str | None, str | None]:
    """The auto-merge class the counted Review 1 and Review 2 record confirm (`COLUMNS`, its fifth and sixth value),
    each only while its run counts for the head (its `on_head`): None for a run without a counted record, a record
    without a class and columns that carry none."""
    found = tuple(columns)
    if len(found) < COUNT:
        return None, None
    first = _class(found[4]) if found[1] is True else None
    second = _class(found[5]) if found[3] is True else None
    return first, second


def confirmed_class(owed: object, columns: Sequence[Any] | None) -> str | None:
    """The class the records confirm (module docstring): the class the build owes (`CLASS_OWED`) once both counted
    records name it, which then holds without a reason; else None and nothing changes - the build kept it as `none`
    with `class_unconfirmed`, so a class without its confirmations, also in a decision without the switch, fails
    closed."""
    if not isinstance(owed, str) or columns is None or confirmations(columns) != (owed, owed):
        return None
    return owed


def released(held_at: object, columns: Sequence[Any] | None) -> bool:
    """Whether the Review 1 record of exactly the head ends a person's draft hold the build kept with its time
    (`HELD_AT`): its time (`COLUMNS`, the seventh value) is newer than the hold (`rules.draft_hold.released`, the rule
    of the Review 1 comment before the switch); never without the hold's time, columns that carry the value or a
    counted record of the head."""
    if not isinstance(held_at, str) or columns is None:
        return False
    found = tuple(columns)
    named = found[6] if len(found) >= COUNT else None
    return isinstance(named, datetime) and draft_hold.released(held_at, named)


def reviews_of(facts: Facts, columns: Sequence[Any]) -> Facts:
    """`facts` with Review 1 and Review 2 taken from the review columns (`words`), the class the build owes confirmed
    by the same records (`confirmed_class`) and a person's draft hold ended by the Review 1 record of exactly the head
    (`released`): the record decides, not the comment the build read. A head whose whole change is result rows is
    owed no record (`conditions.without_review`)."""
    first, second = words(columns)
    found = replace(facts, review1=first, review2=second)
    confirmed = confirmed_class(facts.class_owed, columns)
    if confirmed is not None:
        found = replace(found, change_class=confirmed, class_check=None)
    if facts.draft_hold == "held" and released(facts.draft_held_at, columns):
        found = replace(found, draft_hold="none")
    # a head of result rows alone needs no review: no record is owed, one that names a defect still holds
    return without_review(found)
