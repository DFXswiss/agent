"""The figures of the pull request process of named tasks in a period, with the working mode `coordinator` or without it
(docs/platform/coordinator-figures.md): a pure function over stored rows. It reads no database, no clock and no GitHub,
so the job of the hub (`figurestore`) and a trial in a test VM compute the same figures.

`compute(tasks, until)` answers per task and for three groups: all tasks, those with the mode and those without it. The
definitions follow docs/pr-process-measurement.md where that document has one.

- **Pull requests**: those of a task created in the period. One that several tasks share counts once in a group. With
  the mode it has the coordinator's rows and the marks of all of them, for each task as for a group (`_joined`), so a
  group never looks better than its tasks; what is lost or came again on purpose is judged by each task's own rows
  (`_One.by_task`), and by those of a task that took the pull request over from it (`_taken_over`, `_handed`).
- **Published**: the arrival of the head the first Review 1 names. It exists with and without the mode.
- **A fix**: a head no comparison proved to have the same own change as a reviewed one (`Pull.same`), so a head that
  only takes the base branch in, or changes only lists, is none.
- **A wait**: more than `WAIT` between two events of a pull request, from its publishing to its end. With the mode it
  counts only while the coordinator names neither a job nor a reason (`UNNAMED`).
- **Doubled and repeated**: a job, review, review session or start of checks that came again on purpose (`_again`,
  `_review_marks`, `_start_marks`) is `repeated`; every other one for the same head and kind is `doubled`.
- **Skipped and permitted**: a merge that lacked a review or its checks is `skipped`, unless a rule of the repository
  allows exactly what it lacked (`Pull.later`, `Pull.measured`, `Pull.rows`): then it is `permitted`. While the hub does
  not keep how a check stood at a merge (`Check.unknown`), of which workflow it is (`_checked`), or whether a rule or a
  carried review covered a missing review (`Pull.unsure`), neither can be counted, unless what it does keep proves that
  something else was lacking: then the merge is `skipped` all the same.
- **Not measured**: a figure nothing can be computed for has `count` null and a code in `not_measured`, never a 0. One
  that a read which reached its bound may make too small is `cut`; one that needs a row of the coordinator nobody can
  give to one of two pull requests of the same number is `not_stored` (`OF_STEPS`).
"""

from __future__ import annotations

import math
import statistics
from bisect import bisect_right
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cached_property
from itertools import accumulate, combinations, pairwise
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.pulls.derive import FAILURE

from .failing import STEP_FAILED
from .light import STATUS as LIGHT_STATUS
from .machine import CLOSED, HAND_BACK, REVIEW_IDLE, START

WAIT = timedelta(minutes=10)
"""A longer time between two events of a pull request is a wait (the criterion "No unnamed wait" of the trial)."""
LOST = timedelta(hours=2)
"""A job no row of its pull request followed (`_lost`) in this time, while its head stayed the newest, is lost."""
UNNAMED = frozenset({"silent", "review_late", "light_late", STEP_FAILED})
"""The reasons of the coordinator that say that it knows none, that a start is late, or that its decision fails
(`failing.STEP_FAILED`): none says what the pull request waits for."""
ITEMS_SHOWN = 200
"""The findings an answer names one by one; `items_left_out` says how many more there are."""
RED = FAILURE | {"stale"}
"""The conclusions of a check a merge may not have."""
EMPTY, GREEN, BAD = 0, 1, 2
"""How a check stood at a merge (`_stood`); of two runs with the same number the worse one counts."""
Run = tuple[int, int]
"""The number of a run (`Check.id`) and how it stood."""
CLEAN = "no_defect"
LIGHT, APP, SINGLE = "light", "app", "single"
"""What `Check.workflow` names where it is no name of a workflow (`Check.source`): the file of a light workflow or the
`AGGREGATE`, another App than GitHub Actions, or a run that proves no owner and stands by itself."""
AGGREGATE = LIGHT_STATUS
"""The `Check.workflow` of the source `LIGHT` that stands for the aggregate the CI controller posts."""
SESSION_ENDED = "session_ended"
"""The reason of a job's row when the hub started a main session for it (`store.SESSION_ENDED`)."""
REVIEW_JOBS = frozenset({"job_review_1", "job_review_2"})
NOT_LED = frozenset({START, CLOSED})
"""The steps whose rows do not say that their task led the pull request (`_led`). In `START` the coordinator has no pull
request it may decide for the task, as after another task took it over (`store.SOLE`); the row of the end (`CLOSED`)
every task with the pull request may get."""
NO_PULL, NO_REVIEW, NO_MERGE, NO_MODE = "no_pull", "no_review", "no_merge", "no_mode"
SKIPPED, PERMITTED = "skipped", "permitted"
CLOCKS = timedelta(minutes=1)
"""How far GitHub's clock and the hub's may be apart (`_start_marks`)."""
CUT, NOT_STORED, WITHHELD = "cut", "not_stored", "withheld"
"""Why a figure is not measured: a read reached its bound, so it may be too small; the hub keeps no such value; or the
reader lacks the right to see it (`figurestore`)."""


@dataclass(frozen=True)
class Change:
    """A change of a pull request the hub kept (`hub.core_pull_change`)."""

    at: datetime
    kind: str
    before: str | None = None
    after: str | None = None


@dataclass(frozen=True)
class Review:
    """A review the hub counts (`hub.core_review`); `started` is the start of the session that gave it, None where no
    session is known (a review by a comment)."""

    at: datetime
    run: int
    head: str
    result: str
    record: bool = True
    started: datetime | None = None
    counts: bool = True
    """False for a Review 2 of a model the hub did not count at the merge (`figurestore._counted`)."""


@dataclass(frozen=True)
class Check:
    """A check run, a commit status or the run of a light workflow at one head."""

    head: str
    name: str
    conclusion: str | None
    started: datetime | None
    completed: datetime | None
    workflow: str = ""
    """The name GitHub gives its workflow, or what its `source` says. Empty while the hub does not know it."""
    id: int = 0
    """GitHub's ID: of two runs of one name the higher one counts (`_Runs`)."""
    kind: str = "check_run"
    """`check_run` or `status`: GitHub numbers them apart, and neither replaces one of the other kind
    (`agent_hub.pulls.derive.superseded_by`)."""
    counts: bool = True
    """False for an entry another one judges (`figurestore._controlled`), or that is no check: only an event."""
    unknown: bool = False
    """The hub keeps no longer how this check stood at the merge, or whether it was there: it may have been green."""
    source: str = ""
    """What `workflow` names: empty for the name of a workflow, which anybody may choose, so it never stands for one of
    `LIGHT`, `APP` and `SINGLE`, whatever it is."""


@dataclass(frozen=True)
class Start:
    """A start of checks at one head: an order to start checks (`ordered`) or, where the hub keeps none, a workflow run
    somebody dispatched; `what` is the names of the checks or the workflow's file."""

    at: datetime
    head: str
    what: str
    ordered: bool = False
    hub: bool = False
    """The hub ordered it by itself, no person."""


@dataclass(frozen=True)
class Step:
    """A row of the coordinator about a task (the audit action `task.mode_driver`), in the order they were written."""

    at: datetime
    step: str
    job: str | None = None
    head: str | None = None
    number: int | None = None
    reason: str | None = None
    delivery: bool = False
    mid: bool = False
    cause: str | None = None
    """What a job `fix_checks` or `write_back` is for (`store._cause`); None for another job and for an older row."""
    task: str = ""
    """The task whose row it is, named only in a pull request that several tasks share (`_joined`)."""


@dataclass(frozen=True)
class Pull:
    """A pull request created in the period, with everything kept of it."""

    name: str
    number: int
    created: datetime
    head: str
    merged: datetime | None = None
    closed: datetime | None = None
    release: bool = False
    changes: tuple[Change, ...] = ()
    reviews: tuple[Review, ...] = ()
    review_sessions: tuple[datetime, ...] = ()
    """The creation of each review session linked to the pull request."""
    same: frozenset[str] = frozenset()
    """The heads a comparison proved to have the own change of a reviewed one."""
    carried: tuple[tuple[int, datetime], ...] = ()
    """The review runs carried over to the merged head, and when. None counts beside an own review of the run."""
    visual: tuple[tuple[int, datetime], ...] = ()
    """Those the visual baseline carry kept, which count beside an own clean review the hub did not count."""
    later: bool = False
    """The setting of its repository or a release of it or of its task let Review 2 follow the merge when it was
    merged."""
    measured: bool = False
    """A measuring run wrote the merged head: no review is ordered for it."""
    rows: bool = False
    """The whole change of the merged head was result rows of test runs: it owes no review."""
    unsure: frozenset[int] = frozenset()
    """The review runs of which the hub does not keep whether a rule or a carried review covered them at the merge."""
    light: tuple[str, ...] = ()
    """The light checks its repository requires, each as the `Check.workflow` of the source `LIGHT` that passes for it:
    the file of its workflow, or `AGGREGATE`; empty where the hub knows none."""
    checks: tuple[Check, ...] = ()
    starts: tuple[Start, ...] = ()
    restarts: tuple[tuple[str, datetime], ...] = ()
    """The starts of checks the hub itself recorded as another one of the head, and when."""
    cut: bool = False
    """A read reached its bound: no figure counts this pull request."""


@dataclass(frozen=True)
class Outside:
    """A pull request of the task created outside the period: it counts in no figure, but rows may mean it."""

    number: int
    created: datetime
    name: str = ""
    heads: frozenset[str] = frozenset()
    """Every head it had, where a pull request of the period has its number: both may have had the same one."""


@dataclass(frozen=True)
class Task:
    """A task with the mode or without it, and what the hub kept of it in the period."""

    id: str
    mode: bool
    pulls: tuple[Pull, ...] = ()
    outside: tuple[Outside, ...] = ()
    steps: tuple[Step, ...] = ()
    replaced: int = 0
    """The main sessions created in the period after the task's first one."""
    turns: int = 0
    """The turns the task's main sessions began in the period."""
    waits: tuple[tuple[int, int], ...] = ()
    """The waits of its sessions for GitHub's budget: how many, and the seconds of the longest, per row."""
    waits_kept: bool = True
    """The hub kept those waits during the whole period."""
    cut: tuple[str, ...] = ()
    """The reads of the task that reached their bound."""


@dataclass(frozen=True)
class _Led:
    """The time in which a task led a pull request, by its rows about it without those of `NOT_LED`."""

    first: datetime
    last: datetime
    followed: datetime | None
    """Its first row without a reason: what follows a job that another task left behind (`_lost`)."""


@dataclass(frozen=True)
class _One:
    """A pull request in its task, with the coordinator's rows about it, everything up to the end of the period."""

    task: str
    """Of several tasks with the mode that share it, the first one (`_whole`)."""
    mode: bool
    pull: Pull
    steps: tuple[Step, ...]
    until: datetime
    heads: tuple[tuple[datetime, str], ...]
    unclear: bool = False
    """A row of the coordinator may mean this pull request or another one of the same number: no figure that needs the
    rows (`OF_STEPS`) can be said of it."""

    @property
    def end(self) -> datetime:
        """Its merge, its closing, or the end of the period."""
        return self.pull.merged or self.pull.closed or self.until

    @cached_property
    def by_task(self) -> list[tuple[Step, ...]]:
        """The rows of each task: the coordinator leads a shared pull request in every one by itself, so a row of one
        task neither follows nor replaces a job of another that did not hand it over (`_taken_over`)."""
        found: dict[str, list[Step]] = {}
        for step in self.steps:
            found.setdefault(step.task, []).append(step)
        return [tuple(steps) for steps in found.values()]

    # each finding is computed once, however many tasks share the pull request and however many groups count it
    @cached_property
    def led(self) -> dict[str, _Led]:
        """When each task led it; a task without a row that says so is not among them."""
        return _led(self)

    @cached_property
    def jobs(self) -> int:
        """The rows that order a job: a row with a reason repeats what an earlier one ordered."""
        return sum(step.job is not None and step.reason is None for step in self.steps)

    @cached_property
    def moves(self) -> list[tuple[datetime, int]]:
        """The beginnings and the ends of its jobs, in order of time."""
        return sorted(_moves(self))

    @cached_property
    def waits(self) -> list[tuple[datetime, int]]:
        return [] if self.unclear else _waits(self)

    @cached_property
    def repeats(self) -> tuple[list[Finding], list[Finding]]:
        """What is doubled, and what came again on purpose."""
        return ([], []) if self.unclear else _repeats(self)

    @cached_property
    def lacks(self) -> tuple[list[str], str | None]:
        """What its merge lacked, and how that counts."""
        return _lacks(self)

    @cached_property
    def lost(self) -> list[Step]:
        return [] if self.unclear else _lost(self)


def _before(at: datetime | None, until: datetime) -> datetime | None:
    return at if at is not None and at < until else None


def _heads(pull: Pull) -> tuple[tuple[datetime, str], ...]:
    """The heads of the pull request with their arrival, the first one with its creation."""
    moves = [change for change in pull.changes if change.kind == "head" and change.after]
    first = moves[0].before if moves and moves[0].before else pull.head
    return ((pull.created, first), *((move.at, str(move.after)) for move in moves))


def _up_to(pull: Pull, until: datetime) -> Pull:
    """The pull request as it was at the end of the period, whose own moment is no part of it."""
    return replace(
        pull,
        merged=_before(pull.merged, until),
        closed=_before(pull.closed, until),
        changes=tuple(change for change in pull.changes if change.at < until),
        reviews=tuple(sorted((item for item in pull.reviews if item.at < until), key=lambda item: item.at)),
        review_sessions=tuple(at for at in pull.review_sessions if at < until),
        starts=tuple(start for start in pull.starts if start.at < until),
    )


Key = tuple[int, datetime, str]
"""A pull request of a task by its number, its creation and its name: two repositories may have one of a number."""


class _Meaning:
    """Which pull request of the task a row of the coordinator is about (`of`), its numbers and heads read once."""

    def __init__(self, task: Task) -> None:
        self.numbers: dict[int, list[Key]] = {}
        self.heads: dict[str, list[Key]] = {}
        self.outside: set[Key] = {(older.number, older.created, older.name) for older in task.outside}
        keys: list[Key] = [(pull.number, pull.created, pull.name) for pull in task.pulls]
        keys += self.outside
        for key in keys:
            self.numbers.setdefault(key[0], []).append(key)
        for pull in task.pulls:
            for sha in {sha for _, sha in _heads(pull)}:
                self.heads.setdefault(sha, []).append((pull.number, pull.created, pull.name))
        for older in task.outside:
            for sha in older.heads:
                self.heads.setdefault(sha, []).append((older.number, older.created, older.name))
        known = sorted((created, number) for number, created, _ in keys)
        self.created = [created for created, _ in known]
        self.highest = list(accumulate((number for _, number in known), max))
        """Per creation the highest number until then."""
        self.ordered: int | None = None
        """The number the last job without one was for."""
        self.waiting: dict[int, str] = {}
        """The numbers with a job no session got yet, the newest job last, each with the step its pull request is in."""

    def _given(self, step: Step, highest: int) -> int:
        """The number a delivery without one is for: of the jobs that wait the last one ordered without a number comes
        first, since the task's own pull request is named by none, then the newest one ordered with its number, whose
        pull request became the task's own since. One whose step the delivery names goes before every other one. Where
        none waits, it is of the last job without a number."""
        own = [highest if self.ordered is None else self.ordered]
        waiting = [number for number in (*own, *reversed(self.waiting)) if number in self.waiting]
        return next((number for number in waiting if self.waiting[number] == step.step), (waiting or own)[0])

    def _follow(self, step: Step, number: int) -> None:
        """Keep which jobs wait (`waiting`) after the row, which is about `number`; the end of a pull request ends its
        job."""
        if step.job is not None and step.reason is None:
            self.waiting.pop(number, None)  # the newest job stands last
            self.waiting[number] = step.step
        elif step.delivery or step.step == CLOSED:
            self.waiting.pop(number, None)
        elif number in self.waiting:
            self.waiting[number] = step.step

    def of(self, step: Step) -> list[Key]:
        """The number the row names, else the one of the head it names, else the task's own pull request at that time:
        the one with the highest number, as the driver takes it (`store.facts`; it names the number of every other
        one). A delivery names no head, and the driver leaves out a pull request that another task leads
        (`store.SOLE`), so the highest number need not be its own: it is of a job that waits (`_given`). Of several
        repositories with that number the head tells which; one that is of none whose heads are known is of a pull
        request outside the period. More than one is left where nothing tells them apart, also where several had that
        head. The rows are asked for in the order of their time."""
        named = [key for key in self.heads.get(step.head or "", ()) if key[1] <= step.at]
        place = bisect_right(self.created, step.at)
        number = step.number
        if number is None:
            number = max(named)[0] if named else self.highest[place - 1] if place else 0
            if step.delivery:
                number = self._given(step, number)
            elif step.job is not None:
                self.ordered = number
        self._follow(step, number)
        meant = [key for key in self.numbers.get(number, ()) if key[1] <= step.at]
        if len(meant) > 1 and step.head:
            of_head = [key for key in meant if key in named] or [key for key in meant if key in self.outside]
            return of_head or meant
        return meant


def _of_task(task: Task, until: datetime) -> list[_One]:
    """The pull requests of the task with the coordinator's rows about each. The heads come from the whole history: the
    first one is known only by the change that replaced it, which may lie after the period."""
    meaning, rows, unclear = _Meaning(task), dict[Key, list[Step]](), set[Key]()
    for step in sorted(task.steps, key=lambda step: step.at):
        meant = meaning.of(step) if step.at < until else []
        if len(meant) == 1:
            rows.setdefault(meant[0], []).append(step)
        else:
            unclear.update(meant)
    found = []
    for pull in task.pulls:
        if pull.created < until:
            key = (pull.number, pull.created, pull.name)
            heads = tuple((at, sha) for at, sha in _heads(pull) if at < until)
            steps = tuple(rows.get(key, ()))
            found.append(_One(task.id, task.mode, _up_to(pull, until), steps, until, heads, key in unclear))
    return found


Part = tuple[Task, list[_One]]
"""A task and its pull requests (`_of_task`), computed once for every group."""


def _whole(sharing: Sequence[_One]) -> _One:
    """The pull request with the rows and the marks of all tasks `sharing` it, as the first of them has it. All of them
    get this one object, so its rows are put together and judged once and not once for each task."""
    one = sharing[0]
    if len(sharing) < 2:
        return one
    steps = (replace(step, task=other.task) for other in sharing for step in other.steps)
    cut = any(other.pull.cut for other in sharing)
    unsure = frozenset(run for other in sharing for run in other.pull.unsure)
    unknown = (check for other in sharing for check in other.pull.checks if check.unknown)
    checks = tuple(dict.fromkeys((*one.pull.checks, *unknown)))
    return replace(
        one,
        steps=tuple(sorted(steps, key=lambda step: step.at)),
        unclear=any(other.unclear for other in sharing),
        pull=replace(one.pull, cut=cut, checks=checks, unsure=unsure),
    )


def _joined(parts: Sequence[Part]) -> list[Part]:
    """The parts with each pull request that several tasks with the mode share made whole (`_whole`). A task without the
    mode has no rows of the coordinator and keeps its own."""
    shared: dict[str, list[_One]] = {}
    for task, ones in parts:
        for one in ones if task.mode else ():
            shared.setdefault(one.pull.name, []).append(one)
    whole = {name: _whole(sharing) for name, sharing in shared.items()}
    return [(task, [whole[one.pull.name] for one in ones] if task.mode else ones) for task, ones in parts]


def _ones(parts: Sequence[Part]) -> list[_One]:
    """The pull requests of the tasks, each once: one that several tasks share is named by the first with the mode and
    holds the rows of all of them (`_joined`)."""
    found: dict[str, _One] = {}
    for _, ones in sorted(parts, key=lambda part: not part[0].mode):
        for one in ones:
            found.setdefault(one.pull.name, one)
    return sorted(found.values(), key=lambda one: (one.pull.created, one.pull.name))


def _published(one: _One) -> tuple[datetime, Review] | None:
    """When the pull request was published (module docstring) and its first Review 1, None without one."""
    first = next((review for review in one.pull.reviews if review.run == 1), None)
    if first is None:
        return None
    arrived = [at for at, sha in one.heads if sha == first.head and at <= first.at]
    return None if not arrived else (max(arrived), first)


def _last_fix(one: _One) -> datetime | None:
    """The arrival of the last fix before the merge (module docstring): the first head is always one."""
    merged = one.pull.merged
    if merged is None:
        return None
    first, *later = one.heads
    return max((at for at, sha in later if at <= merged and sha not in one.pull.same), default=first[0])


def _seconds(start: datetime, end: datetime) -> int:
    return round((end - start).total_seconds())


def _named(step: Step) -> bool:
    """Whether the row names a job or a reason of the pull request, which holds until the next one that is no
    delivery."""
    return step.job is not None or (step.reason is not None and step.reason not in UNNAMED)


def _events(one: _One) -> Iterator[datetime | None]:
    pull = one.pull
    yield from (change.at for change in pull.changes)
    for review in pull.reviews:
        yield from (review.at, review.started)
    for check in pull.checks:
        yield from (check.started, check.completed)
    yield from (start.at for start in pull.starts)
    yield from (step.at for step in one.steps)


def _waits(one: _One) -> list[tuple[datetime, int]]:
    """The waits of the pull request without a named reason: when each began and its seconds."""
    published = _published(one)
    begin, end = one.pull.created if published is None else published[0], one.end
    between = {at for at in _events(one) if at is not None and begin < at < end}
    rows = [step for step in one.steps if one.mode and not step.delivery]
    written = [step.at for step in rows]
    found = []
    for start, stop in pairwise((begin, *sorted(between), end)):
        if stop - start > WAIT:
            place = bisect_right(written, start)
            if not (place and _named(rows[place - 1])):
                found.append((start, _seconds(start, stop)))
    return found


def _at_head(one: _One, at: datetime) -> str:
    """The newest head at `at`."""
    return next((sha for arrived, sha in reversed(one.heads) if arrived <= at), one.heads[0][1])


Finding = tuple[str, str, int, tuple[datetime, str]]
"""What was done again for which head, how often (the first time included), and when last and by which task (`Mark`)."""
Mark = tuple[str, str, datetime, bool, str]
"""One time something was done again: what, for which head, when, whether on purpose, and the task whose job it was:
empty for everything but a job, and where no other task shares the pull request (`Step.task`)."""


def _reviews_once(one: _One) -> list[Review]:
    """The reviews that count: a record and the comment that shows it are one."""
    records = {(review.run, review.head) for review in one.pull.reviews if review.record}
    return [review for review in one.pull.reviews if review.record or (review.run, review.head) not in records]


def _given(steps: Sequence[Step], place: int) -> datetime | None:
    """When a session got the job `steps[place]`, None when none did. A delivery belongs to the last job ordered before
    it, so it is looked for only up to the next one."""
    for step in (steps[later] for later in range(place + 1, len(steps))):
        if step.job is not None and step.reason is None:
            return None
        if step.delivery:
            return step.at
    return None


def _other_cause(before: Step, job: Step) -> bool:
    """Both jobs name what they are for, and it is not the same."""
    return None not in (before.cause, job.cause) and before.cause != job.cause


def _again(steps: Sequence[Step], before: int, place: int) -> bool:
    """Whether the job `steps[place]` repeats the one at `before` on purpose, as the machine orders a job again: a
    session got the one before and `REVIEW_IDLE` passed since, or that session ended and the hub started another one
    for the new job; or no session got it and another step or job had taken its place; or no session got a hand-back
    whose decision failed since, as its kept state is given up and it is given once more (`failing.UNREAD_WAIT`); or
    the new one is for another cause."""
    job = steps[place]
    if _other_cause(steps[before], job):
        return True
    given = _given(steps, before)
    if given is None:
        between = steps[before + 1 : place]
        if job.job == HAND_BACK and any(step.reason == STEP_FAILED for step in between):
            return True
        return any(step.reason is None and (step.job, step.head) != (job.job, job.head) for step in between)
    for step in steps[place + 1 :]:
        if step.reason is None:
            break
        if step.reason == SESSION_ENDED and step.job == job.job:
            return True
    return job.at - given >= REVIEW_IDLE


def _led(one: _One) -> dict[str, _Led]:
    """When each task led the pull request (`_One.led`)."""
    found: dict[str, _Led] = {}
    for steps in one.by_task:
        rows = [step for step in steps if step.step not in NOT_LED]
        if rows:
            followed = next((step.at for step in rows if step.reason is None), None)
            found[rows[0].task] = _Led(rows[0].at, rows[-1].at, followed)
    return found


def _after(own: _Led | None, other: _Led | None) -> bool:
    """The `other` task took the pull request over from `own`: its every row came after the last one of that. The
    coordinator leads an open pull request in one task at a time (`store.SOLE`), so rows of two tasks by turns are no
    hand-over but show that both led it."""
    return own is not None and other is not None and own.last < other.first


def _taken_over(one: _One, task: str) -> list[_Led]:
    """The times of the tasks that took the pull request over from `task` (`_after`)."""
    return [other for other in one.led.values() if _after(one.led.get(task), other)]


def _reviewed(one: _One, job: Step) -> bool:
    """The review the job asks for was there, clean, when it was ordered: the newest one until then decides, so a clean
    one that a later one with defects superseded is there no more. A comment counts only without a record, as in
    `_reviews_once`."""
    given = [
        review
        for review in one.pull.reviews
        if (f"review_{review.run}", review.head) == (job.job, job.head) and review.at <= job.at
    ]
    newest = ([review for review in given if review.record] or given)[-1:]
    return any(review.result == CLEAN and review.counts for review in newest)


def _handed(one: _One, steps: Sequence[Step], before: int, job: Step) -> bool:
    """Whether the `job` of a further task repeats the one at `before` of `steps` on purpose: its task took the pull
    request over (`_after`), the review it asks for was not there yet, and the one before was as within a task
    (`_again`) for another cause, without a session that had got it, or given `REVIEW_IDLE` ago. That the hub started a
    session for the new task says nothing of the one that had the job before."""
    earlier = steps[before]
    if not _after(one.led.get(earlier.task), one.led.get(job.task)) or _reviewed(one, job):
        return False
    given = _given(steps, before)
    return given is None or job.at - given >= REVIEW_IDLE or _other_cause(earlier, job)


def _job_marks(one: _One) -> Iterator[Mark]:
    """The jobs ordered again for a head, on purpose or not: within a task (`_again`), and the first one of each further
    task against the last one of the task that ordered it before (`_handed`)."""
    orders: dict[tuple[str, str], list[tuple[Step, Sequence[Step], int]]] = {}
    for steps in one.by_task:
        first: dict[tuple[str, str], Step] = {}
        last: dict[tuple[str, str], int] = {}
        for place, step in enumerate(steps):
            if step.job is None or step.reason is not None or step.head is None:
                continue
            key = (step.job, step.head)
            if key in last:
                yield f"job_{step.job}", step.head, step.at, _again(steps, last[key], place), step.task
            first.setdefault(key, step)
            last[key] = place
        for key, step in first.items():
            orders.setdefault(key, []).append((step, steps, last[key]))
    for (kind, head), found in orders.items():
        for (_, rows, before), (job, _, _) in pairwise(sorted(found, key=lambda order: order[0].at)):
            yield f"job_{kind}", head, job.at, _handed(one, rows, before, job), job.task


def _review_marks(one: _One) -> Iterator[Mark]:
    """A review of a head that has one of the same run: on purpose when the one before was not clean or not counted."""
    last: dict[tuple[int, str], Review] = {}
    for review in _reviews_once(one):
        before = last.get((review.run, review.head))
        if before is not None:
            yield f"review_{review.run}", review.head, review.at, before.result != CLEAN or not before.counts, ""
        last[review.run, review.head] = review


def _session_marks(one: _One, ordered: Mapping[str, int]) -> Iterator[Mark]:
    """The review sessions of a head beyond the reviews that came of them, once nothing of the head can still run: as
    many on purpose as review jobs of the head were `ordered` again on purpose."""
    given = Counter(review.head for review in _reviews_once(one))
    started: dict[str, list[datetime]] = {}
    for at in one.pull.review_sessions:
        started.setdefault(_at_head(one, at), []).append(at)
    over = one.pull.merged is not None or one.pull.closed is not None
    for head, times in started.items():
        if over or head != one.heads[-1][1]:
            extra = sorted(times)[max(1, given[head]) :]
            for place, at in enumerate(extra):
                yield "review_session", head, at, place < ordered.get(head, 0), ""


def _start_marks(pull: Pull) -> Iterator[Mark]:
    """A start of the same checks at a head that had one: on purpose when the hub recorded another start of the head
    since the one before (`Pull.restarts`), or ordered it by itself after the pull request was opened again. A run's
    time is GitHub's, in whole seconds, so the hub's record of its start may be up to `CLOCKS` later; one record
    explains one start."""
    ordered = {start.head for start in pull.starts if start.ordered}  # an order names its checks, a run only its file
    opened = [change.at for change in pull.changes if change.kind == "reopened"]
    last: dict[tuple[str, str], datetime] = {}
    for start in sorted(pull.starts, key=lambda start: start.at):
        if start.ordered or start.head not in ordered:
            before, used = last.get((start.what, start.head)), start.at
            if before is not None:
                known = [at for head, at in pull.restarts if head == start.head and before < at <= start.at + CLOCKS]
                known += [at for at in opened if start.hub and before < at <= start.at]
                yield f"start_{start.what}", start.head, start.at, bool(known), ""
                used = max(start.at, min(known, default=start.at))
            last[start.what, start.head] = used


def _repeats(one: _One) -> tuple[list[Finding], list[Finding]]:
    """The jobs, reviews, review sessions, starts of checks and merges there were more than one of for the same head
    and kind: the doubled ones, and those that came again on purpose. A second merge never is."""
    pull, jobs = one.pull, list(_job_marks(one))
    merges = [change.at for change in pull.changes if change.kind == "merged"]
    marks = [
        *jobs,
        *_review_marks(one),
        *_session_marks(one, Counter(head for what, head, _, meant, _ in jobs if meant and what in REVIEW_JOBS)),
        *_start_marks(pull),
        *(("merge", _at_head(one, at), at, False, "") for at in merges[1:]),
    ]
    found: tuple[dict[tuple[str, str], list[tuple[datetime, str]]], ...] = ({}, {})
    for what, head, at, meant, task in marks:
        found[meant].setdefault((what, head), []).append((at, task))
    doubled, repeated = (
        [(what, head, 1 + len(times), max(times)) for (what, head), times in kind.items()] for kind in found
    )
    return doubled, repeated


def _own_review(one: _One, run: int, merged: datetime) -> Review | None:
    """The last review of the run the merged head itself had when it was merged."""
    own = [item for item in one.pull.reviews if item.run == run and item.head == one.pull.head and item.at <= merged]
    return own[-1] if own else None


def _clean(one: _One, run: int, merged: datetime) -> bool:
    """The merged head had a clean review of the run at the merge: its own, else one carried over to it until then. Its
    newest own one decides, as for the live decision (`pulls.store.runs`): a clean one of a model the hub did not count
    (`Review.counts`) is none and brings no earlier one back. Beside any own one no record of a carried review counts
    (`records.lists.DECIDING`), only what the visual baseline carry kept (`automerge.review_columns`), and that only
    beside an uncounted clean one: one that is not clean always holds."""
    pull, own = one.pull, _own_review(one, run, merged)
    if own is not None and (own.counts or own.result != CLEAN):
        return own.result == CLEAN
    kept = pull.visual if own is not None else (*pull.carried, *pull.visual)
    return any(carried == run and at <= merged for carried, at in kept)


def _stood(check: Check, merged: datetime) -> int:
    """How the check stood at the merge: `EMPTY` for a run that checked nothing, as a skipped one, `GREEN`, or `BAD` for
    a red or unfinished one."""
    if check.conclusion == "skipped":
        return EMPTY
    if check.completed is None or check.completed > merged or check.conclusion in RED:
        return BAD
    return GREEN if check.conclusion == "success" else EMPTY


def _covered(needs: Iterable[tuple[int, bool]], runs: Iterable[Run]) -> bool:
    """Whether each of the `needs` gets one of the `runs` for itself: one newer than its number and, where it says so, a
    green one. The need of the highest number has the fewest runs to choose from, so it goes first, and a green run is
    taken only where no empty one is left."""
    left, free = sorted(runs), {True: 0, False: 0}
    for number, green in sorted(needs, reverse=True):
        while left and left[-1][0] > number:
            free[left.pop()[1] == GREEN] += 1
        taken = green or not free[False]
        if not free[taken]:
            return False
        free[taken] -= 1
    return True


Workflow = tuple[str, str]
"""What tells the runs of one workflow from those of another one: `Check.source` and `Check.workflow`."""


@dataclass
class _Runs:
    """The runs of one name and kind at the merge, each with its number and how it stood (`_stood`): the newest one of
    every workflow the hub knows, which replaced the older ones, and all of an unknown workflow. Each of these is of
    exactly one workflow, one of the known ones or any other, and replaces the older runs of that one alone."""

    known: dict[Workflow, Run] = field(default_factory=dict)
    unknown: list[Run] = field(default_factory=list)

    def may_give(self, wanted: Collection[Workflow]) -> bool:
        """Whether these runs may leave nothing bad and a green run of each `wanted` workflow: a run of an unknown
        workflow replaces the bad one of each known workflow, and a bad one of an unknown workflow was replaced by any
        newer one."""
        good = [run for run in self.unknown if run[1] != BAD]
        bad = max((number for number, stood in self.unknown if stood == BAD), default=-2)
        if bad >= max((number for number, stood in (*good, *self.known.values()) if stood != BAD), default=-1):
            return False
        needs = [(number, of in wanted) for of, (number, stood) in self.known.items() if stood == BAD or of in wanted]
        return _covered([*needs, *((-1, True) for of in wanted if of not in self.known)], good)

    def may_lack(self, light: Workflow | None) -> bool:
        """Whether none of these runs, of which none is bad, may be a green one of the workflow `light`, or a green one
        at all for None: an empty run replaced each."""
        every = light is None
        empty = [run for run in self.unknown if run[1] == EMPTY]
        green = max((number for number, stood in self.unknown if every and stood == GREEN), default=-2)
        if green >= max((number for number, stood in (*empty, *self.known.values()) if stood == EMPTY), default=-1):
            return False
        greens = [(run[0], False) for of, run in self.known.items() if run[1] == GREEN and (every or of == light)]
        return _covered(greens, empty)


def _may_pass(names: Sequence[_Runs], light: Sequence[Workflow]) -> bool:
    """Whether the checks passed if the runs of unknown workflows are of the right ones (`_Runs.may_give`). Only a run
    of the light workflow itself passes for it, whatever its name: a namesake in another workflow never does. A green
    run of an unknown workflow fills in for one without a green run, but never for the `AGGREGATE`, which is no
    workflow. A repository has two light workflows at most (`light.RUNS`), so there are four sets of missing ones
    at most."""
    green = any(stood == GREEN for one in names for _, stood in (*one.known.values(), *one.unknown))
    missing = set(light) - {of for one in names for of, run in one.known.items() if run[1] == GREEN}
    if not green or (LIGHT, AGGREGATE) in missing:
        return False
    parts = [frozenset(part) for size in range(len(missing) + 1) for part in combinations(missing, size)]
    given = {frozenset[Workflow]()}
    for one in names:
        fits = [part for part in parts if one.may_give(part)]
        given = {before | part for before in given for part in fits}
    return frozenset(missing) in given


def _may_fail(names: Sequence[_Runs], light: Sequence[Workflow]) -> bool:
    """Whether the checks failed if the runs of unknown workflows are of the wrong ones: a bad one stands where nothing
    surely replaced it, and a light check, or any green one where the repository has none, may be missing."""
    if any(stood == BAD for one in names for _, stood in (*one.known.values(), *one.unknown)):
        return True
    return any(all(one.may_lack(wanted) for one in names) for wanted in (light or (None,)))


def _checked(one: _One, merged: datetime) -> bool | None:
    """Whether the merged head was checked at the merge: of the checks begun until then, without skipped and replaced
    runs, one at least succeeded, none was red or unfinished, and each light check of the repository (`Pull.light`)
    succeeded. Each run whose workflow the hub does not know is of exactly one (`_Runs`): False where the checks failed
    whichever it is, True where they passed whichever it is, None where that depends on it. A check of which the hub
    does not keep how it stood (`Check.unknown`) is taken as green, the best it can have been: what fails all the same
    failed in any case, and what passes only with it is None."""
    names: dict[tuple[str, str, str], _Runs] = {}
    unknown = False
    for check in one.pull.checks:
        if check.counts and check.head == one.pull.head and (check.started is None or check.started <= merged):
            unknown = unknown or check.unknown
            single = check.workflow if check.source == SINGLE else ""  # it replaces none, and none replaces it
            runs = names.setdefault((check.kind, check.name, single), _Runs())
            run = check.id, GREEN if check.unknown else _stood(check, merged)
            of = check.source, check.workflow
            if any(of):
                runs.known[of] = max(run, runs.known.get(of, run))
            else:
                runs.unknown.append(run)
    found, light = list(names.values()), [(LIGHT, of) for of in one.pull.light]
    if not _may_pass(found, light):
        return False
    return None if unknown or _may_fail(found, light) else True


def _excused(one: _One, run: int, merged: datetime) -> bool | None:
    """The rules of the repository permit the merge without the run (`Pull.later`, `Pull.measured`, `Pull.rows`), but
    never over a review of the merged head that is not clean. None while the hub does not keep whether one did, or
    whether a carried review covered the run (`Pull.unsure`)."""
    pull, own = one.pull, _own_review(one, run, merged)
    if own is not None and own.result != CLEAN:
        return False
    if pull.measured or pull.rows or (pull.later and run == 2):
        return True
    return None if run in pull.unsure else False


def _lacks(one: _One) -> tuple[list[str], str | None]:
    """What the merge of the pull request lacked, and how it counts: `SKIPPED`, `PERMITTED` when its rules allow all of
    it (`_excused`; without checks no merge is permitted), `NOT_STORED` while nothing else is skipped and the hub does
    not keep how its checks stood or whether a missing review was covered, None for a merge that lacked nothing. A
    release has rules of its own and is left out."""
    pull, merged = one.pull, one.pull.merged
    if merged is None or pull.release:
        return [], None
    missing = [run for run in (1, 2) if not _clean(one, run, merged)]
    excused = {run: _excused(one, run, merged) for run in missing}
    left = [f"review_{run}" for run in missing if excused[run] is False]
    checked = _checked(one, merged)
    if checked is False:
        left.append("checks")
    if left:
        return left, SKIPPED
    if checked is None or None in excused.values():
        return [], NOT_STORED
    return [f"review_{run}" for run in missing], PERMITTED if missing else None


def _lost(one: _One) -> list[Step]:
    """The jobs nothing followed (`LOST`): neither a delivery nor another step or job. A row with a reason follows none:
    before the delivery nobody took the job, whatever the hub names, and after it the delivery followed. A job whose
    time is over only with the period is none: what followed at that moment is no part of it. Only a row of the same
    task follows a job (`_One.by_task`), or one of a task that took the pull request over (`_taken_over`), whose own
    jobs are judged the same way."""
    found = []
    for steps in one.by_task:
        taken = [other.followed for other in _taken_over(one, steps[0].task) if other.followed is not None]
        followers = sorted([*(step.at for step in steps if step.reason is None), *taken])
        for step in (step for step in steps if step.job is not None and step.reason is None):
            late, place = step.at + LOST, bisect_right(followers, step.at)
            followed = place < len(followers) and followers[place] <= late
            over = late < one.until and one.end >= late
            if not followed and over and step.head in (None, _at_head(one, late)):
                found.append(step)
    return found


def _moves(one: _One) -> Iterator[tuple[datetime, int]]:
    """The beginning (1) and the end (-1) of each job (`_One.moves`): it runs until the next step or job of its task's
    pull request, or until another task took that over."""
    for steps in one.by_task:
        ordered = [step for step in steps if not step.delivery and step.reason is None]
        over = min((other.first for other in _taken_over(one, steps[0].task)), default=None)
        for step, after in pairwise((*ordered, None)):
            ends = [at for at in (None if after is None else after.at, over) if at is not None]
            end = min(ends, default=one.end)
            if step is not None and step.job is not None and end > step.at:
                yield from ((step.at, 1), (end, -1))


def _together(ones: Sequence[_One]) -> int:
    """The most jobs that ran at the same time (`_One.moves`)."""
    running = most = 0
    for _, move in sorted(move for one in ones for move in one.moves):  # at the same time an end comes before a start
        running += move
        most = max(most, running)
    return most


def _number(value: float) -> int | float:
    """A whole number as one, else one decimal."""
    rounded = round(value, 1)
    return int(rounded) if rounded == int(rounded) else rounded


def _figure(
    count: int | None, values: Sequence[float] = (), *, why: str | None = None, left: int = 0
) -> dict[str, Any]:
    """One figure: its number, and median, 90th percentile (the nearest rank) and maximum of `values`."""
    ranked = sorted(values)
    return {
        "count": count,
        "median": _number(statistics.median(ranked)) if ranked else None,
        "p90": _number(ranked[math.ceil(0.9 * len(ranked)) - 1]) if ranked else None,
        "max": _number(ranked[-1]) if ranked else None,
        "not_measured": why,
        "left_out": left,
    }


def _times(values: Sequence[int], *, why: str, left: int = 0) -> dict[str, Any]:
    """The figure of a duration: without one it is not measured, and why."""
    return _figure(len(values), values, left=left) if values else _figure(None, why=why, left=left)


def _durations(ones: Sequence[_One], none: str | None) -> dict[str, Any]:
    """The three durations of the process. A review whose start nobody kept is left out of the first."""
    begun: list[int] = []
    merged: list[int] = []
    fixed: list[int] = []
    unknown = 0
    for one in ones:
        published, fix, end = _published(one), _last_fix(one), one.pull.merged
        if published is not None:
            arrived, first = published
            if first.started is None or first.started < arrived:
                unknown += 1
            else:
                begun.append(_seconds(arrived, first.started))
            if end is not None:
                merged.append(_seconds(arrived, end))
        if fix is not None and end is not None:
            fixed.append(_seconds(fix, end))
    done = any(one.pull.merged is not None for one in ones)
    return {
        "review_start": _times(begun, why=none or (NOT_STORED if unknown else NO_REVIEW), left=unknown),
        "merge": _times(merged, why=none or (NO_REVIEW if done else NO_MERGE)),
        "fix_merge": _times(fixed, why=none or NO_MERGE),
    }


def _counted(count: int, why: str | None, left: int = 0) -> dict[str, Any]:
    """The figure of a number without values; with `why` it is not measured."""
    return _figure(None if why else count, why=why, left=left)


def _of_steps(ones: Sequence[_One], none: str | None, leading: bool) -> dict[str, Any]:
    """Waits, doubled, repeated, skipped, permitted and lost steps; `leading` says that a task has the mode."""
    waits = [seconds for one in ones for _, seconds in one.waits]
    led = [one for one in ones if one.mode]
    ended = [one for one in ones if one.pull.merged is not None and not one.pull.release]
    unmerged = none or (NO_MERGE if not ended else None)
    unled = (none or (NO_PULL if not led else None)) if leading else NO_MODE
    merges = Counter(verdict for _, verdict in (one.lacks for one in ended))
    unknown = merges[NOT_STORED]
    unjudged = unmerged or (NOT_STORED if unknown else None)
    return {
        "waits": _figure(None if none else len(waits), waits, why=none),
        "doubled": _counted(sum(len(one.repeats[0]) for one in ones), none),
        "repeated": _counted(sum(len(one.repeats[1]) for one in ones), none),
        "skipped": _counted(merges[SKIPPED], unjudged, unknown),
        "permitted": _counted(merges[PERMITTED], unjudged, unknown),
        "lost": _counted(sum(len(one.lost) for one in led), unled),
    }


def _of_tasks(tasks: Sequence[Task], ones: Sequence[_One], until: datetime) -> dict[str, Any]:
    """Jobs, sessions, prompts and the waits for GitHub's budget."""
    led = [task for task in tasks if task.mode]
    jobs = sum(one.jobs for one in ones if one.mode)
    told = sum(step.reason == "undelivered" and step.at < until for task in led for step in task.steps)
    why = None if led else NO_MODE
    prompts = {task.id: task.turns + sum(step.mid for step in task.steps if step.at < until) for task in tasks}
    made = {task.id: sum(pull.created < until for pull in task.pulls) for task in tasks}
    working = [task.id for task in tasks if made[task.id]]
    waits = [wait for task in tasks for wait in task.waits]
    together = _figure(jobs if led else None, why=why)
    held = hub_waits(sum(held for held, _ in waits), max((seconds for _, seconds in waits), default=None))
    return {
        "jobs_at_once": {**together, "max": _together([one for one in ones if one.mode]) if led else None},
        "jobs_told_again": _figure(told if led else None, why=why),
        "sessions_replaced": _figure(sum(task.replaced for task in tasks)),
        "prompts": _figure(
            sum(prompts[task] for task in working) if working else None,
            [prompts[task] / made[task] for task in working],
            why=None if working else NO_PULL,
            left=len(tasks) - len(working),
        ),
        "github_waits": held if all(task.waits_kept for task in tasks) else not_stored(),
    }


OF_PULLS = (
    *("review_start", "merge", "fix_merge", "waits", "doubled", "repeated", "skipped", "permitted", "lost"),
    "jobs_at_once",
)
"""The figures counted from the pull requests."""
OF_STEPS = ("waits", "doubled", "repeated", "lost", "jobs_at_once")
"""Those of them that need the coordinator's rows about each pull request (`_One.unclear`)."""
TOO_SMALL: Mapping[str, tuple[str, ...]] = {
    "pull": OF_PULLS,
    "pulls": (*OF_PULLS, "prompts"),
    "steps": (*OF_PULLS, "jobs_told_again", "prompts"),
    "sessions": ("sessions_replaced", "prompts"),
    "prompts": ("prompts",),
    "github_waits": ("github_waits",),
}
"""The figures a read that reached its bound may make too small: one of a pull request (`Pull.cut`), or a task's
(`Task.cut`)."""


def _group(parts: Sequence[Part], until: datetime) -> tuple[dict[str, Any], list[_One]]:
    """The figures of the tasks together, and the pull requests they counted. A figure that a cut read may make too
    small is not measured (`TOO_SMALL`), nor is one that needs rows of which nobody can say what they mean
    (`OF_STEPS`); one that needs the mode stays `no_mode` without it."""
    tasks, every = [task for task, _ in parts], _ones(parts)
    ones = [one for one in every if not one.pull.cut]
    none = None if ones else NO_PULL
    leading = any(task.mode for task in tasks)
    figures = {**_durations(ones, none), **_of_steps(ones, none, leading), **_of_tasks(tasks, ones, until)}
    unclear = sum(one.unclear for one in ones)
    for name in OF_STEPS if unclear else ():
        if figures[name]["not_measured"] != NO_MODE:
            figures[name] = _figure(None, why=NOT_STORED, left=unclear)
    cut = {read for task in tasks for read in task.cut} | ({"pull"} if len(ones) < len(every) else set())
    for name in {name for read in cut for name in TOO_SMALL[read]}:
        if figures[name]["not_measured"] != NO_MODE:
            figures[name] = _figure(None, why=CUT, left=len(every) - len(ones) if name in OF_PULLS else 0)
    return {"tasks": len(tasks), "pulls": len(every), "figures": figures}, ones


def _item(one: _One, kind: str, at: datetime, **more: Any) -> dict[str, Any]:
    blank: dict[str, Any] = {"what": None, "seconds": None, "head": None, "count": None, "missing": []}
    return {"kind": kind, "task": one.task, "pull": one.pull.name, "at": format_time(at), **blank, **more}


def _items(ones: Sequence[_One]) -> list[dict[str, Any]]:
    """Every finding by itself: the skipped, doubled and lost steps, the waits, the longest first, then what was done
    again on purpose and what a rule permits. A job names the task that ordered it, every other finding the first one
    with the pull request."""
    lacking: dict[str, list[dict[str, Any]]] = {SKIPPED: [], PERMITTED: []}
    again: dict[str, list[dict[str, Any]]] = {"doubled": [], "repeated": []}
    lost = []
    for one in ones:
        missing, verdict = one.lacks
        if verdict in lacking and one.pull.merged is not None:
            more = {"head": one.pull.head, "missing": missing}
            lacking[verdict].append(_item(one, verdict, one.pull.merged, what="merge", **more))
        for kind, found in zip(again, one.repeats, strict=True):
            again[kind] += [
                _item(one, kind, at, what=what, head=sha, count=count, task=task or one.task)
                for what, sha, count, (at, task) in found
            ]
        if one.mode:
            lost += [
                _item(one, "lost", step.at, what=f"job_{step.job}", head=step.head, task=step.task or one.task)
                for step in one.lost
            ]
    waits = sorted(((seconds, at, one) for one in ones for at, seconds in one.waits), key=lambda wait: -wait[0])
    waited = [_item(one, "wait", at, seconds=seconds) for seconds, at, one in waits]
    return [*lacking[SKIPPED], *again["doubled"], *lost, *waited, *again["repeated"], *lacking[PERMITTED]]


def not_stored() -> dict[str, Any]:
    """The figure of a value the hub does not keep."""
    return _figure(None, why=NOT_STORED)


def withheld() -> dict[str, Any]:
    """The figure a reader lacks the right to see."""
    return _figure(None, why=WITHHELD)


def hub_waits(count: int, longest: int | None) -> dict[str, Any]:
    """The figure of the hub's own waits for GitHub's budget; `longest` in seconds, None without one."""
    return {**_figure(count), "max": longest}


def compute(tasks: Sequence[Task], until: datetime, hub: Mapping[str, Any]) -> dict[str, Any]:
    """The figures of `tasks` (module docstring) before `until`, the end of the period or the present if that is
    earlier, beside those of the hub's load (`hub`), which are of no task."""
    parts = _joined([(task, _of_task(task, until)) for task in tasks])
    split = {"mode": [part for part in parts if part[0].mode], "no_mode": [part for part in parts if not part[0].mode]}
    total, ones = _group(parts, until)
    items = _items(ones)
    alone = [
        {
            "task": task.id,
            "mode": task.mode,
            "outside": len(task.outside),
            "cut": sorted({*task.cut, *(["pulls"] if any(one.pull.cut for one in own) else [])}),
            **{name: value for name, value in _group([(task, own)], until)[0].items() if name != "tasks"},
        }
        for task, own in parts
    ]
    return {
        "tasks": alone,
        "all": total,
        **{name: _group(group, until)[0] if group else None for name, group in split.items()},
        "items": items[:ITEMS_SHOWN],
        "items_left_out": max(0, len(items) - ITEMS_SHOWN),
        "hub": dict(hub),
    }
