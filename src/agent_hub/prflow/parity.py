"""The parity comparison of ADR-1661 section 6 step 3: the recorded intents against what happened (pure: no read, no
write; `agent_hub.prflow.parity_store` reads the rows and records the result).

`judge` takes what the hub kept of one pull request (`History`) and gives its cases of a period, in both directions: a
recorded intent and what followed it, and something that happened without an intent. A case has one of four results:

- `agree`: an intent and its counterpart at the same head. The cause is `matched`, or `own_write` where the hub itself
  carried the intent out: that shows that the write happened, not that another path decided the same.
- `explained`: a difference the closed catalogue `EXPLAINED` names, each entry with the rule that intends it. The rows
  must prove the entry; a difference nobody can explain by them stays `unexplained`.
- `unexplained`: every other difference.
- `not_judged`: the hub keeps no fact that decides the case (`NOT_JUDGED`). It is never an agreement.

**What the planner covers** (`plan`, `routes`, `measured`). It plans for an open pull request at its current head, and
only once the head is assessed; while the head is held it plans nothing but the hold, and while it is in conflict
nothing but the base merge. The reviews, fixes, conflicts and starts belong to a pull request into the integration
branch (`History.route`). A release step gets Ready, hold and merge request alone, every other pull request nothing but
its cancels, a fork no run, and the pull request with the results of a measuring run nothing but its runs. The light
checks of a pull request no open task leads go on without a Review 1 while they are missing or red (`unled`, ADR-1921):
then it plans nothing but runs there, and its status names the light checks instead of the missing Review 1; once they
run or are green, it orders the Review 1 as for every other one. A cancel needs neither an assessment nor a route. In
the same pass as its intents the planner records how it sees the head (`status`), so the kept statuses say what it saw
and since when (`_views`). `PLANNED` says of every kind and status whether the planner plans the kind then.

**What a verdict rests on.** Each input has one place that every rule asks, and one that is not proven gives
`not_judged`, never `explained` nor `agree`:

- the light checks of a head at a time: `_light`, of each run by its latest attempt that had ended, of each workflow by
  the run made last (then by the ID, as `automerge.hubfacts.workflow_runs`). Whether the mirror proves them for the head
  is `_unread`: it does not while a reason is open that a delivery about the head was not applied (`History.unsettled`,
  `ghmirror.ci.UNHELD`), and then no case of its runs is judged. A green run whose further attempt had not ended yet may
  be going again (`UNSURE`).
- when a run was made: `Run.made`, which has no plain time (`Made`). The end of a run is no creation: one the mirror
  keeps no creation of may have been made at any time before its first kept end. So nobody takes it for made or not made
  by a time without saying what an unknown answer means, nor for the one made last (`_last`).
- what the mirror lacks of the light checks: such a begin, or an attempt between or before the kept ones (`_gaps`),
  which may have ended either way. Then the head showed one of several things (`_may_show`), a state began within a time
  (`Since`), and what depends on which one it was is not judged. A re-run is judged in each possible world of what it
  could select and what followed it (`_as_it_was`, `_agreed`), and beyond `WORLDS` of them not at all.
- whose a run was when a write could name it: `Run.named_by`, from when the intent was sent until it expired.
- the runs of one start: `_act`, all within one hour, also those that only may be of it.
- a job of the coordinator: `parity_waits.Standing`, with its head and since when it was given. Only the row that gives
  it is a fact (`History.jobs`); one that tells of it again is none. It is of one pull request of the task, decided once
  for all of them (`parity_waits._Whose`), or of none that is known (`Drive.unclear`).
- that the coordinator ordered the re-run: `parity_waits.gave`, from the begin of the runs that miss an attempt on. No
  wait explains one it ordered and nothing followed (`_not_rerun`).
- the merge: `Merge`. What the head showed and what the merge answers is asked for the time it happened by GitHub's
  word (`History.merged_at`); its day is the one the hub saw it on, since an earlier one may be compared already.

**The kinds**: when the planner records an intent, what carries it out, and what proves it.

- `review_1`: no valid Review 1 at the head; once per head and state. A review of that run (`hub.core_review`), or the
  coordinator's job for it. One the hub carried over from an earlier head (ADR-2930) is none: nobody gave it, so it is
  no agreement, and without an intent it is no case.
- `review_2`: as `review_1`, after a clean Review 1 and green light checks. It may follow the merge (ADR-1153).
- `fix_review`: a review with defects; `fix_checks`: a red light check after its re-run, or at once where the retries
  are a person's, and at once for missing rows of the heavy runs (ADR-3478); `conflict`: GitHub's conflict at the
  head. Each once per head (and review): the coordinator's job, for a conflict also an auto-fix order.
- `ci_dispatch`, `ci_recover`: no light run after a clean Review 1, or without one for a pull request no task leads,
  and still none after the first start; once per head and open cycle. A start dispatches every light workflow, so each
  needs a dispatched run of its own in the time of the intent, all within `LEFT_WITHIN` of the first one. A start the
  hub repeats after an answer that may pass (`refused:again`) sends only the workflows that lack one, so the runs since
  the claim of the first of those attempts count, but for a start marked `records` (`_since`), which leaves out every
  workflow that had a run of the head before it, the second one after a time limit every one that had passed or still
  ran, and the further one of a head also every one that had run more than once (`_ran`).
  A run whose event the mirror does not keep may be such a run or not, as may one without a kept begin: it proves no
  agreement and no difference (`event_not_kept`), and only a light workflow without any run says that the start did not
  follow whole.
- `ci_rerun`: a red light check; once per head. It asks for a second attempt of each light run that was red at its first
  one and that the intent names (`plan.RERUNS`), each by the ID of the run, and judges each on its own: what a late
  attempt of one leaves open says nothing of another that surely has none. Another red run, such as the failure of an
  older head or one a person cancelled, is not asked for; an attempt of it that followed belongs to the re-run, since
  the hub also takes one the triage named only at the claim. An intent from before the IDs were kept asks for every red
  run. Which ones it could select is decided when it was sent (`_selected`).
- `ci_cancel`: the pull request left the head, or was closed at it, with a branch of its own; on every route, once per
  departure. The light runs that went then, by their IDs, ended `cancelled` before the pull request returned to the
  head. One started later is none of them, nor a dispatched run, since the hub never cancels one (`run_starter`): the
  end of a dispatched run is no cancel of the pull request, with an intent or without. Of a run without a kept event
  nobody knows it (`event_not_kept`).
- `ready`, `draft_hold`: a finished draft, and a held pull request out of draft. The draft change at the head. The hub's
  own Ready (mode `hub`) is a recorded intent too. Several sessions may ask for one within seconds: what it carried out
  again for the same transition is the first one's case (`_again`).
- `merge_request`: a finished pull request out of draft; once per head. The merge of exactly the head, before a return
  to draft or a close. Who merged comes first: what a person did or ordered shows nothing of the handoff
  (`person_merge`), with an intent or without, and one of an unknown origin is not judged. Before both comes a merge
  while the light checks of the head were not green (`merged_not_green`, `_merge_checks`): it is always a case of its
  own on the day of the merge, however long before that its intent was recorded, and that intent then says nothing more
  (`merge_counted`). Where no row proves that they were green, the merge is not judged.
- `status`, `ask`, `ci_approve`: nothing is kept that answers them (`NO_FACT`).

**An intent.** One the hub tried to write itself is judged by what became of it. One it carried out (`done`) stands for
the first fact after it, and for the planner's own record of the same step. One that ended otherwise (`stale`, refused
or failed) never stands for a fact, whoever did the same afterwards: it is judged by its own outcome. A start whose
write was refused or failed is explained by the hub's own later start alone (`start_repeated`): one of the same head,
open cycle and reason that it carried out within the hour the first one could run, or, where nothing of the first one
was carried out (`REPEATS`) and the hub therefore plans it again, at any later time (`_given_again`). The case of that
later one says what followed it. A start somebody else gave explains nothing, since a permission the hub lacks would
never show as long as people start the checks by hand; it is no case of its own either. Every other
intent, a record of the planner nobody ran or one without a recorded end, stands for a remaining fact (`matched`). So a
write that failed for the hub but reached GitHub all the same shows as a difference, never as an agreement.

**What belongs together** is one notion for every kind:

- a `Stay` is a time the pull request was open at a head, with its real begin and end. A fact belongs to the stay that
  contains it (`_stay_of`). Between two stays it belongs to the earlier one, whose end the reader may have kept late; of
  a time GitHub gives, the nearer one within `CLOCKS`. So no job of the hub is ever moved across a return.
- an intent is `sent` at its claim, or its record, and everything it did or could name is judged by that time alone.
  It stands from then until the stay of that time ended (`_gone`), its step was undone
  or the planner recorded it again; a write the hub carried out within the hour it could run (`_window`).
- a run belongs to the step only where the writer's own rule lets the hub name it (`runs.own`, `runs.cancellable`): one
  of two pull requests is left alone (`run_shared`), and where the kept rows do not say whose it was, it decides nothing
  (`owner_not_kept`).

A fact stands for one intent at most, and only in that time. Only a job of the coordinator may come before its intent,
since both decide on their own: in the same stay, and after the state it answers began (`_begun`), less the time a pass
of the coordinator takes (`BEGAN`), whose rows have the time the pass began. A part of the state the rows do not show is
estimated, but never lifts the bound of one they do show. A review the hub
carried over explains one intent, by the same rule. The hub's own write and the planner's record of the same transition,
in one stay and with nothing undone between them, are one; a write that ended without being carried out stands only for
a record from before its claim, since the planner recorded a later one for a state the write knew nothing of. A part of
what an intent asks for is no agreement (`partly_followed`). A Ready, a hold or a merge at a time the planner's status
had come to refuse it answers no earlier intent (`_turned`): the hub's executor reads the same conditions right before
it merges, a Review 2 with defects among them also where Review 2 follows the merge
(`automerge.conditions.review2_holds`). An intent whose state
ended that way within the hour it could run, and never began again for longer than that, is explained (`state_ended`).
How long a state stood is the time of its period, whatever statuses lie in between (`_periods`).

**An order nothing answered** is judged by what the coordinator's rows say of the pull request at that time
(`parity_waits.together`). Each time its state stood (`_standing`), every period of at least a pass in which a
coordinator drove the pull request is judged, however late it began and whatever the ones before it say. Nobody decided
the step where there is none (`no_coordinator`). It is explained where in each of them a reason that by the
coordinator's own code forbids the order stood without a gap from at most a pass after its begin to its end
(`coordinator_waited`); it stays a difference where the rows name none for a part of one. A Review 2 is owed past
the merge (ADR-1153): neither the merge nor a wait that stood until then explains one nobody gave (`_over`, `_waits`).
Only a Review 2 of the head the coordinator had given before the planner recorded the step, and that a session still had
then, does (`ordered_before`).
A re-run the hub does not send itself is the coordinator's order as well, so one nothing followed is judged the same.

**The states**: since when the planner orders a step, until when, and what it waits for beyond the state.

- `review_1`: since the pull request is at the head without a valid Review 1, or since the last invalid one, until the
  next Review 1; no wait. An invalid review is a missing one to the planner, so it never records the step again.
- `fix_review`: since the review with defects, one of Review 2 as well not before the clean Review 1 and the green light
  checks, until the next review of that run; no wait.
- `review_2`: since the last of the clean Review 1, the green light checks and the rows of the heavy runs (and an
  invalid Review 2), until the next Review 2, also past the merge; no wait.
- `fix_checks`: since the last of the clean Review 1, the red light check and the recorded retry, until the next light
  run. It waits `RERUN_WAIT_SECONDS` after every retry, whether or not the retry is red again already: no assessor sets
  `Assessment.light_red_after_rerun`. After the first second start of a head it may wait `CI_WAIT_SECONDS` longer
  (`_waited`). Where the retries are a person's there is no retry and no wait. For missing rows
  of the heavy runs it is a step of its own (`_for_rows`): since the last of the clean Review 1 and the green light
  checks while the planner's status names the rows, without a retry and a wait.
- `conflict`: since GitHub reported the conflict until it reported none; no wait.
- `ci_dispatch`: since the clean Review 1 without a light run until the first one; `ci_recover` waits `CI_WAIT_SECONDS`
  after it.
- `ci_rerun`: since the red light check until the next light run. A red job makes the check red while its run still
  goes; the hub's re-run then waits for the first attempts still going (`runs.going`) and takes each that ended red and
  that the triage names then.
- `ci_cancel`: since the pull request left the head, or ended at it, until it is back; no wait.
- `ready`, `merge_request`: since the last thing the planner's status waited for (`LIFTS`) until the draft change or the
  merge; no wait. `draft_hold`: since the held pull request left draft until it is back in it. The planner plans it
  only where the pull request is to go back for the hold (`Assessment.send_back`), which no row keeps: so a return to
  draft at a held head without an intent is not judged (`send_back_not_kept`), whatever the status refused before.

Each planner's pass may see a state up to `PASS` late, so a state that lasted less proves nothing: neither a step
without an intent, nor an intent recorded in the next stay for an order given in the last pass of the one before, or
while the planner had no assessment of the head until that one ended (`_assessed`).

**A fact without an intent** is `unexplained` only where the kept rows show that the planner had to record one
(`_missing`): a status in which it plans the step (`PLANNED`) stood for at least one pass of the time the step can
answer (`_state`). A Ready, a return to draft or a merge is one as well where the planner's status refused it: another
path then did what the planner decided against. What the planner does not cover is `explained` where a kept row proves
it, and everything else is `not_judged`.

A case belongs to the period its intent was recorded in, or, without an intent, the period of the fact; the counterpart
may lie outside it. Each intent is a case, but a start recorded before the review records decided, beside the one
recorded since that was followed. Without an intent, a stay at a head has at most one case of each attempt of an order
(`_attempt`), whose job is often given again, and there is one for each start, re-run, departure and transition.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from itertools import product
from math import prod
from typing import NamedTuple

from agent_hub.automerge.rules import checks
from agent_hub.coordinator import machine

from . import parity_waits
from .parity_waits import Drive
from .plan import CI_WAIT_SECONDS, HEAVY_ROWS, NO_CHANGE, PENDING, PROVEN, RERUN_WAIT_SECONDS, RERUNS, TIME_LIMIT
from .runs import CLOCKS as CLAIM_CLOCKS
from .runs import RED

AGREE, EXPLAINED_RESULT, UNEXPLAINED, NOT_JUDGED_RESULT = "agree", "explained", "unexplained", "not_judged"
RESULTS = (AGREE, EXPLAINED_RESULT, UNEXPLAINED, NOT_JUDGED_RESULT)
MATCHED, OWN_WRITE = "matched", "own_write"
ADR = "ADR-1661"

EXPLAINED: Mapping[str, tuple[str, str]] = {
    "head_left": (
        f"{ADR} step 5",
        "The pull request left the head, ended, or returned to draft before its merge, within the hour an intent can"
        " still run: a write for another state is stale and never sent. The merge ends no Review 2 (ADR-1153).",
    ),
    "stale": (
        f"{ADR} step 5",
        "The hub's own revalidation right before the write found that the intent no longer held.",
    ),
    "state_ended": (
        f"{ADR} step 5",
        "The planner's status turned to one that refuses the step within the hour the intent could still run, and never"
        " allowed it again for as long: a write for another state is stale and never sent.",
    ),
    "hold_recorded": (
        f"{ADR}, addendum on the draft hold",
        "The planner's draft hold is a record alone: the hub never returns a pull request to draft for it, and the hold"
        " still keeps it from every Ready and merge of the hub.",
    ),
    "nothing_to_cancel": (
        f"{ADR} step 5",
        "No light run of the head was going when the cancel was recorded: a cancellation names only runs that go.",
    ),
    "run_starter": (
        f"{ADR} step 5",
        "Only dispatched light runs of the head were going: the hub never cancels a run whose starter it cannot know.",
    ),
    "run_shared": (
        f"{ADR} step 5",
        "The light runs a cancel or a re-run would name belong to another pull request as well, by their link or"
        " branch: the hub leaves such a run alone.",
    ),
    "start_repeated": (
        f"{ADR} step 5",
        "The hub's own start was refused or failed, and the hub itself carried out a later one of the same head, open"
        " cycle and reason: within the hour the first one could still run, or at any time where nothing of it was"
        " carried out. A start somebody else gave explains none.",
    ),
    "coordinator_waited": (
        "ADR-1417 section 3",
        "The coordinator's kept rows show a wait, an open conflict job or a question to a person that by its own rules"
        " forbids this order of the head, all the time it drove the pull request while the state of the order stood.",
    ),
    "ordered_before": (
        "ADR-1417 section 3",
        "The coordinator had given its Review 2 of the head before the planner recorded the step, and a session still"
        " had that job then: the order was given, whatever came of it after the merge.",
    ),
    "review_carried": (
        "ADR-2930 section 12",
        "The hub carried the review of an earlier head over to this one after the intent: the head needs no new one.",
    ),
    "release_step": (
        f"{ADR} section 5",
        "A branch of the release chain: the planner orders no review and no fix of it, and writes nothing to its runs.",
    ),
    "off_route": (
        f"{ADR} section 4",
        "The planner recorded that the pull request is on no route of the chain, such as a stacked one: it plans no"
        " step of it but the cancel of its runs.",
    ),
    "fork_head": (
        f"{ADR} section 5",
        "The head is a fork's: the planner starts, re-runs and cancels no run of it and orders no fix of its checks.",
    ),
    "measured_pull": (
        "ADR-2852",
        "The pull request holds the results of a measuring run: the planner keeps nothing of it but its light checks.",
    ),
    "light_not_green": (
        f"{ADR} section 5",
        "A Review 2 before the light checks were green, which its runs and the planner's status show: the planner"
        " orders it only after them.",
    ),
    "needs_person": (
        f"{ADR} section 5",
        "A release step: its merge request is recorded for a person and never enters the queue by itself.",
    ),
    "person_retry": (
        "ADR-1467 section 2",
        "A repository whose retries are a person's: the planner starts nothing there once a light check has a run.",
    ),
    "person_draft": (
        f"{ADR} section 5",
        "A person returned the pull request to draft: a person may always restrict, and the planner plans no such act.",
    ),
    "person_ready": (
        "ADR-1298",
        "A person's own Ready on GitHub is a person's step, which the planner does not plan.",
    ),
    "person_merge": (
        "ADR-1660 section 2",
        "A person merged, asked for the merge or gave the order for it: the planner reads no person's request.",
    ),
}
"""The differences that are intended, each with the rule that intends it and one sentence (module docstring)."""
NOT_JUDGED: Mapping[str, str] = {
    "no_counterpart": "Nothing but the planner writes this status, so there is nothing to compare it with.",
    "reason_not_kept": "No kept row says why the coordinator asked a person, or which of two waits one reason named.",
    "approver_not_kept": "The mirror does not keep whether and by whom a held run was approved.",
    "mirror_not_current": "The mirror of GitHub is off, behind, without the repository or did not apply a delivery"
    " about the head: its runs or actors are not known.",
    "no_light_workflows": "The hub knows no light workflow of the repository.",
    "no_coordinator": "No coordinator drove the pull request for a pass while the state stood: nobody decided it.",
    "jobs_cut": "No row that was read says whether a coordinator drove it then, or of which pull request of the task"
    " the job was.",
    "planner_silent": "The planner had recorded no status of the head by then, so nothing says that it saw it.",
    "planner_waited": "The planner's statuses of the head are none in which it plans the step, or they decide nothing.",
    "route_not_kept": "The hub does not keep the route the pull request had then, or whether its head is a fork's.",
    "state_not_kept": "No kept row shows that the state the step answers stood at the head.",
    "recorded_once": "The planner had recorded the step for the head already, and records it only once.",
    "came_late": "What decides ended only after the pull request had left the head; the hub keeps no begin of it.",
    "between_passes": "The state lasted less than one pass of the planner, which may never have seen it.",
    "canceller_not_kept": "A run of the current head was cancelled; the mirror does not keep by whom or why.",
    "owner_not_kept": "The mirror does not keep whose the run was then: it lacks the branch, or another pull request"
    " had the same branch or commit and may have been open; the hub leaves a shared run alone.",
    "starter_not_kept": "The mirror does not keep who started or re-ran a run, and no kept row says the hub had to.",
    "event_not_kept": "The mirror does not keep the event of a run, so nobody knows whether it was dispatched.",
    "send_back_not_kept": "No row keeps whether the held pull request was to go back (`Assessment.send_back`).",
    "actor_not_kept": "The mirror is current, but no event it keeps names who did it.",
    "merge_counted": "The merge that followed was not green: it is a case of its own, on the day of the merge.",
    "seen_later": "Compared again, the day lost a difference only by what the hub kept after the first comparison.",
}
"""Why a case is not judged (module docstring)."""
NO_FACT: Mapping[str, str] = {
    "status": "no_counterpart",
    "ask": "reason_not_kept",
    "ci_approve": "approver_not_kept",
}
"""The kinds the hub keeps no fact for, with their cause of `NOT_JUDGED`."""
NOTHING_FOLLOWED, PARTLY_FOLLOWED = "nothing_followed", "partly_followed"
NO_INTENT, WRITE_FAILED = "no_intent", "write_failed"
MERGED_NOT_GREEN = "merged_not_green"
STALE, FAILED = (EXPLAINED_RESULT, "stale"), (UNEXPLAINED, WRITE_FAILED)
HOLD_RECORDED = (EXPLAINED_RESULT, "hold_recorded")
UNEXPLAINED_CAUSES = (NOTHING_FOLLOWED, PARTLY_FOLLOWED, NO_INTENT, WRITE_FAILED, MERGED_NOT_GREEN)
"""An intent nothing followed, or only a part of what it asks for, a fact no intent was recorded for, an intent whose
write was refused or failed, and a merge of a head whose light checks were not green, whoever merged it."""

ORDERS = ("review_1", "review_2", "fix_review", "fix_checks", "conflict")
STARTS = ("ci_dispatch", "ci_recover")
RUN_KINDS = (*STARTS, "ci_rerun", "ci_cancel")
"""The kinds judged by the workflow runs of the mirror."""
RELEASE_KINDS = ("ready", "draft_hold", "merge_request")
"""The kinds the planner plans for a release step as well."""
KINDS = (*ORDERS, *RUN_KINDS, *RELEASE_KINDS, *NO_FACT)
"""Every kind the planner records (`plan.IntentKind`; a test keeps both equal)."""
EVER = parity_waits.EVER
"""A time before every kept row."""
LEFT_WITHIN = timedelta(hours=1)
"""How long an intent can still run (`store.LIVE_WINDOW`; a test keeps both equal)."""
PASS = timedelta(seconds=60)
"""One pass of the planner (`jobs.SWEEP_INTERVAL_SECONDS`; a test keeps both equal)."""
CLOCKS = timedelta(seconds=60)
"""How far GitHub's time of a run and the reader's time of a change may lie apart."""
BEGAN = timedelta(seconds=60)
"""How long before what it answers a job of the coordinator may be dated: its row has the time its pass began, which
takes at most about its interval (`parity_waits.PASS` is twice that: a wait begins up to a pass late as well)."""
RERUN_WAIT = timedelta(seconds=RERUN_WAIT_SECONDS)
"""How long the planner waits for a re-run before it orders the fix."""
PROOF_WAIT = timedelta(seconds=CI_WAIT_SECONDS)
"""How much longer it may wait after the first second start of a head (`_waited`)."""
OFF_ROUTE = ("not_a_route_of_the_chain", "back_merge_of_long_lived_branch")
"""The statuses of a pull request the planner sees on no route (`routes.classify`; a test keeps them equal)."""
PASSED = (
    *("waits_for", "earlier_open", "not_admin", "summary_missing", "ready_allowed", "ready_refused"),
    *("merge_allowed", "merge_refused"),
)
"""The statuses of a head with a clean Review 1, green light checks and the rows of its heavy runs that no Review 2
holds: it is clean, or it follows the merge (ADR-1153) and may be missing."""
STATUSES = (
    *("held", "conflict", NO_CHANGE, "review1_missing", "review1_invalid", "review1_defects"),
    *("light_missing", "light_pending", "light_failed", "light_unreadable", HEAVY_ROWS),
    *("review2_missing", "review2_invalid", "review2_defects", *PASSED, "release_needs_person"),
)
"""Every status the planner records of a head it assessed on a route (`plan._explain`; a test keeps both equal); `held`
stands for each `held:<reasons>`. Every other text, `UNDECIDED` first of all, decides nothing."""
UNDECIDED = (PENDING, *OFF_ROUTE)
PLANS, BY_STATE, FORBIDS, NOTHING = "plans", "by_state", "forbids", "nothing"


def _planned(plans: Iterable[str], by_state: Iterable[str] = (), nothing: Iterable[str] = UNDECIDED) -> dict[str, str]:
    given = {**dict.fromkeys(by_state, BY_STATE), **dict.fromkeys(plans, PLANS)}
    return {**dict.fromkeys(STATUSES, FORBIDS), **given, **dict.fromkeys(nothing, NOTHING)}


PLANNED: Mapping[str, Mapping[str, str]] = {
    "review_1": _planned(("review1_missing", "review1_invalid")),
    "review_2": _planned(("review2_missing", "review2_invalid"), PASSED),
    "fix_review": _planned(("review1_defects", "review2_defects")),
    "fix_checks": _planned((HEAVY_ROWS,), ("light_failed",)),
    "conflict": _planned(("conflict",)),
    "ci_dispatch": _planned(("light_missing",)),
    "ci_recover": _planned((), ("light_missing", "light_failed")),
    "ci_rerun": _planned((), ("light_failed",)),
    # whatever the status is; only a release step, whose branch is one of the chain, gets none
    "ci_cancel": _planned((*(s for s in STATUSES if s != "release_needs_person"), *UNDECIDED), nothing=()),
    "ready": _planned(("ready_allowed",)),
    "draft_hold": _planned((), ("held",)),
    "merge_request": _planned(("merge_allowed",), ("release_needs_person",)),
}
"""What each status says of each kind (`plan._transitions`; a test derives the same from `plan.plan`): the planner
`PLANS` it, as far as it had not recorded it before; it plans it where the kept rows show the state the step answers
(`BY_STATE`); it `FORBIDS` it; or the status decides `NOTHING`."""
READIED = ("merge_allowed", "merge_refused", "release_needs_person")
"""The statuses that say no more of a Ready than that the pull request has left draft."""
REVIEWED_1, REVIEWED_2, RAN, JUDGED = "review_1", "review_2", "run", "mergeable"
PERSON, EARLIER = "waits_for", "earlier_open"
"""The two holds of `History.lifted`, each named as the status it causes."""
LIFTS: Mapping[str, tuple[str, ...]] = {
    "held": (REVIEWED_1,),
    "conflict": (JUDGED,),
    **dict.fromkeys((NO_CHANGE, "review1_missing", "review1_invalid", "review1_defects"), (REVIEWED_1,)),
    **dict.fromkeys(("light_missing", "light_pending", "light_failed", "light_unreadable"), (RAN,)),
    **dict.fromkeys(("review2_missing", "review2_invalid", "review2_defects"), (REVIEWED_2,)),
    PERSON: (PERSON,),
    EARLIER: (EARLIER,),
    **dict.fromkeys((HEAVY_ROWS, "not_admin", "summary_missing"), ()),
}
"""What can end a status beside a move of the head, a reopening and a draft change, which can end each: a review of a
run (a person's hold ends with a Review 1 record, `review_columns.released`), the end of a light run, GitHub's word on
a conflict, or the end of the hold it names (`History.lifted`), never of the other one, which may end while this one
goes on. Nothing kept says when `HEAVY_ROWS`,
`not_admin` or `summary_missing` ended; the first ends by itself once the rows are there, so a Ready or a merge after
it is never judged, nor one after a status of the light checks where no light run is kept (`_changed`). Every other
status may end with each of them."""
ACTOR_WITHIN = timedelta(minutes=10)
"""How far GitHub's event and the change the reader kept may lie apart to be the same act (`facts.SHOWN_WITHIN`)."""


@dataclass(frozen=True)
class Intent:
    """A recorded intent and the outcomes of its run. Only this class reads `recorded`: what an intent did, and what it
    could do it to, is a question of when it was `sent`; how long it can run, of when it `expires`; and its case has the
    time of its record (`case`). A test keeps it so."""

    kind: str
    head: str
    recorded: datetime
    mode: str = "shadow"
    detail: Mapping[str, str] = field(default_factory=dict)
    outcomes: frozenset[str] = frozenset()
    claimed: datetime | None = None
    """When the hub claimed the write, right before it sent it; None where it never did."""

    @property
    def sent(self) -> datetime:
        """When it was really sent, and so decided what it does: the claim of the hub's own write, which looks at
        everything anew (`live`), up to an hour after the record; for every other intent the record."""
        return self.claimed or self.recorded

    @property
    def expires(self) -> datetime:
        """Until when it can still run: the hour counts from the record, whenever it is claimed."""
        return self.recorded + LEFT_WITHIN

    def recorded_by(self, at: datetime) -> bool:
        return self.recorded <= at

    @property
    def lost(self) -> str | None:
        """The code its write ended with where it was refused or failed (`failed`, `refused:<code>`)."""
        return max((o for o in self.outcomes if o == "failed" or o.startswith("refused:")), default=None)

    def case(self, result: str, cause: str) -> Case:
        return Case(self.kind, self.head, self.recorded, result, cause, self.lost if cause == WRITE_FAILED else None)


class Made(NamedTuple):
    """When a run was made: after `after` and at the latest at `by`, both the same where the mirror keeps it. It has no
    plain time, so whoever asks has to say what an unknown one means."""

    after: datetime
    by: datetime

    @property
    def known(self) -> datetime | None:
        return self.by if self.after == self.by else None

    def until(self, at: datetime) -> bool | None:
        """It was made by `at`; None where nobody knows it."""
        return True if self.by <= at else None if self.known is None else False


@dataclass(frozen=True)
class Run:
    """One attempt of a workflow run; `ended` is the time of its newest state."""

    head: str
    id: int
    attempt: int
    file: str
    status: str
    conclusion: str | None
    dispatched: bool | None
    """A `workflow_dispatch` started it; None while the mirror does not keep its event, so nobody knows its origin."""
    created_at: datetime | None
    """What the mirror keeps of its begin: only `made` reads it, and `_alike` gives it to every attempt of the run."""
    ended: datetime
    rerunnable: bool | None = True
    """The hub's re-run may name the run (`runs.own`); None while the kept rows do not say it."""
    cancellable: bool | None = True
    """The hub's cancel may name it (`runs.cancellable`); None while the kept rows do not say it."""
    written: datetime = EVER
    """When the mirror wrote its newest state."""
    named: tuple[tuple[str, datetime, bool | None], ...] = ()
    """The same for each re-run and cancel of the head, by its kind and when it was sent: other pull requests of its
    branch come and go."""
    there: datetime | None = None
    """By when the run was surely there: the first end of its kept attempts (`_alike`; None: its own)."""

    @property
    def made(self) -> Made:
        """When the run was made, the same for each of its attempts."""
        if self.created_at is not None:
            return Made(self.created_at, self.created_at)
        return Made(EVER, self.there or self.ended)

    def named_by(self, intent: Intent) -> bool | None:
        """The re-run or cancel `intent` may name the run."""
        always = self.rerunnable if intent.kind == "ci_rerun" else self.cancellable
        return next((own for kind, at, own in self.named if (kind, at) == (intent.kind, intent.sent)), always)


@dataclass(frozen=True)
class Review:
    """A review of a run at a head; `carried`: the hub carried it over from an earlier head (ADR-2930)."""

    run: int
    head: str
    at: datetime
    result: str = "no_defect"
    """`no_defect`, `defects` or `invalid` (`hub.core_review.result`)."""
    carried: bool = False

    @property
    def clean(self) -> bool:
        return self.result == "no_defect"


@dataclass(frozen=True)
class Change:
    """A change of the pull request the reader kept: `head` (`old`, `new`), `draft` (`new` `true` or `false`),
    `mergeable` (`new` `clean` or `conflict`), `closed`, `merged` or `reopened`."""

    kind: str
    at: datetime
    old: str | None = None
    new: str | None = None


@dataclass(frozen=True)
class History:
    """What the hub kept of one pull request."""

    head: str
    intents: tuple[Intent, ...] = ()
    changes: tuple[Change, ...] = ()
    reviews: tuple[Review, ...] = ()
    jobs: tuple[tuple[str, str, datetime], ...] = ()
    """The kind of intent, the head and the time of each job of the coordinator and each auto-fix order."""
    drives: tuple[Drive, ...] = ()
    """What the coordinator of each task of the pull request did with it."""
    runs: tuple[Run, ...] | None = None
    """The runs of the light workflows; None while the mirror does not say them."""
    light: tuple[str, ...] = ()
    """The paths of the repository's light workflows, each of which a start dispatches; empty: the hub knows none."""
    route: str | None = "ordinary"
    """The planner's route of the pull request as it is now (`routes.classify`): `ordinary`, `release` or `off_route`;
    None while the chain of the repository or the origin of the head is not known."""
    fork: bool = False
    chain_branch: bool = False
    """The head branch is the repository's own and one of its release chain (`routes.Chain.is_long_lived`)."""
    measured: bool = False
    """The current head holds the results of a measuring run (`measured`)."""
    person_retries: bool = False
    """The retries of the repository are a person's (`light.manual_retry`)."""
    platform_runs: bool = False
    """The platform runs the light checks of the repository itself (`light.platform_runs`): no run of them is kept."""
    unsettled: frozenset[str] = frozenset()
    """The heads whose runs the mirror does not prove: a delivery about them was not applied (`ghmirror.ci.UNHELD`)."""
    elsewhere: frozenset[str] = frozenset()
    """The heads with a light run left out of `runs` since it names other pull requests alone."""
    actors: tuple[tuple[bool, datetime, str | None], ...] | None = None
    """GitHub's events into draft (True) and out of it, each with its time and login; None while the mirror does not say
    them, which leaves `merged_by` unknown as well."""
    merged_by: str | None = None
    merged_at: datetime | None = None
    """When it was merged by GitHub's time; the kept change has the time the hub saw it."""
    requests: tuple[tuple[str, str], ...] = ()
    """The origin and the head of each merge request of the executor that merged."""
    updated: datetime = EVER
    """When GitHub last changed the pull request."""
    lifted: tuple[tuple[str, datetime], ...] = ()
    """The holds that ended, each with when: a wait for a person (`PERSON`), and the last of the earlier pull requests
    its text names (`EARLIER`), none while one of them is open."""


@dataclass(frozen=True)
class Case:
    kind: str
    head: str
    at: datetime
    result: str
    cause: str
    outcome: str | None = field(default=None, compare=False)
    """The code the hub's own write ended with, where that is the difference (`Intent.lost`)."""
    event: datetime | None = field(default=None, compare=False)
    """When the hub saw the merge an intent is judged by, which is a case of its own at that time as long as it is a
    difference: the same event in every comparison, of whatever day (`judge_again`)."""


class Stay(NamedTuple):
    """A time the pull request was open at a head: since when (`EVER`: since before every kept change) and until when
    (None: it still is)."""

    since: datetime
    until: datetime | None


def head_at(history: History, at: datetime) -> str:
    """The head the pull request had at `at`."""
    moves = [change for change in history.changes if change.kind == "head"]
    later = next((move for move in moves if move.at > at), None)
    return history.head if later is None else later.old or history.head


def _came(history: History, head: str, at: datetime) -> datetime:
    """Since when the pull request was at `head` at `at`, open or not; `EVER` where no kept change says it."""
    moves = [c.at for c in history.changes if c.kind == "head" and c.new == head and c.at <= at]
    return max(moves, default=EVER)


def _left(history: History, head: str, after: datetime) -> datetime | None:
    """When the pull request left `head`, or ended at it, after `after`; `after` when it was no longer at it."""
    if head_at(history, after) != head or _ended(history, after):
        return after
    ends = [c.at for c in history.changes if c.at > after and c.kind in ("head", "closed", "merged")]
    return min(ends, default=None)


def _ended(history: History, at: datetime) -> bool:
    """The pull request was closed or merged at `at`."""
    states = [c for c in history.changes if c.kind in ("closed", "merged", "reopened") and c.at <= at]
    return bool(states) and states[-1].kind != "reopened"


def _stays(history: History, head: str) -> list[Stay]:
    """Every time the pull request was open at `head` that the kept changes know, in their order."""
    found: list[Stay] = []
    for since in (EVER, *(c.at for c in history.changes if c.kind in ("head", "reopened"))):
        left = _left(history, head, since)
        if left != since and (not found or (found[-1].until is not None and found[-1].until <= since)):
            found.append(Stay(since, left))
    return found


def _stay(history: History, head: str, at: datetime) -> Stay | None:
    """The newest stay at `head` that began by `at`; None when the kept changes know none."""
    return next((stay for stay in reversed(_stays(history, head)) if stay.since <= at), None)


def _stay_of(history: History, head: str, at: datetime, *, github: bool = False) -> Stay | None:
    """The stay at `head` a fact at `at` belongs to: the one that contains it. One between two stays belongs to the
    earlier one, whose end the reader may have kept late; but `github`, one whose time GitHub gives, to the nearer one,
    as far as the clocks may lie apart. One before every stay belongs to the first one within the clocks."""
    stay = _stay(history, head, at)
    if stay is not None and (stay.until is None or at < stay.until):
        return stay
    after = next((s for s in _stays(history, head) if at < s.since <= at + CLOCKS), None)
    if stay is None or stay.until is None or after is None:
        return stay or after
    return after if github and after.since - at < at - stay.until else stay


def _gone(history: History, intent: Intent) -> datetime | None:
    """Until when a fact can belong to the stay `intent` was sent in: for as long after its end as the clocks may lie
    apart, but never past the return to the head."""
    left = _left(history, intent.head, intent.sent)
    if left is None:
        return None
    return _first(left + CLOCKS, *(stay.since for stay in _stays(history, intent.head) if stay.since > left))


def _window(
    history: History, intent: Intent, others: Iterable[Intent], undone: Iterable[datetime] = ()
) -> tuple[datetime, datetime | None]:
    """The time in which a fact can stand for `intent`: since its claim or record, as far as the clocks tell, until its
    stay ended (`_gone`), its step was `undone` or the next of the `others` was recorded; for a write the hub carried
    out, also only within the hour it could run."""
    ends = [at for at in (*undone, *(other.sent for other in others)) if at > intent.sent]
    hour = intent.expires + CLOCKS if _done(intent) else None
    return intent.sent - CLOCKS, _first(_gone(history, intent), hour, *ends)


def _human(login: str | None) -> bool:
    return login is not None and not login.endswith("[bot]")


def _done(intent: Intent) -> bool:
    return "done" in intent.outcomes


def _lost(intent: Intent) -> tuple[str, str] | None:
    """The result of an intent whose write by the hub ended without being carried out; None for every other one."""
    if _done(intent):
        return None
    if intent.lost is not None:
        return FAILED
    return STALE if "stale" in intent.outcomes else None


def _over(history: History, intent: Intent) -> datetime | None:
    """When the pull request left the head of `intent` or ended (`_left`), so nobody owes its step any more. The merge
    ends no Review 2, which may follow it (ADR-1153)."""
    left = _left(history, intent.head, intent.sent)
    return None if left is not None and intent.kind == "review_2" and _merged_at(history, intent.head, left) else left


def _merged_at(history: History, head: str, at: datetime) -> bool:
    """The pull request was merged at `head` by `at`."""
    states = [c.kind for c in history.changes if c.kind in ("closed", "merged", "reopened") and c.at <= at]
    return states[-1:] == ["merged"] and head_at(history, at) == head


def _unfollowed(history: History, intent: Intent, undone: Iterable[datetime] = ()) -> tuple[str, str]:
    """The result of an intent nothing followed, as far as every kind shares it; `undone`: when its step was undone."""
    lost = _lost(intent)
    if lost is not None:
        return lost
    left = _first(_over(history, intent), *(at for at in undone if at > intent.sent))
    if left is not None and left <= intent.expires:
        return EXPLAINED_RESULT, "head_left"
    if not _done(intent) and _lapsed(history, intent):
        return EXPLAINED_RESULT, "state_ended"
    return UNEXPLAINED, NOTHING_FOLLOWED


def _later(history: History, intent: Intent, before: datetime | None = None) -> list[Period]:
    """The periods (`_periods`) in which the planner's statuses of the head since `intent`, and `before` a time, refuse
    its step (`FORBIDS`) or allow it (`PLANS`). One that says no more than that the pull request left draft refuses no
    Ready. A fix of a red light check and one for the rows of the heavy runs are two steps (`_for_rows`)."""
    fix = intent.kind == "fix_checks"
    rows = fix and _for_rows(history, intent.head, intent.sent)

    def says(text: str) -> str | None:
        verdict = _verdict(text, intent.kind)
        if verdict == NOTHING or (intent.kind == "ready" and text in READIED):
            return None
        return FORBIDS if verdict == FORBIDS or (fix and (text == HEAVY_ROWS) != rows) else PLANS

    views = [view for view in _views(history, intent.head) if view[0] > intent.sent]
    return _periods([view for view in views if before is None or view[0] < before], says)


def _lapsed(history: History, intent: Intent) -> bool:
    """The state of `intent` ended within the hour it could run, and the step was never allowed again for longer than
    that until the next status that refuses it or the departure from the head."""
    later = _later(history, intent)
    first = next((period.since for period in later if period.says == FORBIDS), None)
    if first is None or first > intent.expires:
        return False
    left = _over(history, intent)
    again = [(p.since, _first(p.until, left)) for p in later if p.says != FORBIDS and p.since > first]
    return all(end is not None and end - at <= LEFT_WITHIN for at, end in again)


def _turned(history: History, intent: Intent, at: datetime) -> str | None:
    """Whether what happened at `at` can still answer `intent`: None where the planner's newest status since the intent
    does not refuse the step; `FORBIDS` where they had for a pass; `between_passes` where nothing says so for a pass."""
    later = _later(history, intent, at)
    if not later or later[-1].says != FORBIDS:
        return None
    last = later[-1]
    stood = last.shown is None or last.shown >= at
    changed = _changed(history, intent.kind, intent.head, at)
    return FORBIDS if stood and at - max(last.since, changed) >= PASS else "between_passes"


def _changed(history: History, kind: str, head: str, at: datetime) -> datetime:
    """When something last happened to `head` before `at` that can have ended the planner's status of it then (`LIFTS`)
    and so begun the state of the step `kind`: at any time for the rows of the heavy runs, whose end nobody keeps, and
    for a status of the light checks where no light run is kept, or an attempt that may have ended right before is not;
    `EVER` when nothing did. The planner may not have seen
    it for a pass, nor the hub the end of a run, whose time is GitHub's, for as long as the clocks lie apart."""
    views = _views(history, head)
    # the last one that says something, also where the head has had no assessment since
    said = next((text for since, _, text in reversed(views) if since < at and text not in UNDECIDED), "")
    ran = RAN in LIFTS.get(said, ()) and (
        history.platform_runs or _unread(history, head) is not None or _lacks_end(history, head, at)
    )
    if kind != "draft_hold" and (ran or said == HEAVY_ROWS):
        return at - timedelta(microseconds=1)
    times = [c.at for c in history.changes if c.kind in ("head", "reopened", "draft")]
    ends = [(c.at, JUDGED) for c in history.changes if c.kind == "mergeable"]
    ends += [(review.at, f"review_{review.run}") for review in history.reviews if review.head == head]
    ends += [(run.ended, RAN) for run in history.runs or () if run.head == head]
    ends += [(when, hold) for hold, when in history.lifted]
    for when, what in ends:
        text = next((text for since, _, text in reversed(views) if since <= when), "")
        if when < at and what in LIFTS.get(_named(text), (what,)):
            times.append(min(when + CLOCKS, at - timedelta(microseconds=1)) if what == RAN else when)
    return max((when for when in times if when < at), default=EVER)


def _lacks_end(history: History, head: str, at: datetime) -> bool:
    """An attempt of a light run of `head` the mirror lacks may have ended so shortly before `at` that no pass of the
    planner saw it."""
    gaps = [gap for own in _tries(run for run in history.runs or () if run.head == head).values() for gap in _gaps(own)]
    return any((one is None or one.ended < at) and run.ended > at - PASS - CLOCKS for one, run in gaps)


def _first(*times: datetime | None) -> datetime | None:
    """The first of the times that are known."""
    return min((at for at in times if at is not None), default=None)


def _own(intent: Intent) -> str:
    return OWN_WRITE if _done(intent) else MATCHED


def _waiting(intent: Intent) -> bool:
    """No write of the hub ended for the intent: only another path, or a write without a recorded end, can follow."""
    return not _done(intent) and _lost(intent) is None


def _by_head(history: History, *kinds: str) -> dict[str, list[Intent]]:
    """The intents of `kinds` of each head in their order of time."""
    found: dict[str, list[Intent]] = {}
    for intent in sorted(history.intents, key=lambda i: i.sent):
        if intent.kind in kinds:
            found.setdefault(intent.head, []).append(intent)
    return found


View = tuple[datetime, datetime | None, str]
"""A status the planner recorded of a head: since when, until when (None: it still stands), and its text."""


class Period(NamedTuple):
    """A time in which the statuses of a head say the same, whatever their texts (`_periods`)."""

    seen: datetime
    """Since when it may have gone on unseen: a head without an assessment shows no state, so from the first of the
    statuses right before it on that say nothing."""
    since: datetime
    shown: datetime | None
    """Until when a status still said it (None: one still does)."""
    until: datetime | None
    """When the next status said something else (None: none did)."""
    says: str


def _periods(views: Iterable[View], says: Callable[[str], str | None]) -> list[Period]:
    """The `views` of a head as the periods in which they say the same. How long something stood is always the time of
    its period, never of one status: another status that says the same goes on with it, and one that says nothing
    (None), such as a missing assessment, does not end it."""
    found: list[Period] = []
    unseen: datetime | None = None
    for at, end, text in views:
        said = says(text)
        if said is None:
            unseen = unseen or at
            continue
        if found and found[-1].says == said:
            found[-1] = found[-1]._replace(shown=end)
        else:
            found[-1:] = [period._replace(until=at) for period in found[-1:]]
            found.append(Period(unseen or at, at, end, None, said))
        unseen = None
    return found


def _views(history: History, head: str) -> list[View]:
    """How the planner saw `head`: each status it recorded, since when and until when (None: it still stands). The
    reasons of a refused row (`HEAVY_ROWS` with `:`) are left out: the plan is the one of `HEAVY_ROWS`."""
    texts = (
        (i.sent, i.detail.get("description", "")) for i in history.intents if i.kind == "status" and i.head == head
    )
    seen = sorted((at, HEAVY_ROWS if text.startswith(f"{HEAVY_ROWS}:") else text) for at, text in texts)
    return [(at, seen[n + 1][0] if n + 1 < len(seen) else None, text) for n, (at, text) in enumerate(seen)]


def _named(text: str) -> str:
    """The status `text` as `STATUSES` names it."""
    return "held" if text.startswith("held:") else text


def _verdict(text: str, kind: str) -> str:
    """What the status `text` says of `kind` (`PLANNED`)."""
    return PLANNED[kind].get(_named(text), NOTHING)


def _blocks(text: str, kind: str, *, shown: bool) -> bool:
    """The status `text` does not prove that `kind` without an intent is a difference; `shown`: the kept rows show the
    state the step answers. Another path that sets Ready, returns to draft or merges while the planner refuses it always
    is one; an order or a start beside the planner's decision says nothing of it."""
    refused = kind in RELEASE_KINDS
    proving = {FORBIDS if refused else PLANS, *((PLANS, BY_STATE) if shown else ())}
    return _verdict(text, kind) not in proving


def _uncovered(history: History, kind: str, head: str) -> tuple[str, str] | None:
    """The rule by which the planner plans no `kind` of the pull request at all; None where it may."""
    if history.measured and head == history.head and kind not in RUN_KINDS:
        return EXPLAINED_RESULT, "measured_pull"
    if history.fork and kind in (*RUN_KINDS, "fix_checks"):
        return EXPLAINED_RESULT, "fork_head"
    released = history.chain_branch if kind == "ci_cancel" else history.route == "release"
    if released and kind not in RELEASE_KINDS:
        return EXPLAINED_RESULT, "release_step"
    return None


class Span(NamedTuple):
    """The time in which a step without an intent answers a state: since when (`EVER`: the whole stay) and until when
    (None: its end), and why the kept rows do not show that state (None: they do). It began at the latest at `since`;
    `low` is the earliest time it can have begun at (None: just then)."""

    since: datetime
    until: datetime | None
    unknown: str | None = None
    low: datetime | None = None


State = Span | str
"""That time, or the cause why no status can say that the planner had to record the step."""


def _missing(history: History, kind: str, head: str, stay: Stay | None, state: State) -> tuple[str, str]:
    """The result of what happened in `stay` at `head` without an intent of `kind` (module docstring)."""
    if stay is None:  # the reader never saw the pull request at the head, so the planner did not either
        return NOT_JUDGED_RESULT, "between_passes"
    uncovered = _uncovered(history, kind, head)
    views = [view for view in _views(history, head) if stay.until is None or view[0] < stay.until]
    if uncovered is None and views and all(text in OFF_ROUTE for _, _, text in views):
        uncovered = EXPLAINED_RESULT, "off_route"
    if uncovered is not None:
        return uncovered
    since, until = stay
    if isinstance(state, Span):
        since, until = max(state.since, since), _first(state.until, until)
    if until is not None and until - since < PASS:
        cause: str | None = "between_passes"
    else:
        cause = state if isinstance(state, str) else _unseen(history, kind, views, Span(since, until, state.unknown))
    return (UNEXPLAINED, NO_INTENT) if cause is None else (NOT_JUDGED_RESULT, cause)


def _unseen(history: History, kind: str, views: Sequence[View], span: Span) -> str | None:
    """Why the `views` of a head do not say that the planner had a pass to plan `kind` in `span`; None where one period
    of them (`_periods`) does, from its first status in `span` to the end of its last one."""
    views = [view for view in views if span.until is None or view[0] < span.until]
    if not views:
        return "planner_silent"
    if history.route in (None, "off_route"):
        return "route_not_kept"

    def says(text: str) -> str | None:
        verdict = _verdict(text, kind)
        if verdict == NOTHING:
            return None
        if _blocks(text, kind, shown=span.unknown is None):
            return NOTHING
        if kind == "fix_checks" and text == HEAVY_ROWS:  # another step than the fix of a red light check
            return HEAVY_ROWS
        return FORBIDS if verdict == FORBIDS else PLANS

    inside = [(max(at, span.since), _first(end, span.until), text) for at, end, text in views]
    periods = _periods([view for view in inside if view[1] is None or view[0] < view[1]], says)
    # of a step whose record no row shows, the last word before it decides: a refusal that ended is none of it
    if span.unknown is not None and kind in RELEASE_KINDS:
        periods = periods[-1:]
    proving = [period for period in periods if period.says != NOTHING]
    if any(period.shown is None or period.shown - period.since >= PASS for period in proving):
        return None
    return "between_passes" if proving else span.unknown or "planner_waited"


Fact = tuple[datetime, bool]
"""When an order was answered, by a review (False) or by a job (True)."""


class Step(NamedTuple):
    """What belongs to one stay at a head: the intents of an order, its facts, and the reviews of it the hub carried
    over from an earlier head."""

    intents: list[Intent]
    free: list[Fact]
    carried: list[Fact]


def _unclear(history: History, kind: str, head: str) -> list[Fact]:
    """The jobs of `kind` for `head` that are of this pull request or of another one of the task, in their order: no
    row says which (`parity_waits.Drive.unclear`)."""
    given = {job for drive in history.drives for job in drive.unclear}
    return sorted((at, True) for name, of, at in given if (name, of) == (kind, head))


def _facts(history: History, kind: str) -> dict[str, list[Fact]]:
    """The reviews and jobs of `kind` of each head; one the hub carried over is none (module docstring)."""
    found: dict[str, list[Fact]] = {}
    for review in history.reviews:
        if kind == f"review_{review.run}" and not review.carried:
            found.setdefault(review.head, []).append((review.at, False))
    for name, head, at in history.jobs:
        if name == kind:
            found.setdefault(head, []).append((at, True))
    return found


def _grouped(
    history: History, kind: str, head: str, planned: Iterable[Intent], facts: Iterable[Fact]
) -> Iterable[tuple[Stay | None, Step]]:
    """The steps of an order at `head` by the stay they belong to (`_stay_of`)."""
    grouped: dict[Stay | None, Step] = {}
    for intent in planned:
        grouped.setdefault(_stay_of(history, head, intent.sent), Step([], [], [])).intents.append(intent)
    for fact in sorted(facts):
        stay = _stay_of(history, head, fact[0], github=not fact[1])
        grouped.setdefault(stay, Step([], [], [])).free.append(fact)
    for review in history.reviews:
        stay = _stay_of(history, head, review.at, github=True)
        if review.carried and review.head == head and kind == f"review_{review.run}" and stay in grouped:
            grouped[stay].carried.append((review.at, False))
    return grouped.items()


def _orders(history: History, kind: str) -> list[Case]:
    """The reviews, fixes and conflicts: the intents of each stay at a head against its jobs and reviews."""
    planned, facts = _by_head(history, kind), _facts(history, kind)
    cases = _of_nobody(history, kind, planned)
    for head in dict.fromkeys([*planned, *facts]):
        for stay, (intents, free, carried) in _grouped(history, kind, head, planned.get(head, []), facts.get(head, [])):
            every, end = list(free), _order_end(history, kind, stay)
            names = [_attempt(history, kind, head, intent.sent) for intent in intents]
            for n, intent in enumerate(intents):
                again = [
                    later.sent for later, name in zip(intents[n + 1 :], names[n + 1 :], strict=True) if name == names[n]
                ]
                until = _first(end, *again)
                result = _answered(history, intent, stay, free, carried, until=until)
                cases.append(intent.case(*(result or _unanswered(history, intent, free, end))))
            # a job given again and the review it led to are one step: of each attempt, only its first fact can lack its
            # intent, and only where it came before that
            firsts: dict[str, Fact] = {}
            for fact in every:
                firsts.setdefault(_attempt(history, kind, head, fact[0] + _early(kind)), fact)
            for attempt, first in firsts.items():
                sent = next((i.sent for i, name in zip(intents, names, strict=True) if name == attempt), None)
                if first not in free or (sent is not None and first[0] >= sent):
                    continue
                earlier = [intent for intent in planned.get(head, []) if intent.sent < first[0]]
                if any(_attempt(history, kind, head, intent.sent) == attempt for intent in earlier):
                    result = _missing(history, kind, head, stay, "recorded_once")
                else:
                    result = _unplanned_order(history, kind, head, stay, first[0], recorded=sent)
                cases.append(Case(kind, head, first[0], *result))
    return cases


def _answered(
    history: History,
    intent: Intent,
    stay: Stay | None,
    free: list[Fact],
    carried: list[Fact],
    *,
    until: datetime | None,
) -> tuple[str, str] | None:
    """The result of an order one of the facts of its `stay` answers, or may answer, and which is taken from `free` or
    `carried` then; None where none does. A job nobody knows the pull request of is asked for in the same stay alone, as
    each that is known is (`_grouped`)."""

    def first(facts: Iterable[Fact], *said: bool | None) -> Fact | None:
        return next((fact for fact in facts if _answers(history, intent, fact, until) in said), None)

    if (answer := first(free, True)) is not None:
        free.remove(answer)
        return AGREE, MATCHED
    if (copy := first(carried, True)) is not None:
        carried.remove(copy)
        return EXPLAINED_RESULT, "review_carried"
    jobs = _unclear(history, intent.kind, intent.head)
    if first((job for job in jobs if _stay_of(history, intent.head, job[0]) == stay), True, None) is not None:
        return NOT_JUDGED_RESULT, "jobs_cut"
    if (doubt := first(free, None)) is not None:
        free.remove(doubt)
        return NOT_JUDGED_RESULT, "state_not_kept"
    return None


def _of_nobody(history: History, kind: str, planned: Mapping[str, Sequence[Intent]]) -> list[Case]:
    """A case of each attempt of an order whose first job no row gives to one pull request of the task (`_unclear`) and
    that can stand for no intent of this one: it may lack its intent here, so it is not judged."""
    found: dict[tuple[str, Stay | None, str], datetime] = {}
    heads = {head: None for drive in history.drives for name, head, _ in drive.unclear if name == kind}
    for head in heads:
        for at, job in _unclear(history, kind, head):
            stay = _stay_of(history, head, at)
            own = [intent for intent in planned.get(head, []) if _stay_of(history, head, intent.sent) == stay]
            if all(_answers(history, intent, (at, job), None) is False for intent in own):
                found.setdefault((head, stay, _attempt(history, kind, head, at + _early(kind))), at)
    return [Case(kind, head, at, NOT_JUDGED_RESULT, "jobs_cut") for (head, _, _), at in found.items()]


def _early(kind: str) -> timedelta:
    """How long before the review it answers the job of a fix may be dated (`BEGAN`)."""
    return BEGAN if kind == "fix_review" else timedelta()


def _attempt(history: History, kind: str, head: str, at: datetime) -> str:
    """What the planner names an order of `kind` at `at` by beside the head (`plan._reviews_and_ci`): a fix by the run
    of its review or by the rows it is for. Every other one it records once: an invalid review is a missing one to it
    (`facts._review`), so the review it orders then has the name it had before."""
    if kind == "fix_checks":
        return HEAVY_ROWS if _for_rows(history, head, at) else ""
    if kind != "fix_review":
        return ""
    before = sorted((r for r in history.reviews if r.head == head and r.at <= at), key=lambda r: r.at)
    return next((f"review_{r.run}" for r in reversed(before) if r.result == "defects"), "")


def _for_rows(history: History, head: str, at: datetime) -> bool:
    """A fix of `head` at `at` is for the missing rows of its heavy runs, not for a red light check: the planner's
    status names them then, or does within its next pass that assesses the head while no kept light run is red."""
    views = _views(history, head)
    if any(text == HEAVY_ROWS and since <= at and (end is None or end > at) for since, end, text in views):
        return True
    found = _periods(views, lambda text: None if text in UNDECIDED else HEAVY_ROWS if text == HEAVY_ROWS else NOTHING)
    rows = [period for period in found if period.says == HEAVY_ROWS and (period.shown is None or period.shown > at)]
    return any(period.seen - at < PASS for period in rows) and _lights(history, head, at) != "failed"


def _unanswered(history: History, intent: Intent, free: Sequence[Fact], end: datetime | None) -> tuple[str, str]:
    """The result of an order nothing answered before `end`; `free`: what else happened in its stay."""
    if intent.kind == "fix_checks" and _lost(intent) is None and _undated(history, intent.head, intent.sent):
        return NOT_JUDGED_RESULT, "state_not_kept"  # that run may have ended its state long before its own end
    drove = _drove(history, intent)
    if isinstance(drove, str):
        return NOT_JUDGED_RESULT, drove
    result = _unfollowed(history, intent)
    if result[0] != UNEXPLAINED:
        return result
    cause = _undecided(history, intent, free, end)
    if cause is None and intent.kind == "fix_checks" and _unread(history, intent.head) == "mirror_not_current":
        cause = "mirror_not_current"  # a light run may have ended its state
    if cause is not None:
        return NOT_JUDGED_RESULT, cause
    return _held_back(history, intent, drove)


class Driven(NamedTuple):
    """What the coordinators did with the pull request, one of whom drove it at one of the times `stood` in which an
    order was owed: each time its state stood long enough for a pass of the coordinator, or the first one where none
    did."""

    drive: Drive
    stood: list[tuple[datetime, datetime | None]]

    @property
    def cut(self) -> bool:
        """Nobody knows of a pass of those times whether a coordinator drove it."""
        return any(self.drive.periods(*span, unread=True) for span in self.stood)


def _drove(history: History, intent: Intent) -> Driven | str:
    """What the coordinators did where one drove the pull request while the order `intent` was owed, or why it is not
    judged where none did."""
    drive, stood = parity_waits.together(history.drives), _standing(history, intent)
    long = [(since, until) for since, until in stood if until is None or until - since >= parity_waits.PASS]
    found = Driven(drive, long or stood[:1])
    if any(drive.periods(*span) for span in long) if long else drive.driven(intent.sent):
        return found
    return "jobs_cut" if found.cut else "no_coordinator"


def _held_back(history: History, intent: Intent, drove: Driven) -> tuple[str, str]:
    """The result of an order nothing followed and nothing but a wait of the coordinator can explain, at each time it
    was owed. A Review 2 is owed past the merge, when the coordinator waits no more: a wait explains one whose state
    stood at the merge only where the coordinator had let go of the pull request before; else only its own job for it
    does (`_ordered_before`)."""
    left = _left(history, intent.head, intent.sent)
    if drove.stood[-1][1] is None and left is not None:  # merged (`_over`)
        last = drove.drive.at(left)
        if last is None or last.step not in {*parity_waits.LET_GO, parity_waits.UNREAD}:
            before = _ordered_before(history, intent, drove.drive, left)
            return (EXPLAINED_RESULT, "ordered_before") if before else (UNEXPLAINED, NOTHING_FOLLOWED)
    drive = drove.drive.cleared(c.at for c in history.changes if c.kind == "mergeable" and c.new != "conflict")
    shown = partial(_shown, history, intent.head)
    came = _came(history, intent.head, intent.sent)
    said = {drive.waited(intent.kind, intent.head, *span, shown, came=came) for span in drove.stood}
    if False in said:
        return UNEXPLAINED, NOTHING_FOLLOWED
    if drove.cut:
        return NOT_JUDGED_RESULT, "jobs_cut"
    return (NOT_JUDGED_RESULT, parity_waits.NOT_SAID) if None in said else (EXPLAINED_RESULT, "coordinator_waited")


def _ordered_before(history: History, intent: Intent, drive: Drive, left: datetime) -> bool:
    """A session had the coordinator's Review 2 of the head when the planner recorded `intent`, given in the same stay
    and without a Review 2 of the head since, and still had it at the merge (`left`): the order was given, only before
    the planner saw its state."""
    stands, last = drive.at(intent.sent), drive.at(left)
    if last is not None and last.step == machine.CLOSED and left - last.at < parity_waits.PASS:
        last = drive.at(last.at - timedelta(microseconds=1))  # the row of this merge, at the time its pass began
    if stands is None or stands.given is None or not stands.reviews(intent.kind, intent.head, intent.sent):
        return False
    given = stands.given
    if last is None or last.given != given or not last.reviews(intent.kind, intent.head, left):
        return False  # its session ended, or another job came after it
    came = any(r.run == 2 and r.head == intent.head and given <= r.at <= intent.sent for r in history.reviews)
    return not came and _stay_of(history, intent.head, given) == _stay_of(history, intent.head, intent.sent)


def _shown(history: History, head: str, fact: str, *, since: datetime, until: datetime | None) -> bool | None:
    """`head` showed the `fact` of `parity_waits.BESIDE_FIX` from `since` until a pass of the coordinator before
    `until`, by when it had acted on its end; None where no kept row says it."""
    last = None if until is None else until - parity_waits.PASS
    if fact == parity_waits.REVIEW_2_FLAWED:
        second = sorted((r.at, r.result) for r in history.reviews if r.head == head and r.run == 2)
        before = [result for at, result in second if at <= since + parity_waits.PASS]
        later = [r for at, r in second if at > since + parity_waits.PASS and (last is None or at < last)]
        return {*(before[-1:] or ["missing"]), *later} == {"defects"}
    if history.platform_runs or _unread(history, head) is not None:
        return None
    if fact == parity_waits.LIGHT_GREEN:
        return _long_green(history, head, since, until)
    runs = [run for run in history.runs or () if run.head == head]
    times = [since, *(at for at in _turns(history, head) if at > since)]

    def red(at: datetime) -> bool | None:
        # a red job shows the check red before GitHub ends its run
        going = [run for run in runs if run.conclusion in RED and at < run.ended]
        states = _may_show(history, head, at)
        if states == {"failed"} or any(run.attempt == 1 and run.made.until(at) for run in going):
            return True
        # nor does any row say when a further attempt began
        return None if "failed" in states or any(run.made.until(at) is not False for run in going) else False

    said = {red(at) for at in times if at == since or last is None or at < last}
    # without a red light run by then the job was for another red check of the head, whose end no row keeps
    if False in said and not any(run.conclusion in RED and run.made.until(since) is not False for run in runs):
        return None
    return False if False in said else None if None in said else True


def _long_green(history: History, head: str, since: datetime, until: datetime | None) -> bool | None:
    """The light runs of `head` were green without a break for longer than `LEFT_WITHIN` from `since` to `until`, or are
    green to the end where the time has none: the coordinator read that long ago. None where that depends on an attempt
    nobody knows the begin of (`UNSURE`)."""
    turns = {at for at in _turns(history, head) if at > since and (until is None or at < until)}
    states = [(at, _lights(history, head, at)) for at in sorted({since, *turns})]

    def green(*wanted: str) -> bool:
        began: datetime | None = None
        for at, state in states:
            if state in wanted:
                began = began or at
                continue
            if began is not None and at - began > LEFT_WITHIN:
                return True
            began = None
        return began is not None and (until is None or until - began > LEFT_WITHIN)

    sure = green("passed")
    return sure if sure == green("passed", UNSURE) else None


def _standing(history: History, intent: Intent) -> list[tuple[datetime, datetime | None]]:
    """Every time the state of an order nothing answered stood while the pull request was at the head, from the intent
    on: it ends where the planner's status refuses the step, GitHub reports no conflict any more or a light run begins
    again, and comes back where a later status or report of GitHub says so (None: it still stands, for a Review 2 also
    past the merge)."""
    marks = [(period.since, period.says != FORBIDS) for period in _later(history, intent)]
    if intent.kind == "conflict":
        marks += [(c.at, c.new == "conflict") for c in history.changes if c.kind == "mergeable"]
    if intent.kind in ("fix_checks", parity_waits.RETRY):
        # one without a known begin: `_undated`
        begins = [run.made.known for run in history.runs or () if run.head == intent.head]
        marks += [(at, False) for at in begins if at is not None]
    left = _over(history, intent)
    found: list[tuple[datetime, datetime | None]] = []
    since: datetime | None = intent.sent
    for at, stands in sorted(mark for mark in marks if mark[0] > intent.sent and (left is None or mark[0] < left)):
        if since is not None and not stands:
            found.append((since, at))
            since = None
        elif since is None and stands:
            since = at
    return found if since is None else [*found, (since, left)]


def _undecided(history: History, intent: Intent, free: Sequence[Fact], end: datetime | None) -> str | None:
    """Why the kept rows do not show that nothing followed an order nothing answered; None where they do."""
    if end is not None and any(at >= end and not job for at, job in free):
        return "came_late"
    state = _begun(history, intent)
    # what the rows do not show excuses no job from before a part of the state they do show
    parts = _known(_parts(history, intent.kind, intent.head, intent.sent, CLOCKS))
    known = max((part.low for part in parts), default=EVER)
    if state.unknown is not None and any(at < intent.sent and at + BEGAN >= known for at, _ in free):
        return state.unknown
    # given before the planner had a pass to order it in an earlier stay, or while it had no assessment of the head
    # until that stay ended: it saw the state only in this one, and orders once a head
    name = _attempt(history, intent.kind, intent.head, intent.sent)
    retried = intent.kind == "fix_checks" and name != HEAVY_ROWS
    due = max(_waited(_retries(history, intent.head, intent.sent)), default=EVER) if retried else EVER
    ends = [stay.until for stay in _stays(history, intent.head) if stay.until is not None and stay.until <= intent.sent]
    jobs = [at for kind, head, at in history.jobs if (kind, head) == (intent.kind, intent.head)]
    jobs += [at for at, _ in _unclear(history, intent.kind, intent.head)]
    jobs = [at for at in jobs if at >= (state.low or state.since) or (retried and _reddening(history, intent, at))]
    given = [at for at in jobs if _attempt(history, intent.kind, intent.head, at) == name]
    missed = (not _assessed(history, intent.head, max(at, due), left) for at in given for left in ends if at <= left)
    return "between_passes" if any(missed) else None


def _assessed(history: History, head: str, since: datetime, until: datetime) -> bool:
    """The planner had a pass with an assessment of `head` from `since` to `until`: its status names one that began in
    that time, or stood for a pass of it."""
    if until - since < PASS:
        return False
    views = [(at, min(end or until, until)) for at, end, text in _views(history, head) if text not in UNDECIDED]
    return any(since <= at < until or end - max(at, since) >= PASS for at, end in views)


def _reddening(history: History, intent: Intent, at: datetime) -> bool:
    """A light run of the head of `intent` that ended red (`RED`, also cancelled by a close) was going at `at`, after a
    clean Review 1: a red job shows the check red before GitHub ends its run, and no row keeps when. Where no light run
    of the head is kept, no row says that none was red."""
    clean = _clean_since(
        [r for r in sorted(history.reviews, key=lambda r: r.at) if r.head == intent.head and r.at < at]
    )
    runs = [run for run in history.runs or () if run.head == intent.head]
    red = any(at < run.ended and run.made.until(at) is not False for run in runs if run.conclusion in RED)
    return clean is not None and (not runs or red or intent.head in history.unsettled)


def _order_end(history: History, kind: str, stay: Stay | None) -> datetime | None:
    """Until when an order of `stay` can be answered; None: without an end. A Review 2 may follow the merge."""
    if stay is None or stay.until is None:
        return None
    merged = any(change.kind == "merged" and change.at == stay.until for change in history.changes)
    return None if merged and kind == "review_2" else stay.until + CLOCKS


def _answers(history: History, intent: Intent, fact: Fact, until: datetime | None) -> bool | None:
    """The fact of the same stay can stand for `intent` (module docstring): it came after it and before `until`, or is a
    job of the state the intent was recorded for. None where no row says whether that state stood yet."""
    at, job = fact
    if until is not None and at >= until:
        return False
    if job:
        # a pass of the coordinator may have read a review younger than its row
        names = {_attempt(history, intent.kind, intent.head, when) for when in (at, at + _early(intent.kind))}
        if _attempt(history, intent.kind, intent.head, intent.sent) not in names:
            return False  # the fix of another review, or for the rows of the heavy runs instead of a red check
    if not job or at >= intent.sent:
        return at >= intent.sent - CLOCKS
    if at < _before(history, intent):
        return False
    state = _begun(history, intent)
    return True if at + BEGAN >= state.since else None if at + BEGAN >= (state.low or state.since) else False


def _before(history: History, intent: Intent) -> datetime:
    """Since when a job is of no earlier conflict of the head: the last time GitHub reported none; `EVER` without it."""
    if intent.kind == "conflict":
        times = [c.at for c in history.changes if c.kind == "mergeable" and c.new != "conflict" and c.at <= intent.sent]
        return max(times, default=EVER)
    return EVER


def _begun(history: History, intent: Intent) -> Span:
    """Since when the state the order `intent` answers stood (module docstring, "The states"). Where the kept rows do
    not show all of it the planner's own statuses say the rest (`_said`), as far as they do, and `unknown` names that:
    the state began no earlier than each part the rows do show."""
    parts = _parts(history, intent.kind, intent.head, intent.sent, CLOCKS)
    known = _known(parts)
    whole = len(known) == len(parts)
    said = [] if whole else [_said(history, intent.kind, intent.head, intent.sent)]
    since, low = max([*said, *(part.high for part in known)]), max([*said, *(part.low for part in known)])
    return Span(since, None, None if whole else "state_not_kept", low)


class Since(NamedTuple):
    """Since when a part of a state stood: not before `low` and at the latest since `high`, both the same where the kept
    rows say it."""

    low: datetime
    high: datetime


def _exactly(at: datetime | None) -> Since | None:
    return None if at is None else Since(at, at)


def _known(parts: Iterable[Since | None]) -> list[Since]:
    return [part for part in parts if part is not None]


def _parts(history: History, kind: str, head: str, at: datetime, early: timedelta) -> list[Since | None]:
    """Since when each part of the state of an order at `at` stood without a break; None for one the kept rows do not
    show. `early`: how far GitHub's time of a run may lie after the time it answers."""
    if kind == "conflict":
        known = [change for change in history.changes if change.kind == "mergeable" and change.at <= at]
        return [_exactly(known[-1].at if known and known[-1].new == "conflict" else None)]
    reviews = sorted((r for r in history.reviews if r.head == head and r.at < at), key=lambda r: r.at)
    clean = _exactly(_clean_since(reviews))
    if kind == "fix_checks" and _for_rows(history, head, at):
        green = _light_since(history, head, at + early, "passed", early)
        return [clean, green, _exactly(_said(history, kind, head, at))]
    if kind == "fix_checks":
        retries = [i.sent - PASS for i in _retries(history, head, at)]
        red = _light_since(history, head, at + early, "failed", early)
        if red is not None and red.high + early > at:  # the planner saw the red job before GitHub ended the run
            said = _said(history, kind, head, at)
            red = Since(min(red.low, said), min(red.high, said))
        return [clean, red, _exactly(min(retries, default=EVER))]
    if kind == "fix_review":
        found = next((r for r in reversed(reviews) if r.result == "defects"), None)
        last = None if found is None else found.at
        after = found is not None and found.run == 2
    else:
        last = max((r.at for r in reviews if kind == f"review_{r.run}"), default=EVER)
        after = kind == "review_2"
    if not after:
        return [_exactly(last)]
    rows = [
        end - PASS for _, end, text in _views(history, head) if text == HEAVY_ROWS and end is not None and end <= at
    ]
    green = _light_since(history, head, at + early, "passed", early)
    return [_exactly(last), clean, green, _exactly(max(rows, default=EVER))]


def _clean_since(reviews: Sequence[Review]) -> datetime | None:
    """Since when Review 1 is clean among `reviews` (in their order); None while it is not."""
    since = None
    for review in reversed([review for review in reviews if review.run == 1]):
        if not review.clean:
            break
        since = review.at
    return since


def _said(history: History, kind: str, head: str, at: datetime) -> datetime:
    """Since when the planner's statuses at `at` without a break allow the step `kind`, less the pass it may have seen
    the state late and the clocks; `at` where they never did."""

    def says(text: str) -> str | None:
        verdict = _verdict(text, kind)
        return None if verdict == NOTHING else FORBIDS if verdict == FORBIDS else PLANS

    found = _periods([view for view in _views(history, head) if view[0] <= at], says)
    return found[-1].seen - PASS - CLOCKS if found and found[-1].says == PLANS else at


LIGHTS = ("failed", "missing", "pending", "passed")
"""What the light checks of a head can be, the one that comes first among several workflows first (`facts._light`)."""


def _light(history: History, head: str, file: str, at: datetime, still: datetime | None = None) -> frozenset[str]:
    """What one light workflow of `head` can have been at `at` by its kept runs (`LIGHTS`): the run made last decides,
    each by its latest attempt that had ended (`_said_by`). More than one where the rows do not say it: they keep the
    begin of a first attempt alone, so a green run may have gone again already, may lack when a run was made (`_last`),
    and may lack an attempt (`_gaps`). `still`: when it surely was green yet for a run whose next attempt ended only
    later."""
    # a run that skipped every job ran nothing, so it is none to the planner either (`store.read_pull`)
    kept = [run for run in history.runs or () if (run.head, run.file) == (head, file) and run.conclusion != "skipped"]
    tries = {ident: own for ident, own in _tries(kept).items() if own[0].made.until(at) is not False}
    said = {ident: _said_by(own, at, still) for ident, own in tries.items()}
    sure = [ident for ident, own in tries.items() if own[0].made.until(at)]
    states = {state for ident in _last(list(tries.values()), sure) for state in said[ident]}
    return frozenset(states if sure else {*states, "missing"})


def _said_by(own: Sequence[Run], at: datetime, still: datetime | None) -> frozenset[str]:
    """What the run of the attempts `own` (in their order) can have said of its workflow at `at` (`_light`)."""
    over = [run for run in own if run.status == "completed" and run.ended <= at]
    if not over:  # where its first attempt is not kept that one may have ended either way
        return frozenset({"pending"} if own[0].attempt == 1 else {"failed", "pending", "passed"})
    ended = over[-1]
    said = "failed" if ended.conclusion in RED else "passed" if ended.conclusion == "success" else "pending"
    later = [run for run in own if run.attempt > ended.attempt]
    if later and later[0].attempt > ended.attempt + 1:  # one between them may have ended either way as well
        return frozenset({"failed", "pending", "passed"})
    if not later or said != "passed":
        return frozenset({said})
    if later[0].ended <= at:  # it had begun, and has not ended
        return frozenset({"pending"})
    return frozenset({"passed"} if still is not None and later[0].ended > still else {"passed", "pending"})


def _tries(runs: Iterable[Run]) -> dict[int, list[Run]]:
    """The attempts of each run by its ID, in their order."""
    tries: dict[int, list[Run]] = {}
    for run in sorted(runs, key=lambda run: run.attempt):
        tries.setdefault(run.id, []).append(run)
    return tries


def _alike(runs: Iterable[Run]) -> tuple[Run, ...]:
    """The runs, each attempt with all the mirror keeps of when its run was made (`Run.made`) and of what started it:
    both belong to the run, whichever attempt says it."""
    kept = tuple(runs)
    if all(run.created_at is not None and run.dispatched is not None for run in kept):
        return kept
    known = {
        ident: (next((run.created_at for run in own if run.created_at is not None), None), min(r.ended for r in own))
        for ident, own in _tries(kept).items()
    }
    event = {run.id: run.dispatched for run in kept if run.dispatched is not None}
    return tuple(
        replace(run, created_at=known[run.id][0], there=known[run.id][1], dispatched=event.get(run.id)) for run in kept
    )


def _gaps(attempts: Sequence[Run]) -> list[tuple[Run | None, Run]]:
    """Where the mirror lacks attempts of a run, of which `attempts` are the kept ones in their order: between which two
    kept ones, or before the first one (None). Such an attempt ended by the end of the next kept one, either way."""
    before: list[Run | None] = [None, *attempts[:-1]]
    pairs = list(zip(before, attempts, strict=True))
    return [(one, run) for one, run in pairs if run.attempt > (0 if one is None else one.attempt) + 1]


def _last(tries: Sequence[Sequence[Run]], sure: Iterable[int]) -> set[int]:
    """The runs, each given by its attempts, that can be the one made last (then by the ID, as
    `automerge.hubfacts.workflow_runs` orders them); `sure`: those that were there. One the mirror keeps no creation of
    was made at some time before its first kept end, so it is an earlier one only where another was made after that
    end."""
    low, high = dict[int, tuple[datetime, int]](), dict[int, tuple[datetime, int]]()
    for own in tries:
        made, ident = own[0].made, own[0].id
        low[ident] = (made.after, ident if made.known is not None else 0)
        high[ident] = (made.by, ident)
    last = max((low[ident] for ident in sure), default=(EVER, 0))
    return {ident for ident, place in high.items() if place >= last}


UNSURE, NOT_GREEN = "unsure", "not_green"
"""What the kept runs leave open of the light checks of a head: whether they were green, or only in which way they were
not (`_lights`)."""


def _may_show(history: History, head: str, at: datetime, still: datetime | None = None) -> frozenset[str]:
    """What the light checks of `head` can have been at `at` by the kept runs of every light workflow (`LIGHTS`; `still`
    as in `_light`): one red or missing workflow comes first (`facts._light`). None where the mirror does not prove them
    (`_unread`)."""
    if _unread(history, head) is not None:
        return frozenset()
    each = [_light(history, head, file, at, still) for file in history.light]
    return frozenset(
        state
        for n, state in enumerate(LIGHTS)
        if any(state in one for one in each) and all(one & {*LIGHTS[n:]} for one in each)
    )


def _lights(history: History, head: str, at: datetime) -> str:
    """What the kept light runs say of `head` at `at` (`_may_show`): one of `LIGHTS`, `UNSURE` or `NOT_GREEN`; empty
    where the mirror does not prove them."""
    found = _may_show(history, head, at)
    if len(found) > 1:
        return UNSURE if "passed" in found else NOT_GREEN
    return next(iter(found), "")


def _turns(history: History, head: str) -> set[datetime]:
    """When what the light runs of `head` can show changes: the known begins and the ends. In between it is the same."""
    runs = [run for run in history.runs or () if run.head == head]
    return {at for run in runs for at in (run.made.known, run.ended) if at is not None}


def _light_since(history: History, head: str, at: datetime, wanted: str, early: timedelta) -> Since | None:
    """Since when, less `early`, the light checks of `head` are `wanted` without a break, as the kept runs show it at
    `at`: at the latest since they surely are, at the earliest since they can be. None where they do not surely show it.
    A green run whose next attempt ended only after `at` counts as green yet: the planner that ordered then saw so. A
    run whose begin and first attempt are not kept may have shown it already before the earliest time the rows name."""
    low = high = None
    sure = True
    times = sorted((time for time in _turns(history, head) if time <= at), reverse=True)
    for time in times:
        found = _may_show(history, head, time, at)
        sure = sure and found == {wanted}
        if wanted not in found or (high is None and not sure):
            break
        low = time - early
        high = low if sure else high
    else:
        if times and wanted in _may_show(history, head, times[-1] - timedelta(microseconds=1), at):
            low = EVER
    return None if low is None or high is None else Since(low, high)


def _not_green(history: History, head: str, at: datetime) -> bool:
    """A kept run shows that a light check of `head` was not green at `at`."""
    shown = [_light(history, head, file, at) for file in history.light]
    return _unread(history, head) is None and any("passed" not in one and one != {"missing"} for one in shown)


def _retries(history: History, head: str, at: datetime) -> list[Intent]:
    """The recorded retries of a red light check of `head` by `at`: a re-run, or the second start of a run that only its
    time limit ended."""
    kinds = [i for i in history.intents if i.kind == "ci_rerun" or i.detail.get("reason") == TIME_LIMIT]
    return [intent for intent in kinds if intent.head == head and intent.sent <= at]


def _waited(retries: Iterable[Intent]) -> list[datetime]:
    """Until when the planner waits for each retry before it orders the fix. It waits however soon the retry is red
    again. The wait begins when the retry was sent; only of one the hub sends itself and no row says it claimed, when
    it last could be. After the first second start of a head (`TIME_LIMIT`) it may wait `PROOF_WAIT` longer, for facts
    that prove what a further one (`PROVEN`) is to start (`plan._restarted`). No row keeps whether they did, so that
    wait counts as the longer one."""
    return [
        (i.sent if i.mode == "shadow" or i.claimed is not None else i.expires)
        + RERUN_WAIT
        + (PROOF_WAIT if _reason(i) == TIME_LIMIT and PROVEN not in i.detail else timedelta())
        for i in retries
    ]


def _state(history: History, kind: str, head: str, at: datetime) -> Span:
    """The time in which an order of `kind` at `at` answers its state (`plan._reviews_and_ci`)."""
    if kind == "conflict":
        return _conflict(history, at)
    reviews = sorted((r for r in history.reviews if r.head == head), key=lambda r: r.at)
    before = [r for r in reviews if r.at < at]
    if kind == "fix_checks" and not _for_rows(history, head, at):
        return _red(history, head, at, min((r.at for r in before if r.run == 1 and r.clean), default=None))
    until = None
    if kind in ("review_1", "review_2"):
        before = [r for r in before if kind == f"review_{r.run}"]
        until = next((r.at for r in reviews if kind == f"review_{r.run}" and r.at >= at), None)
    result = before[-1].result if before else None
    shown = result == "defects" if kind == "fix_review" else kind == "fix_checks" or result in {None, "invalid"}
    parts = _parts(history, kind, head, at, timedelta())
    since = max((part.high for part in _known(parts)), default=EVER)
    return Span(since, until, None if shown else "state_not_kept")


def _conflict(history: History, at: datetime) -> Span:
    """The time of the conflict at `at`. The reader keeps no change where the head before was in conflict as well, so
    the planner's status alone says that the conflict goes on."""
    known = [change for change in history.changes if change.kind == "mergeable"]
    last = next((change for change in reversed(known) if change.at <= at), None)
    until = next((change.at for change in known if change.at > at and change.new != "conflict"), None)
    shown = last is not None and last.new == "conflict"
    return Span(EVER if last is None else last.at, until, None if shown else "state_not_kept")


def _red(history: History, head: str, at: datetime, clean: datetime | None) -> Span:
    """The time in which `fix_checks` at `at` answers a red light check after a clean Review 1, whose one retry had its
    time (`plan._red`, `_waited`). A red check of the platform has no retry and no kept run: the planner's status says
    it."""
    if history.platform_runs:
        return Span(EVER, None)
    unread = _unread(history, head)
    runs = [run for run in history.runs or () if run.head == head and run.status == "completed" and run.ended <= at]
    newest: list[Run] = []  # of each workflow the latest attempt of the run made last, or of each that can be it
    red = False
    for file in history.light:
        tries = _tries(run for run in runs if run.file == file)
        found = [tries[ident][-1] for ident in _last(list(tries.values()), tries)]
        red = red or (bool(found) and all(run.conclusion in RED for run in found))
        newest += found
    if unread is not None or clean is None or not red:
        return Span(EVER, None, unread or "state_not_kept")
    since = max(clean, *(run.ended for run in newest))
    # an attempt nobody kept may have been green, and a run nobody knows the begin of may have begun right after
    if "passed" in _may_show(history, head, since) | _may_show(history, head, at) or _undated(history, head, since):
        return Span(EVER, None, "state_not_kept")
    begins = [run.made.known for run in history.runs or () if run.head == head]
    until = min((begin for begin in begins if begin is not None and begin > since), default=None)
    retries = _retries(history, head, at)
    if not retries:
        return Span(since, until) if history.person_retries else Span(EVER, None, "state_not_kept")
    return Span(max(since, *_waited(retries)), until)


def _unplanned_order(
    history: History, kind: str, head: str, stay: Stay | None, at: datetime, *, recorded: datetime | None
) -> tuple[str, str]:
    """The result of an order without an intent, before the one `recorded` in the same stay. A Review 2 before the light
    checks were green is explained where both the runs and the planner's own status say so."""
    state = _state(history, kind, head, at)
    result = _missing(history, kind, head, stay, state._replace(until=_first(state.until, recorded)))
    if kind == "review_2" and result == (NOT_JUDGED_RESULT, "planner_waited"):
        seen = next((text for since, _, text in reversed(_views(history, head)) if since <= at), "")
        if seen.startswith("light_") and _not_green(history, head, at):
            return EXPLAINED_RESULT, "light_not_green"
    return result


def _unread(history: History, head: str | None = None) -> str | None:
    """Why no kind of `RUN_KINDS` can be judged, of the pull request or of `head`: the light runs are not proven."""
    if not history.light:
        return "no_light_workflows"
    return "mirror_not_current" if history.runs is None or head in history.unsettled else None


def _cycle(history: History, run: Run) -> str:
    """The open cycle `run` was started in, as an intent names it (`cycle`): how often the pull request was reopened by
    then, or by the begin of the stay the run belongs to. Of one without a known begin the last one it can be of."""
    stay = _stay_of(history, run.head, run.made.by, github=True)
    by = run.made.by if stay is None else max(stay.since, run.made.by)
    return str(sum(c.kind == "reopened" and c.at <= by for c in history.changes))


def _undated(history: History, head: str, after: datetime) -> bool:
    """A light run of `head` whose creation the mirror does not keep may have been made after `after`."""
    runs = [run for run in history.runs or () if run.head == head]
    return any(run.made.until(after) is None for run in runs)


def _since(intents: Sequence[Intent], intent: Intent) -> datetime:
    """Since when a run of a start can belong to `intent`: since the first earlier attempt of the head and cycle GitHub
    may have carried out in part, since the hub then starts only the workflows without a run since that one
    (`live._restarted`). A start marked `records` sends every workflow without a run of the head (`live._ran`, `_ran`).
    As the hub itself does (`runs.begun`), a run from before the claim of a write belongs to somebody else's start."""
    parts = [i for i in intents if i.sent < intent.sent and any(o.startswith("refused:again") for o in i.outcomes)]
    tried = [intent] if intent.detail.get("records") == "true" else [*parts, intent]
    return min(i.sent - (CLOCKS if i.claimed is None else CLAIM_CLOCKS) for i in tried)


REPEATS = ("refused:unsent_", "refused:limited_")
"""How the outcome of a start begins of which nothing was carried out, so that the planner records it again: it never
left the hub, or GitHub's rate limit refused all of it. The text of the kept row, whatever this version writes."""


def _reason(intent: Intent) -> str | None:
    """Why the start was planned: None for one of a head without light checks, else what it starts once more."""
    return intent.detail.get("reason")


def _given_again(intents: Sequence[Intent], intent: Intent) -> bool:
    """The hub carried out a later start than `intent`, whose write was refused or failed, among the `intents` of its
    head and open cycle, for the same reason: at any time where nothing of it was carried out (`REPEATS`), else within
    the hour it could run. A dispatch and its recovery are one start here, as the planner counts them."""
    until = None if any(outcome.startswith(REPEATS) for outcome in intent.outcomes) else intent.expires
    later = [i for i in intents if _done(i) and i.sent > intent.sent and _reason(i) == _reason(intent)]
    return any(until is None or i.sent <= until for i in later)


Started = dict[tuple[str, str], list[Run]]
"""The first kept attempts of runs by their head and open cycle, in the order of their begins."""


def _dispatched(history: History, runs: Iterable[Run]) -> tuple[Started, Started]:
    """Of `runs`, the first kept attempt of each, those surely dispatched at a known time, and those of which the mirror
    keeps the event or the begin not: one without a kept begin may be of each open cycle until its end."""
    begun: Started = {}
    unknown: Started = {}
    for run in sorted(runs, key=lambda run: run.made.by):
        if run.dispatched is not False:
            dated, cycle = run.made.known is not None, _cycle(history, run)
            sure = run.dispatched and dated
            for number in [cycle] if dated else map(str, range(int(cycle) + 1)):
                (begun if sure else unknown).setdefault((run.head, number), []).append(run)
    return begun, unknown


def _starts(history: History, runs: Sequence[Run]) -> list[Case]:
    """The starts of the light checks of each head and open cycle."""
    planned: dict[tuple[str, str], list[Intent]] = {}
    for head, found in _by_head(history, *STARTS).items():
        for intent in found:
            planned.setdefault((head, intent.detail.get("cycle", "0")), []).append(intent)
    firsts = [own[0] for own in _tries(runs).values()]  # each has the time and the event of its run (`_alike`)
    begun, unknown = _dispatched(history, firsts)
    cases = []
    placed: set[int] = set()  # the runs without a known begin that a case speaks of
    for key in dict.fromkeys([*planned, *begun]):
        head, intents, started, unsure = key[0], planned.get(key, []), begun.get(key, []), unknown.get(key, [])
        free, results = list(started), dict[int, tuple[str, str]]()
        marked = any(intent.detail.get("records") == "true" for intent in intents)
        for intent, since, until in _spans(history, intents):
            left, perhaps = _ran(runs, intent, since)
            own, maybe, whole = _act(history, intent, free, unsure, since=since, until=until, left=left | perhaps)
            free = [run for run in free if run not in own.values()]
            # while the review records decide, the marked intent of the same start is the one that counts
            if own or not marked or intent.detail.get("records") == "true":
                files = own.keys() | left if own else own.keys()
                results[id(intent)] = _start(history, intent, files, maybe=bool(maybe), whole=whole)
                placed |= {run.id for run in maybe} if results[id(intent)][0] != AGREE else set()
        for intent in intents:
            lost = _lost(intent)
            # no start of anybody else says anything of it, and one that failed is no mere record, marked or not
            if lost == FAILED or (lost and (not marked or intent.detail.get("records") == "true")):
                again = lost != STALE and _given_again(intents, intent)
                results[id(intent)] = (EXPLAINED_RESULT, "start_repeated") if again else lost
        cases += [i.case(*results[id(i)]) for i in intents if id(i) in results]
        # what follows a write of the hub that failed, or belongs to a start with a known begin, is of its case
        others = [i.sent for i in intents if _lost(i) == FAILED]
        for run in unsure:
            begins = [*others, *(one.made.by for one in free if one.file != run.file)]
            placed |= {run.id} if any(at - CLOCKS <= run.made.by for at in begins) else set()
        for at in _first_times(free):
            further = at > started[0].made.by
            if not further and any(i.sent - CLOCKS <= at and _lost(i) == FAILED for i in intents):
                continue  # what somebody else started after a write of the hub failed is of its case
            result = _unplanned_start(history, head, at, intents, again=further)
            # it may be a further start
            if result[0] == UNEXPLAINED and any(run.made.until(at) is not False for run in unsure):
                result = NOT_JUDGED_RESULT, "event_not_kept"
            cases.append(Case("ci_recover" if further else "ci_dispatch", head, at, *result))
    return cases + _undated_starts(history, [run for run in firsts if run.id not in placed])


def _undated_starts(history: History, runs: Iterable[Run]) -> list[Case]:
    """The starts of runs (`runs`: the first kept attempt of each) surely dispatched at a time nobody knows, of which no
    other case speaks: each once, by its first end, whatever open cycles it can be of. Runs of different workflows are
    one start."""
    cases: list[Case] = []
    files: dict[str, set[str]] = {}
    for run in sorted(runs, key=lambda run: run.made.by):
        if run.dispatched and run.made.known is None:
            if run.head not in files or run.file in files[run.head]:
                files[run.head] = set()
                result = _uncovered(history, "ci_dispatch", run.head) or (NOT_JUDGED_RESULT, "starter_not_kept")
                cases.append(Case("ci_dispatch", run.head, run.made.by, *result))
            files[run.head].add(run.file)
    return cases


def _ran(runs: Iterable[Run], intent: Intent, since: datetime) -> tuple[set[str], set[str]]:
    """The light workflows with a run of the head from before `since`, which a start marked `records` leaves out
    (`live._ran`), and those with one that may be from before; none for any other start. The second one after a time
    limit leaves out only those that had passed or still ran (`_kept_going`), the further one of a head (`PROVEN`) also
    those that had run more than once (`_ran_again`). That one is sent only while no workflow that lost such a run again
    is known, so each that ran more than once is one it leaves out (`check_details.RETRIED`)."""
    if intent.detail.get("records") != "true":
        return set(), set()
    known = [run for run in runs if run.head == intent.head]
    if _reason(intent) is not None:
        rules = (_kept_going, _ran_again) if PROVEN in intent.detail else (_kept_going,)
        files = {run.file for run in known}
        said = {file: {rule([run for run in known if run.file == file], since) for rule in rules} for file in files}
        surely = {file for file in files if True in said[file]}
        return surely, {file for file in files if None in said[file]} - surely
    left = {run.file for run in known if run.made.by < since}
    return left, {run.file for run in known if run.made.known is None} - left


def _kept_going(runs: Iterable[Run], since: datetime) -> bool | None:
    """The newest of the `runs` of one workflow on a head that was not skipped had succeeded before `since` or still ran
    then (`live._kept_going`); None where the kept rows do not tell: which run was the newest, whether there was one, or
    whether a further attempt of a red one had begun by then. One that still ran although a job of it was lost is sent
    again; no row says so, but such a start has its run, so it is whole either way."""
    there = [run for run in runs if run.conclusion != "skipped" and run.made.until(since) is not False]
    tries = list(_tries(there).values())
    sure = [own[0].id for own in tries if own[0].made.by < since]
    last = _last(tries, sure)
    said: set[bool] = set() if sure or not tries else {False}
    for own in tries:
        if own[0].id in last:
            over = [run for run in own if run.status == "completed" and run.ended < since]
            later = own[len(over) :]
            said |= {over[-1].conclusion == "success"} if over else set()
            said |= {True} if later else set()
            # an attempt nobody kept lies before the next one, and may have ended red by then
            said |= {False} if later and later[0].attempt > (over[-1].attempt if over else 0) + 1 else set()
    return None if len(said) > 1 else said == {True}


def _ran_again(runs: Iterable[Run], since: datetime) -> bool | None:
    """The workflow of the `runs` on a head had run more than once before `since`, counted as the hub's facts count it
    (`check_details._times`): every attempt of a run, but for its last one when that had no job. None where the kept
    rows do not tell: whether a run was there or a further attempt had begun by then, or what became of an attempt
    nobody kept."""
    least = most = 0
    for own in _tries(run for run in runs if run.made.until(since) is not False).values():
        over = [run for run in own if run.status == "completed" and run.ended < since]
        later = own[len(over) :]
        count = int(own[0].attempt == 1)  # its first attempt still ran
        if over:
            last = {"status": over[-1].status, "conclusion": over[-1].conclusion}
            count = over[-1].attempt - checks.without_job(last)
        least += count if own[0].made.until(since) else 0
        most += later[0].attempt if later else count
    return None if least <= 1 < most else least > 1


def _start(history: History, intent: Intent, files: Set[str], *, maybe: bool, whole: bool) -> tuple[str, str]:
    """The result of a start whose write did not fail: `files` are the light workflows dispatched in its time
    (`_spans`) with those it left out (`_ran`); `maybe`: so may others whose event or time the mirror does not keep,
    `whole`: with them it may be every one (`_act`). So nothing explains a start that may have been followed, and none
    that was not whole is one."""
    if files >= set(history.light):
        return AGREE, _own(intent)
    result = (UNEXPLAINED, PARTLY_FOLLOWED) if files else _unfollowed(history, intent)
    if whole or (maybe and result[0] == EXPLAINED_RESULT):
        return NOT_JUDGED_RESULT, "event_not_kept"
    return result


def _spans(history: History, intents: Sequence[Intent]) -> list[tuple[Intent, datetime, datetime | None]]:
    """The time in which a run can stand for each of the `intents` of a head and cycle, in the order in which they take
    theirs: those the hub carried out, then those that wait (`_window`, `_since`). None stands for one whose write ended
    otherwise."""
    done, waiting = [i for i in intents if _done(i)], [i for i in intents if _waiting(i)]
    return [(i, _since(intents, i), _window(history, i, others)[1]) for others in (done, waiting) for i in others]


def _act(
    history: History,
    intent: Intent,
    runs: Iterable[Run],
    unsure: Iterable[Run],
    *,
    since: datetime,
    until: datetime | None,
    left: Set[str],
) -> tuple[dict[str, Run], list[Run], bool]:
    """The start `intent` as one act, whose runs all began within one hour, also where a repeated start completed an
    earlier one: the first of `runs` (in their order) of every light workflow in its stay that began from `since` to
    `until`, those `unsure` that may be of it, and whether they complete it within the same hour, with the workflows it
    may have `left` out: a start of those alone is none. One without a kept
    begin may have begun at any time from `since` until its end, so it is of an hour only where that begins before its
    end: one hour has to hold the begins of them all."""
    stay = _stay_of(history, intent.head, intent.sent)

    def within(run: Run) -> bool:
        at = run.made.by
        if run.made.known is None:
            return at >= since
        ended = until is not None and at >= until
        return at >= since and not ended and _stay_of(history, intent.head, at, github=True) == stay

    own: dict[str, Run] = {}
    for run in filter(within, runs):
        first = next(iter(own.values()), run)
        if run.made.by - first.made.by < LEFT_WITHIN:
            own.setdefault(run.file, run)
    maybe = [run for run in unsure if within(run)]
    dated = [run for run in (*own.values(), *maybe) if run.made.known is not None]
    # the earliest hour that still holds each dated run: a later one holds no further begin of an undated one
    begins = {max(since, run.made.by - LEFT_WITHIN + timedelta(microseconds=1)) for run in dated}
    for begin in sorted({since, *begins}):
        hour = [run for run in dated if begin <= run.made.by < begin + LEFT_WITHIN]
        files = {run.file for run in (*hour, *(r for r in maybe if r.made.known is None and r.made.by >= begin))}
        if files and files | left >= set(history.light) and all(run in hour for run in own.values()):
            return own, maybe, True
    return own, maybe, False


def _first_times(runs: Sequence[Run]) -> list[datetime]:
    """When each start among `runs` (in their order) began: runs of different workflows within `CLOCKS` are one."""
    times: list[datetime] = []
    files: set[str] = set()
    for run in runs:
        if not times or run.made.by - times[-1] > CLOCKS or run.file in files:
            times.append(run.made.by)
            files = set()
        files.add(run.file)
    return times


def _unplanned_start(
    history: History, head: str, at: datetime, intents: Sequence[Intent], *, again: bool
) -> tuple[str, str]:
    """The result of a start at `at` that stands for none of the `intents` of its head and cycle. The planner's status
    says that it had to record one where every intent came before the start and was lost by then. Otherwise the start is
    another's: the planner recorded its own later, or had one that may still run, and the hub does not keep whose the
    other one is, nor why a head was started `again`."""
    state: State = "starter_not_kept"
    if not again and all(intent.sent <= at and _lost(intent) is not None for intent in intents):
        # the last of what the start waited for: the clean Review 1, and a start of the hub that no longer held
        reviews = [r.at for r in history.reviews if r.head == head and r.run == 1 and r.clean and r.at <= at]
        since = max([*sorted(reviews)[:1], *(intent.sent for intent in intents)], default=EVER)
        state = Span(since, at, None if reviews else "starter_not_kept")
    result = _missing(history, "ci_dispatch", head, _stay_of(history, head, at, github=True), state)
    if again and history.person_retries and result == (NOT_JUDGED_RESULT, "starter_not_kept"):
        return EXPLAINED_RESULT, "person_retry"
    return result


def _reruns(history: History, runs: Sequence[Run]) -> list[Case]:
    """The re-runs of each head: its intents, and each further attempt that stands for none."""
    planned = _by_head(history, "ci_rerun")
    again: dict[str, list[Run]] = {}
    for run in sorted(runs, key=lambda r: (r.attempt, r.ended)):
        if run.attempt > 1:
            again.setdefault(run.head, []).append(run)
    cases = []
    for head in dict.fromkeys([*planned, *again]):
        intents, free = planned.get(head, []), again.get(head, [])
        waiting = [intent for intent in intents if _waiting(intent)]
        for intent in [*filter(_done, intents), *waiting]:
            until = _first(*(i.sent for i in waiting if intent in waiting and i.sent > intent.sent))
            near = [r for r in free if until is None or r.ended < until]
            result, followed = _rerun(history, intent, runs, near)
            free = [run for run in free if run not in followed]
            cases.append(intent.case(*result))
        cases += [i.case(*lost) for i in intents if (lost := _lost(i)) is not None]
        for attempt in sorted({run.attempt for run in free}):
            at = max(run.ended for run in free if run.attempt == attempt)
            result = _missing(history, "ci_rerun", head, _stay_of(history, head, at), "starter_not_kept")
            if history.person_retries and result == (NOT_JUDGED_RESULT, "starter_not_kept"):
                result = EXPLAINED_RESULT, "person_retry"
            cases.append(Case("ci_rerun", head, at, *result))
    return cases


def _not_rerun(history: History, intent: Intent, missed: Sequence[Run]) -> tuple[str, str]:
    """The result of a re-run the hub does not send itself (mode `shadow`) and none of the runs `missed` followed: a
    session re-runs by the coordinator's job. Once the coordinator gave that job since those runs began, also before the
    planner recorded the step, no wait explains the missing attempt, neither its own nor the one for the fix after
    it."""
    since = min((run.made.after for run in missed), default=EVER)
    dated = all(run.made.known is not None for run in missed)
    gave = parity_waits.gave(
        history.drives, parity_waits.RERUN, intent.head, since, _left(history, intent.head, intent.sent)
    )
    if gave and dated:
        return UNEXPLAINED, NOTHING_FOLLOWED
    if _undated(history, intent.head, intent.sent):  # it may have ended the state long before its own end
        return NOT_JUDGED_RESULT, "state_not_kept"
    drove = _drove(history, intent)
    if isinstance(drove, str):
        return NOT_JUDGED_RESULT, drove
    result = _held_back(history, intent, drove)
    if result[0] == EXPLAINED_RESULT and gave is not False:
        return NOT_JUDGED_RESULT, "state_not_kept" if gave else "jobs_cut"
    return result


WORLDS = 100
"""The most possible worlds one case is judged in; beyond them it is not judged."""


def _agreed(said: Iterable[tuple[str, str]], unknown: str) -> tuple[str, str]:
    """The one result of a case that was judged in every possible world: a verdict only where all of them agree on it,
    else not judged for what is `unknown`. Differences alone stay one, with the cause that says least."""
    found = set(said)
    if len(found) == 1:
        return found.pop()
    if {result for result, _ in found} == {UNEXPLAINED}:
        return min(found, key=lambda one: UNEXPLAINED_CAUSES.index(one[1]))
    return NOT_JUDGED_RESULT, unknown


def _rerun(
    history: History, intent: Intent, runs: Sequence[Run], free: Sequence[Run]
) -> tuple[tuple[str, str], list[Run]]:
    """The result of a re-run, and the attempts among `free` that can stand for it: judged in each possible world of
    what the mirror lacks of the runs of the head (`_as_it_was`), so nothing takes an unknown time for a known one."""
    own = {(run.id, run.attempt): run for run in runs if run.head == intent.head}
    left = _left(history, intent.head, intent.sent)
    each = [_as_it_was(intent, attempts, left) for attempts in _tries(own.values()).values()]
    if prod(map(len, each)) > WORLDS:
        return (NOT_JUDGED_RESULT, "state_not_kept"), [run for run in free if (run.id, run.attempt) in own]
    said, taken = [], set[tuple[int, int]]()
    for world in product(*each):
        there = [run for attempts in world for run in attempts]
        lacked = [run for run in there if run.attempt > 1 and (run.id, run.attempt) not in own]
        near = [*free, *(run for run in lacked if run.ended >= intent.sent - CLOCKS)]
        near.sort(key=lambda run: (run.attempt, run.ended))
        result, followed, missed = _reran(history, intent, there, near)
        if result == (UNEXPLAINED, NOTHING_FOLLOWED) and intent.mode == "shadow":
            result = _not_rerun(history, intent, [own.get((run.id, run.attempt), run) for run in missed])
        said.append(result)
        taken |= {(run.id, run.attempt) for run in followed}
    # where the one that followed is lacking, the next kept one of the run shows it
    lacking = {ident for ident, attempt in taken if (ident, attempt) not in own}
    known = [run for run in free if (run.id, run.attempt) in taken or run.id in lacking]
    return _agreed(said, "state_not_kept"), known


def _as_it_was(intent: Intent, own: Sequence[Run], left: datetime | None) -> list[list[Run]]:
    """The attempts of a run as they can have been for the re-run `intent`, whose pull request left the head at `left`,
    where `own` are the kept ones in their order: each choice differs in what the re-run could select or what followed
    it (`_selected`, `_reran`). A red run without a known begin had begun when the re-run was sent, within the clocks
    or later. A first attempt that is not kept was red before or after that, or not red; a second one that is not kept
    had ended before it, or followed it in time or with the next kept one."""
    tiny, first, sent = timedelta(microseconds=1), own[0], intent.sent
    red = first.attempt > 1 or first.conclusion in RED
    if red and intent.claimed is None and first.made.until(sent) is None:
        begins = {sent, min(sent + CLOCKS, first.made.by), first.made.by}
        return [
            attempts
            for begin in sorted(begins)
            for attempts in _as_it_was(intent, [replace(run, created_at=begin) for run in own], left)
        ]
    worlds = [list(own)]
    near = [run for run in own if run.attempt > 1 and run.ended >= sent - CLOCKS]
    if first.attempt > 1:
        lacks = replace(first, attempt=1, status="completed", conclusion="failure")
        late = min(first.ended, left or first.ended) - tiny
        ends = {min(sent - 2 * CLOCKS, late), *((late,) if late > sent + CLOCKS else ())}
        for end in sorted(ends) if near[:1] == [first] else ():  # each with what its second attempt can have been
            worlds += _as_it_was(intent, [replace(lacks, ended=end), *own], left)
    elif len(own) > 1 and own[1].attempt > 2 and near[:1] == [own[1]]:
        lacks = replace(own[1], attempt=2, status="completed", conclusion="cancelled")
        ends = {max(first.ended, sent) + tiny, *((sent - 2 * CLOCKS,) if first.ended <= sent else ())}
        worlds += [[first, replace(lacks, ended=end), *own[1:]] for end in sorted(ends) if end < own[1].ended]
    return worlds


def _reran(
    history: History, intent: Intent, runs: Sequence[Run], free: Sequence[Run]
) -> tuple[tuple[str, str], list[Run], list[Run]]:
    """The result of a re-run in one possible world, the attempts among `free` that stand for it, and the runs of the
    pull request without one. It asks for a further attempt of every run it could select (`_selected`) of the pull
    request's own then (`Run.named_by`). The mirror keeps the end of an attempt, never its beginning,
    so one that ended after the pull request had left the head proves nothing; a run without a further attempt was
    surely missed, whatever the others show. It is an agreement only where the rows prove that one of the runs that
    followed is the pull request's own."""
    left = _left(history, intent.head, intent.sent)
    first = _selected(intent, runs, left, {run.id for run in free})
    seen = {run.id for run in first if run.ended <= intent.sent + CLOCKS}
    red = {run.id for run in first}
    owned = {run.id: run.named_by(intent) for run in first}
    asked = {ident for ident in red if owned[ident] is not False}
    again = {run.id: run for run in reversed(free) if run.id in red}  # one of a shared run beside them decides nothing
    followed = {ident for ident in again if ident in asked}
    late = {ident for ident in followed if left is not None and again[ident].ended >= left + CLOCKS}
    missing = {ident for ident in asked - followed if owned[ident]}
    if not asked:
        result = (EXPLAINED_RESULT, "run_shared") if red else (NOT_JUDGED_RESULT, "state_not_kept")
    elif not late and followed == asked:
        proven = any(owned[ident] for ident in followed)
        result = (AGREE, _own(intent)) if proven else (NOT_JUDGED_RESULT, "owner_not_kept")
    else:
        result = _unfollowed(history, intent)
        # some followed in time: explained only where the pull request moved on while the hub still waited for the rest
        waited = late == followed or seen & asked <= followed
        if followed and missing and not (waited and result[0] == EXPLAINED_RESULT):
            result = UNEXPLAINED, PARTLY_FOLLOWED
        elif not missing and (result[0] == UNEXPLAINED or followed - late):  # the departure is no reason for these
            result = NOT_JUDGED_RESULT, "came_late" if late else "owner_not_kept"
    return result, list(again.values()), [run for run in first if run.id in missing]


def _selected(intent: Intent, runs: Sequence[Run], left: datetime | None, again: Set[int]) -> list[Run]:
    """The first attempts among the `runs` of a head that the re-run `intent` could select: red, and without a further
    attempt that had ended before. The hub decides at its claim, and takes each that had ended by then (`runs.rerun`):
    it waits while one still goes (`runs.going`). Any other path is asked for each that had begun when the planner
    recorded the step, also one that ended red later, as long as the pull request was at the head (until `left`). Of
    one the clocks put right after that time nobody knows it: it counts only where it followed (`again`) or where no
    other one is there. Where the intent names its runs (`plan.RERUNS`), any other counts only where it followed: the
    hub leaves it alone unless the triage named it by the claim, which no row keeps."""
    before = {run.id for run in runs if run.attempt > 1 and run.ended < intent.sent - CLOCKS}
    red = [run for run in runs if run.attempt == 1 and run.conclusion in RED and run.id not in before]
    if RERUNS in intent.detail:
        named = {int(ident) for ident in intent.detail[RERUNS].split(",") if ident}
        red = [run for run in red if run.id in named or run.id in again]
    if intent.claimed is None:
        red = [run for run in red if left is None or run.ended < left or run.ended <= intent.sent + CLOCKS]
    times = [(run, run.made.by if intent.claimed is None else run.ended) for run in red]
    sure = [run for run, at in times if at <= intent.sent]
    maybe = [run for run, at in times if intent.sent < at <= intent.sent + CLOCKS]
    return [*sure, *(run for run in maybe if not sure or run.id in again)]


def _departure(history: History, head: str, at: datetime, early: timedelta = timedelta()) -> datetime | None:
    """The end of the stay at `head` that `at` belongs to, where the pull request had left it by `at`, or within `early`
    after it: None while it is open at it, `EVER` when the kept changes never showed it there."""
    stay = _stay_of(history, head, at)
    if stay is None:
        return EVER
    return stay.until if stay.until is not None and stay.until <= at + early else None


def _named_by(intent: Intent, run: Run) -> bool | None:
    """The cancel `intent` may name `run`: it is no dispatched run (`run_starter`) nor another pull request's as well,
    and it had been started when the cancel was sent. None where the mirror does not say when it was, what started it or
    whose it is."""
    own, made = run.named_by(intent), run.made.until(intent.sent)
    if run.dispatched or own is False or made is False:
        return False
    return None if None in (made, own, run.dispatched) else True


def _behind(run: Run, runs: Iterable[Run], at: datetime) -> bool:
    """An earlier attempt of `run` still went at `at`, so this one began only later: nothing sent then can name it."""
    return any(r.id == run.id and r.attempt < run.attempt and r.ended > at for r in runs)


def _cancels(history: History, runs: Sequence[Run]) -> list[Case]:
    """The cancels of each departure from a head (`_departure`): its intents and the runs that ended cancelled after it
    and before the next one. The runs of one departure are one cancel, so they stand for one intent. A dispatched run
    is none of them, whoever ended it."""
    planned: dict[tuple[str, datetime | None], list[Intent]] = {}
    for head, intents in _by_head(history, "ci_cancel").items():
        for intent in intents:
            planned.setdefault((head, _departure(history, head, intent.sent)), []).append(intent)
    ended: dict[tuple[str, datetime | None], list[Run]] = {}
    for run in sorted(runs, key=lambda r: r.ended):
        if run.conclusion == "cancelled" and not run.dispatched:
            ended.setdefault((run.head, _departure(history, run.head, run.ended, CLOCKS)), []).append(run)
    cases = []
    for key in dict.fromkeys([*planned, *ended]):
        (head, left), cancelled = key, ended.get(key, [])
        intents = sorted(planned.get(key, []), key=lambda i: (not _done(i), i.sent))
        met = False
        for intent in intents:
            # the end of a run the cancel cannot name proves none; another path may have ended the others before the
            # planner's record, but never before the hub's own cancel
            named = [run for run in cancelled if _named_by(intent, run) is not False]
            own = [run for run in named if not _behind(run, runs, intent.sent)]
            known = left is not None and left != EVER and not _done(intent)
            answered = [run for run in own if known or run.ended >= intent.sent - CLOCKS]
            if left is None or met or _lost(intent) is not None:
                answered = []
            met = met or bool(answered)
            result = _cancel(history, intent, runs, cancelled, answered)
            # one that went on makes a difference whatever became of the attempts nobody kept
            if _lost(intent) is None and result[0] != UNEXPLAINED and _lacks_cancelled(intent, runs, left):
                result = NOT_JUDGED_RESULT, "state_not_kept"
            cases.append(intent.case(*result))
        if cancelled and not met:
            tried = any(_lost(intent) is None for intent in intents)
            result = _unplanned_cancel(history, head, None if tried else left)
            kept = [run for run in cancelled if run.dispatched is False]
            if result[0] == UNEXPLAINED and not kept:
                result = NOT_JUDGED_RESULT, "event_not_kept"
            cases.append(Case("ci_cancel", head, (kept or cancelled)[0].ended, *result))
    return cases


def _unplanned_cancel(history: History, head: str, left: datetime | None) -> tuple[str, str]:
    """The result of the cancelled runs of the departure at `left` without an intent."""
    uncovered = _uncovered(history, "ci_cancel", head)
    if uncovered is not None:
        return uncovered
    stay = next((stay for stay in _stays(history, head) if left is not None and stay.until == left), None)
    cause = "canceller_not_kept" if stay is None or left is None else _unseen_cancel(history, head, stay.since, left)
    return (UNEXPLAINED, NO_INTENT) if cause is None else (NOT_JUDGED_RESULT, cause)


def followed(history: History, run: Run) -> str | None:
    """The head that followed the one of `run` at the departure its end belongs to, whose statuses say whether the
    planner had to cancel it (`_unseen_cancel`); None while it belongs to none."""
    left = _departure(history, run.head, run.ended, CLOCKS)
    return None if left is None or left == EVER else head_at(history, left)


def _unseen_cancel(history: History, head: str, since: datetime, left: datetime) -> str | None:
    """Why the kept rows do not say that the planner had to cancel the runs of `head`, which the pull request was at
    from `since` to `left`; None where they do: it had recorded the head, had a pass to see that the pull request left
    it, and had a status of the head it saw then - the next one, or the same one of a closed pull request. It plans a
    cancel whatever that status is (`plan.plan`)."""
    back = _first(*(c.at for c in history.changes if c.kind in ("head", "reopened") and c.at > left))
    if left - since < PASS or (back is not None and back - left < PASS):
        return "between_passes"
    current = head_at(history, left)
    until = left if current == head else back
    views = [view for view in _views(history, current) if until is None or view[0] < until]
    if not views or not any(at < left for at, _, _ in _views(history, head)):
        return "planner_silent"
    if history.route is None:
        return "route_not_kept"
    saw = any(not _blocks(text, "ci_cancel", shown=True) and (end is None or end > left) for _, end, text in views)
    return None if saw else "planner_waited"


def _lacks_cancelled(intent: Intent, runs: Iterable[Run], left: datetime | None) -> bool:
    """An attempt the mirror lacks (`_gaps`) of a run the cancel `intent` may name may have gone when it was sent, or
    since the departure at `left` that another path may have answered before."""
    since = min(intent.sent, left or intent.sent)
    named = [run for run in runs if run.head == intent.head and _named_by(intent, run) is not False]
    gaps = [gap for own in _tries(named).values() for gap in _gaps(own)]
    return any((one is None or one.ended <= intent.sent) and run.ended + CLOCKS > since for one, run in gaps)


def _unsure(intent: Intent, runs: Sequence[Run]) -> str:
    """Why nothing says that the cancel `intent` could name one of `runs`."""
    if any(run.dispatched is None for run in runs):
        return "event_not_kept"
    return "owner_not_kept" if any(run.named_by(intent) is None for run in runs) else "came_late"


def _cancel(
    history: History, intent: Intent, runs: Sequence[Run], cancelled: Sequence[Run], answered: Sequence[Run]
) -> tuple[str, str]:
    """The result of a cancel; `cancelled`: the runs of its departure that ended cancelled, `answered`: those that can
    stand for it. An attempt that followed one still going then came later, and of any other further attempt the mirror
    does not keep whether it had begun."""
    lost = _lost(intent)
    if lost is not None:
        return lost
    going = [
        run
        for run in runs
        if run.head == intent.head
        and run.made.until(intent.sent) is not False
        and (run.status != "completed" or run.ended > intent.sent)
        and not _behind(run, runs, intent.sent)
    ]
    own = [run for run in going if _named_by(intent, run) is not False]
    # one that ended by itself before the cancel could reach it was not left going, one a later departure ended was
    reached = intent.sent + PASS + CLOCKS
    stayed = [run for run in own if run not in cancelled and (run.status != "completed" or run.ended > reached)]
    alone = not stayed and not any(run in cancelled for run in own)
    if answered and not stayed:
        named = any(_named_by(intent, run) for run in answered)
        return (AGREE, _own(intent)) if named else (NOT_JUDGED_RESULT, _unsure(intent, answered))
    if not answered and not own:
        shared = any(not run.dispatched for run in going)
        return EXPLAINED_RESULT, "run_shared" if shared else "run_starter" if going else "nothing_to_cancel"
    back = _first(*(stay.since for stay in _stays(history, intent.head) if stay.since > intent.sent))
    if alone or (back is not None and back - intent.sent < PASS):
        return NOT_JUDGED_RESULT, "between_passes"
    if not any(run.attempt == 1 and _named_by(intent, run) for run in stayed or own):
        return NOT_JUDGED_RESULT, _unsure(intent, stayed or own)
    return UNEXPLAINED, PARTLY_FOLLOWED if answered else NOTHING_FOLLOWED


def _paired(
    history: History, intents: Sequence[Intent], times: Sequence[datetime], turns: Sequence[datetime]
) -> dict[int, Intent]:
    """The intent each of the draft changes at `times` (in their order) stands against, by the place of the change. An
    intent takes the first free one of its time (`_window`), which ends at the next of `turns` (what undoes the step)
    and at the next record of the same step. The intents the hub carried out go first."""
    free = list(range(len(times)))
    found: dict[int, Intent] = {}
    waiting = [intent for intent in intents if _waiting(intent)]
    for intent in [*filter(_done, intents), *waiting]:
        since, until = _window(history, intent, () if _done(intent) else waiting, turns)
        near = [n for n in free if times[n] >= since and (until is None or times[n] < until)]
        place = next((n for n in near if _done(intent) or _turned(history, intent, times[n]) != FORBIDS), None)
        if place is not None:
            free.remove(place)
            found[place] = intent
    return found


def _matched(history: History, intent: Intent, at: datetime) -> tuple[str, str]:
    """The result of `intent` with what followed it at `at`: no agreement is proven where the planner's status had just
    come to refuse the step."""
    if _done(intent) or _turned(history, intent, at) is None:
        return AGREE, _own(intent)
    return NOT_JUDGED_RESULT, "between_passes"


def _beside(history: History, own: Intent, records: Iterable[Intent], turns: Sequence[datetime]) -> Intent | None:
    """The planner's record nearest to the hub's `own` one of the same transition."""
    same = [record for record in records if _waiting(record) and _one_turn(history, own, record, turns)]
    return min(same, key=lambda record: abs(record.sent - own.sent), default=None)


def _one_turn(history: History, one: Intent, other: Intent, turns: Sequence[datetime]) -> bool:
    """Both intents are of the same transition: in the same stay at the head, and with none of `turns` (what undoes the
    step) between them."""
    first, last = sorted((one.sent, other.sent))
    stays = [_stay_of(history, intent.head, intent.sent) for intent in (one, other)]
    return stays[0] == stays[1] and not any(first < turn <= last for turn in turns)


def _again(history: History, own: Sequence[Intent], turns: Sequence[datetime]) -> list[Intent]:
    """The writes among the hub's `own` that it carried out after another one of the same transition: the sessions of a
    task ask for one Ready within seconds, and the writer ends each further one as done, since the pull request already
    is what it asks for (`ready`)."""
    done = sorted(filter(_done, own), key=lambda intent: intent.sent)
    return [one for n, one in enumerate(done) if any(_one_turn(history, first, one, turns) for first in done[:n])]


def _unrecorded(
    history: History, writes: Iterable[Intent], intents: Sequence[Intent], turns: Sequence[datetime]
) -> list[Intent]:
    """The `intents` without the planner's record beside each of the hub's `writes` (`_beside`). One that ended without
    being carried out stands for no record from after its claim: the planner then still wanted the step. Nor does it
    for one that could not run any more at its claim: nobody carried that out in its hour."""
    rest = list(intents)
    for own in writes:
        near = [i for i in rest if i.mode != "hub" and (_lost(own) is None or i.sent <= own.sent <= i.expires)]
        record = _beside(history, own, near, turns)
        if record is not None:
            rest.remove(record)
    return rest


def _transitions(history: History, kind: str) -> list[Case]:
    """`ready` or `draft_hold`: the draft changes of each head and its intents, paired by `_paired`. The hub's own write
    (mode `hub`) and the planner's record of the same transition (`_beside`) are judged once, and so are several of its
    writes of one (`_again`)."""
    into = kind == "draft_hold"
    turns = [change.at for change in history.changes if change.kind == "draft" and (change.new == "true") != into]
    changes: dict[str, list[datetime]] = {}
    for change in history.changes:
        if change.kind == "draft" and (change.new == "true") == into:
            changes.setdefault(head_at(history, change.at), []).append(change.at)
    planned: dict[str, list[Intent]] = {}
    for intent in history.intents:
        if intent.kind == kind:
            planned.setdefault(intent.head, []).append(intent)
    cases = []
    for head in dict.fromkeys([*planned, *changes]):
        intents, times = planned.get(head, []), changes.get(head, [])
        own = [intent for intent in intents if intent.mode == "hub"]
        records = [intent for intent in intents if intent.mode != "hub"]
        written = [intent for intent in own if _lost(intent) is None]
        records = _unrecorded(history, written, records, turns)
        paired = _paired(history, sorted([*own, *records], key=lambda i: i.sent), times, turns)
        met = {id(intent) for intent in (*paired.values(), *_again(history, own, turns))}
        for n, at in enumerate(times):
            if n in paired:
                cases.append(paired[n].case(*_matched(history, paired[n], at)))
            else:
                cases.append(Case(kind, head, at, *_unplanned_transition(history, head, into, at)))
        # a record nothing followed whose transition an ended write of the hub stands for is judged once, by that write
        alone = [intent for intent in [*own, *records] if id(intent) not in met]
        lost = [intent for intent in own if _lost(intent) is not None]
        for intent in _unrecorded(history, lost, alone, turns):
            result = _unfollowed(history, intent)
            recorded = into and intent.mode != "hub" and not _done(intent) and result == (UNEXPLAINED, NOTHING_FOLLOWED)
            cases.append(intent.case(*(HOLD_RECORDED if recorded else result)))
    return cases


def _unplanned_transition(history: History, head: str, into: bool, at: datetime) -> tuple[str, str]:
    near = [(abs(when - at), login) for to, when, login in history.actors or () if to == into and login is not None]
    apart, login = min(near, default=(ACTOR_WITHIN, None))
    known = login is not None and apart <= ACTOR_WITHIN
    if known and _human(login):
        return EXPLAINED_RESULT, "person_draft" if into else "person_ready"
    # the planner plans no second Ready of a head before a hold of its own, and no second hold before the first one was
    # shown (`plan.Done.last_transition`)
    kind = "draft_hold" if into else "ready"
    steps = [i for i in history.intents if i.head == head and i.kind in ("ready", "draft_hold") and _lost(i) is None]
    last = max((intent for intent in steps if intent.sent < at), key=lambda i: i.sent, default=None)
    once = last is not None and last.kind == kind
    if into and last is not None:
        held = [c.at for c in history.changes if c.kind == "draft" and c.new == "true"]
        once = once and not any(last.sent < when < at for when in held)
    # nor does any row keep whether the pull request was to go back for its hold, without which none is planned
    unknown = "recorded_once" if once else "send_back_not_kept" if into else None
    before = head_at(history, at - timedelta(microseconds=1))
    return _sudden(history, kind, before, at, known=known, unknown=unknown)


def _sudden(
    history: History, kind: str, head: str, at: datetime, *, known: bool, unknown: str | None
) -> tuple[str, str]:
    """The result of a step of `head` at `at` without an intent. The state it ended began with the last thing that
    can have ended the planner's status before it (`_changed`): what cannot leaves the refusal as it stood. `known`: the
    hub knows who did it; `unknown`: why no kept row shows that the planner had to record the step."""
    before = at - timedelta(microseconds=1)
    state = Span(_changed(history, kind, head, at), at, unknown)
    result = _missing(history, kind, head, _stay(history, head, before), state)
    return _nobody_named(history) if result[0] == UNEXPLAINED and not known else result


class Merge(NamedTuple):
    """The merge of `head`."""

    head: str
    seen: datetime
    """When the hub saw it: its day, and its place among the kept changes."""
    at: datetime
    """When it happened by GitHub's time, but never before the pull request came to the head: what it answers, and what
    the planner said then."""


def _merges(history: History) -> list[Case]:
    """The merge requests of each head and the merge. A merge after a return to draft or a close is no answer to an
    intent from before it, nor one while the planner's status refused it (`_turned`), and the planner records none again
    for the same head. The light checks and the origin of a merge come before every agreement; one of a head that was
    not green is a case of its own beside the intent it followed (module docstring)."""
    planned = _by_head(history, "merge_request")
    merged: dict[str, Merge] = {}
    for change in history.changes:
        if change.kind == "merged":
            head, seen = head_at(history, change.at), change.at
            at = min(seen, max(history.merged_at or seen, _came(history, head, seen)))
            merged[head] = Merge(head, seen, at)
    drafts = [change.at for change in history.changes if change.kind == "draft" and change.new == "true"]
    cases = []
    for head, intents in planned.items():
        for intent in intents:
            merge, event = merged.get(head), None
            if merge is not None and _merges_for(history, intent, merge, drafts):
                event = merge.seen
                del merged[head]
                checks = _merge_checks(history, merge)
                result = checks or _merged_by(history, head) or _matched(history, intent, merge.at)
                if result[0] == AGREE and ("coordinator", head) in history.requests:
                    result = AGREE, OWN_WRITE
                elif result[0] == AGREE and not _merger_known(history, head):
                    result = _nobody_named(history)
                elif result[0] == UNEXPLAINED:
                    cases.append(Case("merge_request", head, merge.seen, *result))
                    result = NOT_JUDGED_RESULT, "merge_counted"
            elif intent.detail.get("needs_person") == "true":
                result = EXPLAINED_RESULT, "needs_person"
            else:
                result = _unfollowed(history, intent, drafts)
            cases.append(replace(intent.case(*result), event=event))
    for head, merge in merged.items():
        once = any(intent.sent < merge.at for intent in planned.get(head, []))
        unknown = "recorded_once" if once else None
        known = _merger_known(history, head)
        result = (
            _merge_checks(history, merge)
            or _merged_by(history, head)
            or _sudden(history, "merge_request", head, merge.at, known=known, unknown=unknown)
        )
        cases.append(Case("merge_request", head, merge.seen, *result))
    return cases


def _merges_for(history: History, intent: Intent, merge: Merge, drafts: Iterable[datetime]) -> bool:
    """The merge can stand for `intent`: it happened after it, in the same stay, with no return to draft between them
    and while the planner's status did not refuse it."""
    gone = _gone(history, intent)
    if merge.at < intent.sent - CLOCKS or (gone is not None and merge.seen >= gone):
        return False
    if any(intent.sent < draft < merge.seen for draft in drafts):
        return False
    return _turned(history, intent, merge.at) != FORBIDS


def _merge_checks(history: History, merge: Merge) -> tuple[str, str] | None:
    """What the light checks of the head say of its `merge`, whoever merged it and whether the planner recorded an
    intent or not: a difference where they were not green when it happened, nor within the clocks of it: one was red,
    still ran or never had. Not judged where no row proves either; None where they were green, or where no merge waits
    for a kept run: of a pull request that is no ordinary one, and where the platform runs them itself or the hub knows
    none."""
    if history.route in ("release", "off_route") or history.platform_runs or not history.light:
        return None
    unproven, merged = _unread(history, merge.head), history.merged_at
    if unproven is not None or merged is None:
        return NOT_JUDGED_RESULT, unproven or "state_not_kept"
    said = [_lights(history, merge.head, at) for at in (merged, merged - CLOCKS, merged + CLOCKS)]
    if said[0] == "passed":
        return None
    if UNSURE in said:
        unproven = "state_not_kept"
    elif "passed" in said:
        unproven = "between_passes"
    elif history.route is None:
        unproven = "route_not_kept"
    elif merge.head in history.elsewhere:  # a run that names other pull requests alone may have made the commit green
        unproven = "owner_not_kept"
    return (UNEXPLAINED, MERGED_NOT_GREEN) if unproven is None else (NOT_JUDGED_RESULT, unproven)


def _merged_by(history: History, head: str) -> tuple[str, str] | None:
    """A person's own step where one merged `head` or ordered it, whether the planner recorded an intent or not; None
    where the merge can say something of the handoff."""
    origins = {origin for origin, of in history.requests if of == head}
    ordered = origins & PERSON_ORIGINS or (not origins and _human(history.merged_by))
    return (EXPLAINED_RESULT, "person_merge") if ordered else None


def _merger_known(history: History, head: str) -> bool:
    """A kept row says who merged `head`."""
    return history.merged_by is not None or any(of == head for _, of in history.requests)


def _nobody_named(history: History) -> tuple[str, str]:
    """The result of a step whose actor decides and no kept row names."""
    return NOT_JUDGED_RESULT, "mirror_not_current" if history.actors is None else "actor_not_kept"


PERSON_ORIGINS = frozenset({"api", "merge_order", "release"})
"""The origins of a merge request that name a person's request or order (`merging.requests`); `auto_merge`,
`coordinator` and `records_outside` are the hub's own."""


def judge(history: History, since: datetime, until: datetime) -> list[Case]:
    """The cases of `[since, until)` (module docstring), in their order of time."""
    return _within(_cases(history), since, until)


def _within(cases: Iterable[Case], since: datetime, until: datetime) -> list[Case]:
    return sorted((c for c in cases if since <= c.at < until), key=lambda c: (c.at, c.kind, c.head))


def _cases(history: History) -> list[Case]:
    """The cases of every time."""
    history = replace(history, runs=None if history.runs is None else _alike(history.runs))
    cases = [case for kind in ORDERS for case in _orders(history, kind)]
    unread = _unread(history)
    if unread is None:
        runs = history.runs or ()
        found = [*_starts(history, runs), *_reruns(history, runs), *_cancels(history, runs)]
        for case in found:
            lost = _unread(history, case.head)
            cases.append(case if lost is None else replace(case, result=NOT_JUDGED_RESULT, cause=lost))
    else:
        cases += [i.case(NOT_JUDGED_RESULT, unread) for i in history.intents if i.kind in RUN_KINDS]
    cases += [*_transitions(history, "ready"), *_transitions(history, "draft_hold"), *_merges(history)]
    cases += [i.case(NOT_JUDGED_RESULT, NO_FACT[i.kind]) for i in history.intents if i.kind in NO_FACT]
    cases += [
        Case(kind, head, at, NOT_JUDGED_RESULT, NO_FACT[kind]) for kind, head, at in history.jobs if kind in NO_FACT
    ]
    return cases


def judge_again(history: History, since: datetime, until: datetime, seen: datetime) -> list[Case]:
    """`judge` for a day that was compared before, the first time at `seen`. A case that is a difference by what the hub
    had kept by then, but none any more by what came later, is not judged (`seen_later`): what is newer than the first
    comparison never takes a difference away. Each run whose state is newer counts then as not kept or as one that still
    went, each on its own (`_differed`), since the mirror overwrites the state it had.
    What the later rows say may give the same event another place: a merge that is no difference any more is judged with
    its intent, at the time and on the day of that one, and a start or a cancel is dated by its first kept run. So the
    differences of every day are asked (`Case.event`), and one without a case of its own any more stays one, at the time
    it had."""
    differed, open_heads = _differed(history, seen)

    def lost(case: Case) -> bool:
        times = (case.at, case.event)
        found = any((case.kind, case.head, at) in differed for at in times)
        beyond = case.head in open_heads and any(at is not None and at <= seen for at in times)
        return case.result in (AGREE, EXPLAINED_RESULT) and (found or beyond)

    cases = _cases(history)
    found = [replace(case, result=NOT_JUDGED_RESULT, cause="seen_later") if lost(case) else case for case in cases]
    gone = differed - {(case.kind, case.head, case.at) for case in found}
    return _within([*found, *(Case(*about, NOT_JUDGED_RESULT, "seen_later") for about in gone)], since, until)


def _differed(history: History, seen: datetime) -> tuple[set[tuple[str, str, datetime]], set[str]]:
    """What was a difference by `seen` in one of the possible worlds of the hub then, by its kind, head and time, and
    the heads whose late runs make more of them than `WORLDS`, which nobody judged all. Of a run whose state is newer
    than `seen` nobody knows whether the mirror had it, unless it was made only later (`_as_it_went`); the runs of one
    head say nothing of another."""
    kept = [run for run in history.runs or () if run.written <= seen]
    late: dict[str, list[list[Run]]] = {}
    asked = {head: _asked(history, intents) for head, intents in _by_head(history, "ci_rerun").items()}
    for tries in _tries(_alike(history.runs or ())).values():
        for n, run in enumerate(tries):
            if run.written > seen and run.made.until(seen) is not False:
                late.setdefault(run.head, []).append(_as_it_went(run, tries[:n], seen, asked.get(run.head, ())))
    before = _by(replace(history, runs=None if history.runs is None else tuple(kept)), seen)
    differed = {(c.kind, c.head, c.at) for c in _cases(before) if c.result == UNEXPLAINED and c.at <= seen}
    many: set[str] = set()
    for head, own in late.items():
        alone = replace(
            before,
            intents=tuple(i for i in before.intents if i.head == head or i.kind == "status"),
            jobs=tuple(job for job in before.jobs if job[1] == head),
        )
        mine = [run for run in kept if run.head == head]
        beyond = prod(len(went) + 1 for went in own) > WORLDS
        if beyond:
            many.add(head)
        for choice in [[went[-1] for went in own]] if beyond else product(*([None, *went] for went in own)):
            runs = (*mine, *(run for run in choice if run is not None))
            cases = [case for case in _cases(replace(alone, runs=runs)) if case.head == head and case.at <= seen]
            differed |= {(case.kind, head, case.at) for case in cases if case.result == UNEXPLAINED}
    return differed, many


def _asked(history: History, intents: Sequence[Intent]) -> list[datetime]:
    """When each re-run among the `intents` of a head was sent after which something ended its time: the pull request
    left the head, or a later one was sent. Only then an attempt that still went may have come too late for it."""
    sent = sorted(intent.sent for intent in intents)
    return [at for at in sent if at != sent[-1] or _left(history, intents[0].head, at) is not None]


def _as_it_went(run: Run, before: Sequence[Run], seen: datetime, asked: Iterable[datetime]) -> list[Run]:
    """The states a `run` whose newest one is younger than `seen` can have had then beside none at all, `before` its
    earlier attempts: it still went. A first attempt did since it was made. Where no row says when, as of every further
    one, it began right before its end or as early as it can have: right after what is kept before it; and a further one
    in time for each re-run of `asked` as well (`_asked`)."""
    newest, made = min(run.ended, seen), run.made.known
    since = {made or newest}
    if run.attempt > 1 or made is None:
        after = before[-1].ended if before else made or newest - timedelta(days=30)  # long before it
        since = {newest, min(after + timedelta(microseconds=1), newest)}
        since |= {at for at in asked if run.attempt > 1 and after < at < newest}
    goes = replace(run, status="in_progress", conclusion=None, there=None)
    return [replace(goes, ended=at) for at in sorted(since)]


def _by(history: History, seen: datetime) -> History:
    """`history` but for its runs without what happened after `seen`. Where no row says since when something of the pull
    request is so (its route, the results its head holds), it is taken for what explains nothing if it changed since."""
    moved = head_at(history, seen) != history.head
    return replace(
        history,
        head=head_at(history, seen),
        intents=tuple(i for i in history.intents if i.recorded_by(seen)),
        changes=tuple(c for c in history.changes if c.at <= seen),
        reviews=tuple(r for r in history.reviews if r.at <= seen),
        jobs=tuple(job for job in history.jobs if job[2] <= seen),
        drives=tuple(
            replace(
                d,
                stood=tuple(one for one in d.stood if one.at <= seen),
                unclear=tuple(job for job in d.unclear if job[2] <= seen),
            )
            for d in history.drives
        ),
        actors=None if history.actors is None else tuple(a for a in history.actors if a[1] <= seen),
        lifted=tuple(hold for hold in history.lifted if hold[1] <= seen),
        route="ordinary" if history.updated > seen and history.route is not None else history.route,
        measured=history.measured and not moved and history.updated <= seen,
    )


def counted(cases: Iterable[Case]) -> Counter[tuple[str, str, str]]:
    """The number of cases of each kind, result and cause."""
    return Counter((case.kind, case.result, case.cause) for case in cases)


def totals(counts: Mapping[tuple[str, str, str], int]) -> dict[str, int]:
    """The cases of each result, and `compared`: those a fact decided. Zero compared cases are no data, never parity."""
    found = dict.fromkeys(RESULTS, 0)
    for (_, result, _), count in counts.items():
        found[result] += count
    return {**found, "compared": sum(found.values()) - found[NOT_JUDGED_RESULT]}
