"""What the coordinator's kept rows say of one pull request at a time (ADR-1417 section 3), for the parity comparison
(`agent_hub.prflow.parity`; pure: `parity_store` reads the rows).

The coordinator decides every pull request of a task once a pass and writes an audit row `task.mode_driver` only when
something changed: a new step or job, and in a row of its own after it the reason of a wait. So a row stands until the
next one of the same pull request, and `Drive.of` puts them in order as what stood since when (`Standing`):

- A row names its pull request by its number, but for the task's newest one: that is the highest number the task was
  linked to by then and had not handed back (`coordinator.store._PULLS`), or the one whose head such a row names.
  Several pull requests of the task may have had that head when the row was written (`_had`): one that got it later or
  had left it before is none of them. Whose the row is then is decided once, the same for each of them and for a job as
  for a wait (`_Whose`): in every state the rows before allow it is the same one's, or nobody knows it (`UNREAD`,
  `Drive.unclear`).
- A task may have pull requests of several repositories, and no row names the repository. So a pull request of another
  one that had the head counts as well, and where two have the same number neither a number nor a missing one says which
  of them a row is of: only a head that one of them alone had does. For a third one those two count as one that had the
  heads of both, so a row may be unclear for it that a look at each of the two would settle.
- A row has the time its pass began. So one within a pass before the task was linked to a further pull request may be of
  that one already, and without a number or a head nobody knows whose it is (`PASS`). The same holds for a link of
  another task that came while the pass went.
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
  task handed back several of which such a row can be, no row says which of them it took again, and `_Whose` goes on
  with each. A hand-back without a number is of a place that names no pull request, so never of one the coordinator
  drove.
- A hand-back ends as well when its pull request is closed or merged (`coordinator.store._INVOLVED`): then it is the
  task's newest one again if it has the highest number, and so the row of its close has no number. Such a row is of
  the one that was closed by then (`Link.ended`, `Link.reopened`), and of two such ones nobody knows it. One closed
  for good has no later row: where a row without a number comes and a higher one is handed back, that one is back.
- One task alone drives a pull request at a time (`coordinator.store.SOLE`), and the one that no longer does writes no
  row of that: of several that seem to, the one with the newest row does (`together`). From the link of another task
  with the mode on no row keeps which of them drove it: a row without a number is of one of the pull requests the
  task may have had as its newest, and only a head it names says which (`_Whose._walk`); else nobody knows it
  (`UNREAD`).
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

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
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
ABOUT_JOB = frozenset({"undelivered", "session_ended", *machine.JOB_REASONS})
"""The reasons that say something of the job that stands (`coordinator.store._rows`)."""
BESIDE = frozenset({"review_late", "light_late", "step_failed", *machine.REPEATS})
"""The errors and what repeats without an end, named beside the reason of a wait, which goes on. A decision that fails
(`coordinator.failing`) is no excuse for an order that did not come: the state before it stands, and the missing order
counts."""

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
    # `_head`: before the conflict, the reviews and the checks; of a finished head it only names what holds the merge
    machine.NO_CHANGE_YET: (EVERY, {machine.DONE: FREE}),
    machine.CHANGE_UNREAD: (EVERY, {}),
    machine.OTHER_JOB: (EVERY, {}),  # one job of the task at a time, until ADR-3486 for every kind
    machine.AUTO_FIX: (EVERY, {}),  # `_conflict`: the conflict comes before every other step, and its wait stands
    machine.CONFLICT_LIST: (EVERY, {}),
    # a delivered job whose result has not come (`_BY_STEP`): a fix holds the fix of the same kind and what
    # `BESIDE_FIX` names, the conflict every order until GitHub reports the head clean (`_conflict_stands`,
    # `Drive.cleared`)
    machine.FIX_RUNNING: (_held(OWN), {machine.CONFLICT: EVERY}),
    machine.QUICK_RUNNING: (_held("review_1"), {}),  # the job before Review 1 until ADR-3486
    # a review's own job, or the first job of a review while one runs or waits for a device already; no row says which
    # run that one is. A Review 2 waits only for a review created after the result of Review 1: an older one is that
    # Review 1, whose subagent may run on after its result (`machine._of_run`). A refused one keeps its job until that
    # is ordered again
    **dict.fromkeys(
        (machine.REVIEW_RUNNING, machine.REVIEW_WAITS_DEVICE, machine.REVIEW_REFUSED),
        (
            _held("review_1", unsure={"review_2"}),
            {machine.REVIEW_2: _held("review_2", unsure={"review_1"})},
        ),
    ),
    # a question ends by its reason, which no row keeps (`_asked_out`, `_cause_over`); without a Review 1 none of them
    # ends it: the questions of a finished head (`machine.JOB_HOLDS`, `NOT_MERGED`) come after one. Rows of before
    # ADR-4700 name it `person_asked`
    **dict.fromkeys(
        (machine.SESSION_ASKED, machine.PERSON_ASKED), (_held("review_1", unsure=ALL - {"review_1"}), dict[str, Held]())
    ),
    # before the first job of a review
    machine.MERGE_UNKNOWN: (_held("review_1", "review_2"), {}),
    machine.CARRY_PENDING: (_held("review_1", unsure={"review_2"}), {}),  # of Review 1 or of Review 2
    machine.ROUNDS_PAUSE: (_held("review_1"), {}),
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
    # a second start of a light run whose time limit ended it; in the step of the job `rerun` a red run ends the wait,
    # and one lost with its session holds the first review also while the checks are pending (`_rerun_held`): no row says
    # whether it was lost
    machine.RERUN_PENDING: (_held("fix_checks"), {machine.RERUN: _held(OWN, unsure={"fix_checks", "review_1"})}),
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
    # every red check is red on the base as well (`_on_red_base`): neither the re-run nor the fix comes
    machine.BASE_RED: (_held("fix_checks", RETRY), {}),
    # its turn for the rows of its heavy runs (`coordinator.heavyqueue`): the fix of a light check is no such job, and
    # no row says which of the two an order `fix_checks` is
    machine.HEAVY_QUEUE: (_held(unsure={"fix_checks"}), {}),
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
(`machine._decide`, `_overtakes`), unless the job is named here or ends by itself (`RERUN_ENDS`)."""
RERUN_ENDS = frozenset({"review_2", "fix_checks"})
"""The orders a job `rerun` no session got yet holds only until its retry has shown (`machine._rerun_over`), whether
the hub leads or not: green checks bring the Review 2, and a head that is red at another attempt or beside the job's
runs brings the fix (`Standing._rerun_ended`)."""
RERUN_UNSAID = frozenset({"review_1", "fix_review"})
"""The orders beside a job `rerun` no session got yet of which no kept row says whether it holds them: the job can be
given before a clean Review 1 (`machine._ends_wait`), and once its retry has shown the Review 1 or the fix of a review
follows in its place, so neither is judged there."""
DELIVERED: Mapping[str, str] = {
    machine.QUICK: machine.QUICK_RUNNING,
    machine.REVIEW_1: machine.REVIEW_RUNNING,
    machine.REVIEW_2: machine.REVIEW_RUNNING,
    machine.FIXING: machine.FIX_RUNNING,
    machine.CONFLICT: machine.FIX_RUNNING,
    machine.RERUN: machine.RERUN_PENDING,
    machine.ASKED: machine.SESSION_ASKED,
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
        ended = self.job == machine.RERUN and kind in RERUN_ENDS | RERUN_UNSAID  # led or not
        if ended or not leads:
            return self._rerun_ended(kind, fact, leads) if ended else self._unled(kind, head, fact)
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
        given = (machine.REVIEW_RUNNING, machine.REVIEW_WAITS_DEVICE, machine.REVIEW_REFUSED, machine.TURN_OPEN)
        runs = self.job is None and self.reason in given
        mine = (self.step, self.own, self.head) == (kind, kind, head) and self.given is not None
        return runs and mine and any(begin <= at and (end is None or at < end) for begin, end in self.led)

    def _rerun_ended(self, kind: str, fact: Callable[[str], bool | None], leads: bool) -> bool | None:
        """`held` of an order of `RERUN_ENDS` or `RERUN_UNSAID` while a job `rerun` no session got yet stands: the job
        ends once its retry has shown, and the head's steps go on. Of the Review 1 and the fix of a review no kept row
        says whether it had (`RERUN_UNSAID`), so they are not judged. The Review 2 is held while the light checks were
        not green (`LIGHT_GREEN`) and comes once they were; None where no row says it. Of the fix no kept row says
        which attempt of a run was red, so that case is not judged. While the hub does not lead nothing is free,
        as in `_unled`: the coordinator still waits for the turn of the session (`machine._decide`, `_urgent`) and
        writes no row."""
        if kind != "review_2":
            return None
        green = fact(LIGHT_GREEN)
        if green is None or (green and not leads):
            return None
        return not green

    def _unled(self, kind: str, head: str, fact: Callable[[str], bool | None]) -> bool | None:
        """`held` while the hub does not lead (module docstring): a job no session got yet holds every order of its
        head but those it ends for by itself (`_rerun_ended`, asked before), and a delivered one what it holds in the
        table but `UNLED`. No reason is asked, and nothing is free."""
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
    """Those of which no row says whether they are of this pull request or of another one of the task (`_Whose`)."""

    @staticmethod
    def of(
        rows: Sequence[Row],
        number: int,
        heads: Iterable[str],
        links: Iterable[Link],
        *,
        whole: bool = True,
        led: Led = ALWAYS,
        beside: Mapping[str, Set[int]] | None = None,
        times: Mapping[tuple[str, int | None], Sequence[Time]] | None = None,
        since: datetime | None = None,
    ) -> Drive:
        """The `rows` of the task in their order, read for the pull request `number` with its `heads`; `links`: the
        pull requests of the task; `led`: when the hub led its workgroup; `beside`: the other pull requests of the task
        that had each head, also one that is none of `heads`.
        `links` and `beside` name those of every repository by their number: one of another repository with the same
        `number` is there as well. `times`: when each of `beside` had the head, and this one under None; without them
        it always had it; `since`: when the task was linked to this very pull request, else the first of `links` with
        its `number` is it: no row of a pass before is of it."""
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


class Link(NamedTuple):
    """A pull request of the task, in whichever repository."""

    number: int
    linked: datetime
    rival: datetime | None = None
    """Since when another task could drive it."""
    ended: datetime | None = None
    """When it was closed or merged for good; None while it is open."""
    reopened: datetime | None = None
    """When it was reopened last."""
    own: bool = False
    """It is the one the rows are read for: two of one number may be linked at the same time."""


class _State(NamedTuple):
    """One of the ways in which the rows so far can have come about; pull requests by their index in `_Whose.places`."""

    handed: frozenset[int] = frozenset()
    """Those the task handed back and did not take again."""
    closed: frozenset[int] = frozenset()
    """Those of whose close a row told, and no row of them came after it."""
    unlisted: bool = False
    """The newest one is none the task is known to be linked to: a row named its highest one by the number, or a head
    that none of them had."""


_Told = tuple[int | None, _State]
"""Whose a row is in one of the ways, by the index in `_Whose.places`, and what the way is then."""
STATES = 64
"""The most states `_Whose` keeps. The first one beyond ends it: from then on only a number, or a head that one pull
request alone had, says whose a row is."""
WORK = 8_192
"""The most looks at a pull request in a state `_Whose` takes for one row; the first one beyond ends it as well."""


class _Beyond(Exception):
    """A row leaves more than `STATES`, or takes more than `WORK`."""


@dataclass
class _Whose:
    """Which of the rows of a task are of its pull request `number` with the heads `own`, asked in their order
    (`Drive.of`).

    It keeps every state the rows allow (`_State`), and a row is of the pull request for certain only where every state
    says so. No row says that a hand-back ended, so one lasts until a row can come only from its end, and then no more
    of them ended than that row needs. An independent reference (`tests/platform/hub/prflow/test_parity_whose.py`)
    compares it over every state that two pull requests or three can come to."""

    number: int
    own: Set[str]
    places: list[Link]
    """Those of the task, the highest number first."""
    beside: Mapping[str, Set[int]]
    times: Mapping[tuple[str, int | None], Sequence[Time]]
    first: datetime | None
    """When the task was linked to this one, which tells it from another one with the same number where no link says
    that it is the one (`Link.own`)."""
    mine: int = 0
    states: set[_State] = field(default_factory=lambda: {_State()})
    """Empty once there were too many (`STATES`, `WORK`), and from then on."""
    seen: datetime = EVER
    """The time of the row before."""
    links: list[datetime] = field(default_factory=list)
    """When the task was linked to each, in this order."""
    again: list[tuple[datetime, int]] = field(default_factory=list)
    """When each that was reopened was so last, in this order."""
    near: list[int] = field(default_factory=list)
    """Those a row can be of by its time (`_near`)."""
    work: int = 0
    """The looks the last row took."""

    def __post_init__(self) -> None:
        its = [place for place in self.places if place.number == self.number]
        if not its:
            its = [Link(self.number, EVER)]
            self.places += its
        self.places.sort(key=lambda place: (-place.number, place.linked))
        named = [place for place in its if place.own] or [place for place in its if place.linked == self.first]
        own = named[0] if named else min(its, key=lambda place: place.linked)
        self.mine = self.places.index(own)
        self.links = sorted(place.linked for place in self.places)
        self.again = sorted((at, i) for i, place in enumerate(self.places) if (at := place.reopened) is not None)

    def says(self, row: Row) -> bool | None:
        """The `row` is of this pull request; None where nobody knows it."""
        near = self._near(row.at)
        if not near:
            return False
        if bisect_right(self.links, row.at) > bisect_right(self.links, self.seen):
            self.states = {state._replace(unlisted=False) for state in self.states}
        self._reopen(row.at)
        self.seen = row.at
        may = self._may(row, near)
        owners = self._follow(row, near, may) if self.states else None
        if owners is None:
            owners = {*may}
        if self.mine not in owners or (row.head is not None and row.head not in self.own):
            return False
        return True if len(owners) == 1 else None

    def _reopen(self, at: datetime) -> None:
        """The close a row told of one that was reopened for the last time since the row before and before `at` may be
        over: where a pass saw it open, its next close is told as well. No row says that one did, and with many tasks
        the coordinator looks at each only now and then, so the told close stays possible beside it."""
        start, stop = (bisect_left(self.again, (time, -1)) for time in (self.seen, at))
        for _, index in self.again[start:stop]:
            self.states = self.states | {state._replace(closed=state.closed - {index}) for state in self.states}
            if len(self.states) > STATES:
                self.states = set()

    def _near(self, at: datetime) -> list[int]:
        """Those a row of `at` can be of: it has the time its pass began, so also one that was linked while the pass
        went."""
        count = bisect_right(self.links, at + PASS)
        if count != len(self.near):
            self.near = [index for index, place in enumerate(self.places) if place.linked <= at + PASS]
        return self.near

    def _may(self, row: Row, near: list[int]) -> list[int]:
        """Those of `near` the `row` can be of by its number and its head alone. Where the kept changes give the head to
        none of them then, each that ever had it counts, and where none ever had it, each but this one, whose heads are
        all known. A number that names one says it alone."""
        if row.number is not None:
            near = [index for index in near if self.places[index].number == row.number]
        if row.head is None or (row.number is not None and len(near) < 2):
            return near
        had = self._ever(row.head, near)
        # those of one number share one history, which is read once for the row
        numbers = {index: None if index == self.mine else self.places[index].number for index in had}
        at = {number: _had(self.times.get((row.head, number)), row) for number in {*numbers.values()}}
        then = [index for index in had if at[numbers[index]]]
        return then or had or [index for index in near if index != self.mine]

    def _ever(self, head: str, of: list[int]) -> list[int]:
        """Those `of` the pull requests that ever had the `head`. The others are known by their number, so where two of
        them have the same one, each counts as having had the heads of both."""
        others = self.beside.get(head, frozenset())
        return [i for i in of if (head in self.own if i == self.mine else self.places[i].number in others)]

    def _follow(self, row: Row, near: list[int], may: list[int]) -> set[int | None] | None:
        """Whose the `row` can be in the states kept, which become those it leaves. They are built one by one, and the
        first one beyond the bounds drops them all for good (None)."""
        owners: set[int | None] = set()
        states: set[_State] = set()
        self.work = 0
        try:
            for owner, state in self._told(row, near, may):
                owners.add(owner)
                states.add(state)
                self._look(1)
                if len(states) > STATES:
                    raise _Beyond
        except _Beyond:
            self.states = set()
            return None
        self.states = states or self.states
        return owners

    def _look(self, count: int) -> None:
        self.work += count
        if self.work > WORK:
            raise _Beyond

    def _told(self, row: Row, near: list[int], may: list[int]) -> Iterator[_Told]:
        """What the `row` leaves of the states, one after the other."""
        if row.number is not None:
            for state in self.states:
                for index in may:
                    yield from self._numbered(row, near, state, index)
        elif row.head is not None:
            yield from self._headed(row, near, may)
        elif row.step == machine.CLOSED:
            yield from self._ended(row, near)
        else:
            for state in self.states:
                yield from self._newest(row, near, state)

    def _sure(self, index: int, at: datetime) -> bool:
        """The task had it for certain and no other task could drive it in the whole pass that began at `at`: while it
        is not handed back, the newest one is no lower one."""
        place = self.places[index]
        return place.linked <= at and (place.rival is None or place.rival > at + PASS)

    def _above(self, near: list[int], index: int) -> Iterator[int]:
        """Those of `near` that may be newer than `index`, the highest first: with a higher number, or the same."""
        for other in near:
            if self.places[other].number < self.places[index].number:
                break
            self._look(1)
            if other != index:
                yield other

    def _numbered(self, row: Row, near: list[int], state: _State, index: int) -> Iterator[_Told]:
        """What a `row` leaves of `state` that names the pull request `index` by its number: it was handed back, or the
        coordinator drives it beside a newer one."""
        if row.step == machine.HANDED_BACK:
            yield index, state._replace(handed=state.handed | {index}, closed=state.closed - {index})
            return
        rest = _of_it(state, index, row)
        back, other = [], rest.unlisted
        if not rest.unlisted:
            above = 0
            for i in self._above(near, index):
                above += 1
                if i in rest.handed:
                    back.append(i)
                elif self._sure(i, row.at):
                    yield index, rest
                    return
            # one that is not handed back but may not be the task's is the newer one, or one that was taken again is
            other = len(back) < above
            rest = rest if above else rest._replace(unlisted=True)
        for i in back:
            yield index, rest._replace(handed=rest.handed - {i})
        if other or not back:
            yield index, rest

    def _walk(self, at: datetime, near: list[int], state: _State) -> tuple[list[int], list[int], bool]:
        """Those that can be the newest one at `at` in `state`, those that can once they are taken again, and whether
        one of the first is it for certain. Of two with one number no row says which is the newer one."""
        free: list[int] = []
        held: list[int] = []
        last = None
        for index in near:
            if last is not None and self.places[index].number < last:
                break
            self._look(1)
            (held if index in state.handed else free).append(index)
            if index not in state.handed and self._sure(index, at):
                last = self.places[index].number
        return free, held, last is not None

    def _over(self, at: datetime, state: _State, free: Iterable[int], held: Iterable[int]) -> set[int]:
        """Those of `free` that are closed for good, as a row told, below one of `held` the task had for certain: the
        coordinator writes nothing of them any more, so that one was taken again."""
        told = state.closed.intersection(free)
        top = max((self.places[i].number for i in held if self._sure(i, at)), default=0) if told else 0
        return {i for i in told if self.places[i].number < top and _by(self.places[i].ended, at)}

    def _newest(self, row: Row, near: list[int], state: _State) -> Iterator[_Told]:
        """What a `row` leaves of `state` that names neither a number nor a head: it is of the newest one. One of those
        handed back was taken again only where there is no other one, or the one there is was closed."""
        if state.unlisted:
            yield None, state
            return
        free, held, sure = self._walk(row.at, near, state)
        over = self._over(row.at, state, free, held)
        if sure:
            low = min((self.places[i].number for i in state.closed.intersection(free)), default=None)
            held = [] if low is None else [i for i in held if self.places[i].number > low]
        for index in (*(i for i in free if i not in over), *held):
            yield index, _of_it(state, index, row)

    def _ended(self, row: Row, near: list[int]) -> Iterator[_Told]:
        """What the `row` of a close leaves of the states that names no number: the newest one was closed. That ends a
        hand-back as well, so it can be one of those handed back. It is one that was closed by then as far as the hub
        keeps it, and none of whose close a row told before, unless it was reopened after that: then a second close can
        be told (`_reopen`), and while its last reopening is still to come there may have been one before it. Where no
        state has such a one, what was told says nothing, and where none was closed by then, neither does that."""
        for new, shown in ((True, True), (False, True), (True, False), (False, False)):
            found = False
            for state in self.states:
                if state.unlisted:
                    continue
                free, held, _ = self._walk(row.at, near, state)
                for index in (*free, *held):
                    again = self.places[index].reopened
                    told = index in state.closed and (again is None or again < row.at)
                    if not (new and told) and (not shown or self._closed(index, row.at)):
                        found = True
                        yield index, _of_it(state, index, row)
            if found:
                break
        yield from ((None, state) for state in self.states if state.unlisted)

    def _closed(self, index: int, at: datetime) -> bool:
        """It may have been closed in the pass that began at `at`: the last time is known, and an earlier one only by
        the last time it was reopened."""
        place = self.places[index]
        return _by(place.ended, at + PASS) or (place.reopened is not None and place.reopened >= at)

    def _headed(self, row: Row, near: list[int], may: list[int]) -> Iterator[_Told]:
        """What a `row` leaves of the states that names a head and no number: it is of the newest one, which is one of
        `may`. A state in which none of them can be it is none, unless that is so in every one: then the newer ones
        were handed back without a row, or where none of the task ever had the head, the newest is not listed."""
        of, found = {*may}, False
        for state in self.states:
            free, held, _ = self._walk(row.at, near, state)
            free, held = [i for i in free if i in of], [i for i in held if i in of]
            over = self._over(row.at, state, free, held)
            for index in (*(i for i in free if i not in over), *held):
                found = True
                yield index, _of_it(state, index, row)._replace(unlisted=False)
        if found:
            return
        if not self._ever(row.head or "", may):
            yield from ((None, state._replace(unlisted=True)) for state in self.states)
            return
        for state in self.states:
            for index in may:
                number = self.places[index].number
                newer = {i for i in self._above(near, index) if self.places[i].number > number}
                newer = {i for i in newer if self._sure(i, row.at)}
                yield index, _of_it(_State(state.handed | newer, state.closed - newer), index, row)


def _of_it(state: _State, index: int, row: Row) -> _State:
    """The `state` after a `row` of the pull request `index`: it is not handed back, and it is closed or it is not."""
    if row.step != machine.CLOSED and index not in state.handed and index not in state.closed:
        return state
    closed = state.closed | {index} if row.step == machine.CLOSED else state.closed - {index}
    return state._replace(handed=state.handed - {index}, closed=closed)


def _by(at: datetime | None, until: datetime) -> bool:
    return at is not None and at <= until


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
