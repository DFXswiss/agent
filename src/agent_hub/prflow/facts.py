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
  `light_read` is false where the build could not read them (`hubfacts.LIGHT_UNREAD`).
- `light_timed_out`: a failed light state that only the time limit of its jobs ended (`time_limited`).
- `holds`: a person's hold (`draft_hold` `held`) only; a timeline the reader could not read yet (`unavailable`,
  `pending`) keeps the merge and Ready from being allowed but never sends a pull request back to draft.
- `hub_ready`: the newest Ready of the pull request is the hub's own and newer than that hold (`hub_ready`), so no
  `draft_hold` is planned or written for it; Ready and the merge read the hold as before.
- `waits`: the label `waits-for:<login>` or an earlier pull request of the line `Merge order` that is still open
  (`agent_hub.automerge.holds`, `conditions.waits`), read with the facts as they are now; it keeps Ready and the merge
  from being allowed and never sends a pull request back to draft either. One exception for both: a Ready of the hub
  that raced with a new head is taken back while the new head may not be ready (`prflow.ready._reviewed`).
- `ready_allowed`, `merge_allowed`: `conditions.ready_wanted` and `conditions.first_missing` with the link's default
  conditions (no extra approvals, checks or quiet time; no class while the switch `hub_self_merge` is on,
  `agent_hub.automerge.selfmerge`), the switch and the merge account taken as given. A person's
  merge order, the link's own conditions, the workgroup's switch and the merge account are not read here: the merge
  queue's executor (ADR-1660) revalidates every request against them before it merges, and refuses what they refuse.
- `fork_approval_allowed` (ADR-1661 step 5, the A38 guard's `workflow_approval` of `agent_cli.workflow_approval`):
  the head is an open fork's (`fork` and `open` exactly true), and the kept fact `fork_approval`
  (`hubfacts.FORK_APPROVAL`) says that the guard enforces A38 on the base as its trusted configuration's scope decides
  it (`enforced` exactly true: `a38.enforce`, `a38.exclude` and `a38.default`, enforce without the file), and that the
  trusted guard configuration enables `workflow_approval`; the local report gate holds as the guard decides it for a
  public repository whose trusted file sets `public_ci_on_github` (its `PUBLIC_WAIVER`, `public_ci` exactly true)
  and the head changes no workflow, action or `.github/pr-guard.json`, whose change the guard refuses as a policy
  migration (`ci_unchanged` exactly true); and Review 1 and Review 2 of exactly the head are both `clean`, for every
  fork: no review the visual baseline carry kept from an earlier head (`visual_carry.KEY`), no opener listed in
  `one_review_authors` (the kept flag `one_review_author`, which nothing reads any more) and no Review 2 that follows
  the merge stands for one.
  Everything else - an accepted local report of a private repository, the author's write access, the owner's Review 2
  waiver, facts without `fork_approval` - is not decided from the facts and so allows nothing.

The comparison with the decision engine of ADR-1658 (`agent_hub.mergepolicy`) stays the engine's shadow; this assessor
reads only what auto-merge reads, so the orchestration never acts on facts the hub would not merge by.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.automerge import conditions, holds, hubfacts, review_columns, selfmerge, visual_carry
from agent_hub.automerge.rules import checks, policy
from agent_hub.automerge.rules.guard_copy import _utc

from .plan import Assessment, LightState, ReviewState
from .store import Pull

_FACTS = (
    "SELECT p.head_sha, f.head_sha, "
    + holds.FACTS
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read, now(), f.base_ref"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""The statement while the switch `records_decide` is off: the one from before the switch."""
_FACTS_RECORDED = (
    "SELECT p.head_sha, f.head_sha, "
    + holds.FACTS
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read, now(), f.base_ref, "
    + review_columns.COLUMNS
    + ", (r.unlisted_at IS NULL AND r.coordinated)"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""`_FACTS` with the review columns (`review_columns.COLUMNS`) and the scope of the switch, read only while the switch
`records_decide` is on."""
_IN_SCOPE = 13 + review_columns.COUNT
"""The column of `_FACTS_RECORDED` that says whether the repository is listed and coordinated (the scope of
`records_decide`)."""


def from_records(facts: conditions.Facts, row: Any) -> conditions.Facts:
    """`facts` with Review 1 and Review 2 taken from the review columns of the pull request's row (from `row[13]` on,
    `_FACTS_RECORDED`, switch `records_decide`, `review_columns.reviews_of`): the record decides, not the comment the
    build read, and nothing stands for a missing Review 2."""
    return review_columns.reviews_of(facts, row[13 : 13 + review_columns.COUNT])


DETAILS, TIME_LIMIT, HELPERS = "check_details", "time_limit", "helpers"
"""The kept fact with what the check rows of a head do not say themselves (`agent_hub.automerge`): GitHub's IDs of the
check runs the time limit of their job stopped - GitHub concludes such a run like a cancelled one - and the names of the
helper jobs, which are no check. A build without it names no run (`time_limited`)."""
_RED = (
    "SELECT kind, name, github_id FROM hub.core_check WHERE repo_id = %s AND head_sha = %s"
    " AND ((kind = 'check_run' AND status = 'completed' AND conclusion IS NOT NULL AND conclusion <> ALL(%s))"
    " OR (kind = 'status' AND conclusion = ANY(%s))) ORDER BY github_id"
)
"""The red check runs and statuses of a head, through the unique key `(repo_id, head_sha, kind, workflow, name)`."""


def time_limited(connection: Any, repo_id: UUID, head: str, base: str, kept: Mapping[str, Any]) -> tuple[int, ...]:
    """GitHub's IDs of the red check runs of the head, sorted, when only the time limit of their job ended every one of
    them (the kept fact `DETAILS`); empty when another check run or status of the head is red as well, or when the build
    names none. The verdicts on A38, the hub's own status and the helper jobs are no checks here either."""
    details = kept.get(DETAILS)
    if not isinstance(details, Mapping):
        return ()
    limited = {item for item in details.get(TIME_LIMIT) or () if type(item) is int}
    if not limited:
        return ()
    ignored = policy.own_verdicts(base) | {checks.HUB_STATUS} | {str(name) for name in details.get(HELPERS) or ()}
    rows = connection.execute(_RED, (repo_id, head, list(checks.GOOD_CONCLUSIONS), list(checks.BAD_STATUSES)))
    red = [(str(row[0]), int(row[2])) for row in rows.fetchall() if row[1] not in ignored]
    if not red or any(kind != "check_run" or ident not in limited for kind, ident in red):
        return ()
    return tuple(sorted(ident for _, ident in red))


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
    return facts.review1 == "clean" and facts.review2 == "clean" and not kept.get(visual_carry.KEY)


def hub_ready(facts: conditions.Facts, kept: Mapping[str, Any]) -> bool:
    """The newest Ready of the kept timeline (`hubfacts.READY_HOLD`) is the hub's own and newer than the person's hold:
    than its time where the facts keep it (`draft_held_at`; in the same second while the pull request is no draft), else
    while the pull request is no draft, since a draft event after that Ready would have made it one. False for facts
    that do not name both."""
    fact = kept.get(hubfacts.READY_HOLD)
    ready = fact.get("ready") if isinstance(fact, Mapping) else None
    if not isinstance(ready, Mapping) or ready.get("by") != "hub":
        return False
    if facts.draft_held_at is None:
        return facts.draft is False
    at, held = _utc(str(ready.get("at"))), _utc(str(facts.draft_held_at))
    return at is not None and held is not None and (at > held or (at == held and facts.draft is False))


def assessment_of(
    facts: conditions.Facts, now: datetime, kept: Mapping[str, Any] | None = None, *, review2_after: bool = False
) -> Assessment:
    """The assessment of `facts` (module docstring, "The mapping"); `kept` the kept facts as built, whose fact
    `fork_approval` the decision's `conditions.Facts` do not carry (none: no fork approval); `review2_after`: Review 2
    follows the merge of this pull request (`selfmerge.review2_after`)."""
    defaults = conditions.Conditions(self_merge=selfmerge.on(), review2_after=review2_after)
    missing = conditions.first_missing(facts, defaults, now, enabled=True, account=True)
    held = ("draft_hold:held",) if facts.draft_hold == "held" else ()
    model_read = (kept or {}).get(hubfacts.REVIEW2_MODEL_READ)
    ready_hold = (kept or {}).get(hubfacts.READY_HOLD)
    return Assessment(
        head_sha=str(facts.head_sha),
        review1=_review(facts.review1),
        review2=_review(facts.review2),
        review2_after=review2_after,
        light=_light(facts),
        light_read=(kept or {}).get(hubfacts.LIGHT_UNREAD) is not True,
        ready_allowed=conditions.ready_wanted(facts, defaults, now, missing),
        merge_allowed=missing is None,
        holds=held,
        hub_ready=bool(held) and hub_ready(facts, kept or {}),
        waits=conditions.waits(facts),
        explanation=missing or "",
        fork_approval_allowed=fork_approval_allowed(facts, kept or {}),
        review2_model_read=model_read if isinstance(model_read, bool) else None,
        ready_hold=ready_hold if isinstance(ready_hold, Mapping) and isinstance(ready_hold.get("state"), str) else None,
    )


@dataclass(frozen=True)
class FactsAssessor:
    """The assessor of the hub's own facts of the head (module docstring). With the switch `records_decide` its reviews
    are those of the pull request's review columns (`from_records`), for a pull request of a listed coordinated
    repository only (the switch's scope, `_IN_SCOPE`). `records` None (the default) follows the switch of this process
    (`review_columns.records`, bound at the hub's start), so every caller - the flow's passes, its live re-check, Ready
    and auto-merge's Ready - decides as the switch says; True or False names it for the caller that reads its own
    switches."""

    records: bool | None = None

    def recording(self) -> bool:
        """Whether this assessor takes the reviews from the review columns: `records`, or the switch of this process
        while it is None (class docstring)."""
        return review_columns.records() if self.records is None else self.records

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        """The assessment of the head, None without fresh facts of exactly it and of the base the view names (a pull
        request retargeted without a push keeps fresh facts of its old base: they decide nothing until rebuilt, as the
        guard's `fresh_pull` refuses a changed base). The time is the transaction's (`now()` of the same statement),
        the instant every statement of the decision runs at."""
        records = self.recording()
        statement = _FACTS_RECORDED if records else _FACTS
        row = connection.execute(statement, (pull.repo_id, pull.view.number)).fetchone()
        if row is None:
            return None
        now = cast(datetime, row[11])
        # with the records, facts of a build without the switch that may carry what a comment decided wait
        recorded = records and row[_IN_SCOPE] is True
        if not hubfacts.fresh(row[:10], now, records=recorded) or row[12] != pull.view.base:
            return None
        kept = hubfacts.Kept(pull.repo_id, pull.view.number, str(row[1]), dict(row[2]), bool(row[10]), ())
        facts = hubfacts.facts_of(kept, conditions.Conditions())
        if recorded:
            facts = from_records(facts, row)
        after = selfmerge.review2_after(pull.full_name, pull.view.base)
        found = assessment_of(facts, now, kept.facts, review2_after=after)
        if found.light != "failed":
            return found
        limited = time_limited(connection, pull.repo_id, found.head_sha, pull.view.base, kept.facts)
        return replace(found, light_timed_out=bool(limited))
