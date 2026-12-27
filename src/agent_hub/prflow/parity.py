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

What stands against an intent, by kind:

- `review_1`, `review_2`: a review of that run at the head (`hub.core_review`), or the coordinator's job for it.
- `fix_review`, `fix_checks`, `conflict`: the coordinator's job of the head; for a conflict also an auto-fix order.
- `ci_dispatch`, `ci_recover`: the dispatched runs of the light workflows of the head, the first and the next ones.
- `ci_rerun`: a light run of the head beyond its first attempt.
- `ci_cancel`: a light run of a head the pull request had left, or was closed at, that ended `cancelled`.
- `ready`, `draft_hold`: the change out of draft and into it. The hub's own Ready (mode `hub`) is a recorded intent too.
- `merge_request`: the merge of exactly the head.
- `status`, `ask`, `ci_approve`: nothing (`NO_FACT`).

An intent the hub tried to write itself is judged by what became of it. One it carried out (`done`) stands for the
first fact after it, and for the planner's own record of the same step. One that ended otherwise (`stale`, refused or
failed) never stands for a fact, whoever did the same afterwards: it is judged by its own outcome. Every other intent, a
record of the planner nobody ran or one without a recorded end, stands for a remaining fact in its order (`matched`). So
a write that failed for the hub but reached GitHub all the same shows as a difference, never as an agreement.

A case belongs to the period its intent was recorded in, or, without an intent, the period of the fact; the counterpart
may lie outside it. One head has one case of a kind, but one for each start of the light checks and each transition.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

AGREE, EXPLAINED_RESULT, UNEXPLAINED, NOT_JUDGED_RESULT = "agree", "explained", "unexplained", "not_judged"
RESULTS = (AGREE, EXPLAINED_RESULT, UNEXPLAINED, NOT_JUDGED_RESULT)
MATCHED, OWN_WRITE = "matched", "own_write"
ADR = "ADR-1661"

EXPLAINED: Mapping[str, tuple[str, str]] = {
    "head_left": (
        f"{ADR} step 5",
        "The pull request left the head, or ended, within the hour an intent can still run: a write for another head or"
        " an ended pull request is stale and never sent.",
    ),
    "stale": (
        f"{ADR} step 5",
        "The hub's own revalidation right before the write found that the intent no longer held.",
    ),
    "nothing_to_cancel": (
        f"{ADR} step 5",
        "No light run of the head was going when the cancel was recorded: a cancellation names only runs that go.",
    ),
    "run_starter": (
        f"{ADR} step 5",
        "Only dispatched light runs of the head were going: the hub never cancels a run whose starter it cannot know.",
    ),
    "needs_person": (
        f"{ADR} section 5",
        "A release step: its merge request is recorded for a person and never enters the queue by itself.",
    ),
    "person_retry": (
        "ADR-1467 section 2",
        "A repository whose retries are a person's: the planner plans no re-run and no recovery there.",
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
    "reason_not_kept": "The kept row of the coordinator's question does not name its reason.",
    "approver_not_kept": "The mirror does not keep whether and by whom a held run was approved.",
    "mirror_not_current": "The mirror of the repository's workflow runs is off, behind or without the repository.",
    "no_light_workflows": "The hub knows no light workflow of the repository.",
    "no_coordinator": "No coordinator drove a task of the pull request, so nobody decided the step.",
    "jobs_cut": "The task has more rows of the coordinator than the comparison reads.",
    "between_passes": "The state lasted less than one pass of the planner, which may never have seen it.",
    "canceller_not_kept": "A run of the current head was cancelled; the mirror does not keep by whom or why.",
}
"""Why a case is not judged (module docstring)."""
NO_FACT: Mapping[str, str] = {
    "status": "no_counterpart",
    "ask": "reason_not_kept",
    "ci_approve": "approver_not_kept",
}
"""The kinds the hub keeps no fact for, with their cause of `NOT_JUDGED`."""
NOTHING_FOLLOWED, NO_INTENT, WRITE_FAILED = "nothing_followed", "no_intent", "write_failed"
UNEXPLAINED_CAUSES = (NOTHING_FOLLOWED, NO_INTENT, WRITE_FAILED)
"""An intent nothing followed, a fact no intent was recorded for, and an intent whose write was refused or failed."""

ORDERS = ("review_1", "review_2", "fix_review", "fix_checks", "conflict")
STARTS = ("ci_dispatch", "ci_recover")
RUN_KINDS = (*STARTS, "ci_rerun", "ci_cancel")
"""The kinds judged by the workflow runs of the mirror."""
KINDS = (*ORDERS, *RUN_KINDS, "ready", "draft_hold", "merge_request", *NO_FACT)
"""Every kind the planner records (`plan.IntentKind`; a test keeps both equal)."""
LEFT_WITHIN = timedelta(hours=1)
"""How long an intent can still run (`store.LIVE_WINDOW`; a test keeps both equal)."""
PASS = timedelta(seconds=60)
"""One pass of the planner (`jobs.SWEEP_INTERVAL_SECONDS`; a test keeps both equal)."""
CLOCKS = timedelta(seconds=60)
"""How far GitHub's time of a run and the reader's time of a change may lie apart."""
ACTOR_WITHIN = timedelta(minutes=10)
"""How far GitHub's event and the change the reader kept may lie apart to be the same act (`facts.SHOWN_WITHIN`)."""


@dataclass(frozen=True)
class Intent:
    """A recorded intent and the outcomes of its run."""

    kind: str
    head: str
    at: datetime
    mode: str = "shadow"
    detail: Mapping[str, str] = field(default_factory=dict)
    outcomes: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Run:
    """One attempt of a workflow run; `ended` is the time of its newest state."""

    head: str
    id: int
    attempt: int
    file: str
    status: str
    conclusion: str | None
    dispatched: bool
    created_at: datetime | None
    ended: datetime


@dataclass(frozen=True)
class Change:
    """A change of the pull request the reader kept: `head` (`old`, `new`), `draft` (`new` `true` or `false`), `closed`,
    `merged` or `reopened`."""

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
    reviews: tuple[tuple[int, str, datetime], ...] = ()
    """The run, the head and the time of each review."""
    jobs: tuple[tuple[str, str, datetime], ...] = ()
    """The kind of intent, the head and the time of each job of the coordinator and each auto-fix order."""
    coordinated: bool = False
    """The coordinator drove a task of the pull request."""
    jobs_cut: bool = False
    """More rows of the coordinator exist than were read."""
    runs: tuple[Run, ...] | None = None
    """The runs of the light workflows; None while the mirror does not say them."""
    light: bool = True
    """The hub knows light workflows of the repository."""
    person_retries: bool = False
    """The retries of the repository are a person's (`light.manual_retry`)."""
    actors: tuple[tuple[bool, datetime, str | None], ...] = ()
    """GitHub's events into draft (True) and out of it, each with its time and login."""
    merged_by: str | None = None
    requests: tuple[tuple[str, str], ...] = ()
    """The origin and the head of each merge request of the executor that merged."""


@dataclass(frozen=True)
class Case:
    kind: str
    head: str
    at: datetime
    result: str
    cause: str


def head_at(history: History, at: datetime) -> str:
    """The head the pull request had at `at`."""
    moves = [change for change in history.changes if change.kind == "head"]
    later = next((move for move in moves if move.at > at), None)
    return history.head if later is None else later.old or history.head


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


def _human(login: str | None) -> bool:
    return login is not None and not login.endswith("[bot]")


def _done(intent: Intent) -> bool:
    return "done" in intent.outcomes


def _lost(intent: Intent) -> tuple[str, str] | None:
    """The result of an intent whose write by the hub ended without being carried out; None for every other one."""
    if _done(intent):
        return None
    if any(o == "failed" or o.startswith("refused:") for o in intent.outcomes):
        return UNEXPLAINED, WRITE_FAILED
    return (EXPLAINED_RESULT, "stale") if "stale" in intent.outcomes else None


def _unfollowed(history: History, intent: Intent) -> tuple[str, str]:
    """The result of an intent nothing followed, as far as every kind shares it."""
    lost = _lost(intent)
    if lost is not None:
        return lost
    left = _left(history, intent.head, intent.at)
    if left is not None and left - intent.at <= LEFT_WITHIN:
        return EXPLAINED_RESULT, "head_left"
    return UNEXPLAINED, NOTHING_FOLLOWED


def _first(items: Iterable[tuple[str, datetime]]) -> dict[str, datetime]:
    """The earliest time of each head."""
    found: dict[str, datetime] = {}
    for head, at in items:
        found[head] = min(at, found.get(head, at))
    return found


def _once(intents: Iterable[Intent]) -> dict[str, Intent]:
    """One intent of each head: the first one carried out, else the first without an end, else the first."""
    found: dict[str, Intent] = {}
    for intent in sorted(intents, key=lambda i: 0 if _done(i) else 1 if _lost(i) is None else 2):
        found.setdefault(intent.head, intent)
    return found


def _own(intent: Intent) -> str:
    return OWN_WRITE if _done(intent) else MATCHED


def _waiting(intent: Intent) -> bool:
    """No write of the hub ended for the intent: only another path, or a write without a recorded end, can follow."""
    return not _done(intent) and _lost(intent) is None


def _paired(intents: Sequence[Intent], times: Sequence[datetime]) -> dict[int, Intent]:
    """The intent each of the facts at `times` (in their order) stands against, by the place of the fact (module
    docstring)."""
    free = list(range(len(times)))
    found: dict[int, Intent] = {}
    for intent in intents:
        if _done(intent):
            place = next((n for n in free if times[n] >= intent.at - CLOCKS), None)
            if place is not None:
                free.remove(place)
                found[place] = intent
    found.update(zip(free, filter(_waiting, intents), strict=False))
    return found


def _orders(history: History, kind: str) -> list[Case]:
    planned = _once(i for i in history.intents if i.kind == kind)
    reviewed = [(head, at) for run, head, at in history.reviews if kind == f"review_{run}"]
    facts = _first([*reviewed, *((head, at) for name, head, at in history.jobs if name == kind)])
    cases = []
    for head, intent in planned.items():
        if head in facts:
            result, cause = AGREE, MATCHED
        elif not history.coordinated:
            result, cause = NOT_JUDGED_RESULT, "no_coordinator"
        elif history.jobs_cut:
            result, cause = NOT_JUDGED_RESULT, "jobs_cut"
        else:
            result, cause = _unfollowed(history, intent)
        cases.append(Case(kind, head, intent.at, result, cause))
    for head, at in facts.items():
        if head not in planned:
            cases.append(Case(kind, head, at, *_unplanned(history, head, at)))
    return cases


def _unplanned(history: History, head: str, at: datetime) -> tuple[str, str]:
    """The result of a fact of `head` without an intent: a head that stood for less than a pass is not judged."""
    came = max((c.at for c in history.changes if c.kind == "head" and c.new == head and c.at <= at), default=None)
    left = None if came is None else _left(history, head, came)
    if came is not None and left is not None and left - came < PASS:
        return NOT_JUDGED_RESULT, "between_passes"
    return UNEXPLAINED, NO_INTENT


def _unread(history: History) -> str | None:
    """Why no kind of `RUN_KINDS` can be judged."""
    if not history.light:
        return "no_light_workflows"
    return "mirror_not_current" if history.runs is None else None


def _starts(history: History, runs: Sequence[Run]) -> list[Case]:
    """The starts of the light checks of each head: its intents and its dispatched runs, paired by `_paired`. While
    the review records decide, only the marked intents start anything (`plan.RECORDS`)."""
    planned: dict[str, list[Intent]] = {}
    for intent in history.intents:
        if intent.kind in STARTS:
            planned.setdefault(intent.head, []).append(intent)
    begun: dict[str, dict[str, list[datetime]]] = {}
    for run in runs:
        if run.dispatched and run.attempt == 1:
            begun.setdefault(run.head, {}).setdefault(run.file, []).append(run.created_at or run.ended)
    cases = []
    for head in dict.fromkeys([*planned, *begun]):
        intents = planned.get(head, [])
        marked = [intent for intent in intents if intent.detail.get("records") == "true"]
        intents = marked or intents
        # one start dispatches every light workflow, so the n-th start is the first of their n-th runs
        files = [sorted(times) for times in begun.get(head, {}).values()]
        starts = [min(t[n] for t in files if len(t) > n) for n in range(max((len(t) for t in files), default=0))]
        paired = _paired(intents, starts)
        met = {id(intent) for intent in paired.values()}
        for intent in intents:
            result = (AGREE, _own(intent)) if id(intent) in met else _unfollowed(history, intent)
            cases.append(Case(intent.kind, head, intent.at, *result))
        for n, at in enumerate(starts):
            if n in paired:
                continue
            if n and history.person_retries:
                cases.append(Case("ci_recover", head, at, EXPLAINED_RESULT, "person_retry"))
            else:
                cases.append(Case("ci_recover" if n else "ci_dispatch", head, at, *_unplanned(history, head, at)))
    return cases


def _reruns(history: History, runs: Sequence[Run]) -> list[Case]:
    planned = _once(i for i in history.intents if i.kind == "ci_rerun")
    again = _first((run.head, run.ended) for run in runs if run.attempt > 1)
    cases = []
    for head, intent in planned.items():
        followed = head in again and _lost(intent) is None
        result = (AGREE, _own(intent)) if followed else _unfollowed(history, intent)
        cases.append(Case("ci_rerun", head, intent.at, *result))
    for head, at in again.items():
        if head not in planned:
            person = history.person_retries
            result = (EXPLAINED_RESULT, "person_retry") if person else _unplanned(history, head, at)
            cases.append(Case("ci_rerun", head, at, *result))
    return cases


def _cancels(history: History, runs: Sequence[Run]) -> list[Case]:
    planned = _once(i for i in history.intents if i.kind == "ci_cancel")
    cancelled = [run for run in runs if run.conclusion == "cancelled"]
    gone = [run for run in cancelled if _gone(history, run)]
    after = _first((run.head, run.ended) for run in gone)
    current = _first((run.head, run.ended) for run in cancelled if run not in gone)
    cases = []
    for head, intent in planned.items():
        cases.append(Case("ci_cancel", head, intent.at, *_cancel(history, intent, runs, head in after)))
    for head, at in after.items():
        if head not in planned:
            cases.append(Case("ci_cancel", head, at, UNEXPLAINED, NO_INTENT))
    for head, at in current.items():
        if head not in planned and head not in after:
            cases.append(Case("ci_cancel", head, at, NOT_JUDGED_RESULT, "canceller_not_kept"))
    return cases


def _gone(history: History, run: Run) -> bool:
    """The pull request had left the run's head, or was closed at it, when the run ended."""
    at = run.ended + CLOCKS
    return head_at(history, at) != run.head or _ended(history, at)


def _cancel(history: History, intent: Intent, runs: Sequence[Run], followed: bool) -> tuple[str, str]:
    lost = _lost(intent)
    if followed and lost is None:
        return AGREE, _own(intent)
    going = [
        run
        for run in runs
        if run.head == intent.head
        and (run.created_at is None or run.created_at <= intent.at)
        and (run.status != "completed" or run.ended > intent.at)
    ]
    if not going:
        return EXPLAINED_RESULT, "nothing_to_cancel"
    if all(run.dispatched for run in going):
        return EXPLAINED_RESULT, "run_starter"
    return lost or (UNEXPLAINED, NOTHING_FOLLOWED)


def _transitions(history: History, kind: str) -> list[Case]:
    """`ready` or `draft_hold`: the draft changes of each head and its intents, paired by `_paired`. The hub's own write
    (mode `hub`) and the planner's record nearest to it are one transition, judged once."""
    into = kind == "draft_hold"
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
        for intent in own:
            waiting = [record for record in records if _waiting(record)]
            if waiting and _lost(intent) is None:
                records.remove(min(waiting, key=lambda record: abs(record.at - intent.at)))
        paired = _paired(sorted([*own, *records], key=lambda i: i.at), times)
        met = {id(intent) for intent in paired.values()}
        for n, at in enumerate(times):
            if n in paired:
                cases.append(Case(kind, head, paired[n].at, AGREE, _own(paired[n])))
            else:
                cases.append(Case(kind, head, at, *_unplanned_transition(history, into, at)))
        # a record nothing followed whose transition an ended write of the hub stands for is judged once, by that write
        alone = [intent for intent in [*own, *records] if id(intent) not in met]
        waiting = [intent for intent in alone if intent.mode != "hub" and _waiting(intent)]
        stood_for = {id(intent) for intent in waiting[: sum(_lost(intent) is not None for intent in own)]}
        for intent in (intent for intent in alone if id(intent) not in stood_for):
            cases.append(Case(kind, head, intent.at, *_unfollowed(history, intent)))
    return cases


def _unplanned_transition(history: History, into: bool, at: datetime) -> tuple[str, str]:
    near = [(abs(when - at), login) for to, when, login in history.actors if to == into]
    near = [found for found in near if found[0] <= ACTOR_WITHIN]
    if near and _human(min(near, key=lambda found: found[0])[1]):
        return EXPLAINED_RESULT, "person_draft" if into else "person_ready"
    return _sudden(history, at, "draft")


def _sudden(history: History, at: datetime, *kinds: str) -> tuple[str, str]:
    """A step at `at` without an intent: not judged when the state it ended began less than a pass before - by the head,
    one of `kinds`, a review or the end of a light run."""
    head = head_at(history, at - timedelta(microseconds=1))
    times = [c.at for c in history.changes if c.kind in ("head", "reopened", *kinds) and c.at < at]
    times += [when for _, reviewed, when in history.reviews if reviewed == head and when < at]
    times += [run.ended for run in history.runs or () if run.head == head and run.ended < at]
    if times and at - max(times) < PASS:
        return NOT_JUDGED_RESULT, "between_passes"
    return UNEXPLAINED, NO_INTENT


def _merges(history: History) -> list[Case]:
    planned = _once(i for i in history.intents if i.kind == "merge_request")
    merged = _first((head_at(history, c.at), c.at) for c in history.changes if c.kind == "merged")
    origins = {head: origin for origin, head in history.requests}
    cases = []
    for head, intent in planned.items():
        if head in merged:
            result = AGREE, OWN_WRITE if origins.get(head) == "coordinator" else MATCHED
        elif intent.detail.get("needs_person") == "true":
            result = EXPLAINED_RESULT, "needs_person"
        else:
            result = _unfollowed(history, intent)
        cases.append(Case("merge_request", head, intent.at, *result))
    for head, at in merged.items():
        if head in planned:
            continue
        origin = origins.get(head)
        by_person = origin in PERSON_ORIGINS or (origin is None and _human(history.merged_by))
        result = (EXPLAINED_RESULT, "person_merge") if by_person else _sudden(history, at, "draft")
        cases.append(Case("merge_request", head, at, *result))
    return cases


PERSON_ORIGINS = frozenset({"api", "merge_order", "release"})
"""The origins of a merge request that name a person's request or order (`merging.requests`); `auto_merge`,
`coordinator` and `records_outside` are the hub's own."""


def judge(history: History, since: datetime, until: datetime) -> list[Case]:
    """The cases of `[since, until)` (module docstring), in their order of time."""
    cases = [case for kind in ORDERS for case in _orders(history, kind)]
    unread = _unread(history)
    if unread is None:
        runs = history.runs or ()
        cases += [*_starts(history, runs), *_reruns(history, runs), *_cancels(history, runs)]
    else:
        cases += [Case(i.kind, i.head, i.at, NOT_JUDGED_RESULT, unread) for i in history.intents if i.kind in RUN_KINDS]
    cases += [*_transitions(history, "ready"), *_transitions(history, "draft_hold"), *_merges(history)]
    cases += [
        Case(i.kind, i.head, i.at, NOT_JUDGED_RESULT, NO_FACT[i.kind]) for i in history.intents if i.kind in NO_FACT
    ]
    cases += [
        Case(kind, head, at, NOT_JUDGED_RESULT, NO_FACT[kind]) for kind, head, at in history.jobs if kind in NO_FACT
    ]
    return sorted((c for c in cases if since <= c.at < until), key=lambda c: (c.at, c.kind, c.head))


def counted(cases: Iterable[Case]) -> Counter[tuple[str, str, str]]:
    """The number of cases of each kind, result and cause."""
    return Counter((case.kind, case.result, case.cause) for case in cases)


def totals(counts: Mapping[tuple[str, str, str], int]) -> dict[str, int]:
    """The cases of each result, and `compared`: those a fact decided. Zero compared cases are no data, never parity."""
    found = dict.fromkeys(RESULTS, 0)
    for (_, result, _), count in counts.items():
        found[result] += count
    return {**found, "compared": sum(found.values()) - found[NOT_JUDGED_RESULT]}
