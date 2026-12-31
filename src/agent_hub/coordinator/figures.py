"""The figures of the pull request process of named tasks in a period, with the working mode `coordinator` or without it
(docs/platform/coordinator-figures.md): a pure function over stored rows. It reads no database, no clock and no GitHub,
so the job of the hub (`figurestore`) and a trial in a test VM compute the same figures.

`compute(tasks, until)` answers per task and for three groups: all tasks, those with the mode and those without it. The
definitions follow docs/pr-process-measurement.md where that document has one.

- **Pull requests**: those of a task created in the period. One that several tasks share counts once in a group.
- **Published**: the arrival of the head the first Review 1 names. It exists with and without the mode.
- **A fix**: a head no comparison proved to have the same own change as a reviewed one (`Pull.same`), so a head that
  only takes the base branch in, or changes only lists, is none.
- **A wait**: more than `WAIT` between two events of a pull request, from its publishing to its end. With the mode it
  counts only while the coordinator names neither a job nor a reason (`UNNAMED`).
- **Not measured**: a figure nothing can be computed for has `count` null and a code in `not_measured`, never a 0.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from agent_hub.crypto.encoding import format_time

WAIT = timedelta(minutes=10)
"""A longer time between two events of a pull request is a wait (the criterion "No unnamed wait" of the trial)."""
LOST = timedelta(hours=2)
"""A job no row of its pull request followed (`_follows`) in this time, while its head stayed the newest, is lost."""
UNNAMED = frozenset({"silent", "review_late", "light_late"})
"""The reasons of the coordinator that say that it knows none, or that a start is late."""
ITEMS_SHOWN = 200
"""The findings an answer names one by one; `items_left_out` says how many more there are."""
RED = frozenset({"failure", "timed_out", "cancelled", "startup_failure", "action_required", "stale"})
"""The conclusions of a check a merge may not have."""
NO_PULL, NO_REVIEW, NO_MERGE, NO_MODE = "no_pull", "no_review", "no_merge", "no_mode"
CUT, NOT_STORED = "cut", "not_stored"
"""Why a figure is not measured: the reads of every pull request reached their bound, or the hub keeps no such value."""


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


@dataclass(frozen=True)
class Check:
    """A check run at one head."""

    head: str
    name: str
    conclusion: str | None
    started: datetime | None
    completed: datetime | None


@dataclass(frozen=True)
class Start:
    """A start of checks at one head: an order to start checks (`ordered`) or, where the hub keeps none, a workflow run
    somebody dispatched; `what` is the names of the checks or the workflow's file."""

    at: datetime
    head: str
    what: str
    ordered: bool = False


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
    carried: frozenset[int] = frozenset()
    """The review runs carried over to the merged head."""
    checks: tuple[Check, ...] = ()
    starts: tuple[Start, ...] = ()
    cut: bool = False
    """A read reached its bound: no figure counts this pull request."""


@dataclass(frozen=True)
class Outside:
    """A pull request of the task created outside the period: it counts in no figure, but rows may mean it."""

    number: int
    created: datetime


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
    cut: tuple[str, ...] = ()
    """The reads of the task that reached their bound."""


@dataclass(frozen=True)
class _One:
    """A pull request in its task, with the coordinator's rows about it, everything up to the end of the period."""

    task: str
    mode: bool
    pull: Pull
    steps: tuple[Step, ...]
    until: datetime
    heads: tuple[tuple[datetime, str], ...]

    @property
    def end(self) -> datetime:
        """Its merge, its closing, or the end of the period."""
        return self.pull.merged or self.pull.closed or self.until


def _not_after(at: datetime | None, until: datetime) -> datetime | None:
    return at if at is not None and at <= until else None


def _heads(pull: Pull) -> tuple[tuple[datetime, str], ...]:
    """The heads of the pull request with their arrival, the first one with its creation."""
    moves = [change for change in pull.changes if change.kind == "head" and change.after]
    first = moves[0].before if moves and moves[0].before else pull.head
    return ((pull.created, first), *((move.at, str(move.after)) for move in moves))


def _up_to(pull: Pull, until: datetime) -> Pull:
    """The pull request as it was at the end of the period."""
    return replace(
        pull,
        merged=_not_after(pull.merged, until),
        closed=_not_after(pull.closed, until),
        changes=tuple(change for change in pull.changes if change.at <= until),
        reviews=tuple(sorted((item for item in pull.reviews if item.at <= until), key=lambda item: item.at)),
        review_sessions=tuple(at for at in pull.review_sessions if at <= until),
        starts=tuple(start for start in pull.starts if start.at <= until),
    )


def _meant(step: Step, task: Task) -> tuple[int, datetime] | None:
    """The pull request a row of the coordinator is about, by number and creation: the number it names, the head it
    names, else the task's newest one at that time (a row names a number only for another one than the newest)."""
    known = [(pull.number, pull.created, {sha for _, sha in _heads(pull)}) for pull in task.pulls]
    known += [(other.number, other.created, set()) for other in task.outside]
    found = [item for item in known if item[1] <= step.at]
    if step.number is not None:
        found = [item for item in found if item[0] == step.number]
    elif step.head is not None:
        found = [item for item in found if step.head in item[2]] or found
    newest = max(found, key=lambda item: item[1], default=None)
    return None if newest is None else newest[:2]


def _ones(tasks: Sequence[Task], until: datetime) -> list[_One]:
    """The pull requests of the tasks, each once: one that several tasks share belongs to the first with the mode."""
    found: dict[str, _One] = {}
    for task in sorted(tasks, key=lambda item: not item.mode):
        rows: dict[tuple[int, datetime], list[Step]] = {}
        for step in task.steps:
            meant = _meant(step, task) if step.at <= until else None
            if meant is not None:
                rows.setdefault(meant, []).append(step)
        for pull in task.pulls:
            if pull.created <= until and pull.name not in found:
                steps = tuple(rows.get((pull.number, pull.created), ()))
                own = _up_to(pull, until)
                found[pull.name] = _One(task.id, task.mode, own, steps, until, _heads(own))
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


def _named(steps: Sequence[Step], at: datetime) -> bool:
    """Whether the coordinator named a job or a reason of the pull request at `at`; a delivery changes neither."""
    named = False
    for step in steps:
        if step.at > at:
            break
        if not step.delivery:
            named = step.job is not None or (step.reason is not None and step.reason not in UNNAMED)
    return named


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
    return [
        (start, _seconds(start, stop))
        for start, stop in pairwise((begin, *sorted(between), end))
        if stop - start > WAIT and not (one.mode and _named(one.steps, start))
    ]


def _at_head(one: _One, at: datetime) -> str:
    """The newest head at `at`."""
    return next((sha for arrived, sha in reversed(one.heads) if arrived <= at), one.heads[0][1])


Finding = tuple[str, str, int, datetime]
"""What was done more than once, for which head, how often and when last."""


def _repeated(what: Iterable[tuple[str, str, datetime]]) -> Iterator[Finding]:
    found: dict[tuple[str, str], list[datetime]] = {}
    for kind, head, at in what:
        found.setdefault((kind, head), []).append(at)
    yield from ((kind, head, len(times), max(times)) for (kind, head), times in found.items() if len(times) > 1)


def _reviews_once(one: _One) -> Iterator[tuple[str, str, datetime]]:
    """The reviews that count: a record and the comment that shows it are one."""
    records = {(review.run, review.head) for review in one.pull.reviews if review.record}
    for review in one.pull.reviews:
        if review.record or (review.run, review.head) not in records:
            yield f"review_{review.run}", review.head, review.at


def _review_sessions(one: _One) -> Iterator[Finding]:
    """The heads with more review sessions than reviews that came of them, once nothing of the head can still run."""
    given = Counter(head for _, head, _ in _reviews_once(one))
    started: dict[str, list[datetime]] = {}
    for at in one.pull.review_sessions:
        started.setdefault(_at_head(one, at), []).append(at)
    over = one.pull.merged is not None or one.pull.closed is not None
    for head, times in started.items():
        if (over or head != one.heads[-1][1]) and len(times) > max(1, given[head]):
            yield "review_session", head, len(times), max(times)


def _jobs(one: _One) -> list[Step]:
    """The rows that order a job: a row with a reason repeats what an earlier one ordered."""
    return [step for step in one.steps if step.job is not None and step.reason is None]


def _doubled(one: _One) -> list[Finding]:
    """More than one job, review, start of checks or merge for the same head and kind."""
    pull = one.pull
    jobs = ((f"job_{step.job}", step.head, step.at) for step in _jobs(one) if step.head is not None)
    ordered = {start.head for start in pull.starts if start.ordered}  # an order names its checks, a run only its file
    starts = [start for start in pull.starts if start.ordered or start.head not in ordered]
    merges = (("merge", _at_head(one, change.at), change.at) for change in pull.changes if change.kind == "merged")
    return [
        *_repeated(jobs),
        *_repeated(_reviews_once(one)),
        *_review_sessions(one),
        *_repeated((f"start_{start.what}", start.head, start.at) for start in starts),
        *_repeated(merges),
    ]


def _clean(one: _One, run: int) -> bool:
    """The merged head has a clean review of the run, its own or one carried over to it."""
    own = [review for review in one.pull.reviews if review.run == run and review.head == one.pull.head]
    return run in one.pull.carried or (bool(own) and own[-1].result == "no_defect")


def _checked(one: _One, merged: datetime) -> bool:
    """The merged head had checks, and none of those begun before the merge was red or unfinished then."""
    begun = [
        check
        for check in one.pull.checks
        if check.head == one.pull.head and (check.started is None or check.started <= merged)
    ]
    return bool(begun) and all(
        check.completed is not None and check.completed <= merged and check.conclusion not in RED for check in begun
    )


def _skipped(one: _One) -> list[str]:
    """What the merge of the pull request lacked. A release has rules of its own and is left out."""
    merged = one.pull.merged
    if merged is None or one.pull.release:
        return []
    held = {"review_1": _clean(one, 1), "review_2": _clean(one, 2), "checks": _checked(one, merged)}
    return [name for name, there in held.items() if not there]


def _follows(step: Step) -> bool:
    """Whether the row says that a job went on: one that repeats a job with a reason (nobody took it, a session was
    started for it) does not, nor one that says that a start is late or that no reason is known."""
    return step.reason is None or (step.job is None and step.reason not in UNNAMED)


def _lost(one: _One) -> list[Step]:
    """The jobs nothing followed (`LOST`, `_follows`)."""
    found = []
    for step in _jobs(one):
        late = step.at + LOST
        followed = any(step.at < other.at <= late and _follows(other) for other in one.steps)
        if not followed and one.end >= late and step.head in (None, _at_head(one, late)):
            found.append(step)
    return found


def _together(ones: Sequence[_One]) -> int:
    """The most jobs that ran at the same time: a job runs until the next step or job of its pull request."""
    moves: list[tuple[datetime, int]] = []
    for one in ones:
        ordered = [step for step in one.steps if not step.delivery and step.reason is None]
        for step, after in pairwise((*ordered, None)):
            end = one.end if after is None else after.at
            if step is not None and step.job is not None and end > step.at:
                moves += [(step.at, 1), (end, -1)]
    running = most = 0
    for _, move in sorted(moves):  # at the same time an end comes before a start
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


def _times(values: Sequence[int], *, why: str, left: int) -> dict[str, Any]:
    """The figure of a duration: without one it is not measured, and why."""
    return _figure(len(values), values, left=left) if values else _figure(None, why=why, left=left)


def _durations(ones: Sequence[_One], none: str | None, cut: int) -> dict[str, Any]:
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
        "review_start": _times(begun, why=none or (NOT_STORED if unknown else NO_REVIEW), left=cut + unknown),
        "merge": _times(merged, why=none or (NO_REVIEW if done else NO_MERGE), left=cut),
        "fix_merge": _times(fixed, why=none or NO_MERGE, left=cut),
    }


def _of_steps(ones: Sequence[_One], none: str | None, cut: int) -> dict[str, Any]:
    """Waits, doubled, skipped and lost steps."""
    waits = [seconds for one in ones for _, seconds in _waits(one)]
    led = [one for one in ones if one.mode]
    ended = [one for one in ones if one.pull.merged is not None and not one.pull.release]
    unmerged = none or (NO_MERGE if not ended else None)
    unled = none or (NO_MODE if not led else None)
    return {
        "waits": _figure(None if none else len(waits), waits, why=none, left=cut),
        "doubled": _figure(None if none else sum(len(_doubled(one)) for one in ones), why=none, left=cut),
        "skipped": _figure(None if unmerged else sum(bool(_skipped(one)) for one in ended), why=unmerged, left=cut),
        "lost": _figure(None if unled else sum(len(_lost(one)) for one in led), why=unled, left=cut),
    }


def _of_tasks(tasks: Sequence[Task], ones: Sequence[_One], until: datetime) -> dict[str, Any]:
    """Jobs, sessions, prompts and the waits for GitHub's budget."""
    led = [task for task in tasks if task.mode]
    jobs = sum(len(_jobs(one)) for one in ones if one.mode)
    told = sum(step.reason == "undelivered" and step.at <= until for task in led for step in task.steps)
    why = None if led else NO_MODE
    prompts = {task.id: task.turns + sum(step.mid for step in task.steps if step.at <= until) for task in tasks}
    made = {task.id: sum(pull.created <= until for pull in task.pulls) for task in tasks}
    working = [task.id for task in tasks if made[task.id]]
    waits = [wait for task in tasks for wait in task.waits]
    together = _figure(jobs if led else None, why=why)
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
        "github_waits": {
            **_figure(sum(held for held, _ in waits)),
            "max": max((seconds for _, seconds in waits), default=None),
        },
    }


def _group(tasks: Sequence[Task], until: datetime) -> tuple[dict[str, Any], list[_One]]:
    """The figures of the tasks together, and the pull requests they counted."""
    every = _ones(tasks, until)
    ones = [one for one in every if not one.pull.cut]
    cut = len(every) - len(ones)
    none = None if ones else CUT if cut else NO_PULL
    figures = {**_durations(ones, none, cut), **_of_steps(ones, none, cut), **_of_tasks(tasks, ones, until)}
    return {"tasks": len(tasks), "pulls": len(every), "figures": figures}, ones


def _item(one: _One, kind: str, at: datetime, **more: Any) -> dict[str, Any]:
    blank: dict[str, Any] = {"what": None, "seconds": None, "head": None, "count": None, "missing": []}
    return {"kind": kind, "task": one.task, "pull": one.pull.name, "at": format_time(at), **blank, **more}


def _items(ones: Sequence[_One]) -> list[dict[str, Any]]:
    """Every finding by itself: the skipped, doubled and lost steps, then the waits, the longest first."""
    skipped = [
        _item(one, "skipped", one.pull.merged, what="merge", head=one.pull.head, missing=missing)
        for one in ones
        if (missing := _skipped(one)) and one.pull.merged is not None
    ]
    doubled = [
        _item(one, "doubled", at, what=what, head=head, count=count)
        for one in ones
        for what, head, count, at in _doubled(one)
    ]
    lost = [
        _item(one, "lost", step.at, what=f"job_{step.job}", head=step.head)
        for one in ones
        if one.mode
        for step in _lost(one)
    ]
    waits = sorted(((seconds, at, one) for one in ones for at, seconds in _waits(one)), key=lambda wait: -wait[0])
    return [*skipped, *doubled, *lost, *(_item(one, "wait", at, seconds=seconds) for seconds, at, one in waits)]


def not_stored() -> dict[str, Any]:
    """The figure of a value the hub does not keep."""
    return _figure(None, why=NOT_STORED)


def hub_waits(count: int, longest: int | None) -> dict[str, Any]:
    """The figure of the hub's own waits for GitHub's budget; `longest` in seconds, None without one."""
    return {**_figure(count), "max": longest}


def compute(tasks: Sequence[Task], until: datetime, hub: Mapping[str, Any]) -> dict[str, Any]:
    """The figures of `tasks` (module docstring) up to `until`, the end of the period or the present if that is
    earlier, beside those of the hub's load (`hub`), which are of no task."""
    split = {"mode": [task for task in tasks if task.mode], "no_mode": [task for task in tasks if not task.mode]}
    total, ones = _group(tasks, until)
    items = _items(ones)
    alone = [
        {
            "task": task.id,
            "mode": task.mode,
            "outside": len(task.outside),
            "cut": sorted({*task.cut, *(["pulls"] if any(pull.cut for pull in task.pulls) else [])}),
            **{name: value for name, value in _group([task], until)[0].items() if name != "tasks"},
        }
        for task in tasks
    ]
    return {
        "tasks": alone,
        "all": total,
        **{name: _group(part, until)[0] if part else None for name, part in split.items()},
        "items": items[:ITEMS_SHOWN],
        "items_left_out": max(0, len(items) - ITEMS_SHOWN),
        "hub": dict(hub),
    }
