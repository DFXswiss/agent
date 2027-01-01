"""The shadow job of the hub's pull request orchestration (ADR-1661 step 2): `prflow.shadow`.

Every `SWEEP_INTERVAL_SECONDS` while the switch `hub_pr_orchestration` is on, one pass plans at most `SWEEP_LIMIT` pull
requests (`store.candidates`, going on after the last one of the pass before) and records their intents in the shadow
(`store.record_new`). Each pull request is decided in a transaction of its own, so a pass holds no row a request needs
longer than one decision (ADR-1191 section 3). The job reads only the hub's own tables - the pull requests the reader
keeps for each organization's listed repositories -, so it works alike in every environment, on whatever the
environment's own organizations and fixtures hold. A pass:

1. reads the pull request as the reader keeps it (`store.read_pull`) and revalidates it there: a repository that is no
   longer listed or coordinated is skipped (`gone`);
2. takes the repository's release chain from `core_repos.json` (`agent_hub.pulls.core_repos`, by name or alias);
   a repository the file does not name is skipped (`unchained`), never planned on a guessed chain;
3. asks the assessor for exactly the view's head (`assessors.Assessor`); an assessment of another head is dropped, and
   an assessor that fails - also on a statement of its own, which a savepoint rolls back - counts as no assessment
   (`assessor_failed`), so the planner plans only what needs none -
   the cancellation of a head the pull request left or of a closed one, and the explaining status
   (`assessment_pending`, or the route's explanation for a pull request off its chain; none for a closed one);
   the pull request with the results of a measuring run needs no review and gets its light checks alone (`measured`),
   and one no task leads gets them without Review 1 (`unled`);
4. reads what the hub recorded (`store.read_done`), plans (`plan.plan`) with the pass's write budget `WRITE_BUDGET`, and
   records the planned intents; deferred intents are planned again by a later pass.

The job writes nothing on GitHub, tells no device and starts no session: a recorded intent is a record, never an act.
A pull request whose decision fails is logged with its repository row and number, its transaction rolled back, and the
pass goes on with the next one. Off, the job reads and writes nothing.

While the switch `hub_pr_merge_handoff` is on as well (step 4 of ADR-1661), the merge requests a decision has just
recorded enter the hub's merge queue of ADR-1660 (`handoff`), in the same transaction; the pass counts each outcome as
`handoff:<outcome>`. The queue's executor revalidates every request and merges nothing while it is off.

While the switch `hub_pr_live` is on and the hub's start registered a writer for the pull request's own organization
(`live.OrgWriters.registered`, step 5 of ADR-1661), its intents are recorded in the mode `live` - but the planner's
`ready`, which stays a record (`store.record_new`) -, and the job `prflow.live` carries out their GitHub writes through
that organization's writer; otherwise in the mode `shadow`, which nothing carries out. While that writer is registered
but not ready (`live.OrgWriters.waits`), its new writes are not recorded at all, as deferred ones are not, so every pass
plans them again until it is ready, however long that takes; only a cancellation is, since the planner may no longer
name the head it is for by then.

While the switch `records_decide` is on, the passes take Review 1 and Review 2 from the review columns the review
records set (`facts.FactsAssessor.records`), and the transaction that stores a Review 1 record without a merge blocker
plans the dispatch of the head's light checks at once, as the planner's own transitions would (`plan_record` and
`record_planned`, called by `agent_hub.records.store.decide_review`). That dispatch and its one recovery carry the mark
`plan.RECORDS` and are recorded in the mode `live` (`plan.hub_starts`, `store.record_new`), and the job
`prflow.dispatch` carries them out through the coordinator role of the shared provider (`dispatch`), without
`hub_pr_live`; every other intent keeps the mode above. The start waits for no fresh facts (`start`): a pass plans it on
the kept ones, takes the heads with a clean Review 1 or the results of a measuring run and no planned start first,
whatever the position of the cycle (`store.unstarted`), and records a start still missing two minutes after it became
possible as an error (`start.overdue`). The job `prflow.ci_status` shows the state of those light checks on the page of
each pull request (`cistatus`), and `prflow.run_checks` every run started by `workflow_dispatch` (`runchecks`,
ADR-3794).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from agent_hub import repo_names
from agent_hub.coordinator import noted
from agent_hub.db.pool import transaction
from agent_hub.features import HUB_PR_LIVE, HUB_PR_MERGE_HANDOFF, HUB_PR_ORCHESTRATION, RECORDS_DECIDE
from agent_hub.jobs import Job
from agent_hub.pulls import core_repos

from . import (
    cistatus,
    dispatch,
    handoff,
    live,
    measured,
    parity_store,
    plan,
    ready,
    routes,
    runchecks,
    start,
    store,
    unled,
)
from .assessors import Assessor
from .facts import FactsAssessor

LOG = logging.getLogger("agent_hub.prflow")
SWEEP_INTERVAL_SECONDS = 60.0
SWEEP_LIMIT = 200
WRITE_BUDGET = 1000
"""The GitHub writes one pass may plan; in the shadow nothing is written, but the planner orders and defers the same
way it will live, so the comparison sees the deferrals a live pass would make."""
_after: list[tuple[UUID, int]] = [store.FIRST]
"""The last pull request of the pass before; a position of this process only, never a fact."""
ASSESSOR: list[Assessor] = [FactsAssessor()]
"""The assessor of the passes (ADR-1661 step 3): the hub's own facts of the head, decided as auto-merge decides
(`facts.FactsAssessor`)."""


def chains(entries: Any = None) -> Mapping[str, routes.Chain]:
    """The release chain of every repository of `core_repos.json`, by its lower-case `owner/name` and by its alias."""
    found: dict[str, routes.Chain] = {}
    for entry in core_repos.load() if entries is None else entries:
        if not entry.branches:
            continue
        chain = routes.Chain.of(entry.branches)
        if entry.repo is not None:
            found[entry.repo.lower()] = chain
        if entry.alias is not None:
            found[f"alias:{entry.alias}"] = chain
    return found


def _chain(known: Mapping[str, routes.Chain], pull: store.Pull) -> routes.Chain | None:
    by_name = repo_names.entry(known, pull.full_name)
    if by_name is not None:
        return by_name
    return None if pull.alias is None else known.get(f"alias:{pull.alias}")


def decide(
    connection: Any,
    repo_id: UUID,
    number: int,
    *,
    now: Any,
    known: Mapping[str, routes.Chain],
    budget: int,
    assessor: Assessor,
    handed: list[str] | None = None,
    mode: str = store.SHADOW,
    writable: Callable[[UUID], bool] | None = None,
    waits: Callable[[UUID], bool] | None = None,
    records: bool = False,
    lost: list[str] | None = None,
) -> tuple[str, int, int]:
    """One pull request (module docstring, steps 1 to 4): its outcome, the intents recorded in `mode` and the writes
    planned. With `handed` (step 4 of ADR-1661, the switch `hub_pr_merge_handoff`), the merge requests just recorded go
    to the merge queue (`handoff.hand_over`) and their outcomes are appended to it. With `writable`, a pull request
    whose organization it refuses is recorded in the mode `shadow` instead of `live`: only an organization's own
    writer carries its intents out (`live.OrgWriters.registered`); with `waits`, the new writes of an organization
    whose writer is not ready are left to a later pass (`_waiting`). `records` is the switch `records_decide`: the start
    of the light checks is planned with its mark, which the hub carries out itself (`store.read_done`,
    `plan.hub_starts`, `prflow.dispatch`). While the hub leads the pull requests of the workgroup of the pull request's
    responsible task (`store.Pull.leads`, read with the pull request; none without a responsible task), a light run that
    only its time limit or a failure of a runner ended is started once more (`plan.TIME_LIMIT`). The keys of the
    questions `ci_lost` just recorded are appended to `lost` (`_lost`)."""
    pull = store.read_pull(connection, repo_id, number)
    if pull is None:
        return "gone", 0, 0
    if mode == store.LIVE and writable is not None and not writable(pull.org_id):
        mode = store.SHADOW
    chain = _chain(known, pull)
    if chain is None:
        return "unchained", 0, 0
    outcome = "planned"
    try:
        # a savepoint: a statement of the assessor that fails rolls back to here, so the decision goes on
        with connection.transaction():
            assessment = assessor.assess(connection, pull)
    except Exception:  # an assessor's failure is no assessment: plan only what needs none
        LOG.exception("prflow.shadow assessor repo=%s number=%d failed", repo_id, number)
        assessment, outcome = None, "assessor_failed"
    if assessment is not None and assessment.head_sha != pull.view.head_sha:
        assessment, outcome = None, "stale_assessment"
    if pull.measured and assessment is not None:
        assessment = measured.assessed(assessment)
    # the light checks of a pull request no task leads go on without its Review 1 (`unled`)
    waived = pull.unled and assessment is not None and unled.waives(pull.view, assessment)
    if waived and assessment is not None:
        assessment = unled.assessed(pull.view, assessment)
    writing = mode == store.LIVE
    done = store.read_done(connection, pull, now, records=records, leads=pull.leads, live=writing)
    planned = plan.plan(pull.view, assessment, chain, done, now=now, budget=budget)
    intents = planned.intents
    if records:
        intents = (*intents, *_start(connection, pull, chain, assessment, planned=intents, done=done, now=now))
    if pull.measured:
        intents = measured.kept(intents)
    elif waived:
        intents = unled.kept(intents)
    if writing and waits is not None and waits(pull.org_id):
        intents = tuple(intent for intent in intents if not _waiting(intent))
    added = store.record_new(connection, pull, intents, now, mode)
    if handed is not None:
        handed.extend(handoff.hand_over(connection, pull, added, now))
    writes = sum(1 for intent in intents if intent.kind in plan.WRITES)
    _lost(added, lost)
    return outcome, len(added), writes


def _lost(added: Sequence[plan.Intent], lost: list[str] | None) -> None:
    """Append the keys of the questions `ci_lost` among the intents just recorded to `lost`: with one the coordinator
    orders its job on the head at once (`live.starts_of`), so the pass notes the pull request for its step after the
    commit (`sweep`)."""
    if lost is not None:
        lost.extend(item.key for item in added if item.kind == "ask" and item.detail.get("reason") == "ci_lost")


def _waiting(intent: plan.Intent) -> bool:
    """A write of `prflow.live` left unrecorded while its writer is not ready (module docstring)."""
    return intent.kind in live.KINDS and intent.kind != "ci_cancel" and not plan.hub_starts(intent)


def _start(
    connection: Any,
    pull: store.Pull,
    chain: routes.Chain,
    assessment: plan.Assessment | None,
    *,
    planned: tuple[plan.Intent, ...],
    done: plan.Done,
    now: Any,
) -> list[plan.Intent]:
    """What a pass adds for the start of the light checks while the records decide (`start`): the start on the kept
    facts, whatever their age, while the head has no fresh assessment (with one the planner plans it, in `planned`), or
    the question `ci_lost` once every attempt of that start was lost; else the question of a head whose clean Review 1
    record or measuring run brought no start in time, logged as an error. Each only once per key, and never that last
    question in the pass that adds one of the others."""
    if any(plan.hub_starts(intent) for intent in planned):
        return []
    try:
        # a savepoint: a statement that fails rolls back to here, so the pass records what the planner planned
        with connection.transaction():
            if assessment is None:
                pull, deciding = start.on_kept(connection, pull)
                if deciding is not None and deciding.review1 == "clean" and done.dispatched_at is None:
                    view = pull.view
                    begun = plan.record_dispatch(
                        view, chain, view.head_sha, deciding, now=now, light_seen=pull.light_seen, done=done
                    )
                    if begun is not None:
                        return [begun]
            else:
                deciding = start.settled(pull, assessment)
            question = start.overdue(connection, pull, chain, deciding, now)
    except Exception:  # the next pass tries again
        LOG.exception("prflow.shadow start repo=%s number=%d failed", pull.repo_id, pull.view.number)
        return []
    if question is None or question.key in done.keys:
        return []
    LOG.error(
        "prflow start missing repo=%s number=%d head=%s: its light checks may start and none did after %d s",
        pull.full_name,
        pull.view.number,
        question.head_sha,
        start.START_SECONDS,
    )
    return [question]


@dataclass(frozen=True)
class RecordPlan:
    """What `plan_record` planned for a Review 1 record: the outcome without a dispatch, or the pull request and the
    intent `record_planned` records."""

    outcome: str
    pull: store.Pull | None = None
    intent: plan.Intent | None = None


def plan_record(connection: Any, repo_id: UUID, number: int, head_sha: str, *, switches: Any, now: Any) -> RecordPlan:
    """The dispatch of the light checks of `head_sha` that its Review 1 record without a merge blocker starts (switch
    `records_decide`, docs/platform/pull-request-records.md, "What follows a record instead of a comment"), planned as
    the flow plans every other step: the pull request (`store.read_pull`) and the assessment of its head
    (`facts.FactsAssessor` with the review columns, one statement; without fresh facts the kept ones, `start.on_kept`;
    a failing one is none) go to the planner's own transitions (`plan.record_dispatch`), so nothing is dispatched while
    the assessment holds the pull request, while its light checks are not `missing` (for example `not_required`) or
    without any facts of the pull request; the passes plan it then (`_start`). Read before the record's review row is
    written: that row moves the pull request's `changed_at` and so makes the kept facts of the head stale until the
    reader builds them again. Outcome without an intent: `off` while `hub_pr_orchestration`
    is off (the workflow that listens for the comment still starts the checks), `gone`, `unchained` or `none`."""
    if not switches.enabled(HUB_PR_ORCHESTRATION):
        return RecordPlan("off")
    pull = store.read_pull(connection, repo_id, number)
    if pull is None:
        return RecordPlan("gone")
    chain = _chain(chains(), pull)
    if chain is None:
        return RecordPlan("unchained")
    try:
        # a savepoint: a statement of the assessor that fails rolls back to here, as in `decide`
        with connection.transaction():
            assessment = FactsAssessor(records=True).assess(connection, pull)
            if assessment is None:  # no fresh facts: the start is decided on the kept ones (`start`)
                pull, assessment = start.on_kept(connection, pull)
    except Exception:  # an assessor's failure is no assessment: no dispatch, the passes plan it later
        LOG.exception("prflow record assessor repo=%s number=%d failed", repo_id, number)
        assessment = None
    intent = plan.record_dispatch(pull.view, chain, head_sha, assessment, now=now, light_seen=pull.light_seen)
    return RecordPlan("none", pull, intent)


def record_planned(connection: Any, planned: RecordPlan, *, switches: Any, now: Any) -> str:
    """Record the intent of `planned` (`plan_record`) once per key, so the next pass finds it recorded
    (`store.record_new`, one statement; nothing waits for GitHub). It is the marked start the hub carries out itself
    (`plan.hub_starts`), which `store.record_new` records in the mode `live` for the job `prflow.dispatch`; the mode
    named here - `live` while `hub_pr_live` is on and the organization has a registered writer, else `shadow` - is
    that of any other intent. Its outcome: that of `planned` without an intent, `recorded` or `known` (recorded
    before)."""
    if planned.intent is None or planned.pull is None:
        return planned.outcome
    writing = switches.enabled(HUB_PR_LIVE) and live.WRITER[0].registered(planned.pull.org_id)
    added = store.record_new(connection, planned.pull, (planned.intent,), now, store.LIVE if writing else store.SHADOW)
    return "recorded" if added else "known"


def sweep(context: Any) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome and of the recorded intents (empty while off)."""
    switches = context.config.features
    if not switches.enabled(HUB_PR_ORCHESTRATION):
        return {}
    now = context.clock()
    known = chains()
    start.forget(now)
    with transaction(context.pool) as connection:
        opened, ended = store.candidates(connection, SWEEP_LIMIT, now, _after[0])
        waiting = store.unstarted(connection, SWEEP_LIMIT) if switches.enabled(RECORDS_DECIDE) else []
    # a full pass goes on after its last open pull request; a shorter one reached the end, so the next starts a cycle
    _after[0] = opened[-1] if len(opened) == SWEEP_LIMIT else store.FIRST
    counted: dict[str, int] = {}
    budget = WRITE_BUDGET
    handing = switches.enabled(HUB_PR_MERGE_HANDOFF)
    writer = live.WRITER[0]
    mode = store.LIVE if switches.enabled(HUB_PR_LIVE) else store.SHADOW
    assessor = ASSESSOR[0]
    records = switches.enabled(RECORDS_DECIDE)
    if records and isinstance(assessor, FactsAssessor):
        assessor = FactsAssessor(records=True)  # the record decides: the reviews of the review columns

    # each pull request once, those that wait for their start first
    for repo_id, number in dict.fromkeys([*waiting, *opened, *ended]):
        handed: list[str] | None = [] if handing else None
        lost: list[str] = []
        try:
            with transaction(context.pool) as connection:
                outcome, added, writes = decide(
                    connection,
                    repo_id,
                    number,
                    now=now,
                    known=known,
                    budget=budget,
                    assessor=assessor,
                    handed=handed,
                    mode=mode,
                    writable=writer.registered,
                    waits=writer.waits,
                    records=records,
                    lost=lost,
                )
        except Exception:  # one pull request's failure is logged and never stops the others' decisions
            LOG.exception("prflow.shadow repo=%s number=%d failed", repo_id, number)
            outcome, added, writes, handed, lost = "failed", 0, 0, None, []
        if lost:  # committed: the coordinator's step reads the question now and waits for no sweep
            noted.note_pull((repo_id, number))
        budget = max(0, budget - writes)
        counted[outcome] = counted.get(outcome, 0) + 1
        counted["recorded"] = counted.get("recorded", 0) + added
        for result in handed or ():
            counted[f"handoff:{result}"] = counted.get(f"handoff:{result}", 0) + 1
    if counted.get("recorded") or counted.get("failed"):
        LOG.info("prflow.shadow %s", " ".join(f"{kind}={count}" for kind, count in sorted(counted.items())))
    return counted


JOBS = (
    Job("prflow.shadow", SWEEP_INTERVAL_SECONDS, sweep),
    *live.JOBS,
    *ready.JOBS,
    *dispatch.JOBS,
    *cistatus.JOBS,
    *runchecks.JOBS,
    *parity_store.JOBS_OF_PARITY,
)
"""The shadow job of step 2, the live job of step 5 (`live`), the hub's own Ready writes (`ready`, WP-29b of
ADR-1932), its own start of the light checks while the records decide (`dispatch`), the entry that shows their state on
the page of a pull request (`cistatus`), the check runs that show the dispatched runs there (`runchecks`, ADR-3794) and
the parity comparison of step 3 (`parity_store`); the hub discovers jobs
only here."""
