"""The planner of the hub's pull request orchestration (ADR-1661 §5): one view and one assessment in, intents out.

`plan` replaces the side effects the A38 guard, the CI gate and the sessions carry out on GitHub today with intents
the hub records. It is a pure function: it reads the view (`events.View`), the assessment of exactly the view's head
(`Assessment`, the contract the decision engine fills), the chain of the repository (`routes.Chain`), what the hub
already recorded for the pull request (`Done`) and the time; it writes nothing and calls nothing.

Each intent carries a `key` that names the pull request, the head, the kind and the attempt, so recording the same
intent twice is one record (the store refuses a second key), whatever order or how often the planner runs: a
duplicate, a replayed or an out-of-order event yields the same keys. The intents, in the order the planner gives
them:

- nothing at all for a `tied` view (`events.fold`): two events of one second disagreed, and the planner never acts on
  a guess; the reconciliation or a newer event decides.
- `ci_cancel`: the runs of the head the pull request left (`View.previous_head`), and of the head of a closed or
  merged pull request. Never for the push runs of a branch of the chain (they are the light checks themselves), and
  never for a fork's head, whose runs the hub never started (it dispatches nothing for a fork). The attempt names the
  reason: a cancel for a moved head names the departure alone - `return<n>` for a head the branch left `n` times
  before (`View.left`, every departure of every open cycle), so a reopen never cancels the same departure again - and
  the cancel of a closed or merged pull request adds its open cycle, `pull_closed` or `pull_merged` and the same
  `return<n>`, so the two cancels of one head are two records, and a head the branch returns to and leaves again (A,
  B, A, C), or closes on (A, B, A, closed), gets a new cancel.
- `conflict`: GitHub reports a merge conflict for exactly the head (`View.conflict`): the base merge job of the
  coordinator (ADR-1417, ADR-1469), once per head; nothing else is planned for that head.
- `draft_hold`: a Ready pull request whose assessment holds it (`Assessment.holds`) would go back to draft, as the guard
  returns a pull request to draft on a blocking failure today. It is only ever a record (`RECORDED`): nothing GitHub
  offers binds the write to the Ready it was judged on (`prflow.live`), so the hold keeps the pull request from Ready
  and the merge and leaves it where it is. A recorded hold is not repeated while the view has not
  shown its draft yet (`Done.transition_shown`); once it has, a bot or app that takes the same held head out of draft
  gets the next attempt. A person's Ready ends the hold. One is planned only while the assessment says that the pull
  request goes back (`Assessment.send_back`): a bot or app took it out of draft after the hold, or the hub did without
  having judged the hold; never while the facts do not say who did, or miss an event.
- `status`: the hub's explaining status `CONTEXT` on the head, with the planner's explanation, whenever it differs
  from the one the head carries (`Done.status`); its attempt counts the head's statuses, so an explanation that
  returns to an earlier text is a new record, and an unchanged one none - unless a newer status may have reached GitHub
  (`Done.status_unknown`), after the waits and within the bounds below. While the hub writes it (`Done.live`), an
  explanation the head already carries is not replaced by `assessment_pending` - facts that are read again would write
  it twice each time -, and a head gets at most `STATUS_LIMIT` statuses, those that never left the hub not counted:
  GitHub keeps 1000 per commit and context.
- `review_1`, `review_2`, `fix_review`: the review runs and their fixes the hub orders (today the coordinator's jobs,
  ADR-1417 section 5); the session or the hub's review runner carries them out. A head that adds nothing to its base
  (`Assessment.unchanged`) gets no intent of a review, a check, Ready or the merge, also with a review that was recorded
  for it, as the coordinator gives it no job (its wait `no_change_yet`): the status says `NO_CHANGE`, and once the head
  or the count of its files changed a later pass orders what is due.
- `ci_dispatch`: the light checks of the head after a clean Review 1 (ADR-902), once per head, never for a fork's
  head (its workflow files would run with this repository's secrets) and never for a head of the chain.
- `ci_recover`: the assessment still reports no light check run (`missing`) `CI_WAIT_SECONDS` after the dispatch was
  carried out: one dispatch more, also when a run of the head was seen before and is gone (cancelled or deleted). A
  second wait of `CI_WAIT_SECONDS` after the recovery was carried out records the question `ci_lost` (`ask`) instead of
  dispatching again; a recovery that is recorded but not carried out yet is waited for, never asked about. The same
  question follows at once when every attempt of the dispatch or of the recovery was lost (`TRIES`). An `ask` is a
  record alone: no code sends it to a person; while the hub leads, the coordinator orders its job on that of `ci_lost`
  (`coordinator.machine`).
  A repository whose retries are a person's (`light.manual_retry`) gets that one recovery only while the records decide,
  with the detail `NO_RUN`, and only once facts proven until `runs.KNOWN_AFTER` after the start
  (`Assessment.proven_at`) show a light workflow without a run: nothing ran, so it is no retry, and it starts the
  workflows without a run alone (`live._ran`). The question after it needs the same proof about the recovery. That wait
  ends with the first facts whose proof reaches the time of the start plus `runs.KNOWN_AFTER`, not with the next fresh
  build as such: a build that asked GitHub for the workflow runs proves up to its own time, but one the mirror answered
  only as far as the delivery ledger had compared, so while a long comparison goes on several builds may prove too
  little. The recovery keeps the time its facts prove (`PROVEN`), and it is not sent on facts that prove less: a build
  the mirror answered meanwhile may lack a run an earlier one had seen (`live._proves`).
  Without usable facts (older than `hubfacts.MAX_AGE_S`) nothing is planned. In both cases the job of the
  coordinator ends the wait of a head the hub leads (`coordinator.machine.LIGHT_WAIT`).
  A run that ended with `startup_failure` ran no job and counts as none
  (`automerge.rules.checks.not_run`).
  While the hub leads the pull request (`Done.leads`, the setting of its workgroup) and the records decide, a red head
  that only the time limit of its light jobs or a proven failure of a runner or of GitHub ended
  (`Assessment.light_timed_out`, `facts.time_limited`) gets one `ci_recover` of its own, with
  the detail `reason` = `TIME_LIMIT`, also in a repository whose other retries are a person's (`light.manual_retry`);
  it leaves out the workflows that passed on the head or still run (`live._kept_going`);
  that start is the head's one retry, so a head still red `RERUN_WAIT_SECONDS` after it is fixed without a `ci_rerun`.
  A workflow it left out because it still ran, and that is lost the same way later, gets the start it did not get then:
  one further `ci_recover` (`RESTARTS`), only while no lost workflow was started once more yet
  (`Assessment.light_first_loss`), and not before `CI_WAIT_SECONDS` after the start before it, whose run may show
  late, by facts proven until the end of that wait. A workflow that start brought no run of by then, as after one
  GitHub refused, gets the further one as well, since nothing ran. While only that proof is missing, the head waits for
  it until `RERUN_WAIT_SECONDS` plus `CI_WAIT_SECONDS` after that start, then it is fixed.
  The cancel of a closed pull request, `ci_dispatch`, `ci_recover` and that `ask` carry the open cycle of the view
  (`View.cycle`) in their attempt, and every `ci_cancel` in its detail `cycle`: a pull request closed (its runs
  cancelled) and reopened on the same head gets a new dispatch, recovery and cancel at its next close.
  While the review records decide (`Done.records`, switch `records_decide`), the three carry `RECORDS` in their
  attempt as well, and the dispatch and the recovery the detail `RECORDS` = `true` (`hub_starts`): the hub carries
  those out itself (`prflow.dispatch`), and an intent planned before the switch - a shadow record that nothing
  carried out - never stands for one, so the head gets its start after the switch without a new push.
- `ci_approve`: the approval of the initial held runs of a fork's head (GitHub holds a fork's `pull_request` runs as
  `action_required`), the A38 guard's `workflow_approval` (`agent_cli.workflow_approval`): once per head and open cycle
  (its attempt and detail `cycle`), only for an open fork pull request on the ordinary route (a fork is never a branch
  of the chain), with an assessment of exactly the head that allows it (`Assessment.fork_approval_allowed`) and holds
  nothing. Never for a head of the repository itself, whose light checks the hub dispatches (`ci_dispatch`). It starts
  no workflow and re-runs nothing: it only lets the runs GitHub holds for the head start. It is planned after the other
  intents of the head and before the status.
- `ci_rerun`, `fix_checks`: a red light check of the head is re-run once when it may be re-run (ADR-1467 §2,
  `Assessment.light_rerunnable`); `fix_checks` (the coordinator's job) follows only for a red attempt newer than that
  re-run (`Assessment.light_red_after_rerun`), `RERUN_WAIT_SECONDS` after the re-run was carried out
  (`Done.rerun_at`), or at once for a red run that may not be re-run. A run still going is `failed` as soon as one of
  its jobs is red; the re-run is then planned once that run has ended (`Assessment.light_rerun_waits`), and carried out
  once every light run has (`runs.going`). It keeps the IDs of the runs the triage named (`RERUNS`).
  Review 2 waits for green light checks, as today. Once they are green and only the check of the rows of the heavy
  runs is not (`Assessment.heavy_rows_open`, ADR-3478), `fix_checks` with the attempt `HEAVY_ROWS` follows at once and
  without a re-run, never Review 2 or Ready: the session runs the heavy tests, and their rows make a new head. The same
  follows a row the pull request may not ignore (`Assessment.ignores_refused`, ADR-3374), never a re-run. While
  nobody judged those rows (`Assessment.heavy_rows_unjudged`), the light checks count as `pending`, so nothing follows.
  An unreadable light state records the question `light_unreadable` (`ask`).
- None of `ci_dispatch`, `ci_recover`, its `ask` of `ci_lost`, `ci_rerun` and `ci_approve` for a repository whose light
  checks the platform runs itself (`coordinator.light.PLATFORM`, DFXswiss/backend): the CI controller starts its own
  checks of `.agent/ci.json` on the clean Review 1 record, no runner takes that repository's GitHub workflows, so an
  approval would only release runs that never start (Review 2 of #2494), and a red check of the platform is fixed
  (`fix_checks`), never re-run on GitHub.
- `ready`: a draft whose assessment allows Ready (ADR-1298) and holds nothing. It is only ever a record
  (`store.record_new`): the hub marks a pull request ready through `prflow.ready` alone.
- `merge_request`: a Ready pull request whose assessment allows the merge, handed to the single merge executor, which
  revalidates everything at execution. A release step goes there too, flagged `needs_person`: only a person's approval
  or an explicit policy of the executor releases it.

While the hub writes (`Done.live`), the writes of `prflow.live` (`CARRIED`) have keys of their own (`standing_key`), so
one recorded in the shadow never stands for one, and a write that was lost - it expired without a run, was `stale`, or
never left the hub (`Done.unsent`) - gets the next attempt while it is still wanted. A write that was sent, or whose
sending is not disproved, is lost only when it failed for a reason that passes by itself, such as a server error of
GitHub (`store.AGAIN`); `prflow.live` repeats it only where that can do no harm. What bounds the attempts:

- An attempt that never left the hub uses up none of them, so an outage of any length loses no write; the next one of
  the kind waits longer each time instead, `UNSENT_WAIT` doubled up to `UNSENT_WAIT_MAX` after the last (`Done.waits`):
  about 48 records a day of one kind of a head.
- A write that may have reached GitHub gets at most `AGAIN_TRIES` further attempts in a row, after the same waits; the
  last one is spent, whatever became of it, and what follows a write that did not help follows it.
- The other lost attempts of `ci_dispatch`, `ci_recover`, `ci_cancel` and `ci_approve` end after `TRIES`, those of a
  `ci_rerun` after `RERUN_TRIES`, after which the red head is fixed.
- Each `status` has an attempt of its own (`Done.status_writes`), which `TRIES` does not bound: `STATUS_LIMIT` bounds
  the statuses of a head.

A marked start (`hub_starts`) keeps its plain key, and only one that surely never left the hub - expired without a run,
`stale` or unsent - gets another attempt, with the same waits and `TRIES`, whether or not `Done.live`: it was not
carried out (`store.read_done`), so no `ci_recover` follows it, and the question `ci_lost` only once `TRIES` of them are
used up. One that ended `stale` counts as unsent and uses up none, so a head never loses its start to checks before the
claim that refused it; the first is followed at once, each further one in a row after the wait of the one before it. So
does one GitHub answered with its rate limit before it accepted any request of it (`store.LIMITED`): no run
began. Of one head, open cycle and reason at most `LIMITED_TRIES` such starts are repeated, dispatch and recovery
together; the next is spent. That budget is its own: they use up none of `TRIES`. Any other start that may have reached
GitHub is spent as before.
So every sequence of lost starts ends: with a start, with the recovery after one that is spent, or, once `TRIES` starts
or recoveries expired, with the question `ci_lost` at once.

A GitHub write (`WRITES`) beyond the pass's `budget` is not planned but deferred (`Plan.deferred`), so a rate-limited
pass never half-applies a transition: cancellation and holds come first, the status last.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol

from agent_hub.automerge.conditions import NOT_ADMIN
from agent_hub.coordinator import light

from . import routes
from .events import View
from .runs import KNOWN_AFTER

CONTEXT = "agent/hub"
"""The commit status context of the hub's explanation."""
PENDING = "assessment_pending"
"""The explanation of a head without an assessment."""
NO_CHANGE = "no_change_yet"
"""The explanation of a head without a Review 1 that adds nothing to its base, the coordinator's name of the same wait
(`coordinator.machine.NO_CHANGE_YET`)."""
HEAVY_ROWS = "heavy_test_rows"
"""The explanation of a head whose light checks passed while a heavy run it touches has no row that passed, and the
attempt of its `fix_checks`; with `:` and the reasons where the hub refuses a row the pull request ignores
(`Assessment.ignores_refused`)."""
CI_WAIT_SECONDS = 600
"""How long after a dispatch the hub waits for the first light check run before it recovers once (the 600 s CI
coordination of the hub-only merge)."""
RERUN_WAIT_SECONDS = 900
"""How long after a re-run the planner waits for its result before it orders the fix (ADR-1467 `RERUN_WAIT`)."""

STATUS_LIMIT = 100
"""The most statuses `CONTEXT` the planner wants for one head while the hub writes them (`_status_wanted`). A head runs
through about ten explanations; the bound keeps one that flaps far below GitHub's 1000 per commit and context."""

ReviewState = Literal["missing", "clean", "defects", "invalid"]
LightState = Literal["passed", "failed", "pending", "missing", "unreadable", "not_required"]
IntentKind = Literal[
    "ci_cancel",
    "draft_hold",
    "status",
    "review_1",
    "review_2",
    "fix_review",
    "ci_dispatch",
    "ci_recover",
    "ci_rerun",
    "fix_checks",
    "conflict",
    "ready",
    "merge_request",
    "ask",
    "ci_approve",
]
WRITES: frozenset[IntentKind] = frozenset(
    {"ci_cancel", "draft_hold", "status", "ci_dispatch", "ci_recover", "ci_rerun", "ready", "ci_approve"}
)
"""The intents that are a GitHub write of the hub; review orders, session jobs, asks and merge requests are not."""
RECORDED: frozenset[IntentKind] = frozenset({"ready", "draft_hold"})
"""The writes the planner only ever records (`store.record_new`): Ready has a path of its own, a draft hold is never
written (`prflow.live`)."""
CARRIED: frozenset[IntentKind] = WRITES - RECORDED
"""The writes `prflow.live` carries out (`live.KINDS`)."""
TRIES = 24
"""The most attempts of one write that expired or were `stale`: a day of attempts that expired. Those of `Done.lost`
that never left the hub (`Done.unsent`, a marked start that was `stale` among them) or that GitHub's rate limit refused
(`Done.rate_refused`, `LIMITED_TRIES`) are not counted. Not for a `status` (module docstring)."""
RERUN_TRIES = 3
"""As `TRIES` for a re-run, after which the planner orders the fix instead."""
AGAIN_TRIES = 3
"""The most further attempts in a row of one kind on a head after a write that may have reached GitHub and failed for a
reason that passes by itself (`store.AGAIN`); the one after them is spent."""
LIMITED_TRIES = 6
"""The most starts of the light checks of one head, open cycle and reason that are repeated after GitHub's rate limit
refused them (`store.LIMITED`); the one after them is spent. None of them uses up one of `TRIES`. The wait after each
follows its number in this budget (`store._waits`), whatever starts lie between them, so the waits sum up to at least 61
minutes, longer than GitHub's hourly quota lasts, also in a process that never learned the reset GitHub named."""
UNSENT_WAIT = timedelta(minutes=1)
UNSENT_WAIT_MAX = timedelta(minutes=30)
"""How long after an attempt that never left the hub, or that is repeated (`AGAIN_TRIES`), the next one of its kind and
head waits: doubled with each such attempt in a row, at most the second (`unsent_wait`)."""
RECORDS = "records"
"""The mark of the start of the light checks while the review records decide: a component of the attempt of
`ci_dispatch`, `ci_recover` and the `ask` of `ci_lost`, and the detail of the two writes (module docstring)."""
TIME_LIMIT = "time_limit"
"""The detail `reason`, and a component of the attempt, of the `ci_recover` that starts a light run once more which only
its time limit or a proven failure of a runner or of GitHub ended (module docstring); it is no recovery of a lost start
(`Done.recovered`)."""
RESTARTS = 2
"""The most starts with `TIME_LIMIT` of one head and open cycle: the first, and a further one for a workflow that still
ran then and was lost later (`_restarted`). Each light run is so started once more at most."""
NO_RUN = "no_run"
"""The detail of a `ci_recover` in a repository whose retries are a person's (`light.manual_retry`): `true`, planned
only once the facts prove a light workflow without a run after the start (`Assessment.proven_at`)."""
PROVEN = "proven_at"
"""The detail of the same `ci_recover`: the time until which the facts it was planned on prove that
(`Assessment.proven_at`, ISO 8601). It is sent only on facts that prove at least as much (`live._proves`). The further
second start of a head carries it too, and is known by it (`_restarted`, `live._restart_check`)."""
RERUNS = "runs"
"""The detail of a `ci_rerun`: GitHub's IDs of the runs the triage of the head named when it was planned
(`Assessment.light_reruns`), with `,` between them; empty where it named none at its first attempt. Only the parity
comparison reads it (`parity._selected`): the write takes what the triage names at its claim (`live._allowed`)."""
RERUNS_LIMIT = 40
"""The most IDs `RERUNS` keeps: the column takes 1024 octets. A re-run of more keeps none, never a part of them."""
TRY = "try"
"""The detail with the number of an attempt after the first (`_standing`), from which the next one counts on once the
hub no longer reads the first (`Done.tried`)."""
UNNUMBERED = 10
"""How far, in multiples of the intents read, `_standing_try` looks for an attempt recorded without `TRY`."""
RECORDS_WRITES: frozenset[IntentKind] = frozenset({"ci_dispatch", "ci_recover"})
"""The writes the hub carries out itself while the review records decide (`hub_starts`, `prflow.dispatch`); every
other write stays behind `hub_pr_live` (`prflow.live`)."""


def hub_starts(intent: Intent) -> bool:
    """`intent` is a start of the light checks the hub carries out itself while the records decide: a `ci_dispatch` or
    `ci_recover` with the detail `RECORDS` = `true` (module docstring); `store.record_new` records it `live`."""
    return intent.kind in RECORDS_WRITES and intent.detail.get(RECORDS) == "true"


@dataclass(frozen=True)
class Assessment:
    """The decision engine's verdict on exactly one head (the consumed contract of ADR-1661 §5).

    For a release step the engine reports the reviews as its release rules count them (a release pull request gets no
    A38 review comments, so a waived run is `clean`), and `light` as the push runs of the head commit (ADR-957); a
    repository whose trusted lifecycle names no light check for the base reports `not_required`.
    """

    head_sha: str
    review1: ReviewState
    review2: ReviewState
    light: LightState
    ready_allowed: bool
    merge_allowed: bool
    holds: tuple[str, ...] = ()
    """Reasons that keep the head from Ready and the merge (a hard fail, a policy migration, a person's hold)."""
    explanation: str = ""
    light_rerunnable: bool = True
    """A red light run of the head may be re-run (ADR-1467 §3: below its third attempt, not held, not the failure of an
    older head, not cancelled by somebody); the facts say so only where their triage names runs to re-run
    (`facts.assessment_of`). For a run still going the live job waits (`runs.going`)."""
    light_reruns: tuple[int, ...] = ()
    """GitHub's IDs of the workflow runs the triage names to re-run at their first attempt: a re-run takes no other red
    run of the head, such as the failure of an older head beside them or a run somebody re-ran already (`runs.rerun`),
    and none while this is empty."""
    light_rerun_waits: bool = False
    """A red run of the head is still going, so its triage names no run to re-run yet (`coordinator.checks`, "Going"):
    neither a re-run nor the fix is planned before it ended."""
    light_read: bool = True
    """Whether the light checks of the head ran was read when the facts were built (`hubfacts.LIGHT_UNREAD`); False
    makes `light` unknown for their start (`agent_hub.prflow.start.settled`), whatever it says."""
    light_red_after_rerun: bool = False
    """The red light state comes from an attempt newer than the hub's re-run of the head."""
    heavy_rows_open: bool = False
    """The check of the rows of the heavy runs (`automerge.rules.checks.HEAVY_ROWS`, ADR-3478) is not green: a heavy run
    the change touches has no renewed row yet, or one that failed and is not ignored, or the
    hub refuses an ignored one (`ignores_refused`). No light check."""
    ignores_refused: tuple[str, ...] = ()
    """Why the hub refuses rows of the test runs the pull request ignores (`automerge.ignores.REASONS`, ADR-3374),
    sorted; `heavy_rows_open` is then true, and the explanation names them once the light checks passed."""
    heavy_rows_unjudged: bool = False
    """That check has no result the hub could read (`automerge.heavyrows`): it asks for no job, `light` is not `passed`
    meanwhile, and no Ready is set (`agent_hub.operations.readying.refusal_of`)."""
    light_timed_out: bool = False
    """The light state is `failed` only because the time limit of its jobs, or a proven failure of a runner or of
    GitHub, ended them (`facts.time_limited`)."""
    light_first_loss: bool = False
    """Each light workflow such an end stopped ran once on the head, so none of them was started once more yet
    (`automerge.check_details.FIRST_LOSS`); false where the facts do not say it."""
    fork_approval_allowed: bool = False
    """The held runs of the fork's head may be approved (`ci_approve`): the head is a fork's, the repository's trusted
    guard configuration enables `workflow_approval`, the local report gate holds and Review 1 and Review 2 of exactly
    the head are clean (`facts.fork_approval_allowed`); false whenever the engine cannot decide one of them
    (fail closed)."""
    ready_hold: Any = "none"
    """A person's draft hold as the Ready rule reads it: the kept fact `hubfacts.READY_HOLD` as built (ADR-1905: only a
    person's Ready ends it, a review comment never does, the account a session acts as holds nothing), read for a
    request with `rules.draft_hold.hold_for` (a bare `none`, `held` or `unavailable` is taken as it is); None when the
    kept facts do not name it yet. The Ready rule passes only `none` (`agent_hub.operations.readying.refusal_of`)."""
    review2_model_read: bool | None = True
    """The approval policy loaded when the facts were built, so the Review 2 model of the base was decided
    (`hubfacts.REVIEW2_MODEL_READ`); False or None refuses Ready (`review_unreadable`, fail closed)."""
    review2_after: bool = False
    """Review 2 follows the merge: while it is not there it holds neither Ready nor the merge, one with defects holds
    both (`review2_holds`, `agent_hub.automerge.selfmerge`); its run and the fix of its findings are ordered."""
    send_back: bool | None = True
    """Whether a pull request out of draft would go back to it for what `holds` names (`facts.send_back`): only True
    plans a `draft_hold`, not False and not None - the facts do not say who took the pull request out of draft, or miss
    an event."""
    waits: str | None = None
    """What the pull request waits for, `waits_for`, `earlier_open` or `no_change_yet` (`agent_hub.automerge.holds`):
    the hub sets no Ready on any path while it lasts (`agent_hub.operations.readying.refusal_of`). It is none of
    `holds`, which send a pull request that left draft back to it; only a Ready of the hub that raced with a new head is
    taken back while it lasts (`agent_hub.prflow.ready._reviewed`)."""
    unchanged: bool = False
    """The head adds nothing to its base by the reader's count of its changed files (`coordinator.store.UNCHANGED`), so
    there is nothing to review or to merge yet; False as well while the count of exactly the head is not known."""
    summary_both: bool = True
    """The pull request text has every summary block its repository requires (`hubfacts.SUMMARY_BOTH`); without one the
    pull request does not leave draft on any path (`agent_hub.operations.readying.refusal_of`), and no merge waits."""
    proven_at: datetime | None = None
    """Until when the facts of the head prove what GitHub did not show, a lost delivery included (`prflow.facts`); None
    where the assessment is not of fresh facts, or of ones that name no such time. Only the recovery with `NO_RUN`, the
    question after it and the further second start (`_restarted`) ask it."""

    @property
    def review2_holds(self) -> bool:
        """Review 2 keeps the head from Ready and the merge: every one that is not clean, but where it follows the merge
        (`review2_after`) only one with defects (owner decision of 2026-12-27, ADR-1153)."""
        return self.review2 == "defects" or (self.review2 != "clean" and not self.review2_after)


@dataclass(frozen=True)
class Done:
    """What the hub already recorded for the pull request: the keys of its intents and the facts of its CI."""

    keys: frozenset[str] = frozenset()
    dispatched_at: datetime | None = None
    """When the newest `ci_dispatch` or `ci_recover` of the view's head in the view's open cycle (the intent's detail
    `cycle`) was carried out; None while none was carried out."""
    recovered: bool = False
    """The `ci_recover` of the view's head in the view's open cycle was carried out (not only recorded), so
    `dispatched_at` is its time; a recorded recovery that was not carried out yet leaves it False, and its key in
    `keys` keeps the planner from recording it again."""
    light_seen: bool = False
    """A run of a light check of the head exists: a check run of a light workflow that was not skipped, in any other
    state (`store.read_pull`; a skipped run of the canceller is none). The planner does not read it for the recovery:
    the assessment's `light` decides, and a run that was seen and is gone is recovered like one that never came."""
    rerun_at: datetime | None = None
    """When the executor carried out the `ci_rerun` of the view's head; None while it was not carried out."""
    transitions: int = 0
    """How many `ready` and `draft_hold` intents the view's head got: the attempt of the next one, so a pull request
    held back to draft and released again on the same head is marked Ready again."""
    last_transition: Literal["ready", "draft_hold"] | None = None
    """The kind of the newest of those intents: the planner never plans the same kind twice in a row while the view
    has not caught up with it (`transition_shown`), so a view that still shows the state before a recorded transition
    gets no second one."""
    transition_shown: bool = False
    """A view of the head showed the result of `last_transition` after it was recorded (a draft after `draft_hold`,
    Ready after `ready`); a new transition resets it. After a shown `draft_hold`, a view that is Ready again while
    the head is still held was made Ready by a bot or app, and goes back to draft once more. A shown `ready` repeats
    nothing: a person who returns a pull request to draft restricts, and the hub never overrides a restriction."""
    status: str | None = None
    """The explanation the newest `status` intent of the view's head carried."""
    status_unknown: bool = False
    """A newer `status` than that one may have reached GitHub (`store.AGAIN`) and is repeated: the head may show either,
    so `status` is written again when it is wanted (`_status_wanted`)."""
    status_writes: int = 0
    """How many `status` intents the view's head got: the attempt of the next one, so an explanation that returns to
    an earlier text is written again."""
    live: bool = False
    """The hub carries out the writes planned now (`live.WRITER`), so its statuses are bounded (`_status_wanted`)."""
    lost: frozenset[str] = frozenset()
    """The keys of the writes that get another attempt while the hub writes (`live`): expired without a run, `stale`,
    provably not sent, or one of the few that failed for a reason that passes by itself (`store.read_done`). Those of
    the marked starts (`hub_starts`) that never left the hub, or that GitHub's rate limit refused (`LIMITED_TRIES`),
    whether or not it writes."""
    unsent: frozenset[str] = frozenset()
    """The keys of `lost` that provably never left the hub; they use up no attempt (`standing_key`)."""
    rate_refused: frozenset[str] = frozenset()
    """The keys of `lost` that GitHub's rate limit refused (`store.LIMITED`): `LIMITED_TRIES` bounds them, so they use
    up none of `TRIES` (`standing_key`)."""
    tried: tuple[int, ...] = ()
    """The numbers of the attempts after the first among `keys` (`TRY`), lowest first."""
    cut: bool = False
    """The head has more intents than `store.read_done` reads, so the first attempts may be missing in `keys`."""
    waits: Mapping[tuple[str, str], datetime] = field(default_factory=dict)
    """Until when the next attempt of a kind on a head waits, `(head, kind)`, after the last ones never left the hub or
    are repeated (`unsent_wait`)."""
    status_unsent: int = 0
    """How many of `status_writes` never left the hub, also as outdated or expired: GitHub has none of them
    (`STATUS_LIMIT`)."""
    records: bool = False
    """The review records decide (switch `records_decide`): the start of the light checks is planned with the mark
    `RECORDS`, and `dispatched_at` and `recovered` name only the marked dispatches (`store.read_done`)."""
    leads: bool = False
    """The hub leads the pull requests of the workgroup of the pull request's responsible task (`store.Pull.leads`,
    `agent_hub.coordinator.hubleads`): a light run that only its time limit ended is started once more (`TIME_LIMIT`);
    false, every plan is as before."""
    restarted_at: datetime | None = None
    """When the newest second start of the view's head in the view's open cycle was carried out; None while none was."""
    restarts: int = 0
    """How many second starts of the head and cycle were carried out, at most `RESTARTS`."""


@dataclass(frozen=True)
class Intent:
    kind: IntentKind
    key: str
    head_sha: str
    detail: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    intents: tuple[Intent, ...]
    deferred: tuple[Intent, ...]
    explanation: str


def intent_key(repo: str, number: int, head_sha: str, kind: str, attempt: str = "") -> str:
    """The idempotency key of one intent: the same pull request, head, kind and attempt are one key."""
    text = f"{repo}#{number}@{head_sha}:{kind}:{attempt}"
    return hashlib.sha256(text.encode()).hexdigest()


def standing_key(
    view: View, head: str, kind: IntentKind, attempt: str, done: Done, *, tries: int = TRIES, marked: bool = False
) -> str | None:
    """The key of a write as it stands: the plain one while the hub does not write (`Done.live`) or for a kind
    `prflow.live` does not carry out; else a key of the live writes alone, of the first attempt that was not lost, or
    None once `tries` attempts were, those that never left the hub (`Done.unsent`) and those of the rate limit's own
    budget (`Done.rate_refused`) not counted. `marked`: a start `prflow.dispatch` carries out (`hub_starts`), whose
    first attempt keeps the plain key whether or not the hub writes."""
    found = _standing_try(view, head, kind, attempt, done, tries=tries, marked=marked)
    return None if found is None else found[0]


def _standing_try(
    view: View, head: str, kind: IntentKind, attempt: str, done: Done, *, tries: int, marked: bool
) -> tuple[str, int] | None:
    """`standing_key` with the number of its attempt, 0 for the first. The count begins at the oldest attempt
    `store.read_done` still reads (`Done.tried`), so a head with more intents than it reads never gets an old key. An
    attempt recorded before `TRY` existed names no number: for such a head (`Done.cut`) its key itself tells it."""
    if not marked and (not done.live or kind not in CARRIED):
        return intent_key(view.repo, view.number, head, kind, attempt), 0
    start = "" if marked else "live:"

    def key_of(number: int) -> str:
        again = f"try{number}" if number else ""
        return intent_key(view.repo, view.number, head, kind, f"{start}{attempt}{again}")

    number = used = 0
    if key_of(0) not in done.keys:
        unnumbered = range(1, UNNUMBERED * len(done.keys)) if done.cut else ()
        number = next((tried for tried in (*done.tried, *unnumbered) if key_of(tried) in done.keys), 0)
    while used < tries:
        key = key_of(number)
        if key not in done.lost:
            return key, number
        number += 1
        used += key not in done.unsent and key not in done.rate_refused
    return None


def wait_name(kind: str, *, marked: bool) -> str:
    """The name `Done.waits` keeps the wait of a kind under: that of a marked start (`hub_starts`) is its own."""
    return f"{kind}:{RECORDS}" if marked else kind


def unsent_wait(unsent: int) -> timedelta:
    """How long the next attempt waits after `unsent` attempts in a row that never left the hub (`UNSENT_WAIT`)."""
    doubled: int = 2 ** min(unsent - 1, 10)
    return min(UNSENT_WAIT * doubled, UNSENT_WAIT_MAX)


def _explain(view: View, step: routes.Step, assessment: Assessment | None) -> str:
    """The first reason that holds, in the order of the process (the text of the status `CONTEXT`)."""
    if view.state != "open":
        return f"pull_{view.state}"
    if step.kind == "off_route":
        return step.explanation
    if assessment is None or assessment.head_sha != view.head_sha:
        return PENDING
    reasons: tuple[tuple[bool, str], ...] = (
        (bool(assessment.holds), "held:" + ",".join(sorted(assessment.holds))),
        (view.conflict, "conflict"),
        (assessment.unchanged, NO_CHANGE),
        (assessment.review1 != "clean", f"review1_{assessment.review1}"),
        (assessment.light not in {"passed", "not_required"}, f"light_{assessment.light}"),
        (bool(assessment.ignores_refused), f"{HEAVY_ROWS}:{','.join(assessment.ignores_refused)}"),
        (assessment.heavy_rows_open, HEAVY_ROWS),
        (assessment.review2_holds, f"review2_{assessment.review2}"),
        (assessment.waits is not None, str(assessment.waits)),
        # the hub neither readies nor merges the pull request of no admin by itself; a release says its own reason
        (step.kind != "release" and assessment.explanation == NOT_ADMIN, NOT_ADMIN),
        (view.draft and not assessment.summary_both, "summary_missing"),
        (view.draft, "ready_allowed" if assessment.ready_allowed else "ready_refused"),
        (step.kind == "release", "release_needs_person"),
    )
    for applies, text in reasons:
        if applies:
            return text
    return "merge_allowed" if assessment.merge_allowed else "merge_refused"


def plan(
    view: View,
    assessment: Assessment | None,
    chain: routes.Chain,
    done: Done,
    *,
    now: datetime,
    budget: int,
) -> Plan:
    """The intents for `view` (module docstring); `budget` is the GitHub writes this pass may still make."""
    if view.tied:
        return Plan((), (), "tied_awaiting_reconciliation")
    step = routes.classify(chain, head_ref=view.head_ref, base=view.base, fork=view.fork)
    explanation = _explain(view, step, assessment)
    wanted: list[Intent] = []

    def want(kind: IntentKind, head: str = view.head_sha, attempt: str = "", **detail: str) -> None:
        intent = _standing(view, done, now, kind, head, attempt=attempt, detail=detail)
        if intent is not None:
            wanted.append(intent)

    own_branch = not view.fork and not chain.is_long_lived(view.head_ref)
    cycle = cycle_attempt(view)
    if view.previous_head is not None and own_branch:
        # one key per departure: `left` holds every departure of every cycle, so a reopen never cancels it again
        attempt = _returned(view.left.count(view.previous_head) - 1)
        want("ci_cancel", view.previous_head, attempt=attempt, reason="head_moved", cycle=str(view.cycle))
    if view.state != "open":
        if own_branch:
            reason = f"pull_{view.state}"
            attempt = f"{cycle}{reason}{_returned(view.left.count(view.head_sha))}"
            want("ci_cancel", attempt=attempt, reason=reason, cycle=str(view.cycle))
        return _bounded(wanted, budget, explanation)
    if step.kind != "off_route" and assessment is not None and assessment.head_sha == view.head_sha:
        _transitions(view, assessment, step, done=done, now=now, want=want)
        # not where the platform runs the light checks itself: no runner takes the GitHub runs an approval releases
        approvable = view.fork and step.kind == "ordinary" and not light.platform_runs(view.repo)
        if approvable and assessment.fork_approval_allowed and not assessment.holds:
            want("ci_approve", attempt=cycle, cycle=str(view.cycle))
    if _status_wanted(explanation, done):
        want("status", attempt=f"{done.status_writes}:{explanation}", description=explanation)
    return _bounded(wanted, budget, explanation)


def _standing(
    view: View, done: Done, now: datetime, kind: IntentKind, head: str, *, attempt: str, detail: Mapping[str, str]
) -> Intent | None:
    """The intent of a write as it stands (`standing_key`); None while it is recorded, waits (`Done.waits`) or had its
    tries. A marked start is `prflow.dispatch`'s, also without `hub_pr_live`: only a lost one gets another key. Every
    attempt after the first keeps its number (`TRY`)."""
    marked = kind in RECORDS_WRITES and detail.get(RECORDS) == "true"
    found = _standing_try(view, head, kind, attempt, done, tries=TRIES, marked=marked)
    waits = done.waits.get((head, wait_name(kind, marked=marked)))
    if found is None or found[0] in done.keys or (waits is not None and now < waits):
        return None
    key, number = found
    return Intent(kind, key, head, {**detail, TRY: str(number)} if number else detail)


def _status_wanted(explanation: str, done: Done) -> bool:
    """The head is to carry `explanation` (module docstring, `status`)."""
    if explanation == done.status and not done.status_unknown:
        return False
    if not done.live:
        return True
    sent = done.status_writes - done.status_unsent
    return sent < STATUS_LIMIT and not (explanation == PENDING and done.status is not None)


def record_dispatch(
    view: View,
    chain: routes.Chain,
    head_sha: str,
    assessment: Assessment | None,
    *,
    now: datetime,
    light_seen: bool,
    done: Done | None = None,
) -> Intent | None:
    """The `ci_dispatch` a clean Review 1 record of `head_sha` starts (switch `records_decide`,
    docs/platform/pull-request-records.md, "What follows a record instead of a comment"): exactly the intent the
    planner's own transitions (`_transitions`) give for `assessment` with that clean Review 1, with its key and detail,
    so a pass of `prflow.shadow` that plans it later finds it recorded.

    It plans a dispatch only when all of this holds: the view is open, untied, of exactly `head_sha` and without a
    conflict; the head is the repository's own (a fork's or an unknown head is not: its workflow files would run with
    this repository's secrets); its route is ordinary and its branch is no long-lived branch of the chain; no run of a
    light check of the head was seen (`light_seen`: the light checks run already; a skipped run or one of another
    workflow, such as the canceller's, is none, `store.read_pull`); there is an assessment of exactly that head
    (without one the planner plans nothing either); and the planner's transitions want the dispatch - nothing while the
    assessment holds the pull request or its light checks are anything but `missing`. Otherwise None. `done`, what the
    hub recorded for the head, lets a pass plan the next start after a lost one (`Done.lost`), or the question `ci_lost`
    in its place once every attempt was lost, with the key a pass on fresh facts gives it; a record has none."""
    if view.tied or view.state != "open" or view.conflict or view.head_sha != head_sha or view.fork or light_seen:
        return None
    if view.fork is None or assessment is None or assessment.head_sha != head_sha:
        return None
    step = routes.classify(chain, head_ref=view.head_ref, base=view.base, fork=view.fork)
    if step.kind != "ordinary" or chain.is_long_lived(view.head_ref):
        return None
    found: list[Intent] = []

    def want(kind: IntentKind, head: str = view.head_sha, attempt: str = "", **detail: str) -> None:
        intent = _standing(view, recorded, now, kind, head, attempt=attempt, detail=detail)
        if intent is not None:
            found.append(intent)

    # the planner's transitions with the record's clean Review 1, as the records decide (`Done(records=True)`: the
    # marked start the hub carries out, `hub_starts`)
    recorded = Done(records=True) if done is None else done
    _transitions(view, replace(assessment, review1="clean"), step, done=recorded, now=now, want=want)
    # `_light` wants at most one of the two
    return next((i for i in found if i.kind == "ci_dispatch" or i.detail.get("reason") == "ci_lost"), None)


def cycle_attempt(view: View) -> str:
    """The attempt component of the open cycle (`View.cycle`): empty for the first cycle, so its keys stay those of a
    pull request that was never reopened."""
    return "" if view.cycle == 0 else f"cycle{view.cycle}"


def _returned(returns: int) -> str:
    """The attempt component of a head the branch returned to (`View.left`): empty for a head it never returned to, so
    the cancel of a head left once keeps the key it always had."""
    return "" if returns <= 0 else f"return{returns}"


def _transitions(
    view: View, assessment: Assessment, step: routes.Step, *, done: Done, now: datetime, want: _Want
) -> None:
    """The intents of an open pull request on a route whose assessment names its head."""
    if assessment.holds:
        due = done.last_transition != "draft_hold" or done.transition_shown
        if due and not view.draft and assessment.send_back is True:
            want("draft_hold", attempt=str(done.transitions), reason=",".join(sorted(assessment.holds)))
        return
    if view.conflict:
        if step.kind == "ordinary":
            want("conflict")
        return
    if assessment.unchanged:
        return
    if step.kind == "ordinary":
        _reviews_and_ci(view, assessment, done, now, want)
    if assessment.review1 != "clean" or assessment.review2_holds:
        return
    if assessment.light not in {"passed", "not_required"} or assessment.heavy_rows_open:
        return
    if view.draft:
        if assessment.ready_allowed and done.last_transition != "ready":
            want("ready", attempt=str(done.transitions))
    elif assessment.merge_allowed:
        want("merge_request", needs_person=str(step.needs_person).lower(), route=step.explanation)


def _reviews_and_ci(view: View, assessment: Assessment, done: Done, now: datetime, want: _Want) -> None:
    if assessment.review1 in {"missing", "invalid"}:
        want("review_1", attempt=assessment.review1)
        return
    if assessment.review1 == "defects":
        want("fix_review", attempt="review_1")
        return
    if assessment.light not in {"passed", "not_required"}:
        _light(view, assessment, done, now, want)
        return
    if assessment.heavy_rows_open:
        # the heavy runs start only now, and their rows make a new head: no Review 2 of this one (ADR-3478)
        if not view.fork:
            want("fix_checks", attempt=HEAVY_ROWS)
        return
    if assessment.review2 in {"missing", "invalid"}:
        want("review_2", attempt=assessment.review2)
    elif assessment.review2 == "defects":
        want("fix_review", attempt="review_2")


def _light(view: View, assessment: Assessment, done: Done, now: datetime, want: _Want) -> None:
    """The light checks of the head are not green: dispatch, recover, re-run, fix or ask (module docstring)."""
    if assessment.light == "unreadable":
        want("ask", attempt="light_unreadable", reason="light_unreadable")
        return
    if view.fork:
        return
    if assessment.light == "failed":
        _red(view, assessment, done, now, want)
        return
    if assessment.light != "missing" or light.platform_runs(view.repo):
        return  # the platform's own light checks start on the record (`light.PLATFORM`): no workflow to dispatch
    # while the records decide, a key and a mark of their own (module docstring); off, exactly the intents before
    attempt = f"{cycle_attempt(view)}{RECORDS if done.records else ''}"
    marked = {RECORDS: "true"} if done.records else {}
    kind: IntentKind | None = "ci_dispatch"
    if done.dispatched_at is not None:
        if now - done.dispatched_at < timedelta(seconds=CI_WAIT_SECONDS):
            return
        kind = None if done.recovered else "ci_recover"
        if light.manual_retry(view.repo):
            # no retry, since nothing ran: only on the proof of that, which facts from before the newest start are not
            if not done.records:
                kind = None
            elif assessment.proven_at is None or assessment.proven_at < done.dispatched_at + KNOWN_AFTER:
                return
            else:
                marked |= {NO_RUN: "true", PROVEN: assessment.proven_at.isoformat()}
    if kind is None or standing_key(view, view.head_sha, kind, attempt, done, marked=done.records) is None:
        # nothing helped, or every attempt of the start or the recovery was lost (`TRIES`): no other one follows
        want("ask", attempt=f"ci_lost{attempt}", reason="ci_lost", cycle=str(view.cycle))
    else:
        want(kind, attempt=attempt, cycle=str(view.cycle), **marked)


def _red(view: View, assessment: Assessment, done: Done, now: datetime, want: _Want) -> None:
    """A red light check: re-run once, then fix only once the re-run is red again or had its time (ADR-1467 §2); one
    that only its time limit ended is started once more first while the hub leads (`_restarted`), and that start is the
    head's one retry: still red after it, the head is fixed."""
    if _restarted(view, assessment, done, now, want):
        return
    retried = done.leads and done.restarted_at is not None
    if retried or light.manual_retry(view.repo) or light.platform_runs(view.repo):
        want("fix_checks")  # a check of the platform is no GitHub run to re-run (`light.PLATFORM`)
        return
    rerun = standing_key(view, view.head_sha, "ci_rerun", "", done, tries=RERUN_TRIES)
    if rerun is None:
        want("fix_checks")
        return
    if rerun not in done.keys:
        if not assessment.light_rerun_waits:
            if assessment.light_rerunnable:
                want("ci_rerun", **_named(assessment.light_reruns))
            else:
                want("fix_checks")
        return
    open_ = assessment.light_rerunnable or assessment.light_rerun_waits
    if done.rerun_at is None and open_:
        return
    waited = done.rerun_at is not None and now - done.rerun_at >= timedelta(seconds=RERUN_WAIT_SECONDS)
    if assessment.light_red_after_rerun or waited or not open_:
        want("fix_checks")


def _named(reruns: tuple[int, ...]) -> dict[str, str]:
    """The detail `RERUNS` of a re-run of the runs `reruns`, empty without one; none for more than `RERUNS_LIMIT`."""
    return {RERUNS: ",".join(map(str, reruns))} if len(reruns) <= RERUNS_LIMIT else {}


def _restarted(view: View, assessment: Assessment, done: Done, now: datetime, want: _Want) -> bool:
    """The second start of a light run that only its time limit ended (module docstring, `ci_recover`): planned once per
    head and open cycle, then waited for until `RERUN_WAIT_SECONDS` after it was carried out; False when it is not
    wanted, or had its time and the head is still red. A workflow that still ran then and was lost later gets a further
    one (`_lost_later`), which is waited for in the same way. While that one lacks only its proof, the head waits
    `CI_WAIT_SECONDS` longer for facts that give it; then it is fixed."""
    if not (done.leads and done.records and assessment.light_timed_out) or light.platform_runs(view.repo):
        return False
    attempt = f"{cycle_attempt(view)}{RECORDS}{TIME_LIMIT}"
    marked = {RECORDS: "true"}
    proven = _lost_later(assessment, done, now)
    if proven is not None:
        attempt, marked = f"{attempt}{RESTARTS}", {**marked, PROVEN: proven.isoformat()}
    key = standing_key(view, view.head_sha, "ci_recover", attempt, done, marked=True)
    if key is None:
        return False
    if key not in done.keys:
        want("ci_recover", attempt=attempt, cycle=str(view.cycle), reason=TIME_LIMIT, **marked)
        return True
    if done.restarted_at is None or proven is not None:
        return True  # recorded, not carried out yet
    return now < restart_end(done.restarted_at, done.restarts, first_loss=assessment.light_first_loss)


def restart_end(restarted_at: datetime, restarts: int, *, first_loss: bool) -> datetime:
    """Until when a red head waits for its newest second start, which the hub carried out at `restarted_at` as the one
    with the number `restarts` (`_restarted`): `CI_WAIT_SECONDS` longer while the further one is due but for its proof
    (`first_loss`: `Assessment.light_first_loss`). The coordinator waits as long (`coordinator.machine._second_end`)."""
    unproven = first_loss and restarts < RESTARTS
    return restarted_at + timedelta(seconds=RERUN_WAIT_SECONDS + (CI_WAIT_SECONDS if unproven else 0))


def _lost_later(assessment: Assessment, done: Done, now: datetime) -> datetime | None:
    """Until when the facts prove that only workflows without a second start were lost since the one the head had, so
    they get the further one; None where they do not, or the head had `RESTARTS` of them. Facts from before the first
    one showed its run name the workflow it started as lost for the first time as well, hence, for a run that shows
    late, the wait of `CI_WAIT_SECONDS` the recovery has (`_light`), and the proof until the end of that wait: a run
    that began in it is missing in facts that prove less, and the claim would accept the same ones (`live._proves`). A
    workflow whose start brought no run by then, as after one GitHub refused, gets the further one too: nothing ran."""
    proven, before = assessment.proven_at, done.restarted_at
    if not assessment.light_first_loss or before is None or done.restarts >= RESTARTS:
        return None
    waited = further_from(before)
    return proven if now >= waited and proven is not None and proven >= waited else None


def further_from(before: datetime) -> datetime:
    """Until when the facts of the further second start of a head must be proven, by the time `before` the hub carried
    out the one before it (`_lost_later`); the claim asks the same (`live._waited_out`)."""
    return before + timedelta(seconds=CI_WAIT_SECONDS)


class _Want(Protocol):
    """The signature of `want` in `plan`."""

    def __call__(self, kind: IntentKind, head: str = ..., attempt: str = ..., **detail: str) -> None: ...


def _bounded(wanted: list[Intent], budget: int, explanation: str) -> Plan:
    taken: list[Intent] = []
    deferred: list[Intent] = []
    left = budget
    for intent in wanted:
        if intent.kind in WRITES:
            if left <= 0:
                deferred.append(intent)
                continue
            left -= 1
        taken.append(intent)
    return Plan(tuple(taken), tuple(deferred), explanation)
