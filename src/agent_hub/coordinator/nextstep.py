"""What happens next on an open pull request, who does it, since when and until when (ADR-3368): the field `work` of
each row of `GET /v1/orgs/{org}/pulls/open-all` (`agent_hub.pulls.every`). The job `coordinator.next_steps` works it out
and stores it (`agent_hub.coordinator.nextstore`, KONZEPT E-101); a request only reads the stored answer.

The owner's rule is that an open pull request never rests: a step runs, a job is ordered, it waits for one named event
the hub watches, or its merge lies with the owner. This module only reads which of them holds. It decides nothing: the
state is the one `agent_hub.coordinator.store` keeps, every bound is a constant of `agent_hub.coordinator.machine`, work
is tied to a pull request by the machine's own functions (`store.attributed`, `store.work_on`), and the time a job
nobody works on is ordered again is the machine's (`machine.again_at`, ADR-3364; `machine.review_again_at`).

`derive` answers the first of these that holds (`KINDS`):

1. `running` or `waiting`: the hub merges it now, or has its merge in the queue;
2. `owner`: only the owner's merge is missing - the hub's decision for exactly this head and state says so (an author
   who is no admin, a rule of `mergepolicy.contract.BY_A_PERSON`), or a finished release pull request goes into `main`;
   also, after 3 to 5, a finished head the machine says only a person can go on with (`person_merge`, ADR-3371);
   none of it of a superseded one (`Pull.superseded`), which waits for its end and for no merge;
3. `running`: an operation (a test run first), a review, another subagent or the main session of the task works on it;
   beside a review a limit refused only a review is such work, the rest waits with it (`_working`);
4. `ordered`: the hub ordered a job, and either the device has not confirmed it within `DELIVERY_BOUND` yet, or the
   session has not begun its turn within `DELIVERY_BOUND` after the delivery;
5. `waiting`: the machine waits for a named event (`_wait`), also for the end of work that it counts for the pull
   request though no head it wrote ties it there, such as a subagent started for the delivered job (`Around`);
6. `waiting` for the checks or for GitHub: nothing else is known to happen, nothing of the work is missing, and the
   checks of the head run or GitHub computes its merge state (`Pull.awaits`) - also where the machine does not lead it;
7. `idle`: none of these holds, so nothing works on it, or its finished head waits for a person
   (`agent_hub.personwaits`), which holds none of the jobs before (ADR-3398), or only a person can go on with its head
   in a fork, whose light checks still have no run when the machine's wait for them ends (`person_merge`, ADR-1417).
   The step says what is missing. An order or a wait whose time ran out is `idle` as well, never shown as if it still
   held.

A pull request the machine leads whose decision failed several times in a row (`failing`) is `idle` with `step_failed`
after 1 to 3: its kept state is old, so nothing of it is shown as what happens next. `unknown` then names the class of
the error.

`actor` reads who acts next off that answer, the field `next` of the row (ADR-1516 section 13), and off nothing that
could say something else.

`hidden` stands for a pull request whose task or merge request lies in a workgroup the caller does not read. What a
caller reads depends on that alone, so each pull request has two answers (`Shown`): the full one, and the one for a
caller who does not read each of those workgroups.

`since` and `until` are null where the hub does not know them. `until` is the time by which the state must have ended;
of an `idle` one it is the latest time the machine itself acts again. `overdue` says that it passed. A step or reason
this module does not know is the step `unknown` with the machine's own word in `unknown`: `idle`, unless work runs.

The statements read the given rows only (`read`), each by an index and each once for all of them: the driver state of a
task is unpacked once however many of its pull requests are among them."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import personwaits
from agent_hub.automerge import review_columns
from agent_hub.crypto.encoding import format_time
from agent_hub.mergepolicy.contract import BY_A_PERSON
from agent_hub.pulls import review_source
from agent_hub.pulls.shown import Facts
from agent_hub.records.lists import DECIDING
from agent_hub.supervision.rules import DELIVERY_BOUND

from . import failing, hubleads, machine, store
from .failing import STEP_FAILED

Connection = psycopg.Connection[Any]
Json = Mapping[str, Any]
RUNNING, ORDERED, WAITING, OWNER, IDLE, HIDDEN = "running", "ordered", "waiting", "owner", "idle", "hidden"
KINDS = (RUNNING, ORDERED, WAITING, OWNER, IDLE, HIDDEN)
SESSION, REVIEW, OPERATION, TEST_RUN = "session", "review", "operation", "test_run"
HUB, CHECKS, GITHUB, PERSON = "hub", "checks", "github", "owner"
ACTORS = (SESSION, REVIEW, OPERATION, TEST_RUN, HUB, CHECKS, GITHUB, PERSON)
"""Who has the step (`by.kind`); the first four are named with their ID, a review with the ID of its session."""
MERGE, MERGE_QUEUED, RELEASE_MERGE = "merge", "merge_queued", "release_merge"
WORK, NO_TASK, NOT_LED, NOT_SEEN, HEAD_UNREAD = "work", "no_task", "not_led", "not_seen", "head_unread"
UNKNOWN = "unknown"
OWN = (MERGE, MERGE_QUEUED, RELEASE_MERGE, WORK, NO_TASK, NOT_LED, NOT_SEEN, HEAD_UNREAD, STEP_FAILED, UNKNOWN)
"""The steps the machine has no word for: the merge, the queue of the hub's merges,
a release into another branch than `main` (an agent merges it); a session's work without a job; no open task, a task the
hub does not lead, a pull request the machine has not decided yet, a head it has not decided yet, and one whose decision
fails (`failing`)."""
STEPS = (
    # the machine's jobs (`machine.KINDS`)
    "quick_checks",
    "review_1",
    "review_2",
    "fix_review",
    "fix_checks",
    "rerun",
    "conflict",
    "closing",
    "ask",
    "write_back",
    "hand_back",
    # its reasons of a wait (`machine.WAITS`)
    "checks_pending",
    "checks_held",
    "light_missing",
    "fork_head",
    "auto_fix",
    "conflict_list",
    "rerun_pending",
    "turn_open",
    "no_change_yet",
    "merge_unknown",
    "review_running",
    "quick_running",
    "work_running",
    "fix_running",
    "other_job",
    "person_asked",
    "person_wait",
    "ready_pending",
    "merge_pending",
    "change_unread",
    "carry_pending",
    "review2_unread",
    "silent",
    "person_merge",
    "earlier_open",
    "heavy_queue",
    "base_red",
    "rounds_pause",
    "session_asked",
    "review_waits_device",
    "review_refused",
    # why a job no session got yet waits (`machine.JOB_REASONS`)
    "parked",
    "session_busy",
    "session_paused",
    "session_updating",
    "session_offline",
    "no_device",
    # the reader's reasons (`reads.READ_REASONS`)
    "read_throttled",
    "read_failed",
    "not_tied",
    "not_core",
    "not_read_yet",
    *OWN,
)
"""Every word of `step`, as the contract lists them. Written out on purpose: a word the machine gets later is `unknown`
here until it is added to this list, the contract and the client's texts, and never an answer outside the contract. A
page loaded before knows no word added here, so it is answered as `unknown` with its word
(`agent_hub.pulls.every.LATER_STEPS`)."""
MAIN = "main"

JOB_BOUNDS: Mapping[str, timedelta] = {
    machine.REVIEW_1: machine.REVIEW_WAIT,
    machine.REVIEW_2: machine.REVIEW_WAIT,
    machine.FIX_REVIEW: machine.CHECKS_WAIT,
    machine.FIX_CHECKS: machine.CHECKS_WAIT,
    machine.CONFLICT: machine.CHECKS_WAIT,
    machine.RERUN: machine.RERUN_WAIT,
    machine.ASK: machine.CHECKS_WAIT,
}
"""The longest wait of the machine for the result of a delivered job, from the start of the step (`machine._began`); a
job nobody works on comes again earlier (`_resting`, `machine.review_again_at`). None for `closing`, after which the
machine goes on at its next pass, and for `quick_checks`, a job of before ADR-3486 its next pass withdraws."""
REVIEWS = frozenset({machine.REVIEW_1, machine.REVIEW_2})
READING = frozenset({"not_read_yet", "read_failed", "read_throttled"})
"""The reader's reasons that end by its own next read; the others of `reads.READ_REASONS` last."""
RESTS = frozenset({machine.NO_CHANGE_YET, machine.CHECKS_HELD, machine.TURN_OPEN, machine.SILENT})
"""The reasons nobody works behind: a draft without a change, checks that turn green by nothing, a turn that ended since
the machine's last pass, and no reason at all."""
_JOB_REASONS = frozenset(
    {None, *machine._BY_STEP.values(), machine.WORK_RUNNING, machine.REVIEW_WAITS_DEVICE, machine.PERSON_ASKED}
) - {
    machine.READY_PENDING,
    machine.RERUN_PENDING,
}
"""The reasons that only say that somebody works on the step's job: without that work the job rests."""
_RESTING = _JOB_REASONS | {machine.TURN_OPEN}
"""The reasons of a delivered job that comes again (`Kept.rests`) while the machine waits for its result. With another
one it waits for that event instead: a job `fix_checks` for the checks that run again (`machine._checking`)."""


@dataclass(frozen=True)
class Live:
    """A running operation or session that works on the pull request."""

    by: str
    id: UUID
    since: datetime | None
    beside: bool = False
    """The state still says that a review holds its first job (`Kept.held`), but none that does is left: this is other
    work on the pull request, not what the machine waits for (`Task.tied`)."""


@dataclass(frozen=True)
class Around:
    """The work of the task the machine counts for the pull request besides the one it ties to it alone, and when what
    works on it ended (`store.Work`, `machine._idle`)."""

    live: Live | None = None
    """The most telling of that work while it runs."""
    checking: bool = False
    """A check run of the head has not ended."""
    ends: tuple[datetime | None, ...] = ()
    """The newest ends that start the growing time of a job nobody works on again."""
    until: datetime | None = None
    """Until when work that ended still holds such a job."""
    quiet: datetime | None = None
    """The newest state change of the task's work that counts for the pull request (`store.Work.quiet_since`)."""
    lost: datetime | None = None
    """From when the delivered job counts as lost with its session (`store.Work.lost_at`): nothing works on it."""
    bound: datetime | None = None
    """Until when `live` counts at the latest where it may as well be for another job (`store.Touches.may_fix`); None
    where some of the running work is surely for this one."""

    @property
    def ended(self) -> datetime | None:
        """The newest of `ends`."""
        return max((at for at in self.ends if at is not None), default=None)


NOTHING = Around()


@dataclass(frozen=True)
class Request:
    """The live merge request of the pull request."""

    running: bool
    since: datetime
    until: datetime | None


@dataclass(frozen=True)
class Session:
    """A session of the task that runs, or that a job or a pending operation names."""

    id: UUID
    main: bool
    state: str
    created_at: datetime
    reviews: bool
    moved: datetime | None = None
    began: datetime | None = None
    """When the hub received its newest `working` transition."""
    waits: bool = False
    """It waits for a device (`store.Subagent.waits`)."""
    worked: datetime | None = None
    """When it began to work (`store.Subagent.worked`, `store.first_worked`)."""
    lane: bool = False
    """A review started it (`store.Subagent.lane`)."""

    @property
    def runs(self) -> bool:
        return self.state not in store.QUIET


@dataclass(frozen=True)
class Pull:
    """What the hub keeps of one open pull request of the page."""

    head: str
    base: str = "develop"
    release: bool = False
    ready: bool = False
    """The list shows the state `ready`."""
    task: bool = True
    """An open task works on it."""
    leads: bool = True
    """The machine leads it for that task."""
    hub: bool = True
    """The hub leads the pull requests of the task's workgroup (`agent_hub.coordinator.hubleads`), so it orders a job
    nobody works on again."""
    verdict: str | None = None
    """The hub's decision for exactly this head and state, None without one."""
    codes: frozenset[str] = frozenset()
    request: Request | None = None
    held: bool = False
    """It waits for a person by the hub's row (`agent_hub.personwaits`)."""
    finished: bool = True
    """Nothing of the work is missing on its head and its checks passed (`agent_hub.pulls.shown.Facts.finished`). Only
    then does a state of the machine that calls it finished, or a wait for a person, still hold."""
    awaits: str | None = None
    """`CHECKS` or `GITHUB` where only their result is missing (`agent_hub.pulls.shown.Facts.awaits`)."""
    changed: datetime | None = None
    """The newest change of the pull request the reader saw: since when the hub's decision holds."""
    superseded: bool = False
    """Its title or a label says so (`agent_hub.pulls.shown.BLOCKERS`): it waits for its end, never for a merge."""


def _at(value: object) -> datetime | None:
    """A time of the kept state, None for anything that is none."""
    try:
        found = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return found if found is not None and found.tzinfo is not None else None


def _after(at: datetime | None, bound: timedelta | None) -> datetime | None:
    return None if at is None or bound is None else at + bound


@dataclass(frozen=True)
class Next:
    """The answer (module docstring)."""

    kind: str
    step: str | None
    by: str | None = None
    id: UUID | None = None
    since: datetime | None = None
    until: datetime | None = None
    place: int | None = None
    """The place in the queue for the heavy runs of the task (`machine.State.queue_place`), only with that step."""
    repeats: tuple[str, int] | None = None
    """What repeats without an end on the head, and how often (`Kept.repeats`); the field is left out without one."""
    error: str | None = None
    """The class of the error of `step_failed`."""

    def overdue(self, now: datetime) -> bool:
        return self.until is not None and self.until < now

    def rests(self, now: datetime) -> bool:
        """`idle` at the hub's time `now`: an order or a wait whose time ran out is it as well."""
        return self.kind == IDLE or (self.overdue(now) and self.kind in (ORDERED, WAITING))

    def json(self, now: datetime) -> dict[str, Any]:
        """The field `work` at the hub's time `now`."""
        rests = self.rests(now)
        known = self.step is None or self.step in STEPS
        by = None if rests or self.by is None else self.by
        return {
            "kind": IDLE if rests else self.kind,
            "step": self.step if known else UNKNOWN,
            "unknown": self.error if known else str(self.step)[:64],
            "by": None if by is None else {"kind": by, "id": None if self.id is None else str(self.id)},
            "since": None if self.since is None else format_time(self.since),
            "until": None if self.until is None else format_time(self.until),
            "overdue": self.overdue(now),
            **({} if self.place is None else {"place": self.place}),
            **({} if self.repeats is None else {"repeats": {"reason": self.repeats[0], "count": self.repeats[1]}}),
        }


@dataclass(frozen=True)
class Kept:
    """The machine's kept state of the pull request, read without its strict form (`machine.State.of` refuses a word it
    does not know)."""

    value: Json
    hub: bool = True
    """`Pull.hub`."""

    @property
    def step(self) -> str:
        return str(self.value.get("step") or machine.START)

    @property
    def reason(self) -> str | None:
        found = self.value.get("wait_reason")
        return None if found is None else str(found)

    @property
    def order(self) -> Json | None:
        found = self.value.get("order")
        return found if isinstance(found, Mapping) else None

    @property
    def kind(self) -> str | None:
        """The kind of the kept job, whichever step it is of."""
        return None if self.order is None else str(self.order.get("kind"))

    @property
    def held(self) -> bool:
        """A review that runs already holds the first job of its run (`machine._review_running`), also the one of Review
        2 in the step of Review 1, whose job is still kept (`machine.State.held_run`); any other review step with a job
        waits for the result of that job, with the same reason while the hub leads (`machine._BY_STEP`)."""
        if self.reason not in (machine.REVIEW_RUNNING, machine.REVIEW_WAITS_DEVICE):
            return False
        return self.value.get("held_run") is not None or self.step not in REVIEWS or self.order is None

    @property
    def job(self) -> str | None:
        """The kind of the job whose result the step waits for, None when it has none (an older step's job may still be
        kept). A review step may keep the job of a red check that left the review running: it waits for that review
        again, from its delivery on, which is the start of the step then (`machine._review`)."""
        if self.kind is None or self.held:
            return None
        if self.step in REVIEWS:
            return self.step
        return self.kind if machine.STEP_OF.get(self.kind, self.step) == self.step else None

    @property
    def since(self) -> datetime | None:
        return _at(self.value.get("since"))

    @property
    def until(self) -> datetime | None:
        """The end the machine itself named for its wait (`machine.State.wait_until`): it goes before every bound this
        module works out from the reason and the step."""
        return _at(self.value.get("wait_until"))

    @property
    def place(self) -> int | None:
        found = self.value.get("queue_place")
        return found if type(found) is int and found > 0 else None

    @property
    def endless(self) -> bool:
        """The machine says that no time ends its wait (`machine.State.endless`): `derive` shows none for any reason."""
        return self.value.get("endless") is True

    @property
    def delivered(self) -> datetime | None:
        return None if self.order is None else _at(self.order.get("delivered_at"))

    @property
    def untaken(self) -> str | None:
        """Why the hub cannot replace the session that does not take the job yet (`machine.Order.held`)."""
        found = None if self.order is None or self.delivered is not None else self.order.get("held")
        return None if found is None else str(found)

    @property
    def rests(self) -> bool:
        """The step waits for its own delivered job that comes again when nobody works on it (`machine.rests_on`)."""
        return self.hub and self.kind is not None and machine.rests_on(self.step, self.kind, self.delivered)

    @property
    def reviews(self) -> bool:
        """The step waits for the result of its delivered review job (`machine._review`)."""
        return self.job in REVIEWS and self.delivered is not None

    @property
    def whole(self) -> bool:
        """The machine counts all work of the task for the step, also work on another pull request: where the hub does
        not lead the workgroup it tells them apart nowhere (`store._facts_of`), and the step waits for the result of
        its delivered review or fix job (`machine._run_ended`, `machine._unpushed`). Its question waits for a new head,
        whoever works."""
        waits = (REVIEWS | machine.REST_KINDS) - {machine.ASK}
        return not self.hub and self.delivered is not None and self.job in waits

    @property
    def hub_since(self) -> datetime | None:
        """Since when nothing holds the finished head but the hub's own Ready or merge (`machine.State.hub_since`)."""
        return _at(self.value.get("hub_since")) if self.hub else None

    @property
    def checked(self) -> bool:
        """A check run of the head moves the time the machine acts again at."""
        return self.rests or self.hub_since is not None

    @property
    def rested(self) -> int:
        """How often the job came again because nobody worked on it (`machine.Order.rested`)."""
        found = None if self.order is None else self.order.get("rested")
        return found if isinstance(found, int) else 0

    @property
    def offered_again(self) -> bool:
        """The machine offers the job again at once when it is lost with its session (`machine._interrupted`)."""
        found = None if self.order is None else self.order.get("reoffered")
        return self.kind in machine.REOFFER_KINDS and (found if isinstance(found, int) else 0) < machine.REOFFERS

    @property
    def repeats(self) -> tuple[str, int] | None:
        """What the machine says repeats without an end, and how often (`machine.State.repeats`,
        `machine.State.repeated`); None for a word this module does not know."""
        reason = self.value.get("repeats")
        if not self.hub or reason not in machine.REPEATS:
            return None
        rounds = self.value.get("total", self.value.get("rounds"))
        count = self.rested if reason == machine.JOB_AGAIN else rounds
        return (str(reason), count) if isinstance(count, int) else None

    @property
    def began(self) -> datetime | None:
        """When the wait of the step began (`machine._began`)."""
        order = self.order
        own = order is not None and order.get("at") == self.value.get("since")
        return self.delivered if own else self.since


def _owners(pull: Pull) -> bool:
    """Only the owner's merge is missing (module docstring, 2), which a superseded pull request never waits for."""
    if pull.superseded:
        return False
    if pull.release:
        return pull.base == MAIN and (pull.ready or pull.verdict == "person")
    return pull.verdict == "person" or (bool(pull.codes) and pull.codes <= BY_A_PERSON)


def _working(live: Live, kept: Kept | None) -> Next:
    """Somebody works on it: the machine's step where the state is of this head, with the machine's bound of it. While
    the machine waits for a re-run, with or without a job of the step, it acts again after that wait (`_rerun`), whoever
    works. Where a limit refused the review subagent no review runs: an operation or a session that still works on the
    pull request is not that review, and the machine's own wait is shown (`machine.REVIEW_REFUSED`)."""
    if kept is None or kept.step in (machine.START, machine.CLOSED):
        return Next(RUNNING, WORK, live.by, live.id, live.since)
    if kept.reason == machine.REVIEW_WAITS_DEVICE and live.by == REVIEW:
        return Next(WAITING, kept.reason, live.by, live.id, live.since)
    if kept.reason == machine.REVIEW_REFUSED and live.by != REVIEW:
        return _event(kept, kept.reason)
    rerun = _rerun(kept).until if kept.reason == machine.RERUN_PENDING else None
    if kept.job is not None:
        until = rerun if kept.reason == machine.RERUN_PENDING else _bound(kept)
        return Next(RUNNING, kept.job, live.by, live.id, live.since, until)
    if kept.reason in WORK_BOUNDS and not live.beside:
        return Next(RUNNING, kept.reason, live.by, live.id, live.since, _bound(kept))
    step = WORK if kept.step in machine.STEPS else kept.step
    return Next(RUNNING, step, live.by, live.id, live.since, kept.until or rerun)


WORK_BOUNDS: Mapping[str | None, timedelta] = {
    machine.REVIEW_RUNNING: machine.REVIEW_WAIT,
    machine.WORK_RUNNING: machine.AUTHOR_WAIT,
}
"""The longest wait of the machine for work of the task without a job of the step: for a review, or for the author of a
head before its first job (`machine._authored`)."""


def _bound(kept: Kept, *, worked: bool = True) -> datetime | None:
    """Until when the machine waits at the latest for the work of the step: the end it named itself (`Kept.until`), else
    that of its delivered job, else that of the work of the task.
    Where the hub does not lead the workgroup it orders no fix job again: it asks after `machine.FIX_WAIT` unless
    somebody works on it (`worked`, `machine._unpushed`), and its question waits for a new head without an end."""
    if kept.until is not None:
        return kept.until
    if kept.job is None:
        return _after(kept.since, WORK_BOUNDS.get(kept.reason))
    if kept.delivered is None:
        return None
    bound = JOB_BOUNDS.get(kept.job)
    if not kept.hub and kept.job in machine.REST_KINDS:
        bound = None if kept.job == machine.ASK else bound if worked else machine.FIX_WAIT
    return _after(kept.began, bound)


def _ordered(kept: Kept, session: Session | None, main: Session | None, now: datetime) -> Next | None:
    """The job of the kept state while it is on its way (module docstring, 4); None without one, or once its session
    began its turn, ended or had `DELIVERY_BOUND` to begin it (`store._running`). A job that waits for the end of the
    turn of the main session `main` (`machine.Order.parked`, ADR-3486) is a wait for that session, and the time of its
    delivery begins with that end (`machine.Order.offered`, ADR-4700 point 6), as in `machine.retold`. One the session
    does not take while the hub cannot replace it yet is a wait for what holds it (`Kept.untaken`). A kept job beside a
    first review job that is held (`Kept.held`) is done. A job the facts hide (`machine.State.hidden_since`) is not on
    its way: the machine waits for the facts and names that reason (`_wait`)."""
    order = kept.order
    if order is None or kept.held or (kept.delivered is None and kept.value.get("hidden_since") is not None):
        return None
    kind, at, delivered = str(order.get("kind")), _at(order.get("at")), kept.delivered
    if delivered is None:
        at = _at(order.get("offered")) or at
        turn = main if order.get("parked") is True and main is not None and main.runs else None
        reason = kept.untaken if turn is None else machine.PARKED
        if reason is None:
            return Next(ORDERED, kind, HUB, None, at, _after(at, DELIVERY_BOUND))
        return Next(WAITING, reason, HUB if turn is None else SESSION, None if turn is None else turn.id, at)
    if session is None or session.state in ("stopped", "failed") or now - delivered >= DELIVERY_BOUND:
        return None
    if session.began is not None and store.in_ms(session.began) > delivered:  # the kept state has milliseconds
        return None
    return Next(ORDERED, kind, SESSION, session.id, at, delivered + DELIVERY_BOUND)


def _rerun(kept: Kept) -> Next:
    """The wait for a re-run: the hub's second start of a run its time limit ended, the hub's own re-run, whose newest
    claim only the machine knows (`Kept.until`; none in a state stored before it), or the job `rerun`, also in the step
    of the review it left running (`machine._rerun_began`)."""
    limited, own = _at(kept.value.get("limited_since")), _at(kept.value.get("rerun_since"))
    if limited is not None:
        return Next(WAITING, machine.RERUN_PENDING, HUB, None, limited, kept.until or limited + machine.RERUN_WAIT)
    if own is not None:
        return Next(WAITING, machine.RERUN_PENDING, HUB, None, own, kept.until)
    # one no session got waits from the pass that hid it (`machine._rerun_hidden`)
    given = (kept.delivered or _at(kept.value.get("hidden_since"))) if kept.kind == machine.RERUN else kept.began
    until = kept.until or _after(given, machine.RERUN_WAIT)
    return Next(WAITING, machine.RERUN_PENDING, CHECKS, None, given, until)


def _wait(kept: Kept, main: Session | None, around: Around) -> Next:
    """The wait the machine names for a head without an order on its way and without work (module docstring, 5, 7)."""
    # a wait for a person that ended since the machine's last pass is no reason any more (`Pull.held`)
    reason = None if kept.reason == machine.PERSON_WAIT else kept.reason
    if reason == machine.RERUN_PENDING:
        return _rerun(kept)
    if reason in (machine.OTHER_JOB, machine.TURN_OPEN) and main is not None and main.runs:
        return Next(WAITING, machine.OTHER_JOB, SESSION, main.id, kept.since)
    if kept.rests and reason in _RESTING:
        return _resting(kept, around)
    if reason in RESTS:
        since = _at(kept.value.get("silent_since")) if reason == machine.SILENT else kept.since
        held = reason == machine.CHECKS_HELD and (kept.step == machine.CHECKS or kept.job == machine.FIX_CHECKS)
        until = _after(kept.began, machine.CHECKS_WAIT) if held else None
        over = reason == machine.TURN_OPEN and kept.hub  # the end was that of the turn, which is over
        return Next(IDLE, reason, since=since, until=until if over else kept.until or until)
    if reason in _JOB_REASONS:
        return _unworked(kept, reason, around)
    return _finished(kept, reason, around) if kept.step == machine.DONE else _event(kept, reason)


def _finished(kept: Kept, reason: str | None, around: Around) -> Next:
    """The finished head (`machine._finished`): it waits for a merge only a person makes, for an earlier pull request,
    or for the hub's own Ready or merge, which has `machine.HUB_WAIT` from the finish and from the end of the newest
    check run, at the latest `machine.CHECKS_WAIT` while one runs; the end the machine named itself comes first
    (`Kept.until`: a merge request and the time of stale facts move it)."""
    if reason == machine.PERSON_MERGE:  # never of a superseded one (`_done`, `derive`)
        return Next(OWNER, reason, PERSON, None, kept.since)
    since = kept.hub_since
    if since is None or reason not in (machine.READY_PENDING, machine.MERGE_PENDING):
        return _event(kept, reason)
    if kept.until is not None:
        return Next(WAITING, reason, HUB, None, since, kept.until)
    until = max(since, around.ended or since) + machine.HUB_WAIT
    if around.checking:
        until = max(until, since + machine.CHECKS_WAIT)
    return Next(WAITING, reason, HUB, None, since, until)


def _resting(kept: Kept, around: Around) -> Next:
    """The delivered fix, conflict or ask job of the step while no work is tied to the pull request: it waits for work
    that may be for it or for a check run, at the latest until the machine orders it again whatever still counts, else
    nothing works on it until then (`machine._rested`). Work that may as well be for another job holds it only until its
    own bound (`Around.bound`), after which it comes again as soon as its growing time passed. One lost with its session
    waits for a check run alone (`machine._interrupted`); one the machine does not offer for its loss any more waits its
    growing time, but not less than until it counts as lost (`machine._left`)."""
    began = kept.began
    if around.lost is not None and kept.offered_again and not around.checking:
        return Next(IDLE, kept.job, since=began, until=around.lost)
    latest = _after(began, machine.CHECKS_WAIT)
    held = max((at for at in (around.until, around.lost) if at is not None), default=None)
    again = None if began is None else machine.again_at(began, kept.rested, around.ends, held)
    if around.live is not None:
        until = latest
        if latest is not None and again is not None and around.bound is not None and not around.checking:
            until = min(latest, max(around.bound, again))
        return Next(WAITING, machine.WORK_RUNNING, around.live.by, around.live.id, around.live.since, until)
    if around.checking:
        return Next(WAITING, machine.CHECKS_PENDING, CHECKS, None, None, latest)
    return Next(IDLE, kept.job, since=began, until=again)


def _unworked(kept: Kept, reason: str | None, around: Around) -> Next:
    """The machine waits for work and none is tied to the pull request: it waits for work the hub cannot tie to one,
    which counts for each, else nothing works on it."""
    if around.live is not None:
        live = around.live
        return Next(WAITING, reason or machine.WORK_RUNNING, live.by, live.id, live.since, _bound(kept))
    if kept.job is not None:
        began, until = kept.began, _bound(kept, worked=False)
        if around.lost is not None and kept.reviews:
            until = around.lost
        elif kept.until is None and kept.reviews and began is not None:
            until = machine.review_again_at(began, around.quiet, kept.rested)
        return Next(IDLE, kept.job, since=began, until=until)
    step = reason or (NOT_SEEN if kept.step in machine.STEPS else kept.step)
    return Next(IDLE, step, since=kept.since, until=_bound(kept))


def _event(kept: Kept, reason: str | None) -> Next:
    """The wait for a named event (module docstring, 5)."""
    began = kept.began
    waits: dict[str | None, tuple[str, datetime | None, timedelta | None]] = {
        machine.CHECKS_PENDING: (CHECKS, began, machine.CHECKS_WAIT),
        machine.LIGHT_MISSING: (HUB, began, machine.CHECKS_WAIT),
        machine.AUTO_FIX: (HUB, began, machine.AUTO_FIX_WAIT if kept.job is None else machine.FIX_WAIT),
        machine.CONFLICT_LIST: (HUB, began, machine.PREPARE_WAIT),
        machine.MERGE_UNKNOWN: (GITHUB, _at(kept.value.get("merge_since")), machine.MERGE_WAIT),
        machine.CHANGE_UNREAD: (HUB, kept.since, machine.CARRY_WAIT),
        machine.CARRY_PENDING: (HUB, kept.since, machine.CARRY_WAIT if kept.step == machine.OBSERVE else None),
        machine.REVIEW2_UNREAD: (HUB, _at(kept.value.get("unread_since")) or kept.since, machine.FIX_WAIT),
        machine.READY_PENDING: (HUB, kept.since, None),
        machine.MERGE_PENDING: (HUB, kept.since, None),
        machine.OTHER_JOB: (HUB, kept.since, None),
        machine.EARLIER_OPEN: (HUB, kept.since, None),
        machine.HEAVY_QUEUE: (HUB, _at(kept.value.get("queued_since")) or kept.since, None),
        machine.BASE_RED: (HUB, _at(kept.value.get("base_since")) or kept.since, machine.CHECKS_WAIT),
        # the machine names the end of these two itself (`Kept.until`)
        machine.ROUNDS_PAUSE: (HUB, _at(kept.value.get("arrived")) or kept.since, machine.FIX_WAIT),
        machine.REVIEW_REFUSED: (HUB, began, machine.FIX_WAIT),
        **dict.fromkeys(READING, (HUB, None, None)),
    }
    if reason not in waits:
        # a reason that lasts, or one this module does not know; in `checks` the machine asks after its own time
        return Next(IDLE, reason, since=kept.since, until=kept.until)
    by, since, bound = waits[reason]
    place = kept.place if reason == machine.HEAVY_QUEUE else None
    return Next(WAITING, reason, by, None, since, kept.until or _after(since, bound), place)


def _started(kept: Kept) -> Next:
    """The machine has no facts of the pull request (`machine.START`): the reader's reason."""
    reason = kept.value.get("start_reason")
    if reason in READING:
        return Next(WAITING, str(reason), HUB)
    return Next(IDLE, NOT_SEEN if reason is None else str(reason))


def _merging(pull: Pull) -> Next | None:
    """The merge by the hub or by the owner (module docstring, 1, 2), None when it is neither."""
    if pull.request is not None:
        kind, step = (RUNNING, MERGE) if pull.request.running else (WAITING, MERGE_QUEUED)
        return Next(kind, step, HUB, None, pull.request.since, pull.request.until)
    return Next(OWNER, MERGE, PERSON) if _owners(pull) else None


def _unled(pull: Pull) -> Next | None:
    """What a pull request the machine does not lead lacks, None for one it leads. A release whose merge the hub left
    to somebody else is named as such first, whoever leads it: into `main` it is the owner's and never comes here
    (`_owners`), into another branch an agent merges it, and a superseded one waits for no merge. A wait for a person
    holds only a
    finished head, as it does where the machine leads (ADR-3398): with a defect, a missing review or a red check it is
    the work that is missing, not the person (defect 8 of ADR-1516 section 13), and while checks run it waits for
    them."""
    if pull.release and pull.verdict == "person" and not pull.superseded:
        return Next(IDLE, RELEASE_MERGE)
    if pull.task and pull.leads:
        return None
    if pull.verdict == "merge":
        return Next(WAITING, machine.MERGE_PENDING, HUB, None, pull.changed, _after(pull.changed, machine.HUB_WAIT))
    if pull.held and pull.finished and not pull.superseded:
        return Next(IDLE, machine.PERSON_WAIT)
    return Next(IDLE, NOT_LED if pull.task else NO_TASK)


_NOBODY = frozenset(
    {
        NO_TASK,
        NOT_LED,
        NOT_SEEN,
        machine.HAND_BACK,
        machine.NO_CHANGE_YET,
        machine.SILENT,
        machine.TURN_OPEN,
        "not_tied",
        "not_core",
    }
)
"""The steps that only say that nothing is known to happen. Every other idle step names what is missing: a job, a
person, or at least one required light workflow that still has no run."""


def _awaited(pull: Pull, found: Next, now: datetime) -> Next:
    """`found`, or the wait for the checks or for GitHub where it only says that nothing is known to happen though their
    result is all that is missing (`Pull.awaits`): the hub reads that result by itself, so the pull request does not
    rest."""
    if pull.awaits is None or not found.rests(now) or found.step not in _NOBODY:
        return found
    return Next(WAITING, machine.CHECKS_PENDING if pull.awaits == CHECKS else machine.MERGE_UNKNOWN, pull.awaits)


def _done(pull: Pull, kept: Kept) -> Next | None:
    """The machine calls the head finished, and no job is on its way; None where its own wait says what happens next.
    Checks that run again are awaited first. With work missing meanwhile, for example a conflict of a moved base, or
    without a check on the head, its decision is outdated until its next pass. A wait for a person holds only Ready and
    the merge (ADR-3398). A superseded one has neither before it, whatever the machine or a person was to do: it waits
    for its end, the step `closing`, which its task has."""
    if pull.awaits == CHECKS:
        return Next(WAITING, machine.CHECKS_PENDING, CHECKS)
    if not pull.finished:
        return Next(WAITING, HEAD_UNREAD, HUB)
    if pull.superseded:
        return Next(IDLE, machine.CLOSING, since=kept.since)
    return Next(IDLE, machine.PERSON_WAIT, since=kept.since) if pull.held else None


def _undecided(kept: Kept, current: bool) -> Next | None:
    """The machine has no decision on the present head yet, or gave the pull request back; None when it has one."""
    if kept.step == machine.HANDED_BACK:
        return Next(IDLE, machine.HAND_BACK, since=kept.since)
    if kept.step == machine.START:
        return _started(kept)
    return None if current and kept.step != machine.CLOSED else Next(WAITING, HEAD_UNREAD, HUB)


def derive(
    pull: Pull,
    state: Json | None,
    live: Live | None,
    now: datetime,
    *,
    given: Session | None = None,
    main: Session | None = None,
    around: Around = NOTHING,
    failure: failing.Shown | None = None,
) -> Next:
    """What happens next on the pull request (module docstring): `state` the machine's kept state of it, `live` the work
    that runs on it, `given` the session its job was delivered to, `main` the task's main session while it runs,
    `around` the work the machine counts for it besides, `failure` why its decision fails."""
    kept = None if state is None else Kept(state, pull.hub)
    current = kept is not None and kept.value.get("head") == pull.head
    merging = _merging(pull)
    if kept is not None and current and kept.untaken is not None and live is not None and main is not None:
        # the session that does not take the job, for example in a turn that hangs, is no work on it
        live = None if live.id == main.id else live
    if merging is None and live is not None:
        works = _working(live, kept if current else None)
        return replace(works, until=None) if current and kept is not None and kept.endless else works
    found = merging or _unled(pull)
    if found is not None:
        return _awaited(pull, found, now)
    if failure is not None:
        return Next(IDLE, STEP_FAILED, since=_at(failure.since), error=failure.error)
    if kept is not None and (current or kept.step == machine.HANDED_BACK):  # a hand-back keeps no head
        found = _ordered(kept, given, main, now)
        if found is None and kept.step == machine.DONE:
            found = _done(pull, kept)
    if kept is None:
        return _awaited(pull, found or Next(IDLE, NOT_SEEN), now)
    found = found or _undecided(kept, current)
    if found is not None:
        return _awaited(pull, found, now)
    waits = _wait(kept, main, around)
    if pull.superseded and waits.step == machine.PERSON_MERGE:  # it waits for its end, whatever step was kept (`_done`)
        waits = Next(IDLE, machine.CLOSING, since=kept.since)
    return _awaited(pull, replace(waits, until=None) if kept.endless else waits, now)


BY_PERSON = frozenset({machine.PERSON_WAIT, machine.PERSON_ASKED, machine.PERSON_MERGE})
"""The steps only a person ends; `person_asked` stands in states of before ADR-4700 only (`machine.SESSION_ASKED`)."""
MERGING = frozenset({MERGE, MERGE_QUEUED, machine.MERGE_PENDING, machine.READY_PENDING})
"""The steps of the merge itself, and the Ready before it."""
HELD_BY_PERSON = frozenset(
    {
        "frozen",
        "assessor_unavailable",
        "criteria_missing",
        "executor_unavailable",
        "paths_protected",
        "fork",
        "base_not_allowed",
        "rules_not_released",
        "waits_for_person",
    }
)
"""The conditions of the hub's merge (`agent_hub.mergepolicy.tree.FOUND`) that never end by what the hub does: a member
ends the freeze, an admin opens the hub's gates and gives its executor back its access, and a head the hub never merges
by itself is merged or released by a person (`agent_hub.mergepolicy.contract.BY_A_PERSON`) or waits for one."""


def actor(work: Json, *, ready: bool, release: bool, task: bool, held: str | None = None) -> str:
    """Who acts next, one of `agent_hub.pulls.shown.NEXT`: read off the full field `work` of the pull request, so the
    two never contradict each other. Only where `work` names nobody, or only the hub, it takes facts `work` does not
    say: whether the pull request is `ready`, which condition of the hub's merge alone holds it (`held`, what the hub
    found, `agent_hub.pulls.shown.Facts.hold`) and whether a task is responsible. The first that holds:

    1. `release`: a release pull request, merged by an agent into `staging` and by a person into `main`;
    2. `person`: the owner's merge, or a step only a person ends (`BY_PERSON`);
    3. `merge`: its merge is queued, runs or is due (`MERGING`); the merge of a held one is not due;
    4. `session`: a session, a review, an operation or a test run has the step;
    5. `ci`: its checks or GitHub have it;
    6. `person`: only a condition holds it that the hub cannot end (`HELD_BY_PERSON`), whatever step the hub has;
    7. `hub`: the hub has it, for example the auto-fix of a conflict, a job on its way or the read of a new head, or its
       own decision fails (`step_failed`), which it tries again with every pass;
    8. nobody has it: `merge` of a ready one, `hub` of a held one, `session` where the responsible task has the work,
       else `author`."""
    step, by = work["step"], None if work["by"] is None else work["by"]["kind"]
    if release:
        return "release"
    if work["kind"] == OWNER or step in BY_PERSON:
        return "person"
    if step in MERGING and not (held is not None and step == machine.MERGE_PENDING):
        return "merge"
    if by is None and step == STEP_FAILED:
        by = HUB
    if held in HELD_BY_PERSON and by in (None, HUB):
        return "person"
    if by is not None:
        return {CHECKS: "ci", GITHUB: "ci", HUB: "hub"}.get(by, "session")
    nobody = "session" if task and step != NO_TASK else "author"
    return "merge" if ready else "hub" if held is not None else nobody


# ---------------------------------------------------------------------------------------------------- the statements

_LEADING = "coalesce(m.state = 'on', false) AND " + store._TASK_LINK
_HANDED = store.handed_back(task="t.id", repo="r.full_name", repo_id="ct.repo_id", number="ct.number")
_LEADS = (
    "SELECT p.id, r.full_name, p.number, p.head_sha, p.base, p.release, l.id, l.wg_id, coalesce(l.leads, false),"
    f" coalesce(l.hub, false), p.changed_at, {personwaits.WAITS}, d.verdict, d.blockers, q.wg_id, q.state = 'running',"
    " q.created_at, q.lease_until"
    " FROM unnest(%(ids)s::uuid[]) AS i(id) JOIN hub.core_pull p ON p.id = i.id"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    f" LEFT JOIN LATERAL (SELECT t.id, t.wg_id, {_LEADING} AS leads, {hubleads.on('t.wg_id')} AS hub"
    " FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id"
    f" LEFT JOIN hub.task_mode m ON m.task_id = t.id AND m.mode = '{store.MODE}'"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND t.state <> 'closed'"
    " AND (ct.source = 'title' OR ct.role = ANY(%(roles)s))"
    " ORDER BY CASE WHEN min(t.id::text) OVER () <> max(t.id::text) OVER ()"
    f" THEN {_LEADING} AND NOT {_HANDED} END DESC,"
    " 3 DESC, coalesce(t.id = p.responsible_task, false) DESC, t.id DESC LIMIT 1) l ON true"
    " LEFT JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
    " AND d.assessed_sha = p.head_sha AND d.source_changed_at IS NOT DISTINCT FROM p.changed_at"
    " LEFT JOIN hub.merge_request q ON q.org_id = p.org_id AND q.repo IN (r.full_name, lower(r.full_name))"
    " AND q.number = p.number AND q.state IN ('queued', 'running') AND q.head_sha = p.head_sha AND q.base = p.base"
)
"""The given pull requests with the task that works on each - the one the machine leads it for first, in the order
of `store.SOLE`, before one that handed it back (`_HANDED`, asked only where several tasks share it, however many
links one task has: it unpacks the kept states) -, whether the hub leads that task's workgroup, whether the pull
request waits for a person, the hub's decision on exactly its present state and its live merge request, which merges
exactly its head into its base."""
_DROPPED = ("carry", "scope", "writes", "wait_read", "start_read", "reran", "limited")
"""The parts of a kept state this module does not read."""
_STATES = (
    "SELECT tm.task_id, (d.state - 'others') - %(dropped)s::text[],"
    " (SELECT jsonb_object_agg(o.key, o.value - %(dropped)s::text[]) FROM jsonb_each(CASE"
    " WHEN jsonb_typeof(d.state -> 'others') = 'object' THEN d.state -> 'others'"
    " ELSE '{}'::jsonb END) o WHERE jsonb_typeof(o.value) = 'object')"
    " FROM hub.task_mode tm CROSS JOIN LATERAL (SELECT tm.driver_state || '{}'::jsonb AS state OFFSET 0) d"
    f" WHERE tm.task_id = ANY(%(tasks)s) AND tm.mode = '{store.MODE}' AND tm.state = 'on'"
)
"""The kept states of the tasks. Each is unpacked once (`OFFSET 0`): a state of many pull requests is stored compressed,
and every expression that names the column would unpack it again."""
_OPERATIONS = (
    "SELECT k.task, o.session_id, o.created_at, NULL::timestamptz, o.type, o.id, coalesce(o.started_at, o.created_at)"
    " FROM unnest(%(tasks)s::uuid[]) AS k(task) CROSS JOIN LATERAL (SELECT * FROM hub.operation x"
    " WHERE x.task_id = k.task AND x.state IN ('accepted', 'executing')) o"
    " UNION ALL SELECT x.task_id, x.session_id, x.created_at, x.finished_at, x.type, x.id, x.created_at"
    " FROM hub.operation x WHERE x.task_id = ANY(%(resting)s::uuid[]) AND x.created_at >= %(began)s"
    " AND x.finished_at >= %(ended)s AND x.state NOT IN ('accepted', 'executing')"
)
"""The pending operations of the tasks (`openpulls.store.PENDING_OPERATIONS`), as literals so that the partial index
`operation_task_running` serves it: a task keeps thousands of ended ones. Of the tasks with a delivered job also
those that ended within `DELIVERY_BOUND` (`store._WORK`), among the ones requested since `began`, by the index
`operation_task`."""
_OF_SESSION = (
    "x.task_id, x.id, x.depth, x.state, x.created_at, x.agent_profile, x.parent_session_id, x.device_id,"
    " x.first_working_at"
)
_SESSIONS = (
    "SELECT s.task_id, s.id, s.depth = 0, s.state, s.created_at,"
    " coalesce(s.agent_profile ->> 'name' = 'review', false),"
    " (SELECT t.at FROM hub.session_transition t WHERE t.session_id = s.id ORDER BY t.seq DESC LIMIT 1),"
    " (SELECT max(t.received_at) FROM hub.session_transition t WHERE t.session_id = s.id AND t.state = 'working'),"
    " s.state = 'requested' AND s.device_id IS NULL, s.first_working_at,"
    " CASE WHEN s.depth > 1 AND s.agent_profile ->> 'name' = 'review' THEN coalesce((SELECT p.agent_profile ->> 'name'"
    " = 'review' FROM hub.session p WHERE p.id = s.parent_session_id), false) ELSE false END"
    f" FROM (SELECT {_OF_SESSION} FROM unnest(%(tasks)s::uuid[]) AS k(task) JOIN hub.session x ON x.task_id = k.task"
    " AND x.state NOT IN ('stopped', 'failed') WHERE x.state <> ALL(%(quiet)s) UNION ALL"
    f" SELECT {_OF_SESSION} FROM hub.session x WHERE x.id = ANY(%(named)s) AND x.task_id = ANY(%(tasks)s)"
    " AND x.state = ANY(%(quiet)s) UNION ALL"
    f" SELECT {_OF_SESSION} FROM hub.session x WHERE x.task_id = ANY(%(resting)s::uuid[]) AND x.state = ANY(%(quiet)s)"
    " AND x.id <> ALL(%(named)s::uuid[]) AND (x.depth = 0 OR x.active_at >= %(moved)s)) s"
)
"""The sessions of the tasks that run, through the partial index `session_task_live`, and those a job or an operation
names, by their key; each with its newest state change, its newest `working` one, whether it waits for a device and
when it began to work, as the machine reads them (`store._SUBAGENTS`). Of the tasks with a delivered job also the main
sessions and the subagents that moved within `machine.FIX_WAIT`, the longest an end holds such a job. The last column
is `store.Subagent.lane`: the review that started one may rest and be no row here, so its profile is read by its key,
and only for a review below another subagent."""
_LINKS = (
    "SELECT k.task, w.* FROM unnest(%(tasks)s::uuid[]) AS k(task) CROSS JOIN LATERAL ("
    + store.LINKS.format(task="k.task", roles="%(roles)s")
    + ") w"
)
"""The newest links of each task in the roles asked for, as the machine reads them (`store.LINKS`)."""
_CHECKS = (
    "SELECT p.id, c.running, c.ended FROM hub.core_pull p CROSS JOIN LATERAL ("
    + store.CHECK_RUNS.format(repo="p.repo_id", head="p.head_sha")
    + ") c(running, ended) WHERE p.id = ANY(%(ids)s)"
)
"""Whether a check run of the head runs and when the newest one ended (`store.checking`), of the pull requests whose
job may rest and of the finished ones."""
_REVIEWED = {
    records: f"SELECT p.id, (SELECT max(v.at) {review_source.HEAD_ROWS} AND v.run = 1 AND {review_source.row(records)}"
    + (f" AND (SELECT {DECIDING} FROM hub.pull_record x WHERE x.id = v.record_id)" if records else "")
    + ") FROM hub.core_pull p WHERE p.id = ANY(%(ids)s)"
    for records in (False, True)
}
"""When the head of each pull request got the result of its Review 1, as the machine reads it (`store._REVIEWS`), by the
switch `records_decide` and by the index `core_review_number`. A Review 1 that only the carry of the visual baselines
keeps for the head (`review_columns.CARRIED_REVIEWS`) has no time here: a review that runs on beside it is then shown as
the one the job waits for, as before."""
STATEMENTS = (_LEADS, _STATES, _OPERATIONS, _SESSIONS, _LINKS, _CHECKS, *_REVIEWED.values())
Operation = tuple[UUID, datetime, datetime | None, str, UUID, datetime]
"""An operation as `store.attributed` takes it - its session, when it was requested, when it ended, its type and its
ID - and when it started."""
Link = tuple[UUID | None, str, int, datetime]
"""A link of a session: the session, the repository, the number and its time."""
Work = tuple[str | None, Live, bool]
"""Running work of a task: the pull request it is tied to (None: the hub cannot tell), and whether it is that of a
review (`store.Subagent.reviews`), which never holds another pull request's job."""


def _worker(item: store.Item) -> Live:
    """The running subagent of `item`."""
    moved = None if item.subagent is None else item.subagent.moved
    return Live(REVIEW if item.reviews else SESSION, cast(UUID, item.id), moved)


@dataclass(frozen=True)
class Task:
    """What the hub keeps of a task that works on one of the pull requests."""

    state: Json
    others: Mapping[str, Json]
    sessions: Mapping[UUID, Session] = field(default_factory=dict)
    working: store.Working | None = None
    """The task's operations and subagents, each with its pull request, as the machine ties them."""
    started: Mapping[UUID, datetime] = field(default_factory=dict)
    """When each operation started."""
    written: frozenset[str] = frozenset()
    """The pull requests its sessions wrote."""

    def with_work(
        self,
        operations: Sequence[Operation],
        sessions: Mapping[UUID, Session],
        written: list[Link],
        links: list[Link],
        now: datetime,
    ) -> Task:
        """The task with its work: `written` the links of what its sessions wrote, `links` of what they read."""
        subagents = {
            session.id: store.Subagent(
                session.created_at,
                session.runs,
                session.reviews,
                session.moved,
                waits=session.waits,
                worked=session.worked,
                lane=session.lane,
            )
            for session in sessions.values()
            if not session.main
        }
        stored = {**self.state, store.OTHERS: dict(self.others)}
        rows = [operation[:5] for operation in operations]
        return replace(
            self,
            sessions=sessions,
            working=store.attributed(subagents, rows, list(written), list(links), stored, now=now),
            started={operation[4]: operation[5] for operation in operations},
            written=frozenset(store.key_of(repo, number) for _session, repo, number, _at in written),
        )

    def of(self, repo: str, number: int) -> Json | None:
        """The machine's kept state of the pull request, also a hand-back that names it."""
        found = [
            state
            for state in (self.state, *self.others.values())
            if state.get("repo") == repo and state.get("number") == number
        ]
        return next((state for state in found if state.get("step") != machine.HANDED_BACK), found[0] if found else None)

    def failure(self, key: str, state: Json | None) -> failing.Shown | None:
        """Why the machine's decision of the pull request `key` with the kept `state` fails: its own failure, that of
        its hand-back, or that of the whole decision of the task (`failing`, `store.failed`). A `state` kept under a
        malformed key (`store.pull_of`) fails under that key."""
        own = [name for name, value in self.others.items() if value is state]
        backs = (store.HANDED,) if any(name.startswith(store.HANDED) for name in own) else ()
        return failing.shown(self.state.get(failing.FAILED), (key, *own, *backs, failing.SHARED))

    def main(self) -> Session | None:
        """The task's main session while it runs."""
        running = [session for session in self.sessions.values() if session.main and session.runs]
        return max(running, key=lambda session: session.created_at, default=None)

    def newest(self) -> store.Newest:
        """The task's newest main session as the machine reads it (`store.newest_main`), without its device."""
        mains = [session for session in self.sessions.values() if session.main]
        found = max(mains, key=lambda session: (session.created_at, session.id), default=None)
        return None if found is None else (found.id, found.state, None, found.moved)

    def counted(
        self,
        kept: Kept | None,
        key: str,
        lives: Sequence[Work],
        checks: tuple[bool, datetime | None],
        *,
        reviewed: datetime | None = None,
    ) -> Around:
        """The work the machine counts for the pull request `key` in its state `kept`: the one review that holds a first
        job (`holder`), all of the task (`everywhere`), else what `around` names, with the time `reviewed` of the result
        of its Review 1."""
        if kept is None:
            return self.around(key, False, lives, checks)
        if kept.held:
            holder = self.holder(kept, key)
            return Around(None if holder is None else holder[1], checks[0])
        if kept.whole:
            return self.everywhere(lives, checks[0])
        return self.around(key, kept.rests, lives, checks, reviews=kept.reviews, reviewed=reviewed)

    def everywhere(self, lives: Sequence[Work], checking: bool) -> Around:
        """The work of the whole task, whatever pull request it is on, as the machine counts it for a step where the
        hub does not lead the workgroup (`Kept.whole`; `store.helpers_of`, `store.operating`)."""
        newest = self.newest()
        moved = [session.moved for session in self.sessions.values() if not session.main]
        if newest is not None:
            moved.append(newest[3])
        quiet = max((at for at in moved if at is not None), default=None)
        return Around(next((live for _pull, live, _reviewer in lives), None), checking, quiet=quiet)

    def holder(self, kept: Kept, key: str) -> tuple[str | None, Live] | None:
        """The subagent for which the machine holds the first job of a review run of the pull request `key`, with the
        pull request it is tied to (`Kept.held`, `machine._review_running`): the newest one that runs, created since
        the step began; where the hub leads the workgroup only a review of exactly this pull request
        (`store.Work.reviewing_since`), or one the session started itself (`store.Work.own_review_since`). Never an
        operation."""
        working = self.working
        if working is None or kept.since is None:
            return None
        found = [
            (item.subagent.at, item.pull == key, item)
            for item in working.items
            if item.began is None and item.subagent is not None and item.subagent.runs
        ]
        found = [
            (at, here, item)
            for at, here, item in found
            if (at >= kept.since and (not kept.hub or (here and item.reviews)))
            or (kept.hub and working.own_review(item, key))
        ]
        newest = max(found, key=lambda entry: entry[:2], default=None)
        return None if newest is None else (newest[2].pull, _worker(newest[2]))

    def tied(self, kept: Kept | None, key: str, lives: Sequence[Work]) -> Live | None:
        """The most telling running work tied to the pull request `key`. While a review holds its first job
        (`holder`), that one or none: nothing else is what the machine waits for. Once it ended, until the machine's
        next pass, other work is `beside` it. Work the hub can tie to no pull request does not hold a job that comes
        again when nobody works on it (`Kept.rests`), so it is not named there (`around`). While the machine waits for a
        review that has no device, that review goes before other work (`_without_device`): none of it is the review."""
        untied = self.alone() and not (kept is not None and kept.rests)
        here, held = {key, *([None] if untied else [])}, kept is not None and kept.held
        holder = self.holder(kept, key) if kept is not None and held else None
        if holder is not None:
            return holder[1] if holder[0] in here else None
        found = next((live for pull, live, _reviewer in lives if pull in here), None)
        if found is not None and kept is not None and not held and kept.reason == machine.REVIEW_WAITS_DEVICE:
            return self._without_device(key, lives) or found
        return replace(found, beside=True) if found is not None and held else found

    def _without_device(self, key: str, lives: Sequence[Work]) -> Live | None:
        """The newest review among `lives` that waits for a device, tied to the pull request `key` or else to none, and
        no part of another review, as the machine picks it (`store._newest_review`)."""
        waits = [
            (pull, live)
            for pull, live, _reviewer in lives
            if live.by == REVIEW and self.sessions[live.id].waits and not self.sessions[live.id].lane
        ]
        return next((live for here in (key, None) for pull, live in waits if pull == here), None)

    def lives(self) -> list[Work]:
        """The task's running work, each with the pull request the machine ties it to, the most telling first: a test
        run, another operation, a review, another subagent, the main session; of one sort the newest."""
        if self.working is None:
            return []
        found: list[tuple[int, datetime, Work]] = []
        for item in self.working.items:
            ident, reviewer = cast(UUID, item.id), item.subagent is not None and item.subagent.reviews
            if item.began is not None:
                if item.ended is None:
                    test = item.kind == "test.run"
                    live = Live(TEST_RUN if test else OPERATION, ident, self.started.get(ident))
                    found.append((0 if test else 1, item.began, (item.pull, live, reviewer)))
            elif item.subagent is not None and item.subagent.runs:
                found.append((2 if item.reviews else 3, item.subagent.at, (item.pull, _worker(item), reviewer)))
        for session in self.sessions.values():
            if session.main and session.runs:
                tied = self.working.touches.on(session.id, None)
                found.append((4, session.created_at, (tied, Live(SESSION, session.id, session.moved), False)))
        found.sort(key=lambda entry: entry[1], reverse=True)
        return [work for _rank, _at, work in sorted(found, key=lambda entry: entry[0])]

    def since_review_1(self, key: str, lives: Sequence[Work], reviewed: datetime) -> list[Work]:
        """`lives` without the reviews created until the result of Review 1 came (`reviewed`): while the machine waits
        for a delivered Review 2 of the pull request `key`, one of them that runs on is not that review
        (`machine._of_run`). Their operations still hold a job its session has (`machine.Facts.operating`), but none
        that was lost with its session (`store._lost`), so there they are left out as well."""
        found = [work for work in lives if work[1].by != REVIEW or self.sessions[work[1].id].created_at > reviewed]
        left = self._operations_until(reviewed)
        if not left or self._work(key, reviewed).lost_at is None:
            return found
        return [work for work in found if work[1].id not in left]

    def _operations_until(self, reviewed: datetime) -> set[UUID | None]:
        """The operations that go on of the reviews created until `reviewed`."""
        if self.working is None:
            return set()
        return {
            item.id
            for item in self.working.items
            if item.began is not None and item.ended is None and item.subagent is not None
            if item.subagent.at <= reviewed and self.working.touches.reviews(cast(UUID, item.session))
        }

    def _work(self, key: str, reviewed: datetime | None) -> store.Work:
        """The task's work on the pull request `key` as the machine reads it (`store.work_on`)."""
        main = self.newest()
        worked = None if main is None else self.sessions[main[0]].worked
        return store.work_on(cast(store.Working, self.working), key, main, worked, reviewed)

    def around(
        self,
        key: str,
        rests: bool,
        lives: Sequence[Work],
        checks: tuple[bool, datetime | None],
        *,
        reviews: bool = False,
        reviewed: datetime | None = None,
    ) -> Around:
        """The work the machine counts for the pull request `key` though it ties it to none, and, for a job that comes
        again when nobody works on it (`rests`), only the work that job began and the ends the machine counts from
        (`store.work_on`); `checks` whether a check run of its head runs and the newest end. For a
        delivered review job (`reviews`) the task's running turn, which the machine waits for before it orders it
        again, and the newest end it counts from (`machine._run_ended`); `reviewed` is the time of the result of the
        head's Review 1, before which no Review 2 was created (`store._lost`)."""
        untied = next((live for pull, live, _reviewer in lives if pull is None), None)
        if not (rests or reviews) or self.working is None:
            return Around(untied, checks[0], tuple(at for at in checks[1:] if at is not None))
        main = self.newest()
        work = self._work(key, reviewed)
        if work.lost_at is not None:  # what else the task works on holds nothing (`machine.Facts.lost`)
            operated = _after(work.operated_at, DELIVERY_BOUND)
            return Around(None, checks[0], (work.rested_since, checks[1]), operated, work.quiet_since, work.lost_at)
        if reviews:
            if untied is None and self.main() is not None:
                untied = next((live for _pull, live, reviewer in lives if not reviewer), None)
            return Around(untied, checks[0], quiet=work.quiet_since)
        began = {item.id: self.working.touches.may_fix(item.session, key) for item in self.working.fixing(key)}
        if main is not None and (work.starting or self.working.turned(key, main)):
            began[main[0]] = None  # also before its first turn: a job it took over is left to it (`machine._left`)
        bounds = [began[live.id] for _pull, live, _reviewer in lives if live.id in began]
        unsure = [at for at in bounds if at is not None]  # work that may as well be for another job
        bound = max(unsure) if unsure and len(unsure) == len(bounds) else None
        live = next((live for _pull, live, _reviewer in lives if live.id in began), None)
        operated = _after(work.operated_at, DELIVERY_BOUND)
        until = max((at for at in (operated, work.may_until) if at is not None), default=None)
        return Around(live, checks[0], (work.rested_since, checks[1]), until, work.quiet_since, bound=bound)

    def alone(self) -> bool:
        """The hub knows one open pull request of the task at most, so work it can tie to none is that one's."""
        states = [self.state, *self.others.values()]
        named = {
            store.key_of(str(state.get("repo")), state["number"])
            for state in states
            if state.get("number") is not None and state.get("step") != machine.CLOSED
        }
        return len(named | self.written) <= 1


def _named_sessions(states: Collection[Json]) -> set[UUID]:
    """The sessions the jobs of the kept states were delivered to; one that is no ID names none, so it stops no other
    pull request of the page (`failing`)."""
    orders = [state.get("order") for state in states]
    found = set()
    for order in orders:
        if isinstance(order, Mapping) and order.get("session_id"):
            with suppress(AttributeError, TypeError, ValueError):
                found.add(UUID(order["session_id"]))
    return found


def _links(connection: Connection, tasks: Sequence[UUID], roles: Sequence[str]) -> dict[UUID, list[Link]]:
    """The newest links of the tasks in `roles`, by task."""
    found: dict[UUID, list[Link]] = {}
    if tasks:
        for task, session, repo, number, at in connection.execute(_LINKS, {"tasks": list(tasks), "roles": list(roles)}):
            found.setdefault(task, []).append((session, str(repo), int(number), at))
    return found


def _tasks(connection: Connection, led: Mapping[UUID, bool], now: datetime) -> dict[UUID, Task]:
    """What the hub keeps of the tasks, each statement once for all of them; `led` names each with `Pull.hub`."""
    tasks = sorted(led)
    if not tasks:
        return {}
    found = {task: Task({}, {}) for task in tasks}
    for task, state, others in connection.execute(_STATES, {"tasks": list(tasks), "dropped": list(_DROPPED)}):
        found[task] = Task(state or {}, others or {})
    states = {task: [item.state, *item.others.values()] for task, item in found.items()}
    resting = [task for task in tasks if any(_counted(Kept(state, led[task])) for state in states[task])]
    operations: dict[UUID, list[Operation]] = {}
    ended = now - DELIVERY_BOUND
    asked = {"tasks": list(tasks), "resting": resting, "ended": ended, "began": ended - machine.CHECKS_WAIT}
    for task, *values in connection.execute(_OPERATIONS, asked):
        operations.setdefault(task, []).append(cast(Operation, tuple(values)))
    named = {operation[0] for items in operations.values() for operation in items}
    for items in states.values():
        named |= _named_sessions(items)
    sessions: dict[UUID, dict[UUID, Session]] = {}
    which = {"tasks": list(tasks), "quiet": list(store.QUIET), "named": sorted(named), "resting": resting}
    for task, *values in connection.execute(_SESSIONS, {**which, "moved": now - machine.FIX_WAIT}):
        sessions.setdefault(task, {})[values[0]] = Session(*values)
    runs = {task for task, kept in sessions.items() if any(session.runs for session in kept.values())}
    busy = [task for task in tasks if task in runs or task in operations or task in resting]
    reviewed = [task for task in busy if any(s.reviews and not s.main for s in sessions.get(task, {}).values())]
    written = _links(connection, busy, store.WRITING_ROLES)
    links = _links(connection, reviewed, store.READING_ROLES)
    return {
        task: item.with_work(
            operations.get(task, []), sessions.get(task, {}), written.get(task, []), links.get(task, []), now
        )
        for task, item in found.items()
    }


def _counted(kept: Kept) -> bool:
    """The time the machine acts again at follows from the task's ended work: of a job that rests, and of a review."""
    return kept.rests or kept.reviews


def _checks(connection: Connection, pulls: Sequence[UUID]) -> dict[UUID, tuple[bool, datetime | None]]:
    """The check runs of the heads of the pull requests (`_CHECKS`)."""
    if not pulls:
        return {}
    rows = connection.execute(_CHECKS, {"ids": list(pulls)}).fetchall()
    return {ident: (running, ended) for ident, running, ended in rows}


def _reviewed(connection: Connection, pulls: Sequence[UUID]) -> dict[UUID, datetime | None]:
    """When the heads of the pull requests got the result of their Review 1 (`_REVIEWED`)."""
    if not pulls:
        return {}
    rows = connection.execute(_REVIEWED[review_columns.records()], {"ids": list(pulls)}).fetchall()
    return {row[0]: row[1] for row in rows}


@dataclass(frozen=True)
class Shown:
    """The two answers of one pull request (module docstring)."""

    wgs: tuple[UUID, ...]
    """The workgroups whose data `work` names: the one of its task and the one of its merge request."""
    work: dict[str, Any]
    outside: dict[str, Any]
    """The answer for a caller who does not read each of `wgs`: `hidden`, but for a merge that lies with the owner while
    no merge request for it is live."""


def _pull(row: Sequence[Any], facts: Facts) -> Pull:
    """The pull request of a row of `_LEADS` with its stored facts."""
    _id, _repo, _number, head, base, release, task, _wg, leads, hub, changed, held, verdict, codes, *request = row
    return Pull(
        head=str(head),
        base=str(base),
        release=bool(release),
        ready=facts.ready,
        task=task is not None,
        leads=bool(leads),
        hub=bool(hub),
        verdict=verdict,
        codes=frozenset(codes or ()),
        request=None if request[1] is None else Request(request[1], request[2], request[3]),
        held=bool(held),
        finished=facts.finished,
        awaits=facts.awaits,
        changed=changed,
        superseded="superseded" in facts.blockers,
    )


def _shown(wgs: set[UUID], pull: Pull, work: Next, now: datetime) -> Shown:
    """Both answers of a pull request whose full one is `work`. The owner's merge is no word of a workgroup, so
    everybody sees it - but not beside a live merge request, whose merge is what happens next (the field `next` says
    so)."""
    open_to_all = not wgs or (_owners(pull) and pull.request is None)
    outside = derive(replace(pull, request=None), None, None, now) if open_to_all else Next(HIDDEN, None)
    return Shown(tuple(sorted(wgs)), work.json(now), outside.json(now))


def read(connection: Connection, pulls: Mapping[UUID, Facts], now: datetime) -> dict[UUID, Shown]:
    """What happens next on each of the pull requests (module docstring), by its ID: `pulls` names each with its stored
    facts, read in the same snapshot."""
    if not pulls:
        return {}
    rows = connection.execute(_LEADS, {"ids": list(pulls), "roles": list(store.WRITING_ROLES)}).fetchall()
    tasks = _tasks(connection, {row[6]: bool(row[9]) for row in rows if row[6] is not None}, now)
    lives = {ident: task.lives() for ident, task in tasks.items()}
    states = {row[0]: tasks[row[6]].of(str(row[1]), int(row[2])) for row in rows if row[6] is not None}
    kept = {row[0]: Kept(value, bool(row[9])) for row in rows if (value := states.get(row[0])) is not None}
    checks = _checks(connection, sorted(ident for ident, state in kept.items() if state.checked))
    # where the hub leads, a wait for a delivered Review 2 leaves out the Review 1 that is left over (`since_review_1`)
    second = [ident for ident, state in kept.items() if state.hub and state.reviews and state.job == machine.REVIEW_2]
    reviewed = _reviewed(connection, sorted(second))
    found: dict[UUID, Shown] = {}
    for row in rows:
        ident, repo, number, task_id, state = row[0], row[1], row[2], row[6], kept.get(row[0])
        pull = _pull(row, pulls[ident])
        live, given, main, around, failure = None, None, None, NOTHING, None
        if task_id is not None:
            task, result = tasks[task_id], reviewed.get(ident)
            key, main = store.key_of(str(repo), int(number)), task.main()
            works = lives[task_id] if result is None else task.since_review_1(key, lives[task_id], result)
            current = None if state is None or state.value.get("head") != row[3] else state
            live = task.tied(current, key, works)
            session = _named_sessions([] if state is None else [state.value])
            given = task.sessions.get(next(iter(session))) if session else None
            around = task.counted(state, key, works, checks.get(ident, (False, None)), reviewed=result)
            failure = task.failure(key, None if state is None else state.value)
        machine_state = None if state is None else state.value
        work = derive(pull, machine_state, live, now, given=given, main=main, around=around, failure=failure)
        led = state is not None and pull.leads and state.value.get("head") == pull.head
        if state is not None and led and work.step != STEP_FAILED:  # of a decision that fails nothing kept is shown
            work = replace(work, repeats=state.repeats)
        wgs = {wg for wg in (row[7], None if pull.request is None else row[14]) if wg is not None}
        found[ident] = _shown(wgs, pull, work, now)
    return found
