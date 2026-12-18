"""Step 3 of ADR-1661: the assessor of the hub's own facts of a head (ADR-1316 P5, `agent_hub.automerge.hubfacts`).

`FactsAssessor` answers `plan.Assessment` of exactly the view's head from the facts the hub's reader built for it
(`hub.core_pull_facts`), decided by the same functions auto-merge decides with today
(`agent_hub.automerge.conditions`): the merge is allowed exactly when `first_missing` names nothing, Ready exactly when
`ready_wanted` holds. The facts count only while auto-merge itself may decide on them (`hubfacts.fresh`: built for
exactly the current head, after the reader's newest change, while the reader reads the repository); otherwise the
answer is None and the job plans only what needs no assessment.

The mapping:

- `review1`, `review2`: the facts' `clean` and `defects` as they are; anything else (`missing`, unknown) is `missing`.
- `light`: the checks of the head - `success` passed, `failure` failed, `pending` pending, anything else missing.
- `holds`: a person's hold (`draft_hold` other than `none`); every other unmet condition only keeps the merge from being
  allowed.
- `ready_allowed`, `merge_allowed`: `conditions.ready_wanted` and `conditions.first_missing` with the link's default
  conditions (no extra approvals, checks or quiet time); a person's merge order or a class decides as in auto-merge.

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
_LIGHT: dict[str, LightState] = {"success": "passed", "failure": "failed", "pending": "pending"}


def _review(value: object) -> ReviewState:
    return "clean" if value == "clean" else "defects" if value == "defects" else "missing"


def assessment_of(facts: conditions.Facts, now: datetime) -> Assessment:
    """The assessment of `facts` (module docstring, "The mapping")."""
    defaults = conditions.Conditions()
    missing = conditions.first_missing(facts, defaults, now, enabled=True, account=True)
    holds = () if facts.draft_hold == "none" else (f"draft_hold:{facts.draft_hold}",)
    return Assessment(
        head_sha=str(facts.head_sha),
        review1=_review(facts.review1),
        review2=_review(facts.review2),
        light=_LIGHT.get(str(facts.checks), "missing"),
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
