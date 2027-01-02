"""Step 5 of ADR-1661: the hub carries out the GitHub writes its orchestration recorded (`prflow.live`).

Every `LIVE_INTERVAL_SECONDS` while the switches `hub_pr_orchestration` and `hub_pr_live` are on and the hub's writer
is available (`WRITER`), one pass takes the recorded intents that are a GitHub write of this job (`KINDS`: `status`,
`ci_dispatch`, `ci_recover`, `ci_rerun`, `ci_cancel`, `ci_approve`), recorded in the mode `live` within `LIVE_WINDOW`
and without any row in `hub.core_pull_intent_run`: first what starts checks, then the cancellations, then the statuses
(`ORDER`), each oldest first, in pages of `LIVE_LIMIT` after the last one it read. It reads
the next page while the page was full, at most `PAGES` pages, and ends once `LIVE_LIMIT` intents got an outcome, so
intents deferred for want of data (step 1) never starve newer ones. An intent recorded in the mode
`shadow` is never carried out: the shadow job records `live` only while `hub_pr_live` is on and the pull request's own
organization has a registered writer (`jobs.sweep`, `OrgWriters.registered`), so a head planned before keeps its shadow
record and is written from its next change.

Two writes have a job of their own, so each is written by exactly one path:

- **Ready.** The planner's own `ready` is always a record (`store.record_new` keeps it `shadow`) and this job never
  takes one. The hub marks a pull request ready only through `prflow.ready`, on the decision of auto-merge or of a
  session's request (`agent_hub.operations.readying`), which honour the pull request's setting, the workgroup's switch,
  a hold and the wait of a pull request and compensate a head that moved meanwhile. The planner reads none of that.
- **The start of the light checks while the review records decide** (`plan.hub_starts`): it is always recorded `live`,
  and the job `prflow.dispatch` alone carries it out, through this module's claim (`_one`) and without `hub_pr_live`;
  this job's pending read leaves it out (`_PENDING`), so it runs at most once.

**A draft hold is never written.** The planner's `draft_hold` is always a record as well. It is judged on one Ready of
the pull request, and a person may return the pull request to draft and mark it Ready again before the write: GitHub's
`convertPullRequestToDraft` takes no expected state, a kept event may arrive after the write, and a Ready the hub gave
back afterwards could undo a still newer draft in the same way. So the hub never takes a Ready it did not set itself
back; the hold keeps the pull request from every merge and Ready of the hub all the same
(`automerge.conditions`, `operations.readying.refusal_of`). Only `prflow.ready` returns a pull request to draft, for the
hub's own Ready that raced with a new head.

While the records do not decide, the CI gate starts the light checks on the Review 1 comment. An unmarked `ci_dispatch`
therefore waits `GATE_SECONDS` after its record, and is written only when the light checks are still missing then.

Which repositories the hub may write to is the decision of each organization, never of this module (the owner's
clarification of 2026-12-19): the hub writes only through the writer its start registered for the intent's own
organization (`OrgWriters`), over that organization's existing connection or installation and its authorized
repository scope, in every environment alike. `WRITER` and `run_pass` take only an `OrgWriters`, so no single writer
can write for every organization. No organization has a writer until the start registers one, so a hub whose
configuration names none - DEV and STG, which never receive a real DFX credential - writes nothing, and a writer never
writes for another organization than its own.

**Pace.** GitHub documents secondary limits of about 80 content-creating requests a minute and 500 an hour, and does not
say which writes count; one it answers pauses every write of the installation. So the jobs of this package and those of
the hub's CI controller (`agent_hub.cicontrol`) share one budget (`PACE`): `PACE_BURST` requests at once and one more
every `PACE_SECONDS`, at most 20 + 60 / 10 = 26 in any minute and 20 + 3600 / 10 = 380 in any hour, plus what the last
write sends beyond its first request, which the next ones wait for. It is kept in memory, since exactly one hub process
runs per database (docs/platform/runbooks/hub-operation.md) and no other environment has the App. Who goes first:

1. The start of the light checks (`prflow.dispatch`) and Ready (`prflow.ready`) never wait for room. They are booked all
   the same, below zero if need be, and every other write waits until that is made up for.
2. The other kinds of this job but the status, those that start checks first.
3. The entry of the light checks (`prflow.ci_status`) and the check runs that show the dispatched runs
   (`prflow.run_checks`, ADR-3794), which leave `ENTRY_KEEP` requests of room to them. Among the entries the results go
   first, then the runs that go, then the waits (`cistatus`, "Writing"); among the check runs the ends, then the starts
   (`runchecks`). The check runs of the hub's own CI controller (`cicontrol.statuses`, ADR-4550) stand beside them, the
   heads with an end first, then those with a start.
4. The explanation (`status`) and the status `agent/migrations` (`cicontrol.migrations`), which leave `STATUS_KEEP`, so
   also room for the entries.

A write that finds no room waits and keeps no record, but for a note of an entry of the light checks (`cistatus`,
"Writing"). After a rate limit or a failure before anything was sent the pass ends, and nothing but the first two is
sent for `HOLD`; of two such holds the later end counts.

A `status` is sent only while its text is the newest planned one of its head (`NEWEST`, in whatever mode); an older one
is `stale` and costs no request. The newest one then takes its turn (`_SUCCESSOR`), so a head waits from the first
change after its last turn on, however often the text changes. Every head so gets its turn within `LIVE_WINDOW` while
the heads that wait and the other requests of that hour are fewer than about 350 together. Beyond that the oldest texts
expire, are planned again and wait anew.

**Time.** Each intent is judged and recorded at its own time (`run_pass`, `clock`), never at the start of a slow pass.
One that is within `MARGIN` of the end of `LIVE_WINDOW` is left alone: the planner may count it as lost
(`plan.Done.lost`) and plan its next attempt. The time is read once more right before the claim is written (`_claim`),
since the checks before it can take long, and the claim is recorded at that time: the planner's waits begin with it.

Each intent is carried out at most once:

1. In a first transaction the job takes the hub's advisory lock of its key without waiting (another hub process that
   holds it carries it out) and, holding it, skips the intent when another process claimed or recorded it since the
   pending read. It revalidates the intent against the reader's newest row of the pull request (`store.read_pull`), in a
   repository still listed and coordinated: an intent whose repository belongs to another organization than the intent
   is recorded `refused:foreign_org` (`FOREIGN`) and never written; an intent of another head than the current one, or
   of a pull request that is no longer open, is `stale`; a `ci_cancel`, made for
   exactly a head the pull request left or a closed pull request, is `stale` the other way round, once the pull request
   is open at that head again. A `ci_dispatch`, `ci_recover`, `ci_rerun` or `ci_approve` is decided on the
   assessment of the head, so the job asks the assessor (`jobs.ASSESSOR`, the hub's own facts) again (`RECHECK`): a
   dispatch or recovery needs a clean Review 1 and missing
   light checks (the second start after a time limit, a recovery with the detail `reason` =
   `plan.TIME_LIMIT`, needs light checks that only their time limit or a failure of a runner ended instead,
   `_restart_check`), a re-run failed
   light checks that may be re-run, a clean Review 1 and no hold (`_rerunnable`), the approval of a fork's held runs
   `fork_approval_allowed` and no hold. The pull request with the results of a measuring run needs no Review 1 here
   either (`measured`). An approval, a dispatch or a recovery of an earlier open cycle is `stale`
   (`CYCLE_KINDS`, `_left`): reopened, the pull request gets one of its own. A re-run the coordinator ordered of
   a session is `stale` as well (`_ordered`): a red head is re-run on one path. An assessment of exactly the head that
   refuses makes the intent `stale`; without one (the facts are not fresh, the assessor failed or answered another head)
   nothing is recorded and the intent is tried again by the next pass, until `LIVE_WINDOW` ends (`deferred`). So is the
   recovery of a start that brought no run, and the further second start, while the newest facts prove less than those
   it was planned on (`_proves`), and that further start also while they prove less than the whole wait after the start
   before it (`_waited_out`).
   The write
   then gets what it names from kept data only (`_filled`): the runs `runs.py`
   picks from the mirror (`agent_hub.ghmirror.runs`). While they are missing or not current the intent is `deferred` as
   well, never guessed. A write that needs the repository's light workflows (`LIGHT_KINDS`) while the hub knows none is
   held without a record, counted as `held:no_light_workflows`, and so is one to a repository of an account GitHub did
   not answer for yet, as `held:scope_unknown` (`OrgWriters.undecided`, ADR-2842): neither holds the next writes. An
   approval nothing kept proves is claimed and refused
   with the reason. A stale intent is recorded at once; any other is claimed (`claimed`), and the transaction commits.
2. The job hands the claimed write to the writer outside every database transaction, so a call to GitHub holds no row
   and no lock a request waits for (ADR-1191 section 3).
3. In a second transaction it records the outcome: `done`, `refused:<code>` (`WriteRefused`) or `failed` (any other
   error, logged with the key).

A write that provably never left the hub (`WriteRefused.unsent`: the rate guard held it, its token could not be had or
no connection was made) is recorded `refused:unsent_<code>`. The rows are append-only (E-66), so its claim stays; it is
released by the planner, for which that write is lost and which plans the next attempt under a new key, however many
there were, after a wait that grows with each (`plan.standing_key`, `plan.Done.waits`). A timeout of the write itself is
never such a failure, nor a write of which one request was sent.

**A write that may have reached GitHub** and failed for a reason that passes by itself (`WriteRefused.passes`: a server
error, no answer in time, GitHub's own rate limit, a write of several requests sent in part) is recorded
`refused:again_<code>`. The planner plans at most `plan.AGAIN_TRIES` further attempts in a row, each under a new key and
after the same growing wait; the one after them is spent. Every other refusal is spent at once, as is `failed`. Each
kind is repeated only where that can do no harm, and every attempt passes step 1 again:

- `status`: a post of the same text on the same commit; only the newest planned one of the head is ever sent.
- `ci_cancel`, `ci_rerun`, `ci_approve`: the runs are picked anew from the mirror, once it knows what the earlier
  attempt did (`TRIED`, `runs.closed`): only those still going, still red at their first attempt and named by the
  triage of the head (`Write.named`), or still held and proven. So a write sent in part goes on with the runs it did
  not reach, and no run is re-run twice.
- `ci_dispatch`, `ci_recover`: as late, and without every workflow of which the mirror shows a run since the first of
  those attempts of either kind (`START_KINDS`, `_restarted`); while the mirror does not answer, nothing is started.

An intent with a claim is never run again, whether or not its outcome was recorded: a hub that stopped after the call,
or a second transaction that failed, leaves the claim, which counts as carried out at its time (`store.read_done`).
So a claimed key is sent at most once; the next head is planned and recorded anew.

**A writer that is registered but not ready** - right after a start, before the provider's first verification, or while
GitHub does not answer - and one whose provider waits out a rate limit (`FullWriter.paused`) lose no write: this job
leaves the intents of its organization without a record (`waits`), and the shadow job records no new write of it but a
cancellation, so the planner plans it again in every pass until the writer is ready (`jobs.decide`). An organization
without a registered writer is refused as before (`ORG_REFUSED`).

**No write reads GitHub** (KONZEPT E-93), before, during or after the call. GitHub's `403` to an approval, which it also
answers for a run another approver released meanwhile, is therefore recorded as that refusal and not looked into.

The status `CONTEXT` (`agent/hub`) is always posted with the state `success` (`STATUS_STATE`), the explanation in its
description: until part 6 of ADR-1661 retires the A38 guard, readers still count every commit status as a check - the
guard's lifecycle (`agent_cli.pr_lifecycle`) and the merge and approval gates of older runners - so a pending or failed
explanation would hold a pull request or send it back to draft. The hub itself counts it nowhere
(`agent_hub.pulls.derive.HUB_STATUSES`). `state_of` is the state each explanation is to carry once that holds no more;
it is not posted yet.

All GitHub functions of the agent run under one existing GitHub App, the DFX Agent App `dfx-agent` (the owner's
decision of 2026-12-19, which supersedes a separate merge App), each with its own least-privilege operation scope; no
new App or installation and no copied key. A `GitHubWriter`'s one authenticated call (`Call`) is handed to it by the
hub's start from the existing installation of the organization it is registered for, scoped to the writes of this
module (commit statuses, Ready and draft for `prflow.ready`, the dispatch and re-run of the light workflows, the cancel,
the approval of a fork's held runs); this module adds no configuration key, environment variable or secret of its own
and never a second credential. Until the hub's start registers an organization's writer the job reads nothing and
writes nothing, and every recorded intent stays as it is (`OrgWriters` without any organization is not available).
A `GitHubWriter` never holds a token itself, and no token reaches a device, a session or a work VM. A merge is never
written here: a `merge_request` goes to the single merge executor (`handoff`, ADR-1660).
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Protocol, cast
from uuid import UUID

from agent_hub.automerge import check_details
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light, machine
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import HUB_PR_LIVE, HUB_PR_ORCHESTRATION
from agent_hub.ghmirror import ci as mirror_ci
from agent_hub.ghmirror import runs as mirror_runs
from agent_hub.jobs import Job

from . import measured, runs, store, unled
from .assessors import Assessor
from .facts import FactsAssessor
from .plan import (
    CARRIED,
    CONTEXT,
    LIMITED_TRIES,
    NO_RUN,
    PROVEN,
    RECORDS,
    TIME_LIMIT,
    Assessment,
    IntentKind,
    further_from,
)

LOG = logging.getLogger("agent_hub.prflow")
ORG_REFUSED = "org_not_authorized"
"""The refusal of a write whose organization has no registered writer (`OrgWriters`)."""
LIVE_INTERVAL_SECONDS = 30.0
LIVE_LIMIT = 100
LIVE_WINDOW = store.LIVE_WINDOW
DESCRIPTION_MAX = 140
"""GitHub's limit of a commit status description, in characters."""
LOCK = 1661_0005
"""The advisory lock class of a key being claimed (`pg_try_advisory_xact_lock(LOCK, hashtext(key))`)."""
CLAIMED = "claimed"
"""The row a write gets before its GitHub call (module docstring, step 1)."""
KINDS: frozenset[IntentKind] = CARRIED
"""The writes this job carries out; the hub's Ready has its own job (`prflow.ready`), and a draft hold is never written
(module docstring)."""
RUN_KINDS = frozenset({"ci_cancel", "ci_rerun", "ci_approve"})
"""The writes that name workflow runs (`runs`)."""
LIGHT_KINDS = frozenset({"ci_dispatch", "ci_recover", "ci_rerun", "ci_cancel"})
"""The writes that need the light workflows of the repository (`_light_files`)."""
START_KINDS = LIGHT_KINDS - RUN_KINDS
"""The writes that start the light workflows (`_restarted`)."""
CYCLE_KINDS = START_KINDS | {"ci_approve"}
"""The writes that belong to the open cycle they were planned in (`_left`)."""
_CHECKS = START_KINDS | {"ci_rerun", "ci_approve"}
ORDER: tuple[tuple[str, ...], ...] = (
    tuple(sorted(_CHECKS)),
    tuple(sorted(KINDS - _CHECKS - {"status"})),
    ("status",),
)
"""The kinds of a pass in their order: what starts checks, what cancels them, what only explains the head."""
PACE_BURST = 20
PACE_SECONDS = 10.0
"""The requests the jobs may send at once, and the time after which they may send one more (module docstring,
"Pace")."""
ENTRY_KEEP = 8
STATUS_KEEP = 12
"""The requests of room an entry of the light checks and an explanation leave to what goes before them."""
HOLD = timedelta(seconds=60)
"""How long the job sends nothing after a rate limit or a failure before anything was sent; GitHub asks to wait at least
a minute after a secondary limit, and the provider's guard holds longer when GitHub names a time."""
MARGIN = timedelta(seconds=60)
"""How long before the end of `LIVE_WINDOW` an intent is no longer claimed (module docstring, "Time")."""
HELD = "held:"
"""The start of the count of an intent left for the next pass because the hub cannot name what it would write."""
NO_LIGHT = "no_light_workflows"
"""Why a write is held while neither the trusted file nor `light.LIGHT` names the repository's light workflows."""
PACED = "paced"
"""The count of the pending intents of a page left for a later pass because the pace had no room."""
GATE_SECONDS = 120
"""How long an unmarked `ci_dispatch` waits for the CI gate's own start of the light checks (module docstring)."""
STATUS_STATE = "success"
"""The only state the hub posts its status `CONTEXT` with until part 6 of ADR-1661 (module docstring)."""
INTERNAL = frozenset({"waits_for", "not_admin", "release_needs_person"})
"""The explanations that name a person's part or an account's role instead of a fact of the code (`public_text`)."""
ON_PLATFORM = "not_merged_yet"
"""What the status on GitHub says in place of an internal explanation; the reason stands on agent.dfx.swiss alone."""
SUCCESS = frozenset({"merge_allowed", "ready_allowed", "release_needs_person"})
"""The explanations `state_of` maps to `success`; a hold, a defect, a failure or an off-route pull request maps to
`failure` (`FAILURE_MARKS`), everything else to `pending`."""
FAILURE_MARKS = ("held:", "defects", "failed", "refused", "not_a_route", "back_merge", "conflict")
FOREIGN = "refused:foreign_org"
"""The outcome of an intent whose repository belongs to another organization than the intent: never written."""
PASSING = frozenset({"timeout", "unreachable", "unavailable", "github_429"})
"""The failures of a request that pass by themselves although it may have reached GitHub (`WriteRefused.passes`), next
to GitHub's server errors."""
DEFERRED = "deferred"
"""The count of an intent the pass left for the next one: no assessment of exactly its head, data it needs missing or
not current, or a writer that is not ready (module docstring)."""


def _light_missing(assessment: Assessment) -> bool:
    return assessment.review1 == "clean" and assessment.light == "missing"


def _time_limited(assessment: Assessment) -> bool:
    return assessment.review1 == "clean" and assessment.light == "failed" and assessment.light_timed_out


def _lost_later(assessment: Assessment) -> bool:
    return _time_limited(assessment) and assessment.light_first_loss


def _rerunnable(assessment: Assessment) -> bool:
    """What the planner asks of a re-run (`plan._transitions`, `plan._red`), still true."""
    red = assessment.light == "failed" and assessment.light_rerunnable
    return red and assessment.review1 == "clean" and not assessment.holds


def restarts(kind: str, detail: Mapping[str, Any]) -> bool:
    """The intent is the second start of a light run that only its time limit or a failure of a runner ended
    (`plan.TIME_LIMIT`). It and the recovery of a lost start never stand for each other, so a head gets one start for
    one reason (`_time_limited`)."""
    return kind == "ci_recover" and detail.get("reason") == TIME_LIMIT


def _restart_check(detail: Mapping[str, Any]) -> Callable[[Assessment], bool]:
    """What the assessment must still say right before a second start (`restarts`): for the further one of a head, which
    names what its facts prove (`plan.PROVEN`), also that no lost workflow had its start yet (`_lost_later`)."""
    return _lost_later if PROVEN in detail else _time_limited


def without_run(kind: str, detail: Mapping[str, Any]) -> bool:
    """The intent is the recovery of a start that brought no run, in a repository whose retries are a person's
    (`plan.NO_RUN`)."""
    return kind == "ci_recover" and detail.get(NO_RUN) == "true" and detail.get(RECORDS) == "true"


def _proves(assessment: Assessment, row: Sequence[Any]) -> bool:
    """The facts of the assessment prove at least as much as those the pending row was planned on (`plan.PROVEN`);
    always true but for the recovery of a start that brought no run (`without_run`) and the further second start of a
    head (`plan._restarted`), which names that time as well. A build the mirror answered can
    replace one that asked GitHub and prove only an earlier time: it may lack a run the plan had seen, and the recovery
    would start that workflow again. One planned before it kept that time needs facts that prove the time of its
    record, which is later than any it can have been planned on."""
    detail = dict(row[6])
    if PROVEN not in detail and not without_run(str(row[4]), detail):
        return True
    needed: datetime = datetime.fromisoformat(detail[PROVEN]) if PROVEN in detail else row[7]
    return assessment.proven_at is not None and assessment.proven_at >= needed


def _waited_out(connection: Any, pull: store.Pull, row: Sequence[Any], assessment: Assessment) -> bool:
    """The facts of the assessment prove the whole wait after the start before the further second start of a head, as
    its plan asks (`plan.further_from`); always true for any other intent. One planned before the plan asked for that
    names an earlier time, which `_proves` takes, and a run that began later in the wait would be started twice.
    Without a start before it, its facts must prove the time of its record."""
    detail = dict(row[6])
    if PROVEN not in detail or not restarts(str(row[4]), detail):
        return True
    before = store.read_done(connection, pull, records=True).restarted_at
    needed: datetime = row[7] if before is None else further_from(before)
    return assessment.proven_at is not None and assessment.proven_at >= needed


RECHECK: Mapping[str, Callable[[Assessment], bool]] = {
    "ci_dispatch": _light_missing,
    "ci_recover": _light_missing,
    "ci_rerun": _rerunnable,
    "ci_approve": lambda assessment: assessment.fork_approval_allowed and not assessment.holds,
}
"""The writes decided on the assessment of the head, and what the assessment must still say right before the write
(module docstring, step 1); the second start after a time limit has a check of its own (`restarts`)."""

PAGES = 10
"""The most pages of `LIVE_LIMIT` pending intents one pass reads, so deferred intents never starve newer ones for a
whole pass and a pass still ends (module docstring)."""

_INTENT = (
    "SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail, i.recorded_at, i.id"
    " FROM hub.core_pull_intent i"
)
_PENDING = (
    _INTENT + " WHERE i.recorded_at > %s AND (i.recorded_at, i.id) > (%s, %s) AND i.kind = ANY(%s) AND i.mode = 'live'"
    " AND (i.detail ->> 'records') IS DISTINCT FROM 'true'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " ORDER BY i.recorded_at, i.id LIMIT %s"
)
"""The next page of pending intents after a position (`recorded_at`, `id`) of the pass; never a start of the light
checks marked while the review records decide (`plan.RECORDS`), which only `prflow.dispatch` carries out, so this job
cannot claim it first with its own writer (Review 2 of #2441)."""
NEWEST = (
    "SELECT i.key FROM hub.core_pull_intent i WHERE i.repo_id = %s AND i.number = %s AND i.head_sha = %s"
    " AND i.org_id = %s AND i.kind = 'status' ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1"
)
"""The newest status planned for the head, by the index `core_pull_intent_pull`: any older one is outdated, also when
the newer one is a `shadow` record of a time the switch was off."""
_SUCCESSOR = (
    _INTENT + " WHERE i.repo_id = %(repo)s AND i.number = %(number)s AND i.head_sha = %(head)s AND i.org_id = %(org)s"
    " AND i.kind = 'status' AND i.mode = 'live' AND i.recorded_at >= %(since)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent s JOIN hub.core_pull_intent_run c"
    "   ON c.org_id = s.org_id AND c.key = s.key AND c.outcome = 'claimed'"
    "   WHERE s.repo_id = %(repo)s AND s.number = %(number)s AND s.head_sha = %(head)s AND s.org_id = %(org)s"
    "   AND s.kind = 'status' AND s.recorded_at >= %(since)s)"
    " ORDER BY i.recorded_at DESC, i.id DESC LIMIT 1"
)
"""The newest pending status of the head of an outdated one, which takes its turn (`_kinds_pass`), by the same index;
none once a text newer than the outdated one (`since`) had a turn, so a head that changes often gets no more turns than
one that changes rarely."""
RERAN = (
    "SELECT max(c.ran_at) FROM hub.core_pull_intent i"
    " JOIN hub.core_pull_intent_run c ON c.org_id = i.org_id AND c.key = i.key AND c.outcome = 'claimed'"
    " WHERE i.repo_id = %s AND i.number = %s AND i.head_sha = %s AND i.kind = 'ci_rerun'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run u WHERE u.org_id = i.org_id AND u.key = i.key"
    "   AND u.outcome LIKE 'refused:unsent%%')"
)
"""When this job claimed the newest re-run of the head that may have reached GitHub (`reran_at`), by the indexes
`TRIED` reads."""
STARTS = (
    "SELECT coalesce(bool_or(i.kind = 'ask'), false), max(c.ran_at) FROM hub.core_pull_intent i"
    " LEFT JOIN hub.core_pull_intent_run c ON c.org_id = i.org_id AND c.key = i.key AND c.outcome = 'claimed'"
    " WHERE i.repo_id = %(repo)s AND i.number = %(number)s AND i.head_sha = %(head)s"
    " AND (i.kind IN ('ci_dispatch', 'ci_recover')"
    "   OR (i.kind = 'ask' AND i.detail ->> 'reason' = 'ci_lost'))"
    " AND coalesce(i.detail ->> 'cycle', '0') = (SELECT count(*)::text FROM hub.core_pull_change o"
    "   WHERE o.repo_id = %(repo)s AND o.number = %(number)s AND o.kind = 'reopened')"
)
"""Whether the planner asked `ci_lost` for the head in its present open cycle, and when the hub claimed its newest start
of the light checks there (`starts_of`), by the indexes `TRIED` reads and `core_pull_change_cycle`."""
RESTARTED = (
    "SELECT max(s.ran_at), count(*) FROM (SELECT r.ran_at, r.good, r.limited,"
    "   count(*) FILTER (WHERE r.limited) OVER (ORDER BY i.recorded_at, i.id) AS nth FROM hub.core_pull_intent i"
    "   JOIN LATERAL (SELECT min(x.ran_at) AS ran_at, bool_or(x.outcome LIKE 'refused:limited%%') AS limited,"
    "     bool_or(x.outcome = 'claimed') AND NOT bool_or(x.outcome LIKE 'refused:unsent%%') AS good"
    "     FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key) r ON true"
    "   WHERE i.repo_id = %(repo)s AND i.number = %(number)s AND i.head_sha = %(head)s AND i.kind = 'ci_recover'"
    "   AND i.detail ->> 'reason' = %(reason)s AND i.detail ->> 'records' = 'true'"
    "   AND coalesce(i.detail ->> 'cycle', '0') = (SELECT count(*)::text FROM hub.core_pull_change o"
    "     WHERE o.repo_id = %(repo)s AND o.number = %(number)s AND o.kind = 'reopened')) s"
    " WHERE s.good AND NOT (s.limited AND s.nth <= %(tries)s)"
)
"""When the hub carried out the newest second start of light runs only their time limit or a runner ended, and how many
it did (`restarted`), of the head in its present open cycle, by the same indexes: without one that never left the hub,
and without the first `plan.LIMITED_TRIES` that GitHub's rate limit refused, which are repeated; every later one counts
as carried out, as the planner reads it (`store._lost_limited`)."""
ORDERED = (
    "SELECT tm.driver_state FROM hub.core_pull_task ct JOIN hub.task_mode tm ON tm.task_id = ct.task_id"
    " WHERE ct.repo_id = %s AND ct.number = %s AND tm.mode = 'coordinator'"
)
"""The driver states of the coordinator of every task of the pull request (`_ordered`); with `LOCKED` it holds them."""
LOCKED = " FOR SHARE OF tm SKIP LOCKED"
"""A decision of the coordinator takes the row `FOR UPDATE SKIP LOCKED` (`coordinator.store.ROW`), so while the claim
holds it, that task is decided later and reads the claim (`RERAN`)."""
TRIED = (
    "SELECT c.ran_at, d.ran_at FROM hub.core_pull_intent i"
    " JOIN hub.core_pull_intent_run c ON c.org_id = i.org_id AND c.key = i.key AND c.outcome = 'claimed'"
    " JOIN hub.core_pull_intent_run d ON d.org_id = i.org_id AND d.key = i.key AND d.outcome LIKE 'refused:again%%'"
    " WHERE i.repo_id = %s AND i.number = %s AND i.head_sha = %s AND i.org_id = %s AND i.kind = ANY(%s)"
    " AND (i.detail ->> 'cycle') IS NOT DISTINCT FROM %s::text"
)
"""The claim and the outcome of the head's earlier attempts of some kinds in an open cycle that GitHub may have carried
out (`store.AGAIN`), by the indexes `core_pull_intent_pull` and `core_pull_intent_run_key`. A start counts those of both
`START_KINDS`: a recovery sends the same requests as the dispatch before it."""
NODE = "SELECT node_id FROM hub.core_pull WHERE repo_id = %s AND number = %s"
"""GitHub's node ID of the pull request as the central reader keeps it (`agent_hub.pulls.graphql.Pull.node_id`, E-93;
the primary key of the reader's row)."""
LINEAR = (
    "SELECT linear_since, pushed_sha <> head_sha FROM hub.core_branch"
    " WHERE repo_id = %s AND name = %s AND unlisted_at IS NULL"
)
"""Since when the base only moved by pushes that were not forced (`agent_hub.pulls.handoff.LINEAR`), and whether the
reader keeps another head than the newest delivered push left; no row for a branch that is not listed."""
_BUILD = (
    "f.built_at, f.source_read_at FROM hub.core_pull_facts f WHERE f.repo_id = %s AND f.number = %s AND f.head_sha = %s"
)
LIFECYCLE = f"SELECT f.facts -> '{checks.LIFECYCLE_OPEN}', {_BUILD}"
"""What the trusted lifecycle still waits for and which workflows ran, by the kept facts of exactly the head (`_ran`),
and the two times that name their build (`_kept_runs`): the primary key of `hub.core_pull_facts`."""
DETAILS = f"SELECT f.facts -> '{check_details.KEY}', {_BUILD}"
"""The same for the second start after a time limit: which workflows passed on the head or still run (`_kept_going`)."""
WORKFLOWS = ".github/workflows/"
"""Where a missing workflow, unlike a missing check, begins (`_ran`)."""
_RAN = "SELECT 1 FROM hub.core_pull_intent_run WHERE org_id = %s AND key = %s LIMIT 1"
_RUN = (
    "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT DO NOTHING"
)


class WriteRefused(Exception):
    """The writer or GitHub refused the write; `code` names why (lower case, at most 40 characters). `unsent`: nothing
    of the write left the hub, for a reason that passes by itself (module docstring); `limited`: a rate limit holds the
    next requests as well; `partly`: some of its requests were sent, and what stopped the others passes by itself;
    `declined`: GitHub answered with its own rate limit, so it carried out nothing of the write (`_each`)."""

    def __init__(
        self, code: str, *, unsent: bool = False, limited: bool = False, partly: bool = False, declined: bool = False
    ) -> None:
        super().__init__(code)
        self.code = code
        self.unsent = unsent
        self.limited = limited
        self.partly = partly
        self.declined = declined

    @property
    def passes(self) -> bool:
        """What stopped the write passes by itself: a rate limit, a server error of GitHub, no answer in time, or the
        rest of a write sent in part. Any other refusal - a missing permission, a request out of form - does not."""
        return self.limited or self.partly or self.code in PASSING or self.code.startswith("github_5")


@dataclass(frozen=True)
class Write:
    """One recorded intent to carry out: the repository, the number, the head branch and the head it is for, and the
    organization the repository belongs to (None: no organization, which no `OrgWriters` writes for) and the base the
    reader's row names at the revalidation (`base`; an approval reads it, and the dispatch of a light workflow that
    takes it, `_inputs`). `runs` are the IDs of the workflow runs a cancellation, a re-run or an approval names,
    `unproven` why an approval or a cancellation left a run out (`runs.Selection`), `workflows` the light workflows
    of the repository (`_light_files`), and `begun` those a start does not send again (`_restarted`, `_ran`,
    `_kept_going`)."""

    repo: str
    number: int
    head_ref: str
    head_sha: str
    kind: str
    detail: Mapping[str, Any]
    org: UUID | None = None
    base: str = ""
    runs: tuple[int, ...] = ()
    unproven: str | None = None
    workflows: tuple[str, ...] = ()
    begun: tuple[str, ...] = ()
    named: tuple[int, ...] = ()
    """The runs the triage of the head allows a re-run to take (`_allowed`); `runs` are those of them it takes."""


class Writer(Protocol):
    def available(self) -> bool:
        """The writer holds the call of the agent's one GitHub App installation (module docstring)."""

    def write(self, write: Write) -> str | None:
        """Carry the write out; `WriteRefused` with a code when it cannot. A Ready answers the head GitHub marked ready
        (`_READY`), every other write None."""


class Unconfigured:
    """The writer until the hub's start hands it the call of the agent's one GitHub App installation (module
    docstring): never available."""

    def available(self) -> bool:
        return False

    def write(self, write: Write) -> None:
        raise WriteRefused("unconfigured")


class OrgWriters:
    """The writers of the organizations the hub's start registered, each over that organization's own existing
    connection or installation and its authorized repository scope (module docstring). A write goes only to the writer
    of its own organization (`Write.org`); one without an organization, of an organization without a registered writer
    or whose writer is not available is refused (`ORG_REFUSED`) before any call, so no organization's connection ever
    writes for another organization."""

    def __init__(self, writers: Mapping[UUID, Writer] | None = None) -> None:
        self._writers = dict(writers or {})

    def writer_of(self, org: UUID | None) -> Writer | None:
        """The available writer of `org`, None when it has none."""
        found = None if org is None else self._writers.get(org)
        return found if found is not None and found.available() else None

    def decides(self, org: UUID | None, repo: str) -> bool:
        """Whether the available writer of `org` can say now if it reaches `repo` (`ready_writer.ReadyWriter.decides`);
        a writer without that question always can."""
        found = self.writer_of(org)
        asked = getattr(found, "decides", None)
        return found is not None and (asked is None or bool(asked(repo)))

    def undecided(self, org: UUID | None, repo: str) -> bool:
        """`org` has an available writer that cannot say yet if it reaches `repo` (`decides`): a write there waits
        without a record. Without an available writer the write itself is refused (`ORG_REFUSED`)."""
        return self.writer_of(org) is not None and not self.decides(org, repo)

    def registered(self, org: UUID) -> bool:
        """The hub's start registered a writer of `org`, whether or not it can write now."""
        return org in self._writers

    def waits(self, org: UUID) -> bool:
        """`org` has a registered writer that is not ready now, or that waits out a rate limit (`paused`): its writes
        wait (module docstring)."""
        if not self.registered(org):
            return False
        paused = getattr(self._writers[org], "paused", None)
        return self.writer_of(org) is None or (paused is not None and bool(paused()))

    def available(self) -> bool:
        return any(writer.available() for writer in self._writers.values())

    def write(self, write: Write) -> str | None:
        writer = self.writer_of(write.org)
        if writer is None:
            raise WriteRefused(ORG_REFUSED)
        return writer.write(write)


WRITER: list[OrgWriters] = [OrgWriters()]
"""The writer of the passes: an `OrgWriters` without any organization until the hub's start registers the writer of the
installation's organization (`ready_writer.register`), which sends a `GitHubWriter`'s requests over that organization's
existing installation (module docstring); no other credential is ever set here."""

Call = Callable[[str, str, Mapping[str, Any] | None], tuple[int, Any]]
"""One authenticated call of the agent's one GitHub App installation (`dfx-agent`, scoped to this module's writes):
method, path below `https://api.github.com`, JSON body; the status and the parsed answer."""


def public_text(explanation: str) -> str:
    """The explanation as GitHub may show it: who waits for whom, who holds a pull request (`held:`) and whose account
    opened it are internal and stay on agent.dfx.swiss (#3317); every other explanation is about the code."""
    return ON_PLATFORM if explanation in INTERNAL or explanation.startswith("held:") else explanation


def state_of(explanation: str) -> str:
    """The state the hub's explanation is to carry once part 6 of ADR-1661 retires the guard (`SUCCESS`,
    `FAILURE_MARKS`); until then every status is posted with `STATUS_STATE` (module docstring)."""
    if explanation in SUCCESS:
        return "success"
    if any(mark in explanation for mark in FAILURE_MARKS):
        return "failure"
    return "pending"


_READY = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
    " { pullRequest { headRefOid isDraft mergeable mergeStateStatus } } }"
)
"""The Ready, answered with the head GitHub marked ready (the write's own answer, no read of its own, E-93): the hub's
job compares it with the head it decided (`prflow.ready`, ADR-1939 section 2), because the mutation takes no expected
head. The same answer names the merge state, which a draft does not have (`Marked`, ADR-3487)."""
_HEAD = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { clientMutationId } }"
_NODE_ID = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
"""The form of a node ID the central reader keeps (`hub.core_pull.node_id`)."""
_ENDED = 409
"""GitHub's answer to a cancellation or re-run of a run that already ended or already runs again: nothing left to do."""
SCOPE_UNKNOWN = "scope_unknown"
"""The refusal of a write to a repository on which GitHub's answer does not decide yet (`github_access.Scope.decides`,
ADR-2842): it passes by itself, so the write is never refused for good."""
PLATFORM_CI = "platform_ci"
"""The refusal of a start or re-run of GitHub workflows of a repository whose light checks the platform runs itself
(`light.PLATFORM`): the CI controller starts them on the Review 1 record, and no runner takes its GitHub jobs."""
PLATFORM_KINDS = frozenset({"ci_dispatch", "ci_recover", "ci_rerun", "ci_approve"})
"""The writes that start a workflow again (`GitHubWriter.write`), and the approval of a fork's held runs, which releases
runs no runner takes there; the planner plans none of them for such a repository, and an approval planned before it
stopped to (#5132) is refused here before any request (Review 2 of #5132). A cancellation starts none."""


class Marked(str):
    """The head GitHub marked ready, with what the same answer says of its merge."""

    __slots__ = ("state",)
    state: str | None
    """GitHub's merge state in the words of its REST answer (`clean`, `unstable`, ...) of a head out of draft that has
    no conflict; None when it is a draft, has a conflict or GitHub did not compute it yet."""

    def __new__(cls, head: str, state: str | None = None) -> Marked:
        found = super().__new__(cls, head)
        found.state = state
        return found


def _carried_out(answer: object) -> Mapping[str, Any] | None:
    """What GitHub answers for a Ready it carried out; null, so None, for one it refused. An error beside it is of a
    field of the answer alone: GitHub then leaves the pull request out of it."""
    data = answer.get("data") if isinstance(answer, Mapping) else None
    marked = data.get("markPullRequestReadyForReview") if isinstance(data, Mapping) else None
    return marked if isinstance(marked, Mapping) else None


def _answered_head(answer: object) -> Marked | None:
    """The head of `markPullRequestReadyForReview`'s answer (`pullRequest.headRefOid`) with its merge state; None when
    the answer names no head in form (the hub then falls back to the reader, `readying.revert`)."""
    marked = _carried_out(answer)
    pull = None if marked is None else marked.get("pullRequest")
    head = pull.get("headRefOid") if isinstance(pull, Mapping) else None
    if not isinstance(pull, Mapping) or not isinstance(head, str) or not _HEAD.fullmatch(head):
        return None
    state, out = pull.get("mergeStateStatus"), pull.get("isDraft") is False
    known = out and pull.get("mergeable") == "MERGEABLE" and isinstance(state, str) and state != "UNKNOWN"
    return Marked(head, str(state).lower() if known else None)


class GitHubWriter:
    """The writer over the agent's App installation (module docstring). It sends exactly the requests of the write and
    never reads GitHub: a lifecycle write names the node ID in its detail (`no_node_id` without one), a cancellation, a
    re-run and an approval the IDs of their runs (`Write.runs`). `light` names the light workflow files of each
    repository (`owner/name` in lower case) that a dispatch starts with the inputs `head` and `pr` (and `base` where the
    workflow takes it, `_inputs`), as the CI gate of ADR-902 dispatches them; a repository it does not name refuses it
    (`no_light_workflows`). An approval or a cancellation posts the runs that were proven and then raises why another
    one was left out (`Write.unproven`). A write of several runs or workflows goes on over all of them after a refusal,
    takes GitHub's `409` (the run already ended) as done, and raises another refusal after the last one (`_each`)."""

    def __init__(self, call: Call, light: Mapping[str, Sequence[str]]) -> None:
        self._call = call
        self._light = {repo.lower(): tuple(files) for repo, files in light.items()}

    def available(self) -> bool:
        return True

    def _ok(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        status, answer = self._call(method, path, body)
        if status >= 400:
            raise WriteRefused(f"github_{status}")
        return answer

    def _each(self, posts: Iterable[tuple[str, Mapping[str, Any] | None]]) -> None:
        """Every post of `posts`, also after a refusal of one, whoever refused it; only a rate limit ends them. Then one
        refusal other than `_ENDED`: the first that passes by itself, so its post may be sent later, else the first;
        `unsent` only when no post was sent, `partly` when some were and that refusal passes, `declined` (with the code
        of the rate limit) only when every other post was unsent: none was accepted, refused otherwise or lost."""
        refusals: list[WriteRefused] = []
        sent = answered = False
        for path, body in posts:
            try:
                status, _ = self._call("POST", path, body)
            except WriteRefused as refused:
                refusals.append(refused)
                sent = sent or not refused.unsent
                if refused.limited:
                    break
                continue
            sent = answered = True
            if status >= 400 and status != _ENDED:
                refusals.append(WriteRefused(f"github_{status}"))
        if refusals:
            declined = next((refused for refused in refusals if refused.declined), None)
            if declined is not None and not answered and all(one.unsent or one.declined for one in refusals):
                raise WriteRefused(declined.code, limited=True, declined=True)
            limited = any(refused.limited for refused in refusals)
            passing = next((refused for refused in refusals if refused.unsent or refused.passes), None)
            code = (passing or refusals[0]).code
            raise WriteRefused(code, unsent=not sent, limited=limited, partly=sent and passing is not None)

    def write(self, write: Write) -> str | None:
        handlers: dict[str, Callable[[Write], str | None]] = {
            "status": self._status,
            "ready": self._lifecycle,
            "draft_hold": self._lifecycle,
            "ci_cancel": lambda found: self._posted(found, "cancel"),
            "ci_rerun": lambda found: self._posted(found, "rerun-failed-jobs"),
            "ci_dispatch": self._dispatch,
            "ci_recover": self._dispatch,
            "ci_approve": lambda found: self._posted(found, "approve"),
        }
        # The planner no longer emits these intents for a manual retry. Refuse older queued writes too.
        # The hub's own two: the second start of a run that only its time limit or a failure of a runner ended
        # (`TIME_LIMIT`), and the recovery of a start that brought no run (`NO_RUN`).
        own = restarts(write.kind, write.detail) or without_run(write.kind, write.detail)
        manual = light.manual_retry(write.repo) and not own
        if write.kind in {"ci_rerun", "ci_recover"} and manual:
            raise WriteRefused("manual_retry")
        # nor for a repository whose light checks the platform runs itself: no GitHub run of it is started or approved
        if write.kind in PLATFORM_KINDS and light.platform_runs(write.repo):
            raise WriteRefused(PLATFORM_CI)
        handler = handlers.get(write.kind)
        if handler is None:
            raise WriteRefused("unknown_kind")
        return handler(write)

    def _status(self, write: Write) -> None:
        explanation = public_text(str(write.detail.get("description", "")))
        body = {"state": STATUS_STATE, "context": CONTEXT, "description": explanation[:DESCRIPTION_MAX]}
        self._ok("POST", f"/repos/{write.repo}/statuses/{write.head_sha}", body)

    def _lifecycle(self, write: Write) -> str | None:
        query = _READY if write.kind == "ready" else _DRAFT
        node = write.detail.get("node_id")  # the central reader's (E-93)
        if not isinstance(node, str) or _NODE_ID.fullmatch(node) is None:
            raise WriteRefused("no_node_id")
        answer = self._ok("POST", "/graphql", {"query": query, "variables": {"id": node}})
        ready = write.kind == "ready"
        # a Ready GitHub carried out is never refused for a field it could not answer: without its head it is unclear
        if isinstance(answer, Mapping) and answer.get("errors") and not (ready and _carried_out(answer) is not None):
            raise WriteRefused("graphql_error")
        return _answered_head(answer) if ready else None

    def _posted(self, write: Write, verb: str) -> None:
        self._each((f"/repos/{write.repo}/actions/runs/{ident}/{verb}", None) for ident in write.runs)
        if write.unproven is not None:
            raise WriteRefused(write.unproven)

    def _files(self, write: Write) -> tuple[str, ...]:
        files = self._light.get(write.repo.lower())
        if not files:
            raise WriteRefused(NO_LIGHT)
        return files

    def _dispatch(self, write: Write) -> None:
        files = [name for name in self._files(write) if name not in write.begun]
        self._each((f"/repos/{write.repo}/actions/workflows/{name}/dispatches", _inputs(write, name)) for name in files)


def _inputs(write: Write, name: str) -> dict[str, Any]:
    """The dispatch of the light workflow `name` for `write`: on the head branch with the inputs `head` and `pr`, and
    `base` - the base the reader's row names at the revalidation (`Write.base`) - where the workflow takes it as its
    repository's gate passes it (`light.takes_base`: DFXswiss/app's `pr.yml` otherwise runs its whole suite)."""
    inputs = {"head": write.head_sha, "pr": str(write.number)}
    if write.base and light.takes_base(write.repo, name):
        inputs["base"] = write.base
    return {"ref": write.head_ref, "inputs": inputs}


class Pace:
    """The room for requests to GitHub (module docstring, "Pace"), a fact of this process: `burst` at once, one more
    every `seconds`. A write that asks starts only with room for one request beside the `keep` it leaves to others; what
    it sends beyond is owed. The jobs run on threads of their own: two that ask at once may both take the last request,
    which is then owed."""

    def __init__(self, burst: int = PACE_BURST, seconds: float = PACE_SECONDS) -> None:
        self._lock = threading.Lock()
        self._step = timedelta(seconds=seconds)
        self._most = self._left = burst * self._step  # the room as the time that earned it, so nothing is rounded
        self._at: datetime | None = None
        self._until: datetime | None = None

    def hold(self, until: datetime) -> None:
        """No room before `until` (`HOLD`), nor before the end of a hold another job set that ends later."""
        with self._lock:
            self._until = until if self._until is None else max(self._until, until)

    def room(self, now: datetime, keep: int = 0) -> bool:
        with self._lock:
            if self._at is not None and now > self._at:
                self._left = min(self._most, self._left + (now - self._at))
            self._at = now if self._at is None else max(self._at, now)
            return self._left >= self._step * (1 + keep) and (self._until is None or now >= self._until)

    def spend(self, requests: int) -> None:
        with self._lock:
            self._left -= requests * self._step


PACE: list[Pace] = [Pace()]
"""The one budget of the jobs `prflow.live`, `prflow.ci_status`, `prflow.run_checks`, `prflow.dispatch`,
`prflow.ready`, `cicontrol.statuses` and `cicontrol.migrations`."""


def requests_of(write: Write) -> int:
    """The most requests the write sends: one per run or light workflow it names, else one."""
    if write.kind in RUN_KINDS:
        return len(write.runs)
    return max(1, len(write.workflows) - len(write.begun)) if write.kind in LIGHT_KINDS else 1


def _allowed(
    connection: Any, pull: store.Pull, row: Sequence[Any], assessor: Assessor
) -> tuple[bool | None, tuple[int, ...]]:
    """Whether the pending row may still be written, and the runs the assessment that said so names for a re-run
    (`Assessment.light_reruns`), so the write takes what was judged. A status may while it is the newest planned one of
    its head (`NEWEST`), a write decided on the assessment while the assessment allows it (`RECHECK`), any other write
    always. None without an assessment of exactly the head: the assessor answered none or another head, or failed; and
    for a start the assessment allows on facts that prove less than those it was planned on (`_proves`), or for a
    further second start less than the whole wait after the one before it (`_waited_out`). The second
    start after a time limit (`restarts`) only while the reread pull request is still led (`store.Pull.leads`): one
    planned while the hub led is stale once the setting of the workgroup went off or the pull request lost its
    responsible task."""
    kind, detail = str(row[4]), dict(row[6])
    if kind == "status":
        newest = connection.execute(NEWEST, (pull.repo_id, pull.view.number, row[3], row[0])).fetchone()
        return newest is not None and newest[0] == row[5], ()
    if restarts(kind, detail) and not pull.leads:
        return False, ()
    check = _restart_check(detail) if restarts(kind, detail) else RECHECK.get(kind)
    if check is None:
        return True, ()
    try:
        # a savepoint: a statement of the assessor that fails rolls back to here, so the claim goes on
        with connection.transaction():
            assessment = assessor.assess(connection, pull)
    except Exception:  # an assessor's failure is no assessment: the intent waits for the next pass
        LOG.exception("prflow.live assessor repo=%s number=%d failed", pull.repo_id, pull.view.number)
        return None, ()
    if assessment is None or assessment.head_sha != pull.view.head_sha:
        return None, ()
    # as the plan it was recorded from (`jobs.decide`): the results of a measuring run need no review, and the light
    # checks of a pull request no task leads wait for none
    if pull.measured:
        assessment = measured.assessed(assessment)
    elif pull.unled:
        assessment = unled.assessed(pull.view, assessment)
    allowed: bool | None = check(assessment)
    if allowed and not (_proves(assessment, row) and _waited_out(connection, pull, row, assessment)):
        allowed = None
    return allowed, assessment.light_reruns


def _light_files(connection: Any, write: Write, repo_id: UUID) -> tuple[str, ...]:
    """The light workflows of the write's repository, none when the hub knows none. For a cancellation or a re-run those
    its trusted file names, as the hub keeps them (`dispatch.trusted_in`), else those of `light.LIGHT`; a start asks in
    the order of `prflow.dispatch`, whose inputs belong to the workflows of `light.LIGHT`."""
    from .dispatch import trusted_in  # noqa: PLC0415 - `dispatch` imports this module

    listed, trusted = light.workflows_of(write.repo), trusted_in(connection, repo_id, write.number)[1]
    return (trusted or listed) if write.kind in RUN_KINDS else (listed or trusted)


def _picked(connection: Any, write: Write, repo_id: UUID, now: datetime, *, mirror: bool) -> Write | str:
    """The write with the runs the kept data names for it (`runs`); `DEFERRED` while the mirror does not answer, holds
    no run of a head whose runs a re-run or an approval names, a light run a re-run may still need goes (`runs.going`),
    or an approval has nothing to decide yet (`runs.awaited`): an approval that names no run is `done` only when the
    runs of the head were released already."""
    found = mirror_runs.pull_runs(connection, write.repo, write.number, write.head_sha, now, enabled=mirror)
    if found is None:
        return DEFERRED
    if write.kind == "ci_cancel":
        going = runs.cancelled(found, write.number, write.workflows)
        return replace(write, runs=going.ids, unproven=going.refused)
    again = write.kind == "ci_rerun"
    if not found.runs or (runs.going(found, write.number, write.workflows) if again else runs.awaited(found, now)):
        return DEFERRED
    if again:
        return replace(write, runs=runs.rerun(found, write.number, write.workflows, write.named).ids)
    since, apart = connection.execute(LINEAR, (repo_id, write.base)).fetchone() or (None, False)
    target = runs.Target(write.number, write.head_sha, write.head_ref, write.base)
    chosen = runs.approved(found, target, None if apart else since)
    # the mirror and the reader disagree about the head or the base: one of them is behind, so neither proves anything
    if chosen.refused in runs.BEHIND or (apart and chosen.refused == runs.BASE_HISTORY):
        return DEFERRED
    return replace(write, runs=chosen.ids, unproven=chosen.refused)


def _restarted(connection: Any, write: Write, since: datetime, now: datetime, *, mirror: bool) -> Write | str:
    """A start of the light workflows after one since `since` whose result the hub does not know: it leaves out every
    workflow the mirror shows a run of (`runs.begun`), so nothing is started twice; `DEFERRED` while the mirror does not
    answer. With none left it sends nothing and is `done`: the earlier start arrived."""
    found = mirror_runs.pull_runs(connection, write.repo, write.number, write.head_sha, now, enabled=mirror)
    return DEFERRED if found is None else replace(write, begun=runs.begun(found, write.workflows, since))


def _kept_runs(connection: Any, row: Sequence[Any]) -> tuple[Any, ...] | None:
    """The kept facts a marked start chooses its workflows by (`LIFECYCLE`, for the second start after a time limit
    `DETAILS`), with the times of their build; None for any other intent and without facts of exactly the head."""
    detail = dict(row[6])
    if detail.get(RECORDS) != "true":
        return None
    statement = DETAILS if restarts(str(row[4]), detail) else LIFECYCLE
    found = connection.execute(statement, (row[1], row[2], row[3])).fetchone()
    return None if found is None else tuple(found)


def _files(paths: Iterable[object]) -> tuple[str, ...]:
    """The file names of the workflows at `paths`, each once."""
    return tuple(path.rsplit("/", 1)[-1] for path in sorted({str(path) for path in paths}))


def _ran(kept: Sequence[Any] | None) -> tuple[str, ...]:
    """The files of the workflows that have a run of the head by the kept facts of exactly it (`_kept_runs`), whatever
    their age and required or not (`checks.LIFECYCLE_OPEN`, `ran`): a marked start of the workflows still missing leaves
    them out, so none runs twice. Only a run the facts name counts: a workflow a label required after the facts were
    built, and one GitHub only skipped, are started. Facts built before `ran` existed still name a running one
    (`running`). None while the facts name no missing workflow: then the start, judged on the same facts (`_chosen`),
    sends every one."""
    still_open = None if kept is None else kept[0]
    if not isinstance(still_open, Mapping) or still_open.get("read") is not True:
        return ()
    if not any(str(name).startswith(WORKFLOWS) for name in still_open.get("missing") or ()):
        return ()
    return _files(path for key in ("ran", "running") for path in still_open.get(key) or ())


def _kept_going(kept: Sequence[Any] | None, *, further: bool = False) -> tuple[str, ...]:
    """The files of the workflows that passed on the head or still run on it, by the kept facts of exactly it
    (`DETAILS`): the second start after a time limit repeats only a run that ended (`CONTRIBUTING.md`). One that runs
    and is lost later gets a start of its own (`plan._restarted`): that `further` one leaves out each workflow that ran
    more than once as well, which had its second run (`check_details.RETRIED`). None by facts built before they named
    them: then it sends every one, as it did."""
    details = None if kept is None else kept[0]
    if not isinstance(details, Mapping):
        return ()
    keys = (check_details.PASSED, check_details.RUNNING, *((check_details.RETRIED,) if further else ()))
    return _files(path for key in keys for path in details.get(key) or ())


def _chosen(connection: Any, write: Write, row: Sequence[Any], judged: Sequence[Any] | None) -> Write | str:
    """A marked start without the workflows that ran already (`_ran`), and the second start after a time limit without
    those that passed or still run, the further one of a head (`plan.PROVEN`) also without those that had their second
    run (`_kept_going`). `judged` are the kept facts from before the check that allowed it
    (`_kept_runs`). `DEFERRED` when they changed since, for the second start as well: a build may have found the run of
    the workflow the check saw missing, or one that began after the time limit, and the start would send that workflow
    again. The next pass judges and chooses anew."""
    kept = _kept_runs(connection, row)
    if kept != judged:
        return DEFERRED
    if not restarts(write.kind, write.detail):
        return replace(write, begun=_ran(kept))
    return replace(write, begun=_kept_going(kept, further=PROVEN in write.detail))


def _filled(connection: Any, write: Write, repo_id: UUID, now: datetime, *, mirror: bool) -> Write | str:
    """The write with everything its request names, from kept data only (module docstring, step 1); `DEFERRED` while
    something is missing or not current, `HELD` with a reason while the hub knows no light workflow. A marked start is
    `prflow.dispatch`'s, which names its workflows itself, and never comes here (`_chosen`). A write that names runs or
    starts workflows after an attempt that may have arrived (`TRIED`) waits until the mirror knows what that attempt did
    (`runs.closed`)."""
    if write.kind == "status":
        return write
    if write.kind in LIGHT_KINDS:
        write = replace(write, workflows=_light_files(connection, write, repo_id))
        if not write.workflows:
            return f"{HELD}{NO_LIGHT}"
    kinds = sorted(START_KINDS) if write.kind in START_KINDS else [write.kind]
    place = (repo_id, write.number, write.head_sha, write.org, kinds, write.detail.get("cycle"))
    tried = connection.execute(TRIED, place).fetchall()
    if not runs.closed(tried, now):
        return DEFERRED
    if write.kind in RUN_KINDS:
        return _picked(connection, write, repo_id, now, mirror=mirror)
    return _restarted(connection, write, min(row[0] for row in tried), now, mirror=mirror) if tried else write


def _gated(row: Sequence[Any], now: datetime) -> bool:
    """An unmarked first start whose head the CI gate may still start itself (`GATE_SECONDS`)."""
    marked = dict(row[6]).get(RECORDS) == "true"
    return row[4] == "ci_dispatch" and not marked and now - row[7] < timedelta(seconds=GATE_SECONDS)


def _left(row: Sequence[Any], view: Any, now: datetime) -> str | None:
    """Why the pull request's state alone ends or holds back a pending row: `stale`, `DEFERRED`, or None."""
    head_sha, kind = row[3], row[4]
    at_head = view.state == "open" and view.head_sha == head_sha
    # a cancellation is for a head the pull request left or a closed one: stale once it is open at that head again
    if at_head == (kind == "ci_cancel"):
        return "stale"
    # an approval or a start is of the open cycle it was planned in: reopened, the pull request gets one of its own
    if kind in CYCLE_KINDS and str(dict(row[6]).get("cycle", "0")) != str(view.cycle):
        return "stale"
    return DEFERRED if _gated(row, now) else None


def reruns(switches: Any, org: UUID) -> bool:
    """This job alone re-runs the red light checks of the organization's pull requests: both its switches are on and the
    organization has a registered writer, as the planner asks for the mode `live` (`jobs.sweep`). The coordinator then
    orders no job `rerun` (`coordinator.machine._red`)."""
    on = switches is not None and switches.enabled(HUB_PR_ORCHESTRATION) and switches.enabled(HUB_PR_LIVE)
    return on and WRITER[0].registered(org)


def reran_at(connection: Any, repo_id: UUID, number: int, head_sha: str) -> datetime | None:
    """When the hub claimed its newest re-run of the head that may have reached GitHub, whatever the switches say now
    (`RERAN`); None without one."""
    return cast("datetime | None", connection.execute(RERAN, (repo_id, number, head_sha)).fetchone()[0])


def starts_of(connection: Any, repo_id: UUID, number: int, head_sha: str) -> tuple[bool, datetime | None]:
    """Whether every start of the light checks of the head was lost, so that the planner plans no further one, and when
    the hub claimed the newest of them (`STARTS`); None without one."""
    row = connection.execute(STARTS, {"repo": repo_id, "number": number, "head": head_sha}).fetchone()
    return bool(row[0]), cast("datetime | None", row[1])


def restarted(connection: Any, repo_id: UUID, number: int, head_sha: str) -> tuple[datetime | None, int]:
    """When the hub carried out its newest second start of lost light runs of the head, None without one, and how many
    it carried out (`RESTARTED`, as `plan.Done.restarted_at` and `restarts`)."""
    place = {"repo": repo_id, "number": number, "head": head_sha, "reason": TIME_LIMIT, "tries": LIMITED_TRIES}
    row = connection.execute(RESTARTED, place).fetchone()
    return cast("datetime | None", row[0]), int(row[1])


def _ordered(connection: Any, repo_id: UUID, number: int, head_sha: str) -> bool | None:
    """A session already got, or gets, the coordinator's job `rerun` for the head (`machine.ordered_rerun`), so this job
    does not re-run it as well; None while a decision of the coordinator holds one of those states. The rows stay
    shared until the claim commits, so of the two only one can decide first."""
    states = connection.execute(ORDERED, (repo_id, number)).fetchall()
    held = connection.execute(ORDERED + LOCKED, (repo_id, number)).fetchall()
    if len(held) < len(states):
        return None
    return any(machine.ordered_rerun(row[0], head_sha) for row in held)


def _revalidated(
    connection: Any, row: Sequence[Any], assessor: Assessor, now: datetime, *, mirror: bool = False
) -> Write | str:
    """The write of a pending row against the reader's newest row (module docstring, step 1); `stale` when it is
    stale, `DEFERRED` when the head has no assessment now or the write needs data that is missing, `HELD` with a reason
    when the hub cannot name what it would write, `FOREIGN` when the
    repository belongs to another organization than the intent. `mirror`: the mirror's switches are on."""
    org, repo_id, number, head_sha, kind, _, detail = row[:7]
    pull = store.read_pull(connection, cast(UUID, repo_id), int(number))
    if pull is None:
        return "stale"
    if pull.org_id != org:
        return FOREIGN
    view = pull.view
    left = _left(row, view, now)
    if left is not None:
        return left
    judged = _kept_runs(connection, row)  # before the check, so a change during it shows in `_chosen`
    allowed, named = _allowed(connection, pull, row, assessor)
    if allowed and kind == "ci_rerun":
        ordered = _ordered(connection, cast(UUID, repo_id), int(number), str(head_sha))
        allowed = None if ordered is None else not ordered
    if allowed is None:
        return DEFERRED
    if not allowed:
        return "stale"
    write = Write(
        pull.full_name,
        int(number),
        view.head_ref,
        str(head_sha),
        str(kind),
        dict(detail),
        org=pull.org_id,
        base=view.base,
        named=named,
    )
    return (
        _chosen(connection, write, row, judged)
        if write.detail.get(RECORDS) == "true"
        else _filled(connection, write, cast(UUID, repo_id), now, mirror=mirror)
    )


def _claim(
    connection: Any,
    row: Sequence[Any],
    now: datetime,
    assessor: Assessor,
    *,
    mirror: bool = False,
    undecided: Callable[[UUID | None, str], bool] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> tuple[str | None, Write | None]:
    """Step 1 of the module docstring: (`stale`, None) for an intent recorded stale, (`FOREIGN`, None) for one recorded
    refused because its repository belongs to another organization, (`DEFERRED` or `HELD` with a reason, None) for one
    left for the next pass without a record, (`claimed`, its write) for one claimed, (None, None) when another process
    holds its lock or claimed it first. `undecided` (`OrgWriters.undecided`) holds a write to a repository on which
    GitHub's answer does not decide yet. An intent whose window came within `MARGIN` of its end by `clock` while it was
    checked is `DEFERRED` as well: no later pass reads it, and the planner records the next attempt. The row gets that
    time of `clock` (None: `now`), since the planner counts its waits from the claim (`store.read_done`)."""
    org, key = cast(UUID, row[0]), str(row[5])
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (LOCK, key)).fetchone()
    if not locked or not locked[0]:
        return None, None
    # another process may have claimed it and committed between the pending read and this lock
    if connection.execute(_RAN, (org, key)).fetchone() is not None:
        return None, None
    found = _revalidated(connection, row, assessor, now, mirror=mirror)
    if isinstance(found, str) and (found == DEFERRED or found.startswith(HELD)):
        return found, None
    write = found if isinstance(found, Write) else None
    if write is not None and undecided is not None and undecided(write.org, write.repo):
        return f"{HELD}{SCOPE_UNKNOWN}", None
    at = now if clock is None else clock()
    if clock is not None and at - row[7] >= LIVE_WINDOW - MARGIN:
        return DEFERRED, None
    outcome = found if isinstance(found, str) else CLAIMED
    connection.execute(_RUN, (uuid7(), org, key, outcome, at))
    return outcome, write


def _carried_out(row: Sequence[Any], write: Write, writer: Writer) -> tuple[str, bool]:
    """Step 2 of the module docstring, outside every transaction: the outcome of the write, and whether the job sends
    nothing for a while (`HOLD`): a rate limit, or a failure before anything was sent. A write to a repository on which
    GitHub's answer stopped deciding after the claim (`SCOPE_UNKNOWN`) concerns that account alone and holds nothing. A
    marked start is `prflow.dispatch`'s, whose recovery follows its own rule, so it is never `store.AGAIN`; one GitHub's
    rate limit refused whole is `store.LIMITED`."""
    try:
        writer.write(write)
    except WriteRefused as refused:
        if refused.unsent:
            start = store.UNSENT
        elif write.detail.get(RECORDS) == "true":
            start = store.LIMITED if refused.declined else "refused:"
        else:
            start = store.AGAIN if refused.passes else "refused:"
        rest = refused.limited or (refused.unsent and refused.code != SCOPE_UNKNOWN)
        return f"{start}{refused.code}"[: len("refused:") + 40], rest
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("prflow.live key=%s org=%s failed", row[5], row[0])
        return "failed", False
    return "done", False


def _one(
    pool: Any,
    row: Sequence[Any],
    now: datetime,
    writer: Writer,
    assessor: Assessor,
    *,
    mirror: bool = False,
    pace: Pace | None = None,
    requests: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> str:
    """Steps 1 to 3 of the module docstring for one pending intent, whose requests `pace` counts (`requests`, None: as
    many as the write names, `requests_of`); the name it is counted by. `clock` gives the times of the claim, with its
    last check (`_claim`; None: `now` without that check), and of its outcome (None: `now`)."""
    orgs = writer if isinstance(writer, OrgWriters) else None
    if orgs is not None and orgs.waits(cast(UUID, row[0])):
        return DEFERRED  # registered but not ready, or held by a rate limit: the write waits without a record
    undecided = None if orgs is None else orgs.undecided
    try:
        with transaction(pool) as connection:
            outcome, write = _claim(connection, row, now, assessor, mirror=mirror, undecided=undecided, clock=clock)
        if write is not None:
            if pace is not None:
                pace.spend(requests_of(write) if requests is None else requests)
            outcome, rest = _carried_out(row, write, writer)
            ended = now if clock is None else clock()
            if rest and pace is not None:
                pace.hold(ended + HOLD)
            with transaction(pool) as connection:
                connection.execute(_RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, ended))
    except Exception:  # one intent's failure is logged and never stops the others; a claim is never run again
        LOG.exception("prflow.live key=%s failed", row[5])
        outcome = "error"
    return "locked" if outcome is None else outcome


def _handled(counted: Mapping[str, int]) -> int:
    """How many intents of the pass got an outcome."""
    left = (DEFERRED, PACED, "locked")
    return sum(count for name, count in counted.items() if name not in left and not name.startswith(HELD))


@dataclass(frozen=True)
class _Pass:
    """What one pass carries its intents out with (`run_pass`)."""

    pool: Any
    writer: OrgWriters
    assessor: Assessor
    clock: Callable[[], datetime]
    mirror: bool
    pace: Pace


def _kinds_pass(run: _Pass, kinds: tuple[str, ...], counted: dict[str, int]) -> bool:
    """The pending intents of `kinds` in their pages (module docstring), counted into `counted`; False once the pace has
    no room or `LIVE_LIMIT` intents of the pass got an outcome, which ends the pass."""
    start = run.clock() - LIVE_WINDOW + MARGIN
    after: tuple[Any, Any] = (start, UUID(int=0))
    keep = STATUS_KEEP if "status" in kinds else 0
    served: set[str] = set()
    for _ in range(PAGES):
        with transaction(run.pool) as connection:
            rows = connection.execute(_PENDING, (start, after[0], after[1], list(kinds), LIVE_LIMIT)).fetchall()
        for index, row in enumerate(rows):
            if _handled(counted) >= LIVE_LIMIT:
                return False
            now = run.clock()
            if not run.pace.room(now, keep):
                counted[PACED] = len(rows) - index
                return False
            if now - row[7] >= LIVE_WINDOW - MARGIN or row[5] in served:
                continue  # its window ended while the pass ran, or it took the turn of an outdated one
            if _counted(run, row, now, counted) == "stale" and row[4] == "status":
                head = {"org": row[0], "repo": row[1], "number": row[2], "head": row[3], "since": row[7]}
                with transaction(run.pool) as connection:
                    newest = connection.execute(_SUCCESSOR, head).fetchone()
                if newest is not None:
                    served.add(newest[5])
                    _counted(run, newest, run.clock(), counted)
        if len(rows) < LIVE_LIMIT:
            break
        after = (rows[-1][7], rows[-1][8])
    return True


def _counted(run: _Pass, row: Sequence[Any], now: datetime, counted: dict[str, int]) -> str:
    """`_one` of the pass, counted into `counted`."""
    name = _one(run.pool, row, now, run.writer, run.assessor, mirror=run.mirror, pace=run.pace, clock=run.clock)
    counted[name] = counted.get(name, 0) + 1
    return name


def run_pass(
    pool: Any,
    now: datetime,
    writer: OrgWriters,
    assessor: Assessor | None = None,
    *,
    mirror: bool = False,
    pace: Pace | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, int]:
    """One pass of the live job (module docstring); the count of each outcome (`locked` for an intent another process
    holds, `deferred` and `held:<code>` for one left for the next pass, `paced` for the rest of a page the pace had no
    room for, `error` for one whose transaction failed). `clock` gives each intent its own time; None: `now` for all.
    `pace` None is a fresh one. Only an `OrgWriters`
    carries writes out, so every write goes through its own organization's writer; any other writer passes nothing.
    `mirror`: the mirror's switches are on (`ghmirror.ci.enabled_in`); off, a write that names runs is deferred."""
    if not isinstance(writer, OrgWriters) or not writer.available():
        return {}
    deciding = FactsAssessor() if assessor is None else assessor
    room = Pace() if pace is None else pace
    run = _Pass(pool, writer, deciding, (lambda: now) if clock is None else clock, mirror, room)
    counted: dict[str, int] = {}
    for kinds in ORDER:
        if not _kinds_pass(run, kinds, counted):
            break
    if counted:
        LOG.info("prflow.live %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while both switches are on (module docstring), with the shadow job's assessor; the writer of
    each organization decides where it writes (`OrgWriters`)."""
    from .jobs import ASSESSOR  # noqa: PLC0415 - `jobs` imports this module for its job list

    switches = context.config.features
    if not (switches.enabled(HUB_PR_ORCHESTRATION) and switches.enabled(HUB_PR_LIVE)):
        return {}
    mirror = mirror_ci.enabled_in(switches)
    clock = context.clock
    return run_pass(context.pool, clock(), WRITER[0], ASSESSOR[0], mirror=mirror, pace=PACE[0], clock=clock)


JOBS = (Job("prflow.live", LIVE_INTERVAL_SECONDS, sweep),)
