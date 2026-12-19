"""Step 3 of ADR-1661: the assessor of the hub's own facts of a head (ADR-1316 P5, `agent_hub.automerge.hubfacts`).

`FactsAssessor` answers `plan.Assessment` of exactly the view's head from the facts the hub's reader built for it
(`hub.core_pull_facts`), decided by the same functions auto-merge decides with today
(`agent_hub.automerge.conditions`): the merge is allowed exactly when `first_missing` names nothing, Ready exactly when
`ready_wanted` holds. The facts count only while auto-merge itself may decide on them (`hubfacts.fresh`: built for
exactly the current head, after the reader's newest change, while the reader reads the repository); otherwise the
answer is None and the job plans only what needs no assessment.

The mapping:

- `review1`, `review2`: the facts' `clean` and `defects` as they are; anything else (`missing`, unknown) is `missing`.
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

The comparison with the decision engine of ADR-1658 (`agent_hub.mergepolicy`) stays the engine's shadow; this assessor
reads only what auto-merge reads, so the orchestration never acts on facts the hub would not merge by.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from agent_hub.automerge import conditions, hubfacts

from .plan import Assessment, LightState, ReviewState
from .store import Pull

_FACTS = (
    "SELECT p.head_sha, f.head_sha, f.facts, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read, now()"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)


def _review(value: object) -> ReviewState:
    return "clean" if value == "clean" else "defects" if value == "defects" else "missing"


def _light(facts: conditions.Facts) -> LightState:
    if facts.red_checks is True:
        return "failed"
    if facts.light_missing is True:
        return "missing"
    return "passed" if facts.checks == "success" else "pending"


def assessment_of(facts: conditions.Facts, now: datetime) -> Assessment:
    """The assessment of `facts` (module docstring, "The mapping")."""
    defaults = conditions.Conditions()
    missing = conditions.first_missing(facts, defaults, now, enabled=True, account=True)
    holds = ("draft_hold:held",) if facts.draft_hold == "held" else ()
    return Assessment(
        head_sha=str(facts.head_sha),
        review1=_review(facts.review1),
        review2=_review(facts.review2),
        light=_light(facts),
        ready_allowed=conditions.ready_wanted(facts, defaults, now, missing),
        merge_allowed=missing is None,
        holds=holds,
        explanation=missing or "",
    )


class FactsAssessor:
    """The assessor of the hub's own facts of the head (module docstring)."""

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        """The assessment of the head, None without fresh facts of exactly it. The time is the transaction's
        (`now()` of the same statement), the instant every statement of the decision runs at."""
        row = connection.execute(_FACTS, (pull.repo_id, pull.view.number)).fetchone()
        if row is None:
            return None
        now = cast(datetime, row[11])
        if not hubfacts.fresh(row[:10], now):
            return None
        kept = hubfacts.Kept(pull.repo_id, pull.view.number, str(row[1]), dict(row[2]), bool(row[10]), ())
        return assessment_of(hubfacts.facts_of(kept, conditions.Conditions()), now)
