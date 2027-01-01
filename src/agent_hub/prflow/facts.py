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
- `unchanged`: the head adds nothing to its base, from the reader's count of its changed files on the pull request's row
  (`coordinator.store.UNCHANGED`, the condition the coordinator waits by) or from the build of the facts
  (`conditions.Facts.no_change_yet`).
- `heavy_rows_open`: the check of the rows of the heavy runs is red, or a run has no row yet (`checks.ROWS`,
  `checks.OPEN`, ADR-3478). It is no light check, so `light` is judged without it. The same holds for a row the pull
  request may not ignore (`agent_hub.automerge.ignores`, ADR-3374), whose reasons are `ignores_refused`: `light` is
  what the light checks said before that verdict (`ignores.LIGHT_KEY`).
- `heavy_rows_unjudged`: nobody judged those rows yet, or the build could not read the verdict
  (`agent_hub.automerge.heavyrows`) or the entry of an ignored one. No proof that nothing is missing, so light checks
  that passed are `pending` until it is there, and Ready waits.
- `light`: the facts the CI gate of ADR-902 decides by - a check that failed but the verdicts on A38 (`red_checks`
  exactly true) failed, a required workflow without a run of the head that was not skipped (`light_missing` exactly
  true, `checks.not_run`) missing, every check passed (`checks` `success`) passed, anything else pending. The hub's
  own status `agent/hub` is no check (`hubfacts.HUB_STATUS`), so the orchestration's explanation never counts against
  the head it explains.
  `light_read` is false where the build could not read them (`hubfacts.LIGHT_UNREAD`).
  A head of which no required workflow ever ran is missing its light checks even beside a red fact (`_never_ran`): that
  fact is none of them, it still holds Ready and the merge, and it never ends a start as `stale`.
- `light_timed_out`: a failed light state that only the time limit of its jobs, or a proven failure of a runner or of
  GitHub, ended (`time_limited`). `light_first_loss`: none of the workflows it ended was started once more yet
  (`automerge.check_details.FIRST_LOSS`); facts that do not name it say no.
- `light_rerunnable`: the fact `triage` (`coordinator.checks.triage`, ADR-1467) names runs to re-run (`rerun`), so every
  red check is a run no person cancelled, no gate held and whose annotations read. Facts without a triage prove nothing
  of that and allow no re-run, nor do facts with an entry out of form (`_named`). `light_reruns`: the IDs of those of
  these runs that the triage saw red at their first attempt, the only ones the write names, and only while the mirror
  shows that attempt as well (`runs.rerun`): where the two disagree, one of them is behind and the run had its re-run.
  `light_rerun_waits`: the triage waits for the end of a red run (`going`).
- `proven_at`: until when the facts prove what GitHub did not show, such as a run that never came
  (`hub.core_pull_facts.proven_at`): as far as the delivery ledger had compared GitHub's lists where the mirror answered
  the workflow runs, else when the build was taken, before it asked GitHub (`hubfacts._proven_at`); a renewal moves it
  as far as the ledger is by then (`automerge.unchanged`). Never `built_at`, since a delivery lost before it may still
  be unknown then, nor `source_read_at`, the time of the pull request's row, which stands still while nothing changes.
- `holds`: a person's hold (`draft_hold` `held`) only; a timeline the reader could not read yet (`unavailable`,
  `pending`) keeps the merge and Ready from being allowed but never sends a pull request back to draft.
- `send_back`: whether a pull request out of draft would go back to it for that hold (`send_back`, `FactsAssessor`):
  True for a Ready of a bot or app newer than the hold, and for the hub's own Ready whose request had not judged it
  (`_judged`); False where none holds as the Ready rule reads it, or the Ready rule had judged it (a session's own
  draft); None - no `draft_hold` is planned - for a person's Ready and whenever the newest event
  the timeline names is a draft although the pull request is out of draft: the Ready after it is missing, and may be a
  person's. None as well while the hub's own records of the pull request (`hub.core_pull_change`) hold a draft or ready
  change newer than the Ready the timeline names last (`_outdated`): the timeline then misses events, and the newest
  one may be a person's Ready. Ready and the merge read the hold as before.
- `waits`: the wait for a person (`agent_hub.personwaits`), an earlier pull request of the line `Merge order` that is
  still open or a head without a change (`agent_hub.automerge.holds`, `conditions.waits`), read with the facts as they
  are now; it keeps Ready and the merge from being allowed and never sends a pull request back to draft either. One
  exception for all: a Ready of the hub that raced with a new head is taken back while the new head may not be ready
  (`prflow.ready._reviewed`).
- `summary_both`: every summary block the repository requires is in the text (`hubfacts.SUMMARY_BOTH`); it keeps Ready
  from being allowed, never the merge.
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
  fork: no review the visual baseline carry kept from an earlier head (`visual_carry.KEY` of the records, and of the
  comments `hubfacts.REVIEWS_ON_HEAD`, which must be exactly true), no opener listed in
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
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.automerge import (
    check_details,
    conditions,
    holds,
    hubfacts,
    ignores,
    review_columns,
    selfmerge,
    visual_carry,
)
from agent_hub.automerge.rules import checks, policy
from agent_hub.automerge.rules.draft_hold import hold_for
from agent_hub.automerge.rules.guard_copy import _utc
from agent_hub.coordinator import light
from agent_hub.coordinator import store as coordinator
from agent_hub.mergepolicy import inputs

from .plan import Assessment, LightState, ReviewState
from .store import LIVE_WINDOW, Pull

_FACTS = (
    "SELECT p.head_sha, f.head_sha, "
    + holds.FACTS
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    f" r.read_error, r.read_failure, f.checks_read, now(), f.base_ref, {coordinator.UNCHANGED}, f.proven_at,"
    " r.full_name FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""The statement while the switch `records_decide` is off: the one from before the switch, with the time of the proof
and the repository's name last (`_PROVEN`, `_REPO`)."""
_FACTS_RECORDED = (
    "SELECT p.head_sha, f.head_sha, "
    + holds.FACTS
    + ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader,"
    " r.read_error, r.read_failure, f.checks_read, now(), f.base_ref, "
    + review_columns.COLUMNS
    + f", (r.unlisted_at IS NULL AND r.coordinated), {coordinator.UNCHANGED}, f.proven_at, r.full_name"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""`_FACTS` with the review columns (`review_columns.COLUMNS`) and the scope of the switch, read only while the switch
`records_decide` is on."""
_IN_SCOPE = 13 + review_columns.COUNT
"""The column of `_FACTS_RECORDED` that says whether the repository is listed and coordinated (the scope of
`records_decide`)."""
_UNCHANGED = 13
"""The column of `_FACTS` that says whether the head adds nothing to its base; in `_FACTS_RECORDED` the one after
`_IN_SCOPE`."""
_REPO = -1
"""The column of both statements with the repository's name, which `hubfacts.fresh` needs to refuse kept facts without
the evidence a repository owes (`hubfacts.evidenced`, ADR-3826 amendment of 2026-12-29)."""
_PROVEN = -2
"""The column of both statements with `Assessment.proven_at`; null for facts of a hub from before the column."""


def from_records(facts: conditions.Facts, row: Any) -> conditions.Facts:
    """`facts` with Review 1 and Review 2 taken from the review columns of the pull request's row (from `row[13]` on,
    `_FACTS_RECORDED`, switch `records_decide`, `review_columns.reviews_of`): the record decides, not the comment the
    build read, and nothing stands for a missing Review 2."""
    return review_columns.reviews_of(facts, row[13 : 13 + review_columns.COUNT])


DETAILS, TIME_LIMIT, RUNNER, HELPERS = "check_details", "time_limit", "runner", "helpers"
"""The kept fact with what the check rows of a head do not say themselves (`agent_hub.automerge`): GitHub's IDs of the
check runs the time limit of their job stopped - GitHub concludes such a run like a cancelled one -, of those a failure
of their runner or of GitHub ended (`coordinator.checks.ended_outside`), and the names of the helper jobs, which are no
check. A build without it names no run (`time_limited`)."""
_RED = (
    "SELECT kind, name, github_id FROM hub.core_check WHERE repo_id = %s AND head_sha = %s"
    " AND ((kind = 'check_run' AND status = 'completed' AND conclusion IS NOT NULL AND conclusion <> ALL(%s))"
    " OR (kind = 'status' AND conclusion = ANY(%s))) ORDER BY github_id"
)
"""The red check runs and statuses of a head, through the unique key `(repo_id, head_sha, kind, workflow, name)`."""


def time_limited(connection: Any, repo_id: UUID, head: str, base: str, kept: Mapping[str, Any]) -> tuple[int, ...]:
    """GitHub's IDs of the red check runs of the head, sorted, when only the time limit of their job, or a proven
    failure of its runner or of GitHub (`RUNNER`), ended every one of them (the kept fact `DETAILS`); empty when another
    check run or status of the head is red as well, or when the build names none. The verdicts on A38, the hub's own
    statuses, the rows of the heavy runs (`checks.HEAVY_ROWS`) and the helper jobs are no checks here either."""
    details = kept.get(DETAILS)
    if not isinstance(details, Mapping):
        return ()
    limited = {item for key in (TIME_LIMIT, RUNNER) for item in details.get(key) or () if type(item) is int}
    if not limited:
        return ()
    ignored = policy.own_verdicts(base) | checks.HUB_STATUSES | {checks.HEAVY_ROWS}
    ignored |= {str(name) for name in details.get(HELPERS) or ()}
    rows = connection.execute(_RED, (repo_id, head, list(checks.GOOD_CONCLUSIONS), list(checks.BAD_STATUSES)))
    red = [(str(row[0]), int(row[2])) for row in rows.fetchall() if row[1] not in ignored]
    if not red or any(kind != "check_run" or ident not in limited for kind, ident in red):
        return ()
    return tuple(sorted(ident for _, ident in red))


def _review(value: object) -> ReviewState:
    return "clean" if value == "clean" else "defects" if value == "defects" else "missing"


def _light(facts: conditions.Facts, kept: Mapping[str, Any]) -> LightState:
    """The state of the light checks; the check of the rows of the heavy runs is none (`checks.LIGHT_ALONE`), but
    `passed` waits until somebody judged them."""
    red: Any = facts.red_checks
    state: Any = facts.checks
    details = kept.get(DETAILS)
    before = details.get(ignores.LIGHT_KEY) if isinstance(details, Mapping) else None
    alone = before if isinstance(before, Mapping) else kept.get(checks.LIGHT_ALONE)
    if isinstance(alone, Mapping):
        red, state = alone.get("red"), alone.get("checks")
    if red is True:
        return "failed"
    if facts.light_missing is True:
        return "missing"
    return "passed" if state == "success" and not _unjudged(kept) else "pending"


def _refused(kept: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """The rows of the test runs the pull request may not ignore, with their reasons (`ignores.refused`)."""
    details = kept.get(DETAILS)
    return ignores.refused(details.get(ignores.KEY)) if isinstance(details, Mapping) else ()


def _unjudged(kept: Mapping[str, Any]) -> bool:
    """Nobody judged the rows of the heavy runs yet, or an entry of an ignored one did not read (`ignores.UNREAD`) and
    none is refused. What the hub holds the head for itself under the same key (`check_details.HUB_REASONS`, ADR-3826)
    is no such entry."""
    if checks.rows_state(kept) == "pending":
        return True
    details = kept.get(DETAILS)
    found = details.get(ignores.KEY) if isinstance(details, Mapping) else None
    return ignores.unread(found) and not _refused(kept)


def _never_ran(facts: conditions.Facts, pull: Pull, kept: Mapping[str, Any]) -> bool:
    """Whether no light check of the head ever ran, by everything the hub knows: the reader saw no run
    (`store.Pull.light_seen`), and every workflow the trusted lifecycle requires is without one
    (`checks.LIFECYCLE_OPEN`, whose workflow runs read). What is red is then no light check - such as a row of the test
    runs the pull request may not ignore in facts built before `ignores.LIGHT_KEY` - and only a start brings one. False
    for a repository whose light checks the platform runs itself (no workflow is theirs), for a head of which one of
    several workflows ran, and for facts out of form."""
    if facts.light_missing is not True or pull.light_seen or light.platform_runs(pull.view.repo):
        return False
    policy_kept, still_open = kept.get(inputs.KEY), kept.get(checks.LIFECYCLE_OPEN)
    config = policy_kept.get("config") if isinstance(policy_kept, Mapping) else None
    if not isinstance(config, Mapping) or not isinstance(still_open, Mapping) or still_open.get("read") is not True:
        return False
    try:
        required, _names = checks.required_lifecycle(config, pull.view.base, frozenset(pull.view.labels))
    except (KeyError, TypeError):  # a kept configuration out of form is unread
        return False
    return bool(required) and set(required) <= set(still_open.get("missing") or ())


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
    if any(found.get(flag) is not True for flag in ("public_ci", "ci_unchanged", hubfacts.REVIEWS_ON_HEAD)):
        return False
    return facts.review1 == "clean" and facts.review2 == "clean" and not kept.get(visual_carry.KEY)


def _ready_event(fact: object) -> tuple[str, datetime] | None:
    """Who took the pull request out of draft by the kept fact `hubfacts.READY_HOLD`, and when; None unless that Ready
    is the newest draft or ready event the timeline names and a person's hold stands before it (`send_back`)."""
    if not isinstance(fact, Mapping) or fact.get("newest") != "ready" or hold_for(fact) != "held":
        return None
    ready = fact.get("ready")
    if not isinstance(ready, Mapping):
        return None
    at = _utc(str(ready.get("at")))
    return None if at is None else (str(ready.get("by")), at)


def send_back(facts: conditions.Facts, kept: Mapping[str, Any]) -> bool | None:
    """`Assessment.send_back` as far as the kept facts say it (module docstring): False without a person's hold as both
    auto-merge and the Ready rule read it, True for a bot's or app's Ready newer than the hold, else None - a Ready of
    the hub is `FactsAssessor._judged`'s. The order of the timeline decides, never two times."""
    fact = kept.get(hubfacts.READY_HOLD)
    if facts.draft_hold != "held" or hold_for(fact) == "none":
        return False
    event = _ready_event(fact)
    return True if event is not None and event[0] == "other" else None


HUB_READY = (
    "SELECT i.detail FROM hub.core_pull_intent i"
    " JOIN hub.core_pull_intent_run r ON r.org_id = i.org_id AND r.key = i.key AND r.outcome = 'claimed'"
    " WHERE i.repo_id = %s AND i.number = %s AND i.org_id = %s AND i.kind = 'ready' AND i.mode = 'hub'"
    " AND i.recorded_at >= %s AND r.ran_at <= %s ORDER BY r.ran_at DESC LIMIT 1"
)
"""The hub's Ready of the pull request claimed last at or before a time, whatever its head (GitHub's event names none):
the intents by `core_pull_intent_pull`, bounded by `LIVE_WINDOW` before that time (an intent is claimed at most that
long after its record), then the claim by the run's key."""
CLOCK_SKEW = timedelta(seconds=5)
"""How far the hub's clock may be ahead of GitHub's (`prflow.ready.CLOCK_SKEW_LIMIT`)."""


def _judged(connection: Any, pull: Pull, fact: Any, at: datetime) -> bool | None:
    """Whether the hub's own Ready of the time `at` is taken back for the person's hold before it: False when the Ready
    rule had judged that hold and let it pass (`readying.refusal_of`: a session's request whose own account set the
    draft, `detail.actor`), True when it had not - the timeline did not name the hold yet when the hub set Ready, and
    no request passes over a hold it reads -, None while the hub's records name no such Ready or the hold does not read
    for that account."""
    row = connection.execute(
        HUB_READY,
        (pull.repo_id, pull.view.number, pull.org_id, at - LIVE_WINDOW - CLOCK_SKEW, at + CLOCK_SKEW),
    ).fetchone()
    if row is None:
        return None
    actor = row[0].get("actor") if isinstance(row[0], Mapping) else None
    held = hold_for(fact, actor if type(actor) is int else None)
    return {"none": False, "held": True}.get(str(held))


DRAFT_CHANGES = (
    "SELECT c.at, c.to_value FROM hub.core_pull_change c WHERE c.repo_id = %s AND c.number = %s AND c.kind = 'draft'"
    " AND c.at >= %s AND NOT (c.to_value = 'true' AND c.at <= %s) ORDER BY c.at, c.id LIMIT 2"
)
"""The draft and ready changes the reader recorded of the pull request since a Ready, but the draft before it, by the
partial index `core_pull_change_cycle`; two are enough to know that more than that Ready happened (`_outdated`)."""
SHOWN_WITHIN = timedelta(minutes=10)
"""How long after GitHub's time of a Ready the reader's record of it may come: by the delivery at once, else by the
reconciliation of a repository, every 300 s at most (`pulls.github_app.SLOW_RECONCILE_SECONDS`), one round missed."""


def _outdated(connection: Any, pull: Pull, at: datetime) -> bool:
    """The hub's own records say that the Ready of the time `at` is not the pull request's newest draft or ready change,
    although the timeline names none after it: it was set to draft since, or taken out of draft again - perhaps by a
    person, whom a `draft_hold` never overrules. The one change those records may hold since then is that Ready itself,
    recorded within `SHOWN_WITHIN`."""
    rows = connection.execute(DRAFT_CHANGES, (pull.repo_id, pull.view.number, at - CLOCK_SKEW, at)).fetchall()
    return len(rows) > 1 or any(row[1] == "true" or row[0] > at + SHOWN_WITHIN for row in rows)


def _named(triage: object) -> tuple[tuple[int, int], ...]:
    """The runs the fact `triage` names to re-run, each with its red attempt (`rerun`, `[[run id, attempt], ...]`); none
    without a triage, and none at all when one entry is no pair of two whole numbers above 0."""
    found = triage.get("rerun") if isinstance(triage, Mapping) else None
    if not isinstance(found, list) or not all(isinstance(item, list) and len(item) == 2 for item in found):
        return ()
    if not all(type(number) is int and number > 0 for item in found for number in item):
        return ()
    return tuple((ident, attempt) for ident, attempt in found)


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
    refused = _refused(kept or {})
    triage = (kept or {}).get("triage")
    named = _named(triage)
    return Assessment(
        head_sha=str(facts.head_sha),
        review1=_review(facts.review1),
        review2=_review(facts.review2),
        review2_after=review2_after,
        light=_light(facts, kept or {}),
        light_rerunnable=bool(named),
        light_reruns=tuple(ident for ident, attempt in named if attempt == 1),
        light_rerun_waits=isinstance(triage, Mapping) and triage.get("going") is True,
        heavy_rows_open=checks.rows_state(kept or {}) in ("failure", checks.OPEN) or bool(refused),
        heavy_rows_unjudged=_unjudged(kept or {}),
        ignores_refused=tuple(sorted({reason for _row, reason in refused})),
        light_read=(kept or {}).get(hubfacts.LIGHT_UNREAD) is not True,
        ready_allowed=conditions.ready_wanted(facts, defaults, now, missing),
        merge_allowed=missing is None,
        holds=held,
        send_back=send_back(facts, kept or {}),
        waits=conditions.waits(facts),
        unchanged=facts.no_change_yet is not False,
        summary_both=facts.summary_both,
        explanation=missing or "",
        fork_approval_allowed=fork_approval_allowed(facts, kept or {}),
        review2_model_read=model_read if isinstance(model_read, bool) else None,
        ready_hold=ready_hold if isinstance(ready_hold, Mapping) and isinstance(ready_hold.get("state"), str) else None,
    )


@dataclass(frozen=True)
class Read:
    """The usable facts of a head (`FactsAssessor.read`): the facts the decisions take, the time of the statement that
    read them, the kept facts as built, whether Review 2 follows the merge (`selfmerge.review2_after`), whether the
    head adds nothing to its base (`coordinator.UNCHANGED`) and `Assessment.proven_at`."""

    facts: conditions.Facts
    now: datetime
    kept: Mapping[str, Any]
    after: bool
    unchanged: bool
    proven_at: datetime | None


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

    def read(self, connection: Any, repo_id: UUID, number: int, base: str) -> Read | None:
        """The usable facts of the head of a pull request, None without fresh ones of exactly it and of the base `base`
        (a pull request retargeted without a push keeps fresh facts of its old base: they decide nothing until rebuilt,
        as the guard's `fresh_pull` refuses a changed base). The time is the transaction's (`now()` of the same
        statement), the instant every statement of the decision runs at."""
        records = self.recording()
        statement = _FACTS_RECORDED if records else _FACTS
        row = connection.execute(statement, (repo_id, number)).fetchone()
        if row is None:
            return None
        now = cast(datetime, row[11])
        # with the records, facts of a build without the switch that may carry what a comment decided wait
        recorded = records and row[_IN_SCOPE] is True
        if not hubfacts.fresh(row[:10], now, records=recorded, repo=str(row[_REPO])) or row[12] != base:
            return None
        kept = hubfacts.Kept(repo_id, number, str(row[1]), dict(row[2]), bool(row[10]), ())
        facts = hubfacts.facts_of(kept, conditions.Conditions())
        if recorded:
            facts = from_records(facts, row)
        unchanged = row[_IN_SCOPE + 1 if records else _UNCHANGED] is True
        return Read(facts, now, kept.facts, selfmerge.review2_after(kept.facts, base), unchanged, row[_PROVEN])

    def assess(self, connection: Any, pull: Pull) -> Assessment | None:
        """The assessment of the head, None without usable facts of it (`read`) for the base the view names."""
        usable = self.read(connection, pull.repo_id, pull.view.number, pull.view.base)
        if usable is None:
            return None
        kept = usable.kept
        found = assessment_of(usable.facts, usable.now, kept, review2_after=usable.after)
        found = replace(found, unchanged=usable.unchanged or found.unchanged, proven_at=usable.proven_at)
        event = _ready_event(found.ready_hold)
        if found.holds and found.send_back is None and event is not None and event[0] == "hub":
            found = replace(found, send_back=_judged(connection, pull, found.ready_hold, event[1]))
        if found.send_back is True and event is not None and _outdated(connection, pull, event[1]):
            found = replace(found, send_back=None)
        if found.light != "failed":
            return found
        if _never_ran(usable.facts, pull, kept):
            return replace(found, light="missing")
        limited = time_limited(connection, pull.repo_id, found.head_sha, pull.view.base, kept)
        first = bool(limited) and check_details.first_loss(kept)
        return replace(found, light_timed_out=bool(limited), light_first_loss=first)
