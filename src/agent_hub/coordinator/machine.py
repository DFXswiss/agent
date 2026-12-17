"""The state machine of the working mode `coordinator` (ADR-1417 section 3): a pure function without I/O.

`decide(facts, state, now, make_id)` answers the next driver state from the facts the hub holds of the task's pull
request (`Facts`, None while the task has none) and the stored driver state (`State`). A state that carries an order
not delivered yet (`Order.delivered_at` None) is the one job the session is to get next (`agent_hub.notices`).

The order of the steps is today's process of the harness rules, moved unchanged from the model to the hub:

1. A pull request that is no longer open: `closed`; reopened, the machine starts over.
2. A new head starts the head's steps again (the rounds count on; after `asked` they start from zero).
3. Nothing is decided while the session's turn runs or its job is not delivered yet: a session that pushes in steps is
   never reviewed in the middle of its work.
4. A conflict GitHub reports for the head: the job `conflict` - unless auto-fix (ADR-1088) orders it, then the machine
   waits in `conflict`. With the switch `coordinator_base_merge` (ADR-1469) the job names the files both sides changed,
   and it waits up to `PREPARE_WAIT` in `conflict` for the build that lists them.
5. Review 1, then Review 2 of the head (the newest comment of each run that names the head): none yet - the job
   `review_1` / `review_2`, which the session starts as a subagent and whose findings it fixes in the same job (a run
   posts its comment only without a defect, as today); no result within `REVIEW_WAIT`, or an invalid record, starts
   the run once more, then `asked`; a record with defects (Review 2, or one a person posted) - the job `fix_review`.
6. Both clean: the checks of the head as auto-merge judges them (`store.checks_of`). `success` - the job `closing` once
   per head, then `done`; `failure` - the job `fix_checks`; still pending or none - `checks`, and `asked` after
   `CHECKS_WAIT`. With the triage of ADR-1467 (`Facts.rerun`, the switch `coordinator_check_triage`): a failure whose
   red runs the hub may re-run gets the job `rerun` first, once per head (`State.reran`); while the same attempts are
   still red the machine waits up to `RERUN_WAIT`, then - or when the re-run failed again - `fix_checks`.

With the light checks on push of ADR-1478 (`Facts.light`, the switch `coordinator_light_on_push`): the first job
`review_1` of a head names the dispatch of its light checks, so they run in parallel with Review 1; a red check of the
head before Review 2 ends the wait for the reviews (`_red`) - while Review 1 has no record yet, its fix job names run 1,
and the session ends its review subagent, which the hub cannot stop. Only the head's first `review_1` job names the
light checks (`State.lit`), and a review whose subagent a `rerun` or `fix_checks` job left running is waited for again
from the start of its wait, never ordered a second time (`State.running`); the job `rerun` names it.

Every wait counts from the delivery of the job that started its step (`_began`).

A job that fixes something counts one round; the round after `ROUNDS` asks the person instead. A fix job after which no
new head comes within `FIX_WAIT` asks the person too. Every number is a constant of version 1 (ADR-1417 section 4).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time, parse_time

START, OBSERVE, REVIEW_1, REVIEW_2, FIXING, CONFLICT = "start", "observe", "review_1", "review_2", "fixing", "conflict"
CHECKS, CLOSING, DONE, ASKED, CLOSED, RERUN = "checks", "closing", "done", "asked", "closed", "rerun"
STEPS = (START, OBSERVE, REVIEW_1, REVIEW_2, FIXING, CONFLICT, CHECKS, RERUN, CLOSING, DONE, ASKED, CLOSED)
FIX_REVIEW, FIX_CHECKS, ASK = "fix_review", "fix_checks", "ask"
KINDS = (REVIEW_1, REVIEW_2, FIX_REVIEW, FIX_CHECKS, RERUN, CONFLICT, CLOSING, ASK)
"""The kinds of job (`Order.kind`)."""
STEP_OF = {
    REVIEW_1: REVIEW_1,
    REVIEW_2: REVIEW_2,
    FIX_REVIEW: FIXING,
    FIX_CHECKS: FIXING,
    RERUN: RERUN,
    CONFLICT: CONFLICT,
    CLOSING: CLOSING,
    ASK: ASKED,
}
ROUNDS_REASON, NO_VERDICT, NO_PUSH, CHECKS_REASON = "rounds", "no_verdict", "no_push", "checks"
REASONS = (ROUNDS_REASON, NO_VERDICT, NO_PUSH, CHECKS_REASON)
"""Why the machine asks the person (`Order.reason` of the job `ask`)."""
NO_DEFECT, DEFECTS, INVALID = "no_defect", "defects", "invalid"
ROUNDS = 10
REVIEW_TRIES = 2
REVIEW_WAIT = timedelta(hours=4)
FIX_WAIT = timedelta(hours=2)
CHECKS_WAIT = timedelta(hours=6)
PREPARE_WAIT = timedelta(minutes=10)
"""How long a conflict job waits for the hub's list of the files of both sides (ADR-1469); then it goes without."""
RERUN_WAIT = timedelta(minutes=15)
"""How long the machine waits for a re-run to show after the job `rerun` (ADR-1467): the same attempts still red after
it give the job `fix_checks`."""
Runs = tuple[tuple[int, int], ...]
"""GitHub Actions runs as `(run id, attempt)`."""


@dataclass(frozen=True)
class Review:
    """The newest A38 review comment of one run that names the head (`hub.core_review`)."""

    result: str
    comment_id: int
    at: datetime


@dataclass(frozen=True)
class Facts:
    """What the hub holds of the task's pull request and its main session (`store.facts`)."""

    repo: str
    number: int
    open: bool
    head: str
    draft: bool
    labels: tuple[str, ...]
    private: bool
    mergeable: str
    ci: str
    review1: Review | None
    review2: Review | None
    turn_ended: bool
    fixer: bool
    overlap: tuple[tuple[str, ...], int] | None = None
    """The files both sides changed since the merge base, kept by the hub's reader for a conflicting head, and the
    count of all (ADR-1469, `basemerge.taken`); None when the hub holds no such list."""
    overlap_pending: bool = False
    """The switch `coordinator_base_merge` is on and the facts of the conflicting head are not built yet (ADR-1469)."""
    rerun: Runs = ()
    """The red runs of the head the hub may re-run once (ADR-1467, `store.triage_of`); empty without the triage."""
    stale: int = 0
    """The failures of an older head on this head the hub left out (ADR-1467), for the measurement."""
    light: tuple[str, ...] = ()
    """The light workflows the session starts on push, in parallel with Review 1 (ADR-1478, `store.facts`): empty
    while the switch is off, for a repository without light checks and for a pull request from a fork."""
    branch: str = ""
    """The head branch of the pull request, which a dispatch of the light checks names."""
    base: str = ""
    """The base branch of the pull request, the input `base` of a light workflow that takes it (`light.takes_base`)."""

    @property
    def labelled(self) -> bool:
        """The pull request carries the label `ci` (any case, surrounding whitespace ignored, as ADR-983 compares)."""
        return any(label.strip().lower() == "ci" for label in self.labels)


@dataclass(frozen=True)
class Order:
    """One job for the session: its kind, the head it is for and the facts its text names (`texts.text`)."""

    id: UUID
    kind: str
    head: str
    at: datetime
    run: int | None = None
    comment_id: int | None = None
    reason: str | None = None
    comments: tuple[int, ...] = ()
    labels: tuple[str, ...] | None = None
    report: bool = False
    delivered_at: datetime | None = None
    session_id: UUID | None = None
    paths: tuple[str, ...] | None = None
    overlap: int | None = None
    runs: Runs = ()
    light: tuple[str, ...] = ()
    branch: str | None = None
    base: str | None = None

    def json(self) -> dict[str, Any]:
        return {
            **_overlap_json(self),
            "id": str(self.id),
            "kind": self.kind,
            "head": self.head,
            "at": format_time(self.at),
            "run": self.run,
            "comment_id": self.comment_id,
            "reason": self.reason,
            "comments": list(self.comments),
            "labels": None if self.labels is None else list(self.labels),
            "report": self.report,
            "delivered_at": None if self.delivered_at is None else format_time(self.delivered_at),
            "session_id": None if self.session_id is None else str(self.session_id),
            "runs": [list(item) for item in self.runs],
            "light": list(self.light),
            "branch": self.branch,
            "base": self.base,
        }

    @staticmethod
    def of(value: Mapping[str, Any]) -> Order:
        labels, delivered, session = value["labels"], value["delivered_at"], value["session_id"]
        return Order(
            runs=runs_of(value.get("runs")),  # a job stored before ADR-1467 has none
            light=tuple(value.get("light") or ()),  # nor before ADR-1478
            branch=value.get("branch"),
            base=value.get("base"),
            id=UUID(value["id"]),
            kind=value["kind"],
            head=value["head"],
            at=parse_time(value["at"]),
            run=value["run"],
            comment_id=value["comment_id"],
            reason=value["reason"],
            comments=tuple(value["comments"]),
            labels=None if labels is None else tuple(labels),
            report=value["report"],
            delivered_at=None if delivered is None else parse_time(delivered),
            session_id=None if session is None else UUID(session),
            **_overlap_of(value),
        )


def _overlap_json(order: Order) -> dict[str, Any]:
    """The list of a conflict job (ADR-1469) in its JSON; nothing for a job without one, so a state of ADR-1417 is
    written as before."""
    if order.paths is None:
        return {}
    return {"paths": list(order.paths), "overlap": order.overlap}


def _overlap_of(value: Mapping[str, Any]) -> dict[str, Any]:
    """The list of a conflict job from its JSON (`_overlap_json`); a stored job without one has none."""
    if value.get("paths") is None:
        return {}
    return {"paths": tuple(value["paths"]), "overlap": value["overlap"]}


@dataclass(frozen=True)
class State:
    """The driver state kept in `hub.task_mode.driver_state` (`json`, `of`); `{}` and null are the start."""

    step: str = START
    repo: str | None = None
    number: int | None = None
    head: str | None = None
    rounds: int = 0
    tries: int = 0
    since: datetime | None = None
    closed_head: bool = False
    order: Order | None = field(default=None)
    reran: Runs = ()
    """The runs of the head the job `rerun` named (ADR-1467): a head gets that job once."""
    stale: int = 0
    """The most failures of an older head the hub left out on this head (ADR-1467, `Facts.stale`)."""
    lit: bool = False
    """A `review_1` job of the head named its light checks (ADR-1478): every later job of the head names none."""
    running: int | None = None
    """The review run whose subagent a `rerun` or `fix_checks` job of a red light check left running (ADR-1478): the
    machine goes back to waiting for its result instead of ordering the run once more. A `fix_checks` job with run 1
    ends Review 1 (`texts.STOP_REVIEW`)."""
    running_since: datetime | None = None
    """When the wait for that review began (`_began` of its step): the wait and the freshness of an invalid record count
    from there again, as if the review step had never been left."""

    @property
    def waiting(self) -> bool:
        """The state holds a job not delivered yet."""
        return self.order is not None and self.order.delivered_at is None

    def json(self, now: datetime) -> dict[str, Any]:
        return {
            "step": self.step,
            "at": format_time(now),
            "repo": self.repo,
            "number": self.number,
            "head": self.head,
            "rounds": self.rounds,
            "tries": self.tries,
            "since": None if self.since is None else format_time(self.since),
            "closed_head": self.closed_head,
            "order": None if self.order is None else self.order.json(),
            "reran": [list(item) for item in self.reran],
            "stale": self.stale,
            "lit": self.lit,
            "running": self.running,
            "running_since": None if self.running_since is None else format_time(self.running_since),
        }

    @staticmethod
    def of(value: Mapping[str, Any] | None) -> State:
        if not value:
            return State()
        since, order = value["since"], value["order"]
        return State(
            reran=runs_of(value.get("reran")),  # a state stored before ADR-1467 has neither
            stale=int(value.get("stale") or 0),
            lit=bool(value.get("lit")),  # a state stored before ADR-1478 has none of these
            running=value.get("running"),
            running_since=None if value.get("running_since") is None else parse_time(value["running_since"]),
            step=value["step"],
            repo=value["repo"],
            number=value["number"],
            head=value["head"],
            rounds=value["rounds"],
            tries=value["tries"],
            since=None if since is None else parse_time(since),
            closed_head=value["closed_head"],
            order=None if order is None else Order.of(order),
        )


def runs_of(value: object) -> Runs:
    """Runs as the driver state keeps them (`[[run id, attempt], ...]`); none for a missing value."""
    if not isinstance(value, list):
        return ()
    return tuple((int(item[0]), int(item[1])) for item in value)


MakeId = Callable[[], UUID]


def decide(facts: Facts | None, state: State, now: datetime, make_id: MakeId) -> State:
    """The next driver state (module docstring)."""
    if facts is None:
        return state if state.step == START else State(rounds=state.rounds)
    if not facts.open:
        return state if state.step == CLOSED else replace(state, step=CLOSED, order=None, since=now)
    if state.step == CLOSED:
        state = State()  # reopened: the machine starts over
    if facts.head != state.head or facts.repo != state.repo or facts.number != state.number:
        rounds = 0 if state.step == ASKED else state.rounds
        state = State(step=OBSERVE, repo=facts.repo, number=facts.number, head=facts.head, rounds=rounds, since=now)
    if facts.stale > state.stale:
        state = replace(state, stale=facts.stale)  # kept for the measurement of ADR-1467, whatever the step
    if not facts.turn_ended or state.waiting or state.step == ASKED:
        return state
    return _head(facts, state, now, make_id)


def _head(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """The steps of the head (module docstring, points 4 to 6)."""
    if facts.mergeable == "conflict":
        return _conflict(facts, state, now, make_id)
    if facts.light and facts.ci == "failure" and (facts.review2 is None or facts.review2.result == INVALID):
        # ADR-1478: a light check that went red on push ends the wait for the reviews of this head; Review 1 may still
        # run in the session's subagent, which the hub cannot stop (the fix job tells the session to end it); the
        # findings of a Review 1 with defects go into the same fix job, so one push fixes both
        review1 = facts.review1
        findings = review1.comment_id if review1 is not None and review1.result == DEFECTS else None
        open_run = 1 if review1 is None or review1.result == INVALID else 2
        left: tuple[int, datetime | None] | None = None  # the review whose subagent may still run, and its wait's start
        if state.step == (REVIEW_1 if open_run == 1 else REVIEW_2):
            left = (open_run, _began(state))
        elif state.running == open_run:
            left = (open_run, state.running_since)
        return _red(facts, state, now, make_id, review=open_run == 1, comment_id=findings, left=left)
    for run, review in ((1, facts.review1), (2, facts.review2)):
        if review is None or review.result == INVALID:
            return _review(facts, state, run, now, make_id)
        if review.result == DEFECTS:
            if _fixing(state, FIX_REVIEW, review.comment_id):
                return _waited(state, now, FIX_WAIT, NO_PUSH, make_id)
            return _round(state, FIX_REVIEW, now, make_id, run=run, comment_id=review.comment_id)
    return _checks(facts, state, now, make_id)


def _conflict(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """GitHub reports a conflict for the head (module docstring, point 4)."""
    if facts.fixer:
        return state if state.step == CONFLICT else _step(state, CONFLICT, now)
    if _fixing(state, CONFLICT):
        return _waited(state, now, FIX_WAIT, NO_PUSH, make_id)
    if facts.overlap_pending:  # ADR-1469: the hub's list of the files of both sides comes with the next build
        if state.step != CONFLICT:
            return _step(state, CONFLICT, now)
        if now - _began(state) <= PREPARE_WAIT:
            return state
    paths = {} if facts.overlap is None else {"paths": facts.overlap[0], "overlap": facts.overlap[1]}
    return _round(state, CONFLICT, now, make_id, **paths)


def _review(facts: Facts, state: State, run: int, now: datetime, make_id: MakeId) -> State:
    """Review run `run` has no valid result for the head (module docstring, point 5)."""
    kind, review = (REVIEW_1, facts.review1) if run == 1 else (REVIEW_2, facts.review2)
    if state.step != kind and state.running == run:
        # ADR-1478: a `rerun` or `fix_checks` job of a red light check left this run's subagent running: back to its
        # wait from where it began, not a second job (an invalid record posted meanwhile is a result of that wait)
        state = replace(state, step=kind, since=state.running_since, running=None, running_since=None)
    if state.step != kind:
        first = _review_facts(facts, run)
        if run == 1 and facts.light and not state.lit:
            # ADR-1478: the first Review 1 job of the head names the dispatch of its light checks, so they run in
            # parallel with the review; every later job of the head names none (the checks ran on this head)
            first = {**first, "light": facts.light, "branch": facts.branch, "base": facts.base}
            return replace(_order(state, now, make_id, kind, tries=1, **first), lit=True)
        return _order(state, now, make_id, kind, tries=1, **first)
    began = _began(state)
    fresh_invalid = review is not None and review.at >= began  # an invalid record from before the job is no result
    if not fresh_invalid and now - began <= REVIEW_WAIT:
        return state
    if state.tries >= REVIEW_TRIES:
        return _ask(state, now, make_id, NO_VERDICT, run=run)
    return _order(state, now, make_id, kind, tries=state.tries + 1, **_review_facts(facts, run))


def _review_facts(facts: Facts, run: int) -> dict[str, Any]:
    """What the job of review run 2 names: Review 1's comment, the labels with `ci` while a draft lacks it (ADR-902) and
    whether the head needs the local CI report of a private repository (ADR-655)."""
    if run == 1:
        return {"run": 1}
    review1 = cast(Review, facts.review1)  # run 2 is ordered only after a clean Review 1
    labels = (*facts.labels, "ci") if facts.draft and not facts.labelled else None
    return {"run": 2, "comments": (review1.comment_id,), "labels": labels, "report": facts.private}


def _checks(facts: Facts, state: State, now: datetime, make_id: MakeId) -> State:
    """Both reviews of the head are clean (module docstring, point 6)."""
    if facts.ci == "success":
        if state.closed_head:
            return state if state.step == DONE else _step(state, DONE, now)
        comments = (cast(Review, facts.review1).comment_id, cast(Review, facts.review2).comment_id)
        return replace(_order(state, now, make_id, CLOSING, comments=comments), closed_head=True)
    if facts.ci == "failure":
        return _red(facts, state, now, make_id)
    if state.step != CHECKS:
        return _step(state, CHECKS, now)
    return _waited(state, now, CHECKS_WAIT, CHECKS_REASON, make_id)


def _red(
    facts: Facts,
    state: State,
    now: datetime,
    make_id: MakeId,
    *,
    review: bool = False,
    comment_id: int | None = None,
    left: tuple[int, datetime | None] | None = None,
) -> State:
    """A check of the head is red (module docstring, point 6): the job `fix_checks` once per head, after the job
    `rerun` where the hub may re-run the red runs (ADR-1467); `review`: Review 1 of the head may still run (ADR-1478),
    so the fix job names run 1 and tells the session to end its review subagent; `comment_id`: Review 1 of the head
    found defects, whose review comment the same fix job names (ADR-1478); `left`: the review run whose subagent may
    still run and the start of its wait (ADR-1478) - kept with its tries (`State.running`) and named in the job `rerun`,
    whose session acts on that review's result; the fix job with run 1 ends Review 1."""
    if _fixing(state, FIX_CHECKS, comment_id):
        return _waited(state, now, FIX_WAIT, NO_PUSH, make_id)
    running, since = (None, None) if left is None else left
    kept = {} if running is None else {"tries": state.tries}
    if facts.rerun and not state.reran:
        # ADR-1467: the red runs are re-run once before the model looks at them; no round, nothing is fixed
        rerun = _order(state, now, make_id, RERUN, runs=facts.rerun, run=running, **kept)
        return replace(rerun, reran=facts.rerun, running=running, running_since=since)
    if set(facts.rerun) & set(state.reran) and now - _rerun_began(state) <= RERUN_WAIT:
        return state  # the re-run has not shown yet: the attempts the job named are still the red ones
    if review and running == 1:
        running, since = None, None  # the fix job ends Review 1 (`texts.STOP_REVIEW`)
    fixed = _round(state, FIX_CHECKS, now, make_id, run=1 if review else None, comment_id=comment_id, **kept)
    return replace(fixed, running=running, running_since=since)


def _fixing(state: State, kind: str, comment_id: int | None = None) -> bool:
    """The session got the fix job `kind` for this head (and this comment) already."""
    order = state.order
    return state.step == STEP_OF[kind] and order is not None and order.kind == kind and order.comment_id == comment_id


def _step(state: State, step: str, now: datetime) -> State:
    return replace(state, step=step, since=now, tries=0)


def _began(state: State) -> datetime:
    """When the step's wait began: the delivery of the job that started the step (a job waits for a session whose
    turn has ended, which can take long), else the step's own time (a step without a job: `checks`, `conflict` while
    auto-fix orders it). The machine decides only on a delivered job (`decide`), so a step's job has its delivery."""
    order, since = state.order, cast(datetime, state.since)  # every step after `start` has its time
    if order is not None and order.at == since:
        return cast(datetime, order.delivered_at)
    return since


def _rerun_began(state: State) -> datetime:
    """When the wait for the re-run began: the delivery of the job `rerun`, also after the machine went back to the wait
    for a review the job left running (ADR-1478), whose step began earlier; else the step's start (`_began`)."""
    order = state.order
    if order is not None and order.kind == RERUN:
        return cast(datetime, order.delivered_at)  # the machine decides only on a delivered job
    return _began(state)


def _waited(state: State, now: datetime, limit: timedelta, reason: str, make_id: MakeId) -> State:
    """Wait in the step until `limit` after it began (`_began`), then ask the person."""
    if now - _began(state) <= limit:
        return state
    return _ask(state, now, make_id, reason)


def _round(state: State, kind: str, now: datetime, make_id: MakeId, **params: Any) -> State:
    """A job that fixes something: one round more, or the person after `ROUNDS`."""
    if state.rounds >= ROUNDS:
        return _ask(state, now, make_id, ROUNDS_REASON)
    return replace(_order(state, now, make_id, kind, **params), rounds=state.rounds + 1)


def _ask(state: State, now: datetime, make_id: MakeId, reason: str, **params: Any) -> State:
    return _order(state, now, make_id, ASK, reason=reason, **params)


def _order(state: State, now: datetime, make_id: MakeId, kind: str, *, tries: int = 0, **params: Any) -> State:
    """A new job of `kind` for the head; it replaces the state's previous one."""
    order = Order(id=make_id(), kind=kind, head=cast(str, state.head), at=now, **params)
    return replace(state, step=STEP_OF[kind], since=now, tries=tries, order=order)
