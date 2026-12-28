"""What the coordinator's kept rows say of one pull request at a time (ADR-1417 section 3), for the parity comparison
(`agent_hub.prflow.parity`; pure: `parity_store` reads the rows).

The coordinator decides every pull request of a task once a pass and writes an audit row `task.mode_driver` only when
something changed: a new step or job, and in a row of its own after it the reason of a wait. So a row stands until the
next one of the same pull request, and `Drive.of` puts them in order as what stood since when (`Standing`):

- A row names its pull request by its number, but for the task's newest one: that is the highest number the task was
  linked to by then and had not handed back (`coordinator.store._PULLS`), or the one whose head such a row names.
  Several pull requests of the task may have had that head when the row was written (`_had`): one that got it later or
  had left it before is none of them. Whose the row is then is decided once, the same for each of them and for a job as
  for a wait (`_owner`): the newest one's where it had the head, and where no row says it, nobody knows it (`UNREAD`,
  `Drive.unclear`).
- A task may have pull requests of several repositories, and no row names the repository. So a pull request of another
  one that had the head counts as well, and where two have the same number neither a number nor a missing one says which
  of them a row is of: only a head that one of them alone had does.
- A reason stands until the next step, job or reason. A job is its own reason until a session gets it, however often it
  is told (`ABOUT_JOB`), and from then on the reason of its step is (`DELIVERED`). An error beside a wait (`BESIDE`)
  ends nothing.
- A job is of one head and was given at one time, and what stands keeps both through its delivery and every later reason
  of its step (`Standing.head`, `Standing.given`). It holds nothing of another head: with its first pass at a new head
  the coordinator lets go of it, always with a row, so a job that still stands then is no word on that head. A reason
  without a job may go on at a new head without a row: of that head nobody knows it (`Drive.waited`, `came`).
- In the step `start` the coordinator has no facts of the task's newest pull request and decides none of the task's
  (`coordinator.store.step`), until that one has a row of another step.
- A pull request it handed back or saw closed, one before its first row and every one of a task whose mode was switched
  off or that was closed is not driven (`UNDRIVEN`): nobody orders anything of it until a later row drives it again.
- A hand-back ends once the coordinator can drive the pull request (ADR-3398), and no row says so. The pull request
  counts as the task's again from the first row that can only come from that: one without a number that names its head,
  or while the task has no other open one, or one that names the pull request in its place by its number. Where the
  task handed back several of which such a row can be, no row says which of them it took again. A hand-back
  without a number is of a place that names no pull request, so never of one the coordinator drove.
- One task alone drives a pull request at a time (`coordinator.store.SOLE`), and the one that no longer does writes no
  row of that: of several that seem to, the one with the newest row does (`together`). From the link of another task
  with the mode on no row keeps which of them drove it: a row without a number is of one of the pull requests the
  task may have had as its newest, and only a head it names says which (`_places`); else nobody knows it (`UNREAD`).
- While the hub does not lead the workgroup of the task (`parity_led`, `Standing.led`) an ended reason writes no row,
  and while a session's turn runs the coordinator names nothing. Then only a step and its job say something, and what
  they do not hold is not known (`Standing._unled`).

`FORBIDS` says of every reason which orders the coordinator does not give while it stands, by the coordinator's own
decision (`coordinator.machine`), never by what the rows of a day happened to show: a test asks the machine itself, and
a reason this table does not know fails one. Where the same reason stands in two cases of which one lets the order pass
and no row says which it was, the order is `unsure`: such a case is not judged. A reason that forbids nothing is no
cause of a missing order. What a running fix or re-run holds beside its own kind depends on the state of the head
(`BESIDE_FIX`), which the comparison reads from its own rows (`Said`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import NamedTuple, Protocol

from agent_hub.coordinator import machine

EVER = datetime.min.replace(tzinfo=UTC)
"""A time before every kept row."""
PASS = timedelta(seconds=120)
"""One pass of the coordinator: twice its interval (`coordinator.jobs.SWEEP_INTERVAL_SECONDS`; a test keeps both equal).
Every row of a pass has the time the pass began, and with many tasks a pass takes about as long as the interval: so a
fact may be up to this much younger than the row that answers it, and up to this much older than the next decision."""
Led = tuple[tuple[datetime, datetime | None], ...]
"""The times the hub is proven to have led the pull requests of a workgroup (`parity_led`), in their order and apart;
None: until today."""
ALWAYS: Led = ((EVER, None),)
OFF = "off"
"""The step this module gives the end of the mode: it was switched off, or the task was closed."""
UNDRIVEN = frozenset({machine.START, machine.HANDED_BACK, machine.CLOSED, OFF})
"""The steps in which the coordinator orders nothing of the pull request, whatever its state."""
UNREAD = "unread"
"""The step this module gives the time before the first row that was read, where that is not every one (`together`)."""
LET_GO = frozenset({machine.HANDED_BACK, OFF})
"""Those by which it let go of a pull request that may still be open; the row of the close comes with the end itself."""
ABOUT_JOB = frozenset({"undelivered", "session_ended"})
"""The reasons that say something of the job that stands (`coordinator.store._rows`)."""
BESIDE = frozenset({"review_late", "light_late"})
"""The errors named beside the reason of a wait, which goes on."""

RETRY = "ci_rerun"
"""The re-run of a red light check, which a session gets as the coordinator's job `rerun` where the hub does not send
it itself. That job is no fact and no excuse: the coordinator decided the same, and only a further attempt shows that
it was done (`Standing.held`)."""
RERUN = machine.RERUN
"""That job (`gave`)."""
ALL = frozenset({"review_1", "review_2", "fix_review", "fix_checks", "conflict", RETRY})
"""The orders of the coordinator (`parity.ORDERS` and the re-run; a test keeps both equal)."""
BUT_CONFLICT = ALL - {"conflict"}
OF_CHECKS = ("review_2", "fix_checks", RETRY)
"""The orders that need the light checks to be read, as green or as red."""


class Held(NamedTuple):
    """Which orders the coordinator does not give, and which it gives or not by what no row keeps."""

    orders: frozenset[str] = frozenset()
    unsure: frozenset[str] = frozenset()


def _held(*orders: str, unsure: Iterable[str] = ()) -> Held:
    return Held(frozenset(orders), frozenset(unsure))


FREE = _held()
EVERY = Held(ALL)
OWN = "own"
"""The kind of the job given last in the step, in place of an order (`Standing.held`)."""
FORBIDS: Mapping[str, tuple[Held, Mapping[str, Held]]] = {
    # nothing at all of a head
    # only a finished head rests for a person, whose next order comes all the same (ADR-3398); a row of another step is
    # from before that, when a pull request that waited for a person got no new job
    machine.PERSON_WAIT: (EVERY, {machine.DONE: FREE}),
    machine.NO_CHANGE_YET: (EVERY, {}),  # `_head`: before the conflict, the reviews and the checks
    machine.CHANGE_UNREAD: (EVERY, {}),
    machine.OTHER_JOB: (EVERY, {}),  # one job of the task at a time, until ADR-3486 for every kind
    machine.AUTO_FIX: (EVERY, {}),  # `_conflict`: the conflict comes before every other step, and its wait stands
    machine.CONFLICT_LIST: (EVERY, {}),
    # a delivered job whose result has not come (`_BY_STEP`): a fix holds the fix of the same kind and what
    # `BESIDE_FIX` names, the conflict every order until GitHub reports the head clean (`_conflict_stands`,
    # `Drive.cleared`)
    machine.FIX_RUNNING: (_held(OWN), {machine.CONFLICT: EVERY}),
    machine.QUICK_RUNNING: (_held("review_1"), {}),  # the job before Review 1 until ADR-3486
    # a review's own job, or the first job of a review while a subagent of the task works: in the step of the one run
    # the reason does not say which of the two it is
    machine.REVIEW_RUNNING: (
        _held("review_1", "review_2"),
        {
            machine.REVIEW_1: _held("review_1", unsure={"review_2"}),
            machine.REVIEW_2: _held("review_2", unsure={"review_1"}),
        },
    ),
    # a question to a person ends by its reason, which no row keeps (`_asked_out`, `_cause_over`); without a Review 1
    # none of them ends it: the questions of a finished head (`machine.SESSION_HOLDS`, `NOT_MERGED`) come after one
    machine.PERSON_ASKED: (_held("review_1", unsure=ALL - {"review_1"}), {}),
    # before the first job of a review
    machine.MERGE_UNKNOWN: (_held("review_1", "review_2"), {}),
    machine.CARRY_PENDING: (_held("review_1", unsure={"review_2"}), {}),  # of Review 1 or of Review 2
    machine.REVIEW2_UNREAD: (_held("review_2"), {}),
    # before the first Review 1 somebody works on the head; after a fix the work may be the fix itself (`_unpushed`)
    machine.WORK_RUNNING: (
        _held("review_1"),
        {machine.FIXING: _held(unsure={"review_1", OWN}), machine.CONFLICT: Held(unsure=ALL)},
    ),
    # while the session's turn runs nothing is decided but what `_urgent` names: a conflict without a job, and from the
    # clean Review 1 on the steps of a head whose merge state is known, where no other job of it is compared
    machine.TURN_OPEN: (
        _held("review_1", "fix_review", unsure={"review_2", "fix_checks", RETRY}),
        {
            **dict.fromkeys((machine.REVIEW_2, machine.FIXING, machine.RERUN), Held(BUT_CONFLICT)),
            machine.ASKED: Held(BUT_CONFLICT, frozenset({"conflict"})),
            machine.CONFLICT: EVERY,
        },
    ),
    # a second start of a light run whose time limit ended it; in the step of the job `rerun` a red run ends the wait
    machine.RERUN_PENDING: (_held("fix_checks"), {machine.RERUN: _held(OWN, unsure={"fix_checks"})}),
    # in the step `checks`: the checks the coordinator read are not green; the same while the fix of a red check stays
    # the head's job and its checks are pending again (`_checking`)
    **dict.fromkeys(
        (machine.CHECKS_HELD, machine.LIGHT_MISSING, machine.FORK_HEAD),
        (_held("review_2"), {machine.FIXING: _held("review_2", OWN)}),
    ),
    # it has not read them: they count as pending to it whatever GitHub shows (`coordinator.store`, `wait_of`), and only
    # a check it read as red is re-run or fixed (`_red`)
    **dict.fromkeys(
        ("read_throttled", "read_failed", "not_tied", "not_core", "not_read_yet"),
        (_held(*OF_CHECKS), {machine.FIXING: _held(*OF_CHECKS, OWN)}),
    ),
    # this one also names a check run that goes hours after any fix was given (`_unpushed`)
    machine.CHECKS_PENDING: (_held("review_2"), {machine.FIXING: _held("review_2", OWN), machine.CONFLICT: EVERY}),
    # a finished head, a wait without a named reason, and what is no wait of a pull request the coordinator drives
    **dict.fromkeys(
        (
            *(machine.READY_PENDING, machine.MERGE_PENDING, machine.PERSON_MERGE, machine.EARLIER_OPEN),
            *(machine.SILENT, "not_named", *ABOUT_JOB, *BESIDE),
        ),
        (FREE, dict[str, Held]()),
    ),
}
"""Which orders of a head a kept reason forbids, and which others in a step of its own (module docstring)."""
REVIEW_2_FLAWED, LIGHT_RED, LIGHT_GREEN = "review_2_flawed", "light_red", "light_green"
"""What the head shows: its newest Review 2 has defects or a light check is red, all of the time a fix runs; or its
light checks were green for longer than the coordinator can take to read them, so `checks_pending` holds no Review 2
any more."""
BESIDE_FIX: Mapping[tuple[str, str], str | None] = {
    # a red check goes before the wait for the fix of a Review 1, never before the one of a Review 2 (`_head`)
    (machine.FIX_REVIEW, "fix_checks"): REVIEW_2_FLAWED,
    (machine.FIX_REVIEW, RETRY): REVIEW_2_FLAWED,
    (machine.FIX_CHECKS, RETRY): None,  # the fix comes after the one re-run of the head (`_red`)
    # a red check ends the wait for the reviews (`_ends_wait`), and its re-run and its fix come before them
    (machine.FIX_CHECKS, "review_1"): LIGHT_RED,
    (machine.RERUN, "review_1"): LIGHT_RED,
}
"""The orders of another kind a delivered fix or re-run holds as it holds its own one, each only while the head shows
that (None: always)."""
UNDELIVERED: Mapping[str, Held] = {
    machine.CONFLICT: EVERY,  # its merge of the base brings a new head, which no other order would be for
    machine.ASK: Held(BUT_CONFLICT, frozenset({"conflict"})),
}
"""Which orders of its head a job no session got yet forbids: every one but a conflict, which overtakes it
(`machine._decide`, `_overtakes`), unless the job is named here."""
DELIVERED: Mapping[str, str] = {
    machine.QUICK: machine.QUICK_RUNNING,
    machine.REVIEW_1: machine.REVIEW_RUNNING,
    machine.REVIEW_2: machine.REVIEW_RUNNING,
    machine.FIXING: machine.FIX_RUNNING,
    machine.CONFLICT: machine.FIX_RUNNING,
    machine.RERUN: machine.RERUN_PENDING,
    machine.ASKED: machine.PERSON_ASKED,
    machine.CLOSING: machine.READY_PENDING,
}
"""The reason of a step from the delivery of its job on (`machine._BY_STEP`, and the quick checks until
ADR-3486; a test keeps both equal), which the coordinator writes with its next pass only."""
UNLED = frozenset(
    {
        (machine.FIX_CHECKS, "review_1"),
        (machine.RERUN, "review_1"),
        *((machine.CONFLICT, kind) for kind in ("fix_review", "fix_checks", RETRY)),
    }
)
"""The orders a delivered job holds only while the hub leads: else a red check ends no wait for the reviews before a
clean Review 1 (`_ends_wait`), and an unknown merge state no conflict (`_conflict_stands`)."""
NOT_SAID = "reason_not_kept"
"""Why a case is not judged where only an order `Held.unsure` stood in the way."""


class Said(Protocol):
    """Whether the head showed a fact (`LIGHT_RED` and the others) in a time (without an end: since then); None where
    no row says it."""

    def __call__(self, fact: str, *, since: datetime, until: datetime | None) -> bool | None: ...


def _unsaid(fact: str, *, since: datetime, until: datetime | None) -> bool | None:
    return None


Job = tuple[str, str, datetime]
"""A job of the coordinator: its kind, its head and when it was given."""


Time = tuple[datetime, datetime | None]
"""A time a pull request had a head; None: it still has it."""


class Row(NamedTuple):
    """A row of the coordinator of a task, or the end of its mode (`OFF`)."""

    at: datetime
    step: str
    reason: str | None = None
    job: str | None = None
    head: str | None = None
    number: int | None = None


class Standing(NamedTuple):
    """What stood of the pull request since `at`, until the next one."""

    at: datetime
    step: str
    reason: str | None = None
    job: str | None = None
    """The job no session got yet."""
    head: str | None = None
    """The head of `own`."""
    own: str | None = None
    """The job given last in this step."""
    given: datetime | None = None
    """When `own` was given; None where only a row that tells of it again was read."""
    led: Led = ALWAYS
    """When the hub led the workgroup of the task whose rows say this."""

    @property
    def driven(self) -> bool:
        return self.step not in UNDRIVEN and self.step != UNREAD

    def held(
        self, kind: str, head: str, fact: Callable[[str], bool | None] = lambda fact: None, *, leads: bool = True
    ) -> bool | None:
        """The coordinator, while it drives the pull request, gives no order of `kind` for `head` while this stands.
        `fact`: whether the head showed one of `BESIDE_FIX` all that time. None where no row says it. Once it gave the
        re-run itself nothing it waits for excuses the missing attempt (`RETRY`). `leads`: the hub led then."""
        away = self.own is not None and self.head != head  # the job of another head (module docstring)
        if away or (kind == RETRY and machine.RERUN in (self.step, self.job)):
            return None if away and not leads else False
        if not leads:
            return self._unled(kind, head, fact)
        if self.reason == machine.CHECKS_PENDING and self.step != machine.CONFLICT and kind == "review_2":
            green = fact(LIGHT_GREEN)
            if green is not False:
                return False if green else None
        if self.job is not None:
            found = UNDELIVERED.get(self.job, Held(BUT_CONFLICT))
        else:
            always, in_step = FORBIDS.get(self.reason or "", (FREE, {}))
            found = in_step.get(self.step, always)
        names = {kind, *((OWN,) if kind == self.own else ())}
        if names & found.orders:
            return True
        unsure = bool(names & found.unsure)
        if OWN in found.orders | found.unsure and (self.own or "", kind) in BESIDE_FIX:
            wanted = BESIDE_FIX[self.own or "", kind]
            shown = True if wanted is None else fact(wanted)
            if shown and OWN in found.orders:
                return True
            unsure = unsure or shown is not False
        return None if unsure else False

    def reviews(self, kind: str, head: str, at: datetime) -> bool:
        """While this stands at `at`, a session has the coordinator's job of the review `kind` for `head`, and no row
        leaves open when it was given or whether it still ran: the hub led, so an ended reason would have a row."""
        runs = self.job is None and self.reason in (machine.REVIEW_RUNNING, machine.TURN_OPEN)
        mine = (self.step, self.own, self.head) == (kind, kind, head) and self.given is not None
        return runs and mine and any(begin <= at and (end is None or at < end) for begin, end in self.led)

    def _unled(self, kind: str, head: str, fact: Callable[[str], bool | None]) -> bool | None:
        """`held` while the hub does not lead (module docstring): a job no session got yet holds every order of its
        head, and a delivered one what it holds in the table but `UNLED`. No reason is asked, and nothing is free."""
        if self.job is not None:
            return True
        if self.own is None or (self.own, kind) in UNLED:
            return None
        return self._replace(reason=DELIVERED.get(self.step)).held(kind, head, fact) or None


@dataclass(frozen=True)
class Drive:
    """What one task's coordinator did with the pull request."""

    stood: tuple[Standing, ...] = ()
    whole: bool = True
    """Whether every row before the first of `stood` was read; if not, nobody knows what stood until then."""
    jobs: tuple[Job, ...] = field(default=(), compare=False)
    """The jobs the coordinator gave for the pull request, by the same rows as `stood`."""
    unclear: tuple[Job, ...] = field(default=(), compare=False)
    """Those of which no row says whether they are of this pull request or of another one of the task (`_owner`)."""

    @staticmethod
    def of(
        rows: Sequence[Row],
        number: int,
        heads: Iterable[str],
        links: Iterable[tuple[int, datetime, datetime | None]],
        *,
        whole: bool = True,
        led: Led = ALWAYS,
        beside: Mapping[str, Set[int]] | None = None,
        times: Mapping[tuple[str, int | None], Sequence[Time]] | None = None,
        since: datetime = EVER,
    ) -> Drive:
        """The `rows` of the task in their order, read for the pull request `number` with its `heads`; `links`: the
        pull requests of the task, each with the time it was linked, and since when another task could drive it; `led`:
        when the hub led its workgroup; `beside`: the other pull requests of the task that had each of the `heads`.
        `links` and `beside` name those of every repository by their number: one of another repository with the same
        `number` is there as well. `times`: when each of `beside` had the head, and this one under None; without them
        it always had it; `since`: when the task was linked to this very pull request: no row of a pass before is of
        it."""
        whose = _Whose(number, set(heads), list(links), beside or {}, times or {}, since)
        jobs: list[Job] = []
        unclear: list[Job] = []
        found: list[Standing] = []
        last: Standing | None = None
        paused = False
        for row in rows:
            if row.step == OFF:
                last, paused = None, False
                found.append(Standing(row.at, OFF))
                continue
            if row.step == machine.HANDED_BACK and row.number is None:
                continue  # of a place that names no pull request
            if row.number is None and row.step == machine.START:
                paused = True
                found.append(Standing(row.at, row.step))
                continue
            mine = whose.says(row)
            if row.number is None:
                if paused and last is not None:
                    found.append(last._replace(at=row.at))
                paused = False
            if row.job is not None and row.head is not None and row.reason not in ABOUT_JOB and mine is not False:
                (unclear if mine is None else jobs).append((row.job, row.head, row.at))
            if mine is None:
                found.append(Standing(row.at, UNREAD))
            elif mine and row.reason not in BESIDE:
                last = _next(last, row)
                if not (paused and last.driven):
                    found.append(last)
        return Drive(tuple(one._replace(led=led) for one in _latest(found)), whole, tuple(jobs), tuple(unclear))

    def at(self, at: datetime) -> Standing | None:
        """What stood at `at`; None before the first kept row."""
        return next((one for one in reversed(self.stood) if one.at <= at), None)

    def driven(self, since: datetime) -> bool | None:
        """The coordinator drove the pull request for a pass from `since` on, or began to within it; None while the
        rows before the first kept one are not known."""
        stood = self.at(since)
        if (stood is None and not self.whole) or (stood is not None and stood.step == UNREAD):
            return None
        return any(began < since + PASS for began, _ in self.periods(since, None))

    def _spans(self) -> list[tuple[Standing, datetime | None]]:
        ends: list[datetime | None] = [*(one.at for one in self.stood[1:]), None]
        return list(zip(self.stood, ends, strict=False))

    def periods(
        self, since: datetime, until: datetime | None, *, unread: bool = False
    ) -> list[tuple[datetime, datetime | None]]:
        """Each time from `since` to `until` (None: until today) in which the coordinator drove the pull request
        without a break, for at least a pass, or for all of a time that is shorter than one; `unread`: in which nobody
        knows whether it did."""
        spans = [
            (max(one.at, since), min((at for at in (end, until) if at is not None), default=None))
            for one, end in self._spans()
            if (one.step == UNREAD if unread else one.driven)
            and (end is None or end > since)
            and (until is None or one.at < until)
        ]
        least = PASS if until is None else min(PASS, until - since)
        return [(began, end) for began, end in _joined(spans) if end is None or end - began >= least]

    def waited(
        self,
        kind: str,
        head: str,
        since: datetime,
        until: datetime | None,
        fact: Said = _unsaid,
        *,
        came: datetime = EVER,
    ) -> bool | None:
        """The kept rows forbid an order of `kind` for `head` in each of the `periods` from `since` to `until`, without
        a gap from at most a pass after its begin to its end: who starts to drive the pull request again decides anew,
        and while nobody does nobody owes the order. None where no row says it at some time. `fact`: what the head
        showed meanwhile; `came`: since when the pull request was at `head`, before which a reason without a job said
        nothing of it. Each part of a time counts for itself, and so does each task's `Standing.led`."""
        said: set[bool | None] = set()
        for first, last in self.periods(since, until):
            for one, end in self._spans():
                began, over = max(one.at, first), min((at for at in (end, last) if at is not None), default=None)
                if over is not None and (over <= began or (over <= first + PASS and over != last)):
                    continue  # of another time, or over before the pass that decides
                old = one.own is None and one.at < came
                for start, stop, leads in _parts(one.led, began, over):
                    held = one.held(kind, head, partial(fact, since=start, until=stop), leads=leads)
                    said.add(None if held and old else held)
        return False if False in said else None if None in said else True

    def cleared(self, times: Iterable[datetime]) -> Drive:
        """The drive with the end of each conflict job GitHub ended by reporting the head clean at one of `times`: the
        coordinator goes on with the head within a pass, so what stood in the step `conflict` holds nothing then."""
        found = list(self.stood)
        for at in times:
            last = self.at(at)
            if last is not None and last.step == machine.CONFLICT and self.at(at + PASS) == last:
                found.append(Standing(at + PASS, last.step, led=last.led))  # without its job
        return Drive(tuple(_latest(found)), self.whole)


def together(drives: Iterable[Drive]) -> Drive:
    """What the coordinators of all tasks did with the pull request, as the `drives` tell it: at any time what the one
    says that drives it then, the one with the newest row (module docstring). Without one nobody knows it (`UNREAD`)
    while the rows of a task from before its first one were not read."""
    every = [drive if drive.whole else Drive((Standing(EVER, UNREAD), *drive.stood)) for drive in drives]
    found: list[Standing] = []
    last: Standing | None = None
    for at in sorted({one.at for drive in every for one in drive.stood}):
        now = [one for drive in every if (one := drive.at(at)) is not None]
        newest = max(now, key=lambda one: (one.driven, one.step == UNREAD, one.at))
        if newest is not last:
            found.append(newest._replace(at=at))
        last = newest
    return Drive(tuple(found))


def gave(drives: Iterable[Drive], job: str, head: str, since: datetime, until: datetime | None) -> bool | None:
    """One of the coordinators gave `job` for `head` from `since` to `until`, whatever stood after it. None where one
    may have: a row tells of the job again and no row says since when, or not every row of that time was read."""
    kept = list(drives)
    own = [one for drive in kept for one in drive.stood if (one.own, one.head) == (job, head)]
    times = [one.given for one in own if one.given is None or one.given >= since]
    if any(at is not None and (until is None or at < until) for at in times):
        return True
    unread = together(kept).periods(since, until, unread=True)
    unclear = any(
        (kind, of) == (job, head) and since <= at and (until is None or at < until)
        for drive in kept
        for kind, of, at in drive.unclear
    )
    return None if unread or unclear or None in times else False


@dataclass
class _Whose:
    """Which of the rows of a task are of its pull request `number` with the heads `own`, asked in their order
    (`Drive.of`)."""

    number: int
    own: Set[str]
    linked: Sequence[tuple[int, datetime, datetime | None]]
    beside: Mapping[str, Set[int]]
    times: Mapping[tuple[str, int | None], Sequence[Time]]
    first: datetime
    """When the task was linked to it: a row of a pass before is of another one, whatever its number and head say."""
    lower: set[int] = field(default_factory=set)
    """The pull requests of the task that are not its newest one, whatever their number: named by their number while no
    other one was higher, until the newest one is handed back."""
    handed: set[int] = field(default_factory=set)
    """Those the task handed back and does not drive again yet."""
    left: set[int] = field(default_factory=set)
    """The numbers of which one of two pull requests was handed back, whichever it is."""
    named: dict[int, bool | None] = field(default_factory=dict)
    """Whether the rows of a place named a head of this pull request."""
    closed: int = 0
    """The pull request the row before closed."""

    def says(self, row: Row) -> bool | None:
        """The `row` is of this pull request; None where nobody knows it."""
        since = Counter(n for n, at, _ in self.linked if at <= row.at)
        known = {*since} - self.lower
        # a row has the time its pass began, so it may be of a pull request that was linked while the pass went
        near = Counter(n for n, at, _ in self.linked if at <= row.at + PASS)
        twice = {n for n, count in near.items() if count > 1}
        self.left |= self.handed & twice  # the other one was linked after the hand-back
        self.handed -= twice
        early = row.at + PASS < self.first
        had, others = self._had(row, near)
        ours = had and not early
        holders = {*others, self.number} if ours else {*others}
        twin = self.number in twice and (row.head is None or self.number in others)  # whichever of the two it is
        others -= {self.number}
        newest = max(known - self.handed, default=0)
        if row.number is not None:
            if row.number not in twice:
                _numbered(row.step, row.number, newest, self.lower, self.handed, linked={*since})
            elif row.step == machine.HANDED_BACK:
                self.left.add(row.number)
            its = ours if row.number in twice else row.head in self.own  # a number that names one says it alone
            mine = row.number == self.number and (row.head is None or its) and not early
            return None if mine and twin else mine
        again: set[int] = set()  # several of which it may have taken one again: which one it was stays open
        alone = ours and self.number in self.handed and not others
        if alone or (self.handed and row.step != machine.CLOSED and newest in (0, self.closed)):
            # without a holder of its head the row is of another one than this one, which would know its own head
            may = holders or known - {self.closed} - (set() if row.head is None else {self.number})
            if len(may) == 1:
                self.handed -= may
            else:
                again = self.handed & may
            newest = max(known - (self.handed - again), default=0)
        self.closed = newest if row.step == machine.CLOSED else 0
        if early:
            return False
        shared = {n for n, _, other in self.linked if other is not None and other <= row.at} | self.left
        places = _places(known - (self.handed - again), shared)
        return _mine(row, places, self.number, self.named, ours=ours, others=others, handed=self.handed, twin=twin)

    def _had(self, row: Row, since: Iterable[int]) -> tuple[bool, Set[int]]:
        """Whether this pull request had the head the `row` names then, and which of the others the task had been linked
        to by it (`since`) did. Where the kept changes give it to none of them then, each that ever had it counts."""
        head = row.head or ""
        if head not in self.own:
            return False, frozenset()
        others = self.beside.get(head, frozenset()) & {*since}
        then = {n for n in others if _had(self.times.get((head, n)), row)}
        ours = _had(self.times.get((head, None)), row)
        return (ours, then) if ours or then else (True, others)


def _had(times: Sequence[Time] | None, row: Row) -> bool:
    """A pull request had the head the `row` names when it was written, within a pass; None: at every time. A row that
    tells of a job again may name a head from before (`ABOUT_JOB`)."""
    again = row.reason in ABOUT_JOB
    return times is None or any(
        begin <= row.at + PASS and (again or end is None or row.at <= end + PASS) for begin, end in times
    )


def times_at(moves: Iterable[tuple[datetime | None, bool]]) -> list[Time]:
    """When a pull request had a head, by the kept changes to it (True) and away from it (False); one without a time is
    the head it has now. Where a change is missing, it had the head for as long as it can have."""
    kept = list(moves)
    dated = sorted((at, came) for at, came in kept if at is not None)
    found: list[Time] = []
    left = EVER
    begin = None if dated and dated[0][1] else EVER
    for at, came in dated:
        if not came:
            found.append((left if begin is None else begin, at))
            left, begin = at, None
        elif begin is None:
            begin = at
    if begin is not None or (None, True) in kept:
        found.append((left if begin is None else begin, None))
    return found


def _places(known: Iterable[int], shared: Iterable[int]) -> list[int]:
    """The pull requests of the task a row without a number can be of: its newest one, and below each that another
    task may have driven (`shared`) the next one."""
    found: list[int] = []
    for number in sorted(known, reverse=True):
        found.append(number)
        if number not in shared:
            break
    return found


def _mine(
    row: Row,
    places: Sequence[int],
    number: int,
    named: dict[int, bool | None],
    *,
    ours: bool,
    others: Set[int],
    handed: Set[int],
    twin: bool,
) -> bool | None:
    """A `row` without a number is of the pull request `number`; `places`: those it can be of, `named`: whose head the
    rows of a place named, `ours`: this one had the head the row names then, `others`: the other pull requests of the
    task that had it, `handed`: those handed back, `twin`: one of another repository with the same number can be meant
    as well. None where nobody knows it."""
    if row.head is None:
        if len(places) > 1:
            return None if number in places else False
        newest = max(places, default=0)
        if newest in handed:  # one of several the task took again
            named[newest] = None if number in handed else False
        said = named.get(newest, newest == number)
        return None if said and twin else said
    said = False
    if ours:
        owner = _owner({number, *others}, places, handed)
        said = None if owner is None or (owner == number and twin) else owner == number
    if len(places) <= 1:
        named[max(places, default=0)] = said
    return said


def _owner(holders: Set[int], places: Sequence[int], handed: Set[int]) -> int | None:
    """Of which of the `holders`, the pull requests of the task that had the head a row names, the row is, the same for
    whichever of them is asked: of the one of `places`, else of the only one there is. None where no row says it: two
    of `places` had the head, or one the task handed back did beside another one, which such a row may take back."""
    found = holders & {*places} or holders
    return next(iter(found)) if len(found) == 1 and (len(holders) == 1 or not holders & handed) else None


def _numbered(step: str, number: int, newest: int, lower: set[int], handed: set[int], *, linked: Set[int]) -> None:
    """What a row of `step` that names its pull request by `number` says of the task's others (`Drive.of`), `linked` to
    the task by then."""
    if step == machine.HANDED_BACK:
        handed.add(number)
        lower.discard(number)  # it is driven by its number no more
        if number == newest:  # the highest one it still drives is the newest again, also one of the lower ones
            lower.discard(max(linked - handed, default=0))
    elif number == newest and max(handed, default=0) > newest:
        handed.difference_update([n for n in handed if n > newest])  # a higher one is the newest again
    elif number == newest or number in handed:
        lower.add(number)
        handed.discard(number)


def _next(last: Standing | None, row: Row) -> Standing:
    """What stands after `row` of the pull request."""
    if row.reason in ABOUT_JOB or row.job is not None:
        same = last is not None and (last.own, last.head) == (row.job, row.head)
        known = last.given if last is not None and same else None
        given = known if row.reason in ABOUT_JOB else row.at
        return Standing(row.at, row.step, None, row.job, row.head, row.job, given)
    if last is None or last.own is None or last.step != row.step:
        return Standing(row.at, row.step, row.reason)
    reason = row.reason or DELIVERED.get(row.step)  # without one the job was delivered
    return last._replace(at=row.at, reason=reason, job=None)


def _latest(found: Iterable[Standing]) -> Iterable[Standing]:
    """Of what a pass wrote at one time, the last word."""
    kept = {one.at: one for one in found}
    return sorted(kept.values(), key=lambda one: one.at)


def _parts(led: Led, since: datetime, until: datetime | None) -> list[tuple[datetime, datetime | None, bool]]:
    """The time from `since` to `until` cut where the hub began or ceased to lead, each part with whether it led. A part
    a cut made shorter than a pass is not led: the coordinator may not have decided in it."""
    found: list[tuple[datetime, datetime | None, bool]] = []
    at = since
    for begin, end in led:
        start = max(begin, at)
        stop = min((time for time in (end, until) if time is not None), default=None)
        if stop is not None and (stop <= start or (stop - start < PASS and (start, stop) != (since, until))):
            continue
        if start > at:
            found.append((at, start, False))
        found.append((start, stop, True))
        if stop is None:
            return found
        at = stop
    return found if at == until else [*found, (at, until, False)]


def _joined(spans: Iterable[tuple[datetime, datetime | None]]) -> list[tuple[datetime, datetime | None]]:
    """The `spans` in their order, those without a gap between them as one."""
    found: list[tuple[datetime, datetime | None]] = []
    for began, end in spans:
        joins = bool(found) and found[-1][1] == began
        found.append((found.pop()[0] if joins else began, end))
    return found
