"""Step 3 of ADR-1661: the assessor of the hub's own facts of a head (ADR-1316 P5, `agent_hub.automerge.hubfacts`).

`FactsAssessor` answers `plan.Assessment` of exactly the view's head from the facts the hub's reader built for it
(`hub.core_pull_facts`), decided by the same functions auto-merge decides with today
(`agent_hub.automerge.conditions`): the merge is allowed exactly when `first_missing` names nothing, Ready exactly when
`ready_wanted` holds. The facts count only while auto-merge itself may decide on them (`hubfacts.fresh`: built for
exactly the current head, after the reader's newest change, while the reader reads the repository) and only for the
base the view names (`base_ref`); otherwise the answer is None and the job plans only what needs no assessment.

The mapping:

- `review1`, `review2`: the facts' `clean` and `defects` as they are; anything else (`missing`, unknown) is `missing`.
  While the switch `records_decide` is on (`FactsAssessor.records`), both come from the review columns of the pull
  request's row instead (`from_records`), which only review records set then (docs/platform/pull-request-records.md,
  "The record decides"); the rest of the facts stays as built.
- `light`: the facts the CI gate of ADR-902 decides by - a check that failed but the verdicts on A38 (`red_checks`
  exactly true) failed, a required workflow without any run of the head (`light_missing` exactly true) missing, every
  check passed (`checks` `success`) passed, anything else pending. The hub's own status `agent/hub` is no check
  (`hubfacts.HUB_STATUS`), so the orchestration's explanation never counts against the head it explains.
- `holds`: a person's hold (`draft_hold` `held`) only; a timeline the reader could not read yet (`unavailable`,
  `pending`) keeps the merge and Ready from being allowed but never sends a pull request back to draft.
- `ready_allowed`, `merge_allowed`: `conditions.ready_wanted` and `conditions.first_missing` with the link's default
  conditions (no extra approvals, checks or quiet time), the switch and the merge account taken as given. A person's
  merge order, the link's own conditions, the workgroup's switch and the merge account are not read here: the merge
  queue's executor (ADR-1660) revalidates every request against them before it merges, and refuses what they refuse.
- `fork_approval_allowed` (ADR-1661 step 5, the A38 guard's `workflow_approval` of `agent_cli.workflow_approval`):
  the head is an open fork's (`fork` and `open` exactly true), and the kept fact `fork_approval`
  (`hubfacts.FORK_APPROVAL`) says that the guard enforces A38 on the base as its trusted configuration's scope decides
  it (`enforced` exactly true: `a38.enforce`, `a38.exclude` and `a38.default`, enforce without the file), and that the
  trusted guard configuration enables `workflow_approval`; the local report gate holds as the guard decides it for a
  public repository whose trusted file sets `public_ci_on_github` (its `PUBLIC_WAIVER`, `public_ci` exactly true)
  and the head changes no workflow, action or `.github/pr-guard.json`, whose change the guard refuses as a policy
  migration (`ci_unchanged` exactly true); and the
  review rule of Ready holds: Review 1 `clean` and Review 2 `clean`, or Review 1 `clean` for an opener listed in
  `one_review_authors` (`one_review_author` exactly true). Everything else - an accepted local report of a private
  repository, the author's write access, the owner's Review 2 waiver, facts without `fork_approval` - is not decided
  from the facts and so allows nothing.

The comparison with the decision engine of ADR-1658 (`agent_hub.mergepolicy`) stays the engine's shadow; this assessor
reads only what auto-merge reads, so the orchestration never acts on facts the hub would not merge by.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast

from agent_hub.automerge import conditions, hubfacts

from .plan import Assessment, LightState, ReviewState
from .store import Pull

_FACTS = (
    "SELECT p.head_sha, f.head_sha, f.facts, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read, now(), f.base_ref,"
    " p.review1_result, p.review1_on_head, p.review2_result, p.review2_on_head, p.author, r.one_review_authors"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)


def _kept(result: object, on_head: object) -> str:
    """A run of the review columns of `hub.core_pull` as a review fact: `clean` or `defects` of exactly the head, else
    `missing`."""
    if on_head is not True:
        return "missing"
    return "clean" if result == "no_defect" else "defects" if result == "defects" else "missing"


def from_records(facts: conditions.Facts, row: Any) -> conditions.Facts:
    """`facts` with Review 1 and Review 2 taken from the review columns of the pull request's row (`row[13:19]` of
    `_FACTS`, switch `records_decide`): the record decides, not the comment the build read. A Review 2 of the author of
    the one-review waiver counts as clean once Review 1 is (`hub.core_repo.one_review_authors`, as the reader derives
    `merge_ready`); a waiver list the reader has not read yet waives nothing."""
    first, second = _kept(row[13], row[14]), _kept(row[15], row[16])
    authors = row[18]
    waived = authors is not None and str(row[17]).lower() in {str(login).lower() for login in authors}
    if waived and first == "clean" and second == "missing":
        second = "clean"
    return replace(facts, review1=first, review2=second)


def _review(value: object) -> ReviewState:
    return "clean" if value == "clean" else "defects" if value == "defects" else "missing"


def _light(facts: conditions.Facts) -> LightState:
    if facts.red_checks is True:
        return "failed"
    if facts.light_missing is True:
        return "missing"
    return "passed" if facts.checks == "success" else "pending"


def fork_approval_allowed(facts: conditions.Facts, kept: Mapping[str, Any]) -> bool:
    """`Assessment.fork_approval_allowed` from the kept facts (module docstring, "The mapping"); fail closed."""
    found = kept.get(hubfacts.FORK_APPROVAL)
    if facts.fork is not True or facts.open is not True:
        return False
    if (
        not isinstance(found, Mapping)
        or found.get("workflow_approval") is not True
        or found.get("enforced") is not True
    ):
        return False
    if found.get("public_ci") is not True or found.get("ci_unchanged") is not True:
        return False
    return facts.review1 == "clean" and (facts.review2 == "clean" or found.get("one_review_author") is True)


def assessment_of(facts: conditions.Facts, now: datetime, kept: Mapping[str, Any] | None = None) -> Assessment:
    """The assessment of `facts` (module docstring, "The mapping"); `kept` the kept facts as built, whose fact
    `fork_approval` the decision's `conditions.Facts` do not carry (none: no fork approval)."""
    defaults = conditions.Conditions()
    missing = conditions.first_missing(facts, defaults, now, enabled=True, account=True)
    holds = ("draft_hold:held",) if facts.draft_hold == "held" else ()
    model_read = (kept or {}).get(hubfacts.REVIEW2_MODEL_READ)
    ready_hold = (kept or {}).get(hubfacts.READY_HOLD)
    return Assessment(
        head_sha=str(facts.head_sha),
        review1=_review(facts.review1),
        review2=_review(facts.review2),
        light=_light(facts),
        ready_allowed=conditions.ready_wanted(facts, defaults, now, missing),
        merge_allowed=missing is None,
        holds=holds,
        explanation=missing or "",
        fork_approval_allowed=fork_approval_allowed(facts, kept or {}),
        review2_model_read=model_read if isinstance(model_read, bool) else None,
        ready_hold=ready_hold if isinstance(ready_hold, Mapping) and isinstance(ready_hold.get("state"), str) else None,
    )


@dataclass(frozen=True)
class FactsAssessor:
    """The assessor of the hub's own facts of the head (module docstring); with `records` (the switch
    `records_decide`) its reviews are those of the pull request's review columns (`from_records`)."""

    records: bool = False

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        """The assessment of the head, None without fresh facts of exactly it and of the base the view names (a pull
        request retargeted without a push keeps fresh facts of its old base: they decide nothing until rebuilt, as the
        guard's `fresh_pull` refuses a changed base). The time is the transaction's (`now()` of the same statement),
        the instant every statement of the decision runs at."""
        row = connection.execute(_FACTS, (pull.repo_id, pull.view.number)).fetchone()
        if row is None:
            return None
        now = cast(datetime, row[11])
        if not hubfacts.fresh(row[:10], now) or row[12] != pull.view.base:
            return None
        kept = hubfacts.Kept(pull.repo_id, pull.view.number, str(row[1]), dict(row[2]), bool(row[10]), ())
        facts = hubfacts.facts_of(kept, conditions.Conditions())
        if self.records:
            facts = from_records(facts, row)
        return assessment_of(facts, now, kept.facts)
