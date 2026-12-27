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

- `review_1`, `review_2`: a review of that run at the head (`hub.core_review`), or the coordinator's job for it. One the
  hub carried over from an earlier head (ADR-2930) is none: nobody gave it, so it is no agreement, and without an intent
  it is no case.
- `fix_review`, `fix_checks`, `conflict`: the coordinator's job of the head; for a conflict also an auto-fix order.
- `ci_dispatch`, `ci_recover`: the starts of the light checks of the head in an open cycle, the first and the next ones.
  A start dispatches every light workflow, so one that lacks a workflow is no agreement (`partly_followed`).
- `ci_rerun`: a further attempt of the light runs of the head.
- `ci_cancel`: the light runs that ended `cancelled` after the pull request had left the head, or was closed at it, each
  departure on its own. A cancel that left a run going it had to end is no agreement (`partly_followed`).
- `ready`, `draft_hold`: the change out of draft and into it. The hub's own Ready (mode `hub`) is a recorded intent too.
- `merge_request`: the merge of exactly the head.
- `status`, `ask`, `ci_approve`: nothing (`NO_FACT`).

An intent the hub tried to write itself is judged by what became of it. One it carried out (`done`) stands for the
first fact after it, and for the planner's own record of the same step. One that ended otherwise (`stale`, refused or
failed) never stands for a fact, whoever did the same afterwards: it is judged by its own outcome. Every other intent, a
record of the planner nobody ran or one without a recorded end, stands for a remaining fact (`matched`). So a write that
failed for the hub but reached GitHub all the same shows as a difference, never as an agreement.

A fact stands for one intent at most, and only for one it can answer: it came after the intent, before the pull request
left the head and before the planner recorded the step again (`_paired`). A job of the coordinator may come first, since
both decide on their own, but not when a review had answered it before the planner recorded the step (`_answers`).

A fact without an intent is `unexplained` only where the kept rows show that the planner had to record one. Where the
hub does not keep who acted, or whether the state the step answers was there, it is `not_judged`.

A case belongs to the period its intent was recorded in, or, without an intent, the period of the fact; the counterpart
may lie outside it. Each intent is a case. Without an intent, a head has at most one case of an order, whose job is
often given again, and one for each start, re-run, departure and transition.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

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
    "review_carried": (
        "ADR-2930 section 12",
        "The hub carried the review of an earlier head over to this one after the intent: the head needs no new one.",
    ),
    "release_step": (
        f"{ADR} section 5",
        "A release pull request: the planner orders no review and no fix of it, and writes nothing to its runs.",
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
    "mirror_not_current": "The mirror of GitHub is off, behind or without the repository: no run or actor is known.",
    "no_light_workflows": "The hub knows no light workflow of the repository.",
    "no_coordinator": "No coordinator drove a task of the pull request, so nobody decided the step.",
    "jobs_cut": "The task has more rows of the coordinator than the comparison reads.",
    "between_passes": "The state lasted less than one pass of the planner, which may never have seen it.",
    "canceller_not_kept": "A run of the current head was cancelled; the mirror does not keep by whom or why.",
    "starter_not_kept": "The mirror does not keep who started or re-ran a run, and no kept row says the hub had to.",
    "actor_not_kept": "The mirror is current, but no event it keeps names who did it.",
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
UNEXPLAINED_CAUSES = (NOTHING_FOLLOWED, PARTLY_FOLLOWED, NO_INTENT, WRITE_FAILED)
"""An intent nothing followed, or only a part of what it asks for, a fact no intent was recorded for, and an intent
whose write was refused or failed."""

ORDERS = ("review_1", "review_2", "fix_review", "fix_checks", "conflict")
STARTS = ("ci_dispatch", "ci_recover")
RUN_KINDS = (*STARTS, "ci_rerun", "ci_cancel")
"""The kinds judged by the workflow runs of the mirror."""
KINDS = (*ORDERS, *RUN_KINDS, "ready", "draft_hold", "merge_request", *NO_FACT)
"""Every kind the planner records (`plan.IntentKind`; a test keeps both equal)."""
EVER = datetime.min.replace(tzinfo=UTC)
"""A time before every kept row."""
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
class Review:
    """A review of a run at a head; `carried`: the hub carried it over from an earlier head (ADR-2930)."""

    run: int
    head: str
    at: datetime
    clean: bool = True
    carried: bool = False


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
    reviews: tuple[Review, ...] = ()
    jobs: tuple[tuple[str, str, datetime], ...] = ()
    """The kind of intent, the head and the time of each job of the coordinator and each auto-fix order."""
    coordinated: bool = False
    """The coordinator drove a task of the pull request."""
    jobs_cut: bool = False
    """More rows of the coordinator exist than were read."""
    runs: tuple[Run, ...] | None = None
    """The runs of the light workflows; None while the mirror does not say them."""
    light: tuple[str, ...] = ()
    """The paths of the repository's light workflows, each of which a start dispatches; empty: the hub knows none."""
    release: bool = False
    """A release pull request (`hub.core_pull.release`)."""
    person_retries: bool = False
    """The retries of the repository are a person's (`light.manual_retry`)."""
    actors: tuple[tuple[bool, datetime, str | None], ...] | None = None
    """GitHub's events into draft (True) and out of it, each with its time and login; None while the mirror does not say
    them, which leaves `merged_by` unknown as well."""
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


def _stay(history: History, head: str, at: datetime) -> tuple[datetime, datetime | None] | None:
    """The newest time the pull request was open at `head` that began by `at`: since when (`EVER`: since before every
    kept change) and until when (None: it still is); None when the kept changes know no such time."""
    begins = [EVER, *(c.at for c in history.changes if c.kind in ("head", "reopened") and c.at <= at)]
    for since in reversed(begins):
        left = _left(history, head, since)
        if left != since:
            return since, left
    return None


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


def _own(intent: Intent) -> str:
    return OWN_WRITE if _done(intent) else MATCHED


def _waiting(intent: Intent) -> bool:
    """No write of the hub ended for the intent: only another path, or a write without a recorded end, can follow."""
    return not _done(intent) and _lost(intent) is None


def _by_head(history: History, *kinds: str) -> dict[str, list[Intent]]:
    """The intents of `kinds` of each head in their order of time."""
    found: dict[str, list[Intent]] = {}
    for intent in sorted(history.intents, key=lambda i: i.at):
        if intent.kind in kinds:
            found.setdefault(intent.head, []).append(intent)
    return found


def _paired(
    history: History,
    intents: Sequence[Intent],
    times: Sequence[datetime],
    *,
    turns: Sequence[datetime] = (),
    ends: bool = False,
) -> dict[int, Intent]:
    """The intent each of the facts at `times` (in their order) stands against, by the place of the fact. An intent
    takes the first free fact that came after it, as far as the two clocks tell, before the next of `turns` (what undoes
    the step) and before the next record of the same step. The intents the hub carried out go first. A fact also has to
    come before the pull request left the head, and for a carried out intent within the hour it could run - unless
    `times` are only the `ends` of what began earlier."""
    free = list(range(len(times)))
    found: dict[int, Intent] = {}
    waiting = [intent for intent in intents if _waiting(intent)]
    for intent in [*filter(_done, intents), *waiting]:
        bounds = [turn for turn in turns if turn > intent.at]
        if not _done(intent):
            bounds += [other.at for other in waiting if other.at > intent.at]
        elif not ends:
            bounds.append(intent.at + LEFT_WITHIN + CLOCKS)
        left = None if ends else _left(history, intent.head, intent.at)
        if left is not None:
            bounds.append(left + CLOCKS)
        until = min(bounds, default=None)
        place = next((n for n in free if times[n] >= intent.at - CLOCKS and (until is None or times[n] < until)), None)
        if place is not None:
            free.remove(place)
            found[place] = intent
    return found


def _orders(history: History, kind: str) -> list[Case]:
    """The reviews, fixes and conflicts: the intents of each head against its jobs and reviews."""
    planned = _by_head(history, kind)
    reviews = [review for review in history.reviews if kind == f"review_{review.run}"]
    facts: dict[str, list[tuple[datetime, bool]]] = {}
    for review in reviews:
        if not review.carried:
            facts.setdefault(review.head, []).append((review.at, False))
    for name, head, at in history.jobs:
        if name == kind:
            facts.setdefault(head, []).append((at, True))
    cases = []
    for head in dict.fromkeys([*planned, *facts]):
        intents, free = planned.get(head, []), sorted(facts.get(head, []))
        known = [review for review in reviews if review.head == head]
        first = free[0] if free else None
        for n, intent in enumerate(intents):
            until = intents[n + 1].at if n + 1 < len(intents) else None
            answer = next((fact for fact in free if _answers(fact, intent, until, known)), None)
            if answer is not None:
                free.remove(answer)
                result = AGREE, MATCHED
            elif any(review.carried and review.at >= intent.at - CLOCKS for review in known):
                result = EXPLAINED_RESULT, "review_carried"
            elif not history.coordinated:
                result = NOT_JUDGED_RESULT, "no_coordinator"
            elif history.jobs_cut:
                result = NOT_JUDGED_RESULT, "jobs_cut"
            else:
                result = _unfollowed(history, intent)
            cases.append(Case(kind, head, intent.at, *result))
        # a job given again and the review it led to are one step: only the first fact of a head can lack its intent
        if first is not None and first in free and (not intents or first[0] < intents[0].at):
            cases.append(Case(kind, head, first[0], *_unplanned(history, kind, head, first[0])))
    return cases


def _answers(fact: tuple[datetime, bool], intent: Intent, until: datetime | None, known: Sequence[Review]) -> bool:
    """A review (`fact` with False) or a job (with True) can stand for `intent` (module docstring): it came after it and
    before the next one, or is a job that no review of the head (`known`) had answered when the intent was recorded."""
    at, job = fact
    if until is not None and at >= until:
        return False
    if at >= intent.at - (timedelta(0) if job else CLOCKS):
        return True
    return job and not any(at < review.at < intent.at for review in known)


def _unplanned(history: History, kind: str, head: str, at: datetime) -> tuple[str, str]:
    """The result of an order of `head` at `at` without an intent. The planner had to record one when the state the
    order answers lasted a pass: since the pull request came to the head - for a fix since the review or the run it
    fixes, for Review 2 since the light checks ended (`plan`) -, until it left the head or the review was there. So a
    Review 2 that follows a merge within a pass of the light checks (ADR-1153) is not judged."""
    if history.release:
        return EXPLAINED_RESULT, "release_step"
    stay = _stay(history, head, at)
    if stay is None:  # the reader never saw the pull request at the head, so the planner did not either
        return NOT_JUDGED_RESULT, "between_passes"
    since, left = stay
    reviews = [review for review in history.reviews if review.head == head]
    runs = [run.ended for run in history.runs or () if run.head == head and (left is None or run.ended < left)]
    began = [since]
    if kind == "fix_review":
        began += [review.at for review in reviews if review.at <= at]
    elif kind == "fix_checks":
        began += [ended for ended in runs if ended <= at]
    elif kind == "review_2":
        began += [*(review.at for review in reviews if review.run == 1 and review.at <= at), *runs]
    ends = [review.at for review in reviews if kind == f"review_{review.run}" and review.at > since]
    until = min(ends if left is None else [*ends, left], default=None)
    if until is not None and timedelta(0) <= until - max(began) < PASS:
        return NOT_JUDGED_RESULT, "between_passes"
    # without the runs the hub cannot tell since when the light checks were green
    unread = _unread(history) if kind == "review_2" else None
    return (UNEXPLAINED, NO_INTENT) if unread is None else (NOT_JUDGED_RESULT, unread)


def _unread(history: History) -> str | None:
    """Why no kind of `RUN_KINDS` can be judged."""
    if not history.light:
        return "no_light_workflows"
    return "mirror_not_current" if history.runs is None else None


@dataclass(frozen=True)
class Start:
    """One start of the light checks: the workflows it dispatched, and when its first and its last run began."""

    files: frozenset[str]
    first: datetime
    last: datetime


def _begun(runs: Iterable[Run]) -> list[Start]:
    """The starts of `runs` (the dispatched runs of a head), in their order. Runs of different workflows within `CLOCKS`
    are one start. So are two starts within the hour a write can be repeated that have no workflow in common, since the
    hub repeats a start only for the workflows that lack it (`live`)."""
    found: list[Start] = []
    for at, file in sorted((run.created_at or run.ended, run.file) for run in runs):
        found.append(Start(frozenset({file}), at, at))
        _join(found, CLOCKS)
    starts: list[Start] = []
    for start in found:
        starts.append(start)
        _join(starts, LEFT_WITHIN)
    return starts


def _join(starts: list[Start], within: timedelta) -> None:
    """Make the last two of `starts` one when they lie within `within` and dispatched no workflow twice."""
    if len(starts) > 1:
        first, last = starts[-2:]
        if not first.files & last.files and last.last - first.first <= within:
            starts[-2:] = [Start(first.files | last.files, first.first, last.last)]


def _cycle(history: History, at: datetime) -> str:
    """The open cycle at `at`, as an intent names it (`cycle`): how often the pull request was reopened by then."""
    return str(sum(c.kind == "reopened" and c.at <= at + CLOCKS for c in history.changes))


def _starts(history: History, runs: Sequence[Run]) -> list[Case]:
    """The starts of the light checks of each head and open cycle: its intents and its dispatched runs, paired by
    `_paired`. While the review records decide, only the marked intents start anything (`plan.RECORDS`)."""
    planned: dict[tuple[str, str], list[Intent]] = {}
    for head, found in _by_head(history, *STARTS).items():
        for intent in found:
            planned.setdefault((head, intent.detail.get("cycle", "0")), []).append(intent)
    begun: dict[tuple[str, str], list[Run]] = {}
    for run in runs:
        if run.dispatched and run.attempt == 1:
            begun.setdefault((run.head, _cycle(history, run.created_at or run.ended)), []).append(run)
    cases = []
    for key in dict.fromkeys([*planned, *begun]):
        head, intents = key[0], planned.get(key, [])
        intents = [intent for intent in intents if intent.detail.get("records") == "true"] or intents
        starts = _begun(begun.get(key, []))
        paired = _paired(history, intents, [start.last for start in starts])
        met = {id(intent) for intent in paired.values()}
        for intent in intents:
            if id(intent) not in met:
                cases.append(Case(intent.kind, head, intent.at, *_unfollowed(history, intent)))
        for n, start in enumerate(starts):
            if n in paired:
                whole = start.files >= set(history.light)
                result = (AGREE, _own(paired[n])) if whole else (UNEXPLAINED, PARTLY_FOLLOWED)
                cases.append(Case(paired[n].kind, head, paired[n].at, *result))
            else:
                result = _unplanned_start(history, head, start.first, again=n > 0, planned=bool(intents))
                cases.append(Case("ci_recover" if n else "ci_dispatch", head, start.first, *result))
    return cases


def _unplanned_start(history: History, head: str, at: datetime, *, again: bool, planned: bool) -> tuple[str, str]:
    """The result of a start without an intent. The planner had to record the first one once a clean Review 1 stood at
    the head for a pass; one it did record that was not carried out (`planned`) says so too. Otherwise the start is
    another's, and the hub does not keep whose, nor why a head was started `again`."""
    if history.release:
        return EXPLAINED_RESULT, "release_step"
    if again:
        return (EXPLAINED_RESULT, "person_retry") if history.person_retries else (NOT_JUDGED_RESULT, "starter_not_kept")
    if planned:
        return UNEXPLAINED, NO_INTENT
    clean = [r.at for r in history.reviews if r.head == head and r.run == 1 and r.clean and r.at <= at]
    stay = _stay(history, head, at)
    if not clean or stay is None:
        return NOT_JUDGED_RESULT, "starter_not_kept"
    brief = at - max(min(clean), stay[0]) < PASS
    return (NOT_JUDGED_RESULT, "between_passes") if brief else (UNEXPLAINED, NO_INTENT)


def _reruns(history: History, runs: Sequence[Run]) -> list[Case]:
    """The re-runs of each head: its intents and, for each further attempt, the end of the last run of it."""
    planned = _by_head(history, "ci_rerun")
    again: dict[str, dict[int, datetime]] = {}
    for run in runs:
        if run.attempt > 1:
            ended = again.setdefault(run.head, {})
            ended[run.attempt] = max(run.ended, ended.get(run.attempt, run.ended))
    # the planner re-runs nothing of a release and nothing whose retries are a person's
    unplanned = NOT_JUDGED_RESULT, "starter_not_kept"
    if history.release or history.person_retries:
        unplanned = EXPLAINED_RESULT, "release_step" if history.release else "person_retry"
    cases = []
    for head in dict.fromkeys([*planned, *again]):
        intents, times = planned.get(head, []), sorted(again.get(head, {}).values())
        paired = _paired(history, intents, times, ends=True)
        met = {id(intent) for intent in paired.values()}
        for intent in intents:
            result = (AGREE, _own(intent)) if id(intent) in met else _unfollowed(history, intent)
            cases.append(Case("ci_rerun", head, intent.at, *result))
        cases += [Case("ci_rerun", head, at, *unplanned) for n, at in enumerate(times) if n not in paired]
    return cases


def _departure(history: History, head: str, at: datetime) -> datetime | None:
    """When the pull request last left `head`, or ended at it, by `at`: None while it is open at it, `EVER` when the
    kept changes never showed it there."""
    stay = _stay(history, head, at)
    if stay is None:
        return EVER
    return stay[1] if stay[1] is not None and stay[1] <= at else None


def _cancels(history: History, runs: Sequence[Run]) -> list[Case]:
    """The cancels of each departure from a head (`_departure`): its intents and the runs that ended cancelled after it.
    The runs of one departure are one cancel, so they stand for one intent."""
    planned: dict[tuple[str, datetime | None], list[Intent]] = {}
    for head, intents in _by_head(history, "ci_cancel").items():
        for intent in intents:
            planned.setdefault((head, _departure(history, head, intent.at)), []).append(intent)
    ended: dict[tuple[str, datetime | None], list[datetime]] = {}
    for run in runs:
        if run.conclusion == "cancelled":
            left = _departure(history, run.head, run.ended + CLOCKS)
            ended.setdefault((run.head, left), []).append(run.ended)
    cases = []
    for key in dict.fromkeys([*planned, *ended]):
        (head, left), times = key, sorted(ended.get(key, []))
        met = None
        for intent in sorted(planned.get(key, []), key=lambda i: (not _done(i), i.at)):
            # another path may have ended the runs before the planner's record, but never before the hub's own cancel
            answered = bool(times) and (_waiting(intent) or (_done(intent) and times[-1] >= intent.at - CLOCKS))
            if left is not None and met is None and answered:
                met = intent
            cases.append(Case("ci_cancel", head, intent.at, *_cancel(intent, runs, followed=met is intent)))
        if times and met is None:
            cases.append(Case("ci_cancel", head, times[0], *_unplanned_cancel(history, left)))
    return cases


def _unplanned_cancel(history: History, left: datetime | None) -> tuple[str, str]:
    """The result of the cancelled runs of the departure at `left` without an intent. The planner had to record one
    when it had a pass to see the pull request at the head, and one to see that head as the last one it left."""
    if left is None or left == EVER:
        return NOT_JUDGED_RESULT, "canceller_not_kept"
    if history.release:
        return EXPLAINED_RESULT, "release_step"
    moves = [EVER, *(c.at for c in history.changes if c.kind in ("head", "reopened"))]
    then = min((at for at in moves if at > left), default=None)
    if left - max(at for at in moves if at < left) < PASS or (then is not None and then - left < PASS):
        return NOT_JUDGED_RESULT, "between_passes"
    return UNEXPLAINED, NO_INTENT


def _cancel(intent: Intent, runs: Sequence[Run], *, followed: bool) -> tuple[str, str]:
    lost = _lost(intent)
    if lost is not None:
        return lost
    going = [
        run
        for run in runs
        if run.head == intent.head
        and (run.created_at is None or run.created_at <= intent.at)
        and (run.status != "completed" or run.ended > intent.at)
    ]
    own = [run for run in going if not run.dispatched]
    if followed:
        # one that ended by itself before the cancel could reach it was not left going
        reached = intent.at + PASS + CLOCKS
        on = any(run.status != "completed" or (run.conclusion != "cancelled" and run.ended > reached) for run in own)
        return (UNEXPLAINED, PARTLY_FOLLOWED) if on else (AGREE, _own(intent))
    if not own:
        return EXPLAINED_RESULT, "run_starter" if going else "nothing_to_cancel"
    return UNEXPLAINED, NOTHING_FOLLOWED


def _transitions(history: History, kind: str) -> list[Case]:
    """`ready` or `draft_hold`: the draft changes of each head and its intents, paired by `_paired`. The hub's own write
    (mode `hub`) and the planner's record nearest to it are one transition, judged once."""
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
        for intent in own:
            waiting = [record for record in records if _waiting(record)]
            if waiting and _lost(intent) is None:
                records.remove(min(waiting, key=lambda record: abs(record.at - intent.at)))
        paired = _paired(history, sorted([*own, *records], key=lambda i: i.at), times, turns=turns)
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
    near = [(abs(when - at), login) for to, when, login in history.actors or () if to == into and login is not None]
    apart, login = min(near, default=(ACTOR_WITHIN, None))
    known = login is not None and apart <= ACTOR_WITHIN
    if known and _human(login):
        return EXPLAINED_RESULT, "person_draft" if into else "person_ready"
    return _sudden(history, at, known=known)


def _sudden(history: History, at: datetime, *, known: bool) -> tuple[str, str]:
    """A step at `at` without an intent: not judged when the state it ended began less than a pass before - by the head,
    a draft change, a review or the end of a light run -, or when the hub does not know who did it (`known`)."""
    head = head_at(history, at - timedelta(microseconds=1))
    times = [c.at for c in history.changes if c.kind in ("head", "reopened", "draft") and c.at < at]
    times += [review.at for review in history.reviews if review.head == head and review.at < at]
    times += [run.ended for run in history.runs or () if run.head == head and run.ended < at]
    if times and at - max(times) < PASS:
        return NOT_JUDGED_RESULT, "between_passes"
    if not known:
        return NOT_JUDGED_RESULT, "mirror_not_current" if history.actors is None else "actor_not_kept"
    return UNEXPLAINED, NO_INTENT


def _merges(history: History) -> list[Case]:
    planned = _by_head(history, "merge_request")
    merged = {head_at(history, c.at): c.at for c in history.changes if c.kind == "merged"}
    origins = {head: origin for origin, head in history.requests}
    cases = []
    for head, intents in planned.items():
        for intent in intents:
            if head in merged and merged[head] >= intent.at - CLOCKS:
                del merged[head]
                result = AGREE, OWN_WRITE if origins.get(head) == "coordinator" else MATCHED
            elif intent.detail.get("needs_person") == "true":
                result = EXPLAINED_RESULT, "needs_person"
            else:
                result = _unfollowed(history, intent)
            cases.append(Case("merge_request", head, intent.at, *result))
    for head, at in merged.items():
        origin = origins.get(head)
        if origin in PERSON_ORIGINS or (origin is None and _human(history.merged_by)):
            result = EXPLAINED_RESULT, "person_merge"
        else:
            result = _sudden(history, at, known=origin is not None or history.merged_by is not None)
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
