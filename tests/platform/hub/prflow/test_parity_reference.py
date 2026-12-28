"""U-HUB-prflow parity (reference): the comparison against a judge that knows the truth (`agent_hub.prflow.parity`,
ADR-1661 section 6 step 3).

The simulation (`test_parity_simulation.py`) plays the planner and a path that decide the same. Here each world is small
and may go wrong: a write leaves out a run, a job comes before its state, nobody follows, or the planner records none.
`Told` keeps beside the rows of the hub what really happened and why, and from that alone, never from the rows, says of
each intent and of each step without one which results are right (`intents`, `steps`). So nothing here repeats a rule of
the comparison: where it disagrees with the truth, one of the two is wrong.

- A write of the hub is recorded, and claimed up to ten minutes later; what it does is decided at the claim (`live`). In
  between the head is left and returned to, the pull request closed and reopened, runs begin and end.
- A run may belong to somebody the rows do not name: then the truth still knows it, and only an agreement the rows prove
  is right.
- A coordinator decides anew about once every two minutes. While it drives the pull request and names no reason that
  forbids the order, it owes it, whoever drove the pull request before; while nobody drives it, nobody owes anything.
- A start of the light checks is the hub's or somebody else's. What somebody else starts gives the hub no permission it
  lacks, so a start GitHub refused the hub stays a difference until the hub itself starts them.
- Whether the hub leads is a setting an admin changes at any moment. The truth knows it for every second; the rows show
  only what a hub that leads writes.
- The rows of a coordinator are read as the job reads them (`Kept`): a new job, its delivery without a row, the reason
  after it, a row that tells of it again. The truth knows for which head and when the job was really given.
- GitHub may have done something long before the hub saw it, and the mirror may have missed a delivery: what a run or a
  merge was is asked for the time it happened, and what no row proves is never judged.
- The mirror may lack when a run was made and an attempt before one it keeps (`hide`), and may deliver a run only after
  a day was compared for the first time (`compared_twice`). Then every case may stay without a verdict, but none may
  have a wrong one, nor one that only some of the ways hold in which the hidden part can have been (`completed`).
- A result the rows cannot tell from the truth is allowed as well, each time with the reason beside it; an agreement
  never is where the truth knows the rows show the difference.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any
from uuid import UUID

import pytest

from agent_hub.prflow import parity, parity_led, parity_store, plan
from agent_hub.prflow import runs as own_runs
from agent_hub.prflow.parity import Change, History, Intent, Review, Run
from agent_hub.prflow.parity_waits import ALWAYS, Drive, Led, Standing
from agent_hub.prflow.runs import RED

AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
A, B = "a" * 40, "b" * 40
FILES = tuple(f".github/workflows/{name}.yml" for name in ("one", "two", "three"))
APP = "invented-app[bot]"
HOUR, PASS, CLOCKS = 3600, 60, 60
"""In seconds: how long an intent can run, a pass of the planner, and how far two clocks may lie apart."""
SWEEP, STEP = 120, 10
"""In seconds: a pass of the coordinator, and how exactly `coordinators` says when something happened."""
YES, WHY, NO, OPEN = parity.AGREE, parity.EXPLAINED_RESULT, parity.UNEXPLAINED, parity.NOT_JUDGED_RESULT
WORLDS = 10_000
"""The worlds of each family: so many that each rule the second review of #3542 found broken shows in some of them."""
HIDDEN = 2_000
"""The worlds of each family of which the mirror lacks something, each with `WAYS` in which that can have been."""
WAYS = 3


def _at(seconds: float) -> datetime:
    return AT + timedelta(seconds=seconds)


class Kept:
    """The rows of one task's coordinator, as the statements of the job find them."""

    def __init__(
        self,
        rows: Sequence[tuple[int, str, str | None, str | None, str | None]],
        holders: Mapping[int, Set[str]] = MappingProxyType({7: frozenset()}),
        handed: int | None = None,
        *,
        elsewhere: Mapping[int, Set[str]] = MappingProxyType({}),
        named: int | None = None,
        moves: Mapping[tuple[UUID, int], Sequence[tuple[datetime | None, bool]]] = MappingProxyType({}),
        linked: Mapping[tuple[UUID, int], datetime] = MappingProxyType({}),
    ) -> None:
        """`holders`: the pull requests of the task in the repository `UUID(int=1)` with the heads each had, `handed`:
        the one it handed back before the last of the `rows`, `elsewhere`: those in the repository `UUID(int=9)`,
        `named`: the number the last row names, `moves`: when one of them came to its head or left it, `linked`: when
        the task was linked to one of them, else long before."""
        self.moves, self.linked = moves, linked
        self.rows, self.found = sorted(rows, key=lambda row: row[0]), list[Any]()
        self.holders, self.handed, self.named = {UUID(int=1): holders, UUID(int=9): elsewhere}, handed, named

    def execute(self, statement: str, params: Sequence[Any]) -> Kept:
        if statement == parity_store.LINKS:
            every = [(repo, n) for repo, held in self.holders.items() for n in held]
            self.found = [(n, self.linked.get((repo, n), _at(-(10**6))), repo, None) for repo, n in every]
        elif statement == parity_store.STOPS:
            self.found = [(_at(at),) for at, step, *_ in self.rows if step == "off"]
        elif statement == parity_store.NEWEST_HEADS:
            repo, numbers, _ = params
            still = [n for n in numbers if (None, True) in self.moves.get((repo, n), ((None, True),))]
            self.found = [(n, sha, None, None) for n in still for sha in sorted(self.holders[repo][n])]
        elif statement == parity_store.HOLDERS:
            repo, numbers = params[3], params[0]
            held = [(n, sha, *move) for n in numbers for sha in self.holders[repo][n] for move in self._moved(repo, n)]
            self.found = [
                (n, at, UUID(int=k), None if came else sha, sha if came else None)
                for k, (n, sha, at, came) in enumerate(held, 1)
            ]
        else:
            assert statement == parity_store.JOBS
            kept: list[tuple[Any, ...]] = [(*row, None) for row in self.rows[:-1]]
            kept.append((*self.rows[-1], self.named))
            if self.handed is not None:
                kept.insert(-1, (self.rows[-1][0] - 1, "handed_back", None, None, None, self.handed))
            told = [(n, _at(row[0]), "coordinator", *row[1:]) for n, row in enumerate(kept, 1)]
            self.found = [row for row in reversed(told) if row[3] != "off" and -row[0] > params[0]]
        return self

    def _moved(self, repo: UUID, number: int) -> list[tuple[datetime, bool]]:
        return [(at, came) for at, came in self.moves.get((repo, number), ()) if at is not None]

    def fetchall(self) -> list[Any]:
        return self.found

    def __iter__(self) -> Iterator[Any]:
        return iter(self.found)


@dataclass
class Try:
    """One attempt of a run as it really was: `mine` says whether it is the pull request's own, `known` what the rows
    say of that."""

    ident: int
    file: str
    began: int
    ended: int
    conclusion: str
    mine: bool = True
    known: bool | None = True
    attempt: int = 1
    dispatched: bool | None = False
    started: int = 0
    """When this attempt began; the rows keep `began`, the begin of its first one, for all."""
    missed: bool = False
    """The mirror did not apply the delivery of its end."""
    dated: bool = True
    """The mirror keeps its begin."""

    def goes(self, at: int) -> bool:
        return self.started <= at < self.ended


@dataclass
class Told:
    """A world: the rows the hub keeps of it, and what is right to say of them. Times are seconds from `AT`."""

    chance: random.Random
    kinds: tuple[str, ...] = ()
    planned: list[Intent] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    reviews: list[Review] = field(default_factory=list)
    jobs: list[tuple[str, str, datetime]] = field(default_factory=list)
    tries: list[Try] = field(default_factory=list)
    light: tuple[str, ...] = FILES
    away: list[tuple[int, int, str]] = field(default_factory=list)
    """The times the pull request was not open at the head: from when until when, and by what."""
    person_end: int | None = None
    earlier_ends: list[int | None] = field(default_factory=list)
    """When the wait for a person ended, and each earlier pull request its text names (None: it did not)."""
    platform: bool = False
    persons: bool = False
    origin: str | None = "auto_merge"
    merger: str | None = APP
    """The origin of the hub's own merge request, and whom GitHub names."""
    driven: bool = True
    """A coordinator drives the pull request."""
    drives: tuple[Drive, ...] = ()
    """What the coordinators of its tasks kept, where that is more than whether one drives it."""
    told: list[tuple[int, str, str | None, str | None, str | None]] = field(default_factory=list)
    """The rows of its one coordinator: when, the step, the reason, the job and its head."""
    led: Led = ALWAYS
    """When the hub led the workgroup of its task, as the job reads it."""
    merged_at: int | None = 0
    """When it was merged, where it was; the hub may have seen that later."""
    unsettled: bool = False
    """A delivery about the head was not applied, and the mirror says so."""
    head: str = A
    intents: dict[tuple[str, int], set[str]] = field(default_factory=dict)
    """The right results of each intent by its kind and record; none: it is judged with another one."""
    steps: dict[tuple[str, int], set[str]] = field(default_factory=dict)
    """The same of what happened without an intent."""
    loose: bool = False
    """What nobody planned may be a case of its own, whatever its result, but never an agreement."""

    # --- chance
    def odds(self, chance: float) -> bool:
        return self.chance.random() < chance

    def some(self, low: int, high: int) -> int:
        return self.chance.randint(low, high)

    # --- the rows
    def status(self, at: int, text: str, head: str = A) -> None:
        self.planned.append(Intent("status", head, _at(at), detail={"description": text}))

    def intent(  # noqa: PLR0917 - the columns of a recorded intent
        self,
        kind: str,
        at: int,
        right: Iterable[str],
        mode: str = "shadow",
        outcome: str = "",
        claimed: int | None = None,
        detail: Mapping[str, str] | None = None,
    ) -> None:
        outcomes = frozenset({outcome} - {""})
        since = None if claimed is None else _at(claimed)
        self.planned.append(Intent(kind, A, _at(at), mode, detail or {"cycle": "0"}, outcomes, since))
        self.intents[kind, at] = set(right)

    def change(self, kind: str, at: int, old: str | None = None, new: str | None = None) -> None:
        self.changes.append(Change(kind, _at(at), old, new))

    def job(self, kind: str, at: int) -> None:
        self.jobs.append((kind, A, _at(at)))

    # --- where the pull request is
    def leave(self, gone: int, back: int, how: str) -> None:
        self.away.append((gone, back, how))
        self.change(*(("head", gone, A, B) if how == "head" else ("closed", gone, "open", "closed")))
        if back < 10**6:
            self.change(*(("head", back, B, A) if how == "head" else ("reopened", back, "closed", "open")))
        elif how == "head":
            self.head = B

    def wander(self, low: int, high: int) -> None:
        """Up to two times away between `low` and `high`, most of them short."""
        at = low
        for _ in range(self.chance.choice((0, 1, 1, 2))):
            gone = at + self.some(5, 240)
            back = gone + self.some(5, self.chance.choice((40, 40, 300)))
            if back > high:
                return
            self.leave(gone, back, self.chance.choice(("head", "closed")))
            at = back

    def here(self, at: int) -> bool:
        return not any(gone <= at < back for gone, back, _ in self.away)

    def stay(self, at: int) -> int:
        """Which of its times at the head `at` is in."""
        return sum(back <= at for _, back, _ in self.away)

    def gone(self, at: int) -> int:
        """When the pull request next leaves the head; far away while it does not."""
        return min((gone for gone, _, _ in self.away if gone > at), default=10**6)

    def cycle(self, at: int) -> str:
        return str(sum(how == "closed" and back <= at for _, back, how in self.away))

    def lifted(self) -> tuple[tuple[str, datetime], ...]:
        ends = [] if self.person_end is None else [("waits_for", _at(self.person_end))]
        known = [end for end in self.earlier_ends if end is not None]
        if known and len(known) == len(self.earlier_ends):  # one that is still open holds the pull request
            ends.append(("earlier_open", _at(max(known))))
        return tuple(ends)

    def history(self) -> History:
        runs = tuple(
            Run(
                *(A, one.ident, one.attempt, one.file, "in_progress" if one.missed else "completed"),
                *(None if one.missed else one.conclusion, one.dispatched, _at(one.began) if one.dated else None),
                # never at the very time of an intent, whose case it is not
                _at(one.began if one.missed else one.ended - 0.5),
                rerunnable=one.known,
                cancellable=one.known,
            )
            for one in self.tries
        )
        jobs, drives = tuple(self.jobs), self.drives
        if self.told:
            read = parity_store._driven(
                Kept(self.told), (UUID(int=1), 7), UUID(int=2), (A, B), _at(-(10**6)), led=self.led
            )
            jobs, drives = read.jobs, (read,)
        return History(
            head=self.head,
            intents=tuple(self.planned),
            changes=tuple(sorted(self.changes, key=lambda change: change.at)),
            reviews=tuple(self.reviews),
            jobs=jobs,
            drives=drives or (Drive((Standing(parity.EVER, "observe" if self.driven else "handed_back"),)),),
            runs=None if self.platform else runs,
            light=() if self.platform else self.light,
            platform_runs=self.platform,
            person_retries=self.persons,
            actors=(),
            merged_by=self.merger,
            merged_at=None if self.merged_at is None else _at(self.merged_at),
            unsettled=frozenset({A} if self.unsettled else ()),
            requests=() if self.origin is None else ((self.origin, A),),
            lifted=self.lifted(),
        )


# --- the families


def starts(told: Told) -> None:
    """A start of the light checks, claimed after its record: `stale` where the pull request is away or in another open
    cycle then, and planned again once it is back."""
    told.kinds = parity.STARTS
    told.light = FILES[:2]
    told.reviews.append(Review(1, A, _at(-3000)))
    told.status(-3000, "light_missing")
    told.wander(0, 900)
    recorded, marked = 0, "false"
    ran: set[str] = set()  # what had a run of the pull request before: only a start of the records leaves it out
    if told.odds(0.3):
        early, since = told.chance.choice(told.light), told.some(-900, -200)
        ran.add(early)
        told.tries.append(Try(9, early, since, since + told.some(30, 1500), "success"))
    while recorded < 1200:
        at = recorded + told.some(1, 600)
        if marked == "false" and told.odds(0.3):
            marked = "true"  # the review records decide from now on: of an open cycle only the starts since then count
            for (_, before), right in told.intents.items():
                if told.cycle(before) == told.cycle(recorded):
                    right.clear()
        cycle = told.cycle(recorded)
        if told.here(at) and told.cycle(at) == told.cycle(recorded):
            files = [file for file in told.light if marked == "false" or file not in ran]
            whole = told.odds(0.85)
            files = files if whole else files[1:]
            began = [at + told.some(1, 20) for _ in files]
            for n, (file, since) in enumerate(zip(files, began, strict=True)):
                told.tries.append(Try(n + 1, file, since, since + 300, "success", dispatched=True))
            right = {YES} if whole else {NO} if files else {NO, WHY}  # what ended may explain that nothing followed
            # the clocks do not say at which time of the head a run began
            if told.gone(at) <= max(began, default=at) + CLOCKS:
                right, told.loose = {YES, WHY, NO, OPEN}, True
            known = {"cycle": cycle, "records": marked}
            told.intent("ci_dispatch", recorded, right, "live", "done", at, known)
            return
        told.intent("ci_dispatch", recorded, {WHY}, "live", "stale", None, {"cycle": cycle, "records": marked})
        while not told.here(at):
            at += PASS
        recorded = at + told.some(1, PASS)


def refusals(told: Told) -> None:
    """A start the hub gives again after attempts of which nothing was carried out, or that ended for good, until one is
    carried out, a person starts the checks or nobody does; the pull request may be closed in between, and the last one
    may be for another reason. Only a start of the hub's own of the same open cycle and reason shows that it may start
    what GitHub had refused it; what a person starts is of the refused attempt's case where there is one."""
    told.kinds, told.light = parity.STARTS, FILES[:2]
    told.reviews.append(Review(1, A, _at(-3000)))
    told.status(-3000, "light_missing")
    if told.odds(0.3):
        gone = told.some(100, 7000)
        told.leave(gone, gone + told.some(120, 600), "closed")
    tries, at, waits = told.some(1, 6), 0, 60
    failed: list[tuple[str, int, int, bool]] = []
    for _ in range(tries):
        at = _open_from(told, at)
        kind, sent = told.chance.choice(parity.STARTS), at + told.some(1, 30)
        outcome = told.chance.choice(("limited_github_403", "limited_github_429", "unsent_throttled", "github_422"))
        told.intent(kind, at, {NO}, "live", f"refused:{outcome}", sent, {"cycle": told.cycle(at), "records": "true"})
        failed.append((kind, at, sent, outcome != "github_422"))
        at, waits = sent + waits + told.some(0, PASS), min(2 * waits, 1800)
    how = told.chance.choice(("hub", "hub", "other reason", "person", "nobody"))
    if how == "nobody":
        return
    at = _open_from(told, at + (told.some(0, 5000) if told.odds(0.3) else 0))
    sent = at + told.some(1, 30)
    began = [sent + told.some(1, 20) for _ in told.light]
    for n, (file, since) in enumerate(zip(told.light, began, strict=True)):
        told.tries.append(Try(n + 1, file, since, since + 300, "success", dispatched=True))
    if how == "person":
        # in an open cycle without an attempt it is a step of its own
        told.loose = all(told.cycle(recorded) != told.cycle(at) for _, recorded, _, _ in failed)
        return
    detail = {"cycle": told.cycle(at), "records": "true"} | ({"reason": "time_limit"} if how != "hub" else {})
    told.intent("ci_recover", at, {YES}, "live", "done", sent, detail)
    for kind, recorded, _, repeats in failed:
        if told.cycle(recorded) != told.cycle(at) or how == "other reason":
            continue
        if repeats or sent <= recorded + HOUR:
            told.intents[kind, recorded] = {WHY}


def _open_from(told: Told, at: int) -> int:
    """The first time from `at` on at which the pull request is open for the next two minutes."""
    while not (told.here(at) and told.gone(at) > at + 2 * PASS):
        at += PASS
    return at


def _first_runs(told: Told) -> None:
    """The first attempts of up to three light runs; the first one is red before the planner records its re-run."""
    for n, file in enumerate(FILES[: told.some(1, 3)]):
        began = told.some(-900, -200) if n == 0 else told.some(-900, 400)
        ended = told.some(began + 30, -5) if n == 0 else began + told.some(30, 900)
        conclusion = told.chance.choice(("failure", "timed_out")) if n == 0 or told.odds(0.6) else "success"
        mine, known = told.chance.choice(((True, True),) * 6 + ((False, False), (True, None), (False, None)))
        told.tries.append(Try(n + 1, file, began, ended, conclusion, mine, known, started=began))
    told.light = tuple(one.file for one in told.tries)


def reruns(told: Told) -> None:
    """A re-run of the red runs, by the hub at its claim or by a session some time later. Either waits while a run of
    the pull request goes, but some sessions do not; either may leave one out."""
    told.kinds = ("ci_rerun",)
    told.reviews.append(Review(1, A, _at(-3000)))
    _first_runs(told)
    told.status(0, "light_failed")
    if told.odds(0.25):
        told.leave(told.some(60, 4000), 10**6, "head")
    left, hub = told.gone(0), told.odds(0.5)
    waits = hub or told.odds(0.6)
    at = told.some(1, 600)
    own = [one for one in told.tries if one.mine]
    while waits and any(one.goes(at) for one in own):
        at += 30
    told.driven = hub or told.odds(0.7)
    acts = at < left and (hub or told.odds(0.8 if told.driven else 0.2))
    red = [one for one in own if one.conclusion in RED]
    # what the hub selects at its claim; a session is asked for what was there when the planner recorded the step
    # and ended before the pull request left the head
    asked = [one for one in red if (one.ended <= at if hub else one.began <= 0 and one.ended < left)]
    chosen = [one for one in red if one.ended <= at] if acts else []
    if len(chosen) > 1 and told.odds(0.15):
        chosen.remove(told.chance.choice(chosen))
    for one in chosen:
        ended = at + told.some(15, 900)
        end = told.chance.choice(("success", "failure", "cancelled", "timed_out"))
        told.tries.append(
            Try(one.ident, one.file, one.began, ended, end, one.mine, one.known, 2, one.dispatched, at + 2)
        )
    if hub and not acts:
        told.intent("ci_rerun", 0, {WHY}, "live", "stale")
    elif hub:
        told.intent("ci_rerun", 0, _reran(told, asked, chosen, left), "live", "done", at)
    else:
        right = _reran(told, asked, chosen, left)
        if any(one.known and 0 < one.began <= at and one not in chosen for one in red):
            right |= {NO, OPEN}  # it began after the record, and nobody knows whether the session saw it
        younger = [one for one in chosen if one.began > 0]
        if younger:  # nobody asked the session for a run that began after the record: it is a step of its own
            told.loose = True
            if not [one for one in asked if one.known is not False]:
                right = {WHY, OPEN, *(right if any(one.began <= CLOCKS for one in younger) else ())}
        told.intent("ci_rerun", 0, right)


def _reran(told: Told, asked: Sequence[Try], chosen: Sequence[Try], left: int) -> set[str]:
    """What is right to say of a re-run asked for the runs `asked` that took those `chosen`."""
    unsure = any(one.known is None for one in told.tries if one.conclusion in RED)
    late = any(one.ended >= left for one in told.tries if one.attempt == 2)
    if not chosen:
        nobody = not [one for one in asked if one.known is not False]
        missed = NO if told.driven else OPEN  # no coordinator drove it: nobody decided the step
        return {missed, *((WHY,) if left <= HOUR or nobody else ()), *((OPEN, WHY) if unsure else ())}
    if [one for one in asked if one not in chosen]:
        doubt = unsure or late or left <= HOUR
        return {NO, *(() if told.driven else (OPEN,)), *((OPEN, WHY) if doubt else ())}
    # no agreement where no row proves that one of them is the pull request's; and the rows keep the end of an attempt
    # alone, so one that ended after the departure may have begun after it
    known = any(one.known for one in chosen)
    return {YES if known else OPEN, *((OPEN,) if unsure else ()), *((OPEN, WHY) if late else ())}


def cancels(told: Told) -> None:
    """A cancel of the runs of a head the pull request left. A run that ended by itself may be re-run by a person, who
    may cancel that second attempt later: that end is not the hub's."""
    told.kinds = ("ci_cancel",)
    told.loose = True
    left = -told.some(5, 60)
    back = told.some(20, 900) if told.odds(0.25) else 10**6
    told.status(-3000, "light_pending")
    told.status(left + 1, "review1_missing", B)
    told.leave(left, back, "head")
    hub, acts, at = told.odds(0.5), told.odds(0.8), told.some(1, 600)
    if back <= at:
        acts = False
    sent = at if hub and acts else 0
    cancelled: list[Try] = []
    for n in range(told.some(1, 2)):
        found = _attempts(told, n, left)
        for one in list(found):
            if acts and one.goes(at) and one.mine and one.dispatched is False:
                one.ended, one.conclusion = min(one.ended, at + told.some(2, 30)), "cancelled"
                cancelled.append(one)
                found = [two for two in found if two.attempt <= one.attempt]
        told.tries += found
    if hub and not acts:
        told.intent("ci_cancel", 0, {WHY} if back <= at else {WHY, NO, OPEN}, "live", "stale")
        return
    right = _ended(told, cancelled, sent, back) if cancelled else _went(told, sent, back)
    if cancelled and not hub and any(one.goes(0) and one.mine and CLOCKS < one.ended <= at for one in told.tries):
        right |= {NO, OPEN}  # the session came so late that one of the runs the planner named had ended by itself
    second = {one.ident for one in told.tries if one.attempt == 2 and one not in cancelled}
    if any(one.attempt == 1 and one.ended <= sent + CLOCKS and one.ident in second for one in told.tries):
        right |= {YES, OPEN, WHY, NO}  # a person's cancel of an attempt that may have gone then looks like the hub's
    told.intent("ci_cancel", 0, right, *(("live", "done", at) if hub else ()))


def _attempts(told: Told, n: int, left: int) -> list[Try]:
    """The first attempt of a run of the head and now and then a second one, as they end by themselves."""
    began = told.some(-900, left - 1)
    mine, known = told.chance.choice(((True, True),) * 6 + ((False, False), (True, None), (False, None)))
    dispatched = told.chance.choice((False,) * 6 + (True, None))
    ended = told.some(max(began + 30, left - 200), 900)
    found = [Try(n + 1, FILES[n], began, ended, "success", mine, known, 1, dispatched, began)]
    if told.odds(0.5):
        since = ended + told.some(5, 60)
        end, ended = told.chance.choice(("success", "failure", "cancelled")), since + told.some(30, 900)
        found.append(Try(n + 1, FILES[n], began, ended, end, mine, known, 2, dispatched, since))
    return found


def _ended(told: Told, cancelled: Sequence[Try], sent: int, back: int) -> set[str]:
    """What is right to say of a cancel that ended the runs `cancelled`."""
    right = {YES} if any(one.known for one in cancelled) else {OPEN}
    unsure = any(one.known is None or one.dispatched is None for one in told.tries)
    second = any(one.attempt == 2 and one.started > sent - CLOCKS for one in cancelled)
    # back at the head so soon, or an attempt that began after the planner's record: no row says who cancelled it
    return right | ({OPEN, WHY, NO} if unsure or second or back <= 600 + CLOCKS + PASS else set())


def _went(told: Told, sent: int, back: int) -> set[str]:
    """What is right to say of a cancel that ended none."""
    went = [one for one in told.tries if one.goes(sent) and one.known and one.dispatched is False]
    unsure = any(one.known is None or one.dispatched is None for one in told.tries)
    long = any(one.ended > sent + PASS + CLOCKS for one in went)
    return {NO, OPEN} if long and back == 10**6 and not unsure else {WHY, OPEN, NO}


def readies(told: Told) -> None:
    """The planner's record of a Ready and the hub's own one of the same head, claimed after its record: one transition
    only while the pull request stays open at the head between the record of the planner and the claim. One that does
    not hold any more at its claim is stale, also at the head, and the planner may record the step again after it: that
    is a step nobody carried out."""
    told.kinds = ("ready",)
    before = -told.some(5, 6000)
    told.status(before, "ready_allowed")
    if before < -700 and told.odds(0.3):
        gone = told.some(before + 10, -400)
        told.leave(gone, gone + told.some(5, 300), told.chance.choice(("head", "closed")))
    told.wander(0, 900)
    at = told.some(1, 600)
    done = told.here(at) and not told.odds(0.2)
    stale = at if told.odds(0.5) else None
    if done:
        told.intent("ready", 0, {YES}, "hub", "done", at)
        told.change("draft", at + told.some(1, 10), "true", "false")
        for again in sorted({at + told.some(2, 15) for _ in range(told.chance.choice((0, 0, 1, 2)))}):
            if told.here(again) and told.stay(again) == told.stay(at):  # the session asks once more for the same
                told.intent("ready", again - 1, (), "hub", "done", again)
    else:
        told.intent("ready", 0, {WHY}, "hub", "stale", stale)
        if told.odds(0.6):
            later = at + told.some(1, 300)
            while not told.here(later):
                later += PASS
            told.intent("ready", later, {WHY} if told.gone(later) - later <= HOUR else {NO})
    left = told.gone(before)
    sent = at if done else stale or 0
    # a write that was lost stands for no record whose hour had passed: nobody carried that one out
    if told.stay(before) == told.stay(sent) and (done or sent - before <= HOUR):
        told.intent("ready", before, ())
    else:
        told.intent("ready", before, {WHY} if left - before <= HOUR else {NO})
    if done and told.gone(at) <= at + 10 + CLOCKS:  # the kept change may name the next head
        told.loose = True
        told.intents = {key: {YES, WHY, NO, OPEN} for key in told.intents if told.intents[key]}


def holds(told: Told) -> None:
    """A merge of the hub's without an intent while the pull request waits for a person, for earlier pull requests or
    for both. Only the end of what the planner named last can have given it a pass it did not see yet."""
    told.kinds = ("merge_request",)
    told.reviews.append(Review(1, A, _at(-9000)))
    told.light = FILES[:1]
    told.tries.append(Try(1, FILES[0], -8900, -8000, "success"))

    def end() -> int | None:
        return told.chance.choice((None, -told.some(1, 200), -told.some(200, 5000), told.some(1, 500)))

    person = told.odds(0.7)
    told.person_end = end() if person else None
    told.earlier_ends = [end() for _ in range(told.some(0 if person else 1, 2))]

    def held(at: int) -> str:
        if person and (told.person_end is None or told.person_end > at):
            return "waits_for"
        return "earlier_open" if any(e is None or e > at for e in told.earlier_ends) else "merge_allowed"

    since, text = -7200 + told.some(0, PASS), ""
    for at in range(since, 0, PASS):
        if held(at) != text:
            text = held(at)
            told.status(at, text)
    ends = [told.person_end] if text == "waits_for" else told.earlier_ends if text == "earlier_open" else []
    known = [e for e in ends if e is not None and e <= 0]
    lately = len(known) == len(ends) and max(known, default=0) > -2 * PASS and bool(ends)
    # the planner named another hold since: it saw a pass of the new one only when it began long enough ago
    newest = max(int((i.recorded - AT).total_seconds()) for i in told.planned)
    told.steps["merge_request", 0] = {NO, OPEN} if lately or newest > -2 * PASS else {NO}
    told.change("merged", 0, "open", "merged")


def merges(told: Told) -> None:
    """A merge by the hub, by a person's order, by a person on GitHub or by nobody the rows name, with the hub's own
    intent or without one, of a head whose light checks are green, red, still going or never ran. A merge of a head
    that was not green is a difference whoever did it, on the day of the merge, also where the intent is of a day
    before; of the others only the hub's own can say something of the hand-over. The hub may see it hours after it
    happened, and may have missed the end of a run: then nobody knows what the head showed."""
    told.kinds = ("merge_request",)
    told.reviews.append(Review(1, A, _at(-9000)))
    told.status(-7000, "merge_allowed")
    told.light = FILES[:2]
    lights = {_light_of(told, n, file) for n, file in enumerate(told.light)}
    told.origin, told.merger = told.chance.choice(
        (("auto_merge", APP), ("coordinator", APP), ("merge_order", APP), ("api", APP), (None, "dev-one"), (None, None))
    )
    hub = told.origin in ("auto_merge", "coordinator")
    known = {WHY} if told.origin or told.merger else {OPEN}
    seen = told.chance.choice((0, 0, told.some(1, 60), told.some(60, 3 * HOUR)))
    told.change("merged", seen, "open", "merged")
    if told.odds(0.2):
        told.unsettled = True
        for one in told.tries:
            one.missed = told.odds(0.5)
        lights = {"unknown"}
    fit = lights == {"green"}
    wrong = "not green" in lights
    planned = told.odds(0.6)
    if planned:
        # up to two days before: that day was compared before the merge
        recorded = -told.some(1, told.chance.choice((6000, 48 * HOUR)))
        if recorded < -7000:
            told.status(recorded, "merge_allowed")
        told.intent("merge_request", recorded, {YES} if fit and hub else known if fit else {OPEN})
    if wrong:
        told.steps["merge_request", seen] = {NO}
    elif not planned:
        # so soon after the last check no pass of the planner may have seen the head green
        lately = any(-2 * PASS < one.ended <= 0 for one in told.tries)
        told.steps["merge_request", seen] = {OPEN} if not fit else {NO, *((OPEN,) if lately else ())} if hub else known


def _light_of(told: Told, n: int, file: str) -> str:
    """The runs of a light workflow of a head merged at 0, and what it was then: `green`, `not green`, or `unknown`
    where the rows cannot tell it: the clocks lie apart, a further attempt went whose begin nobody keeps, or the mirror
    lacks when one of two runs was made."""
    hows = ("red", "going", "never", "again", "regreen", "twins", "twins", "undated", "undated")
    how = told.chance.choice(("green",) * 6 + hows)
    ended = told.some(1, 900) if how == "going" else -told.some(100, 6000)
    if how == "never":
        return "not green"
    if how == "undated":
        return _undated(told, n, file)
    if how == "twins":  # made in one second: the one with the higher ID decides, whatever attempt the other one is at
        older, newer = told.odds(0.5), told.odds(0.5)
        attempt = told.some(1, 3)
        ends = [-told.some(100, 6000) for _ in range(attempt + 1)]
        for number, end in enumerate(sorted(ends[1:]), 1):
            good = older if number == attempt else not older
            told.tries.append(
                Try(n + 1, file, -7000, end, "success" if good else "failure", attempt=number, started=end - 20)
            )
        told.tries.append(Try(n + 11, file, -7000, ends[0], "success" if newer else "failure", started=-7000))
        told.chance.shuffle(told.tries)
        return "green" if newer else "not green"
    red = how in ("red", "again")
    told.tries.append(Try(n + 1, file, -7000, ended, "failure" if red else "success", started=-7000))
    if how == "again":
        told.tries.append(Try(n + 1, file, -7000, min(ended + 30, -70), "success", attempt=2))
    if how == "regreen":
        told.tries.append(Try(n + 1, file, -7000, told.some(1, 900), "success", attempt=2))
    if how == "going":
        return "unknown" if ended <= CLOCKS else "not green"
    return "not green" if red and how != "again" else "unknown" if how == "regreen" else "green"


def _undated(told: Told, n: int, file: str) -> str:
    """Two runs of a light workflow in either order, both ended long before the merge; of one the mirror lacks when it
    was made. The one made last decides, and only an end before the other one was made tells which that is."""
    began = [told.some(-6500, -400) for _ in range(2)]
    ends = [told.some(since + 1, -130) for since in began]
    good = [told.odds(0.5), told.odds(0.5)]
    for run in range(2):
        told.tries.append(
            Try(n + 1 + 10 * run, file, began[run], ends[run], "success" if good[run] else "failure", dated=run == 0)
        )
    if good[0] == good[1] or ends[1] <= began[0]:
        return "green" if good[0] else "not green"
    return "unknown"


def fixes(told: Told) -> None:
    """A red light check: the one re-run of the hub or of a session and the fix after its wait, or, where the retries
    are a person's, the fix at once. When the checks are green again the rows of the heavy runs are missing, whose fix
    is another step. The planner may record nothing, and nobody may follow."""
    told.kinds = ("fix_checks",)
    told.light, told.persons = FILES[:1], told.odds(0.5)
    told.reviews.append(Review(1, A, _at(-20000)))
    red = -told.some(9000, 12000)
    told.tries.append(Try(1, FILES[0], red - 600, red, "failure", started=red - 600))
    seen = red + told.some(1, PASS)
    told.status(seen, "light_failed")
    green = told.odds(0.6)
    if told.persons:
        due, sent = red, red + told.some(1500, 5000)
    else:
        hub = told.odds(0.6)
        sent = seen + (told.some(1, 600) if hub else 0)
        told.intent("ci_rerun", seen, {YES}, *(("live", "done", sent) if hub else ()))
        due = sent + plan.RERUN_WAIT_SECONDS
    ended = sent + told.some(20, 700)
    told.tries.append(Try(1, FILES[0], red - 600, ended, "success" if green else "failure", attempt=2))
    if told.persons or not green:
        _fix(told, max(due, seen - PASS), sent if told.persons else 10**6, "light_failed")
    if green:
        shown = ended + told.some(1, PASS)
        told.status(shown, plan.HEAVY_ROWS)
        _fix(told, shown, 10**6, plan.HEAVY_ROWS)
    last = max([(at - AT).total_seconds() for at in (*(j[2] for j in told.jobs), *(i.recorded for i in told.planned))])
    left = int(last) + told.some(1, 1500) if told.odds(0.5) else 0
    told.leave(left, 10**6, told.chance.choice(("head", "closed")))
    for (kind, at), right in told.intents.items():
        if kind == "fix_checks" and right != {YES} and left - at <= HOUR:
            right.add(WHY)


def _fix(told: Told, since: int, until: int, text: str) -> None:
    """The fix of a state the planner sees from `since` on: its record in the next pass, and the job after it."""
    recorded, given = since + told.some(1, PASS), told.odds(0.8)
    planned = told.odds(0.6)
    job = recorded + told.some(5, 1200)
    if text == plan.HEAVY_ROWS:
        recorded = since  # the status and the step are of one pass
    if given:
        told.job("fix_checks", job)
    if planned:
        # nobody gave it: explained only where the checks were green again within the hour
        right = {YES} if given else {NO, *((WHY,) if until < 10**6 else ())}
        told.intent("fix_checks", recorded, right)
    elif given:
        told.steps["fix_checks", job] = {NO} if job >= recorded + 2 * PASS else {NO, OPEN}


def reviews(told: Told) -> None:
    """A Review 2 after the clean Review 1 and the green light checks, of which the hub keeps a run or, where the
    platform runs them, the planner's status alone. A job may come long before the Review 1: it answers nothing."""
    told.kinds, told.platform = ("review_2",), told.odds(0.5)
    told.light = FILES[:1]
    clean, green = -told.some(10, 3000), -told.some(10, 3000)
    told.reviews.append(Review(1, A, _at(clean)))
    told.tries.append(Try(1, FILES[0], green - 300, green, "success", started=green - 300))
    told.status(-9000, "review1_missing")
    ready = max(clean, green)
    if ready > clean + PASS:
        told.status(clean + PASS, "light_pending")
    recorded = ready + told.some(1, PASS)
    told.status(recorded, "review2_missing")
    how = told.chance.choice(("right", "right", "early", "never"))
    if how == "right":
        told.job("review_2", ready + told.some(1, 900))
    elif how == "early":
        early = clean - told.some(CLOCKS + 1, 2000)
        told.job("review_2", early)
        told.loose = True
    told.intent("review_2", recorded, {YES} if how == "right" else {NO})


def coordinators(told: Told) -> None:
    """A Review 1 nobody gave, and what the coordinators of up to two tasks did meanwhile: each drives the pull request
    for some times, with pauses in between, takes it from the other one or begins only later. In each of its times it
    names a reason that forbids the order at once or some time later, all along or for a while, or none. The head may
    be in conflict for a while, when nobody owes a review."""
    told.kinds = ("review_1",)
    left = STEP * told.some(HOUR // STEP + 1, 1200) if told.odds(0.8) else 10**6
    if left < 10**6:
        told.leave(left, 10**6, "head")
    told.status(-3000, "review1_missing")
    owed = [(0, left)]
    if told.odds(0.3):
        since = STEP * told.some(HOUR // STEP + 1, 700)
        until = since + STEP * told.some(1, 200)
        if until + SWEEP < left:
            told.status(since, "conflict")
            told.status(until, "review1_missing")
            owed = [(0, since), (until, left)]
    kept: tuple[list[Standing], list[Standing]] = ([], [])
    drove: list[tuple[int, int, int, list[tuple[int, int]]]] = []
    at = STEP * told.some(-200, 200)
    for _ in range(told.some(0, 5)):
        task, end = told.some(0, 1), at + STEP * told.some(1, 300)
        over = STEP * told.some(0, 12) if told.odds(0.6) else 0
        waits, stops = min(at + over, end), end
        if told.odds(0.4):
            stops = min(waits + STEP * told.some(0, 60), end)
        kept[task].append(Standing(_at(at), "observe", told.chance.choice((None, "silent", "checks_pending"))))
        if stops > waits:
            kept[task].append(Standing(_at(waits), "observe", told.chance.choice(("turn_open", "other_job"))))
            if stops < end:
                kept[task].append(Standing(_at(stops), "observe", told.chance.choice((None, "silent"))))
        kept[task].append(Standing(_at(end), told.chance.choice(("off", "handed_back", "closed"))))
        drove.append((task, at, end, [(at, waits), (stops, end)] if stops > waits else [(at, end)]))
        at = end + STEP * told.some(1, 200)
    cut = told.some(0, 1) if told.odds(0.2) else None
    first = 0
    if cut is not None and len(kept[cut]) > 1:
        # nobody read what this task's rows said before one of them
        first = told.some(1, len(kept[cut]) - 1)
        read = round((kept[cut][first].at - AT).total_seconds())
        drove = [(t, max(a, read) if t == cut else a, b, silent) for t, a, b, silent in drove if t != cut or b > read]
    told.drives = tuple(
        Drive(tuple({one.at: one for one in rows[first if n == cut else 0 :]}.values()), n != cut or not first)
        for n, rows in enumerate(kept)
    )
    right = _owed(owed, [(a, b, silent) for _, a, b, silent in drove])
    told.intent("review_1", 0, right | ({OPEN} if first and right != {NO} else set()))


def _owed(owed: Sequence[tuple[int, int]], drove: Sequence[tuple[int, int, Sequence[tuple[int, int]]]]) -> set[str]:
    """What is right to say of an order nobody gave, owed at the times `owed`: each time a coordinator drove the pull
    request for at least a pass of them it had to give it, unless it named a reason from its first pass there on.
    `drove`: from when until when one did, and the times in it without such a reason."""
    asked = False
    for since, until in owed:
        for began, ended, silent in drove:
            low, high = max(since, began), min(until, ended)
            if high - low < SWEEP:
                continue
            asked = True
            for at in range(min(low + SWEEP, high - STEP), high, STEP):
                if any(a <= at < b for a, b in silent):
                    return {NO}
    return {WHY} if asked else {OPEN}


def acts(told: Told) -> None:
    """A start of two light workflows that a session gives, or that is torn in two: the second workflow more than an
    hour after the first one, by whomever. The mirror may keep neither what started a run nor when it began. A start is
    one act, whose runs begin within one hour."""
    told.kinds, told.light, told.loose = parity.STARTS, FILES[:2], True
    told.reviews.append(Review(1, A, _at(-3000)))
    told.status(-3000, "light_missing")
    first = told.some(1, 5000)
    whole = told.odds(0.5)
    second = first + (told.some(0, HOUR - 1) if whole else told.some(HOUR, 3 * HOUR))
    files = list(told.light)
    told.chance.shuffle(files)
    for n, (file, began) in enumerate(zip(files, (first, second), strict=True)):
        lost = told.chance.choice(("", "", "event", "begin"))
        told.tries.append(Try(n + 1, file, began, began + 300, "success", dispatched=None if lost == "event" else True))
        told.tries[-1].dated = lost != "begin"
    dark = any(one.dispatched is None for one in told.tries)
    undated = any(not one.dated for one in told.tries)
    # a run without a begin may have begun with the other one
    known = {YES} if whole else {NO}
    if undated or (dark and whole):
        known = {OPEN} if whole else {NO, OPEN}
    one, two = told.tries
    if not one.dated and two.dated and two.began - one.ended >= HOUR:  # it had ended an hour before the other one began
        known = {NO}
    told.intent("ci_dispatch", 0, known)


def owners(told: Told) -> None:
    """A re-run while other pull requests of the same branch come and go. The hub never names a run it shares with one
    that is open; the mirror keeps when each was made and when it last ended. Only one that was there between the time
    the re-run was sent and the time it expired could have been in its way."""
    told.kinds, told.light = ("ci_rerun",), FILES[:1]
    told.reviews.append(Review(1, A, _at(-3000)))
    hub = told.odds(0.5)
    sent = told.some(1, HOUR - 1) if hub else 0
    told.status(0, "light_failed")
    others = []
    for _ in range(told.some(0, 2)):
        made = told.some(-3 * HOUR, 3 * HOUR)
        others.append((made, None if told.odds(0.5) else made + told.some(1, 2 * HOUR)))
    ended = sent + told.some(20, 900)
    for attempt, end, how in ((1, -5, "failure"), (2, ended, "success")):
        told.tries.append(Try(1, FILES[0], -900, end, how, attempt=attempt, started=-900))
    told.intent("ci_rerun", 0, (), *(("live", "done", sent) if hub else ()))
    intent = told.planned[-1]
    beside = [("feature", 70, A, _at(made), None if end is None else _at(end)) for made, end in others]
    row = (A, 1, 1, FILES[0], "completed", "failure", False, _at(-900), _at(-5), (), "pull_request", "feature", 70)
    known = parity_store._named(own_runs.own, (7, ("feature", 70)), beside, row, intent)
    for one in told.tries:
        one.known = known
    there = [made <= HOUR and (end is None or end >= sent) for made, end in others]
    near = [made <= HOUR and (end is None or end >= sent - CLOCKS) for made, end in others]
    told.intents["ci_rerun", 0] = {OPEN} if any(there) else {OPEN, YES} if any(near) else {YES}


def retries(told: Told) -> None:
    """A red light check, and the one re-run of its head by the coordinator's job. The planner may record the step long
    after: in the wait for the new attempt, after it, or beside the fix. A job the coordinator gave and no attempt
    followed is a difference whatever it waits for later; where it never gave one, its waits explain that. One it gave
    for an earlier red run says nothing of this one, of which the head has no re-run left."""
    told.kinds, told.light = ("ci_rerun",), FILES[:2]
    told.reviews.append(Review(1, A, _at(-20000)))
    red = -told.some(1, 2000)
    told.tries.append(Try(1, FILES[0], red - 300, red, "failure", started=red - 300))
    told.status(0, "light_failed")
    told.told.append((-20000, "observe", None, None, None))
    told.loose = True  # an attempt from before the record is a step of its own
    how = told.chance.choice(("gives", "gives", "gives", "earlier", "waits", "silent", "fixes"))
    if how == "earlier":
        first = red - 300 - told.some(3000, 6000)
        told.tries.append(Try(2, FILES[1], first - 500, first, "failure", started=first - 500))
        taken = _handed(told, first + told.some(1, 30), "rerun", "rerun", "rerun_pending")
        told.tries.append(Try(2, FILES[1], first - 500, taken + 200, "success", attempt=2, started=taken + 10))
    right = {WHY}
    if how == "gives":
        given = red + told.some(1, SWEEP)
        delivered = _handed(told, given, "rerun", "rerun", "rerun_pending")
        ended = delivered + told.some(60, 800)
        if told.odds(0.4):
            told.tries.append(Try(1, FILES[0], red - 300, ended, "success", attempt=2, started=delivered + 10))
            # one that had ended before the record is of no step the planner still asks for
            right = {YES} if ended > 0 else {YES, OPEN} if ended >= -CLOCKS else {OPEN}
        else:
            right = {NO}
            if told.odds(0.8):  # after its wait the coordinator orders the fix
                _handed(told, delivered + plan.RERUN_WAIT_SECONDS + told.some(1, SWEEP), "fixing", "fix_checks")
    elif how == "waits":
        reason = told.chance.choice(("turn_open", "other_job"))
        right = {WHY} if reason == "other_job" else {OPEN}  # what an open turn holds beside the reviews no row says
        told.told.append((red + 1, "observe", reason, None, None))
        if told.odds(0.3):
            told.told.append((told.some(SWEEP + 1, 3000), "observe", "silent", None, None))
            right = {NO}
    elif how == "silent":
        right = {NO}
    else:
        _handed(told, red + told.some(1, SWEEP), "fixing", "fix_checks")
    told.intent("ci_rerun", 0, right)


def _handed(told: Told, at: int, step: str, job: str, reason: str = "fix_running") -> int:
    """The rows of a job from when it was given on, told again while no session got it; when one got it."""
    told.told.append((at, step, None, job, A))
    delivered = at + told.some(1, 100)
    if told.odds(0.3):
        delivered = at + told.some(400, 2000)
        told.told.append((at + 300, step, "undelivered", job, A))
    told.told.append((delivered + 20, step, reason, None, None))
    return delivered


def moves(told: Told) -> None:
    """A Review 1 of a new head, whose coordinator had given a job for the head before or waited there for a reason of
    its own. With its first pass at the new head it lets go of that job, always with a row, and decides anew; a reason
    may go on without one. Where its passes fail it writes nothing more, until its mode ends."""
    told.kinds, told.loose = ("review_1",), True  # the job of the head before is a step of its own
    came = -told.some(1, 600)
    told.change("head", came, B, A)
    told.status(0, "review1_missing")
    told.told.append((-9000, "observe", None, None, None))
    before = told.chance.choice(("job", "job", "job", "reason", "silent"))
    waits = told.chance.choice(("turn_open", "other_job", "change_unread"))
    if before == "job":
        kind, step, reason = told.chance.choice(
            (
                ("review_1", "review_1", "review_running"),
                ("fix_review", "fixing", "fix_running"),
                ("conflict", "conflict", "fix_running"),
            )
        )
        given = came - told.some(100, 5000)
        told.told.append((given, step, None, kind, B))
        if told.odds(0.7):
            told.told.append((given + 50, step, told.chance.choice((reason, "turn_open")), None, None))
        elif told.odds(0.5) and given + 90 < came:
            told.told.append((given + 90, step, "undelivered", kind, B))
    elif before == "reason":
        told.told.append((came - told.some(1, 5000), "observe", waits, None, None))
    now = came + told.some(1, SWEEP)
    how = told.chance.choice(("fails", "fails", "waits", "gives", "silent"))
    right = {NO}
    if how == "fails":
        told.told.append((told.some(2 * SWEEP, 7000), "off", None, None, None))
        right = {OPEN} if before == "reason" else {NO}
    elif how == "waits":
        told.told.append((now, "observe", waits if before != "reason" else "turn_open", None, None))
        # the same reason goes on without a row, so the rows of this world look like those of failed passes
        right = {WHY}
        if before == "reason" and told.odds(0.5):
            told.told.pop()
            right = {OPEN}
    elif how == "gives":
        told.told.append((max(now, 1), "review_1", None, "review_1", A))
        right = {YES}
    else:
        told.told.append((now, "observe", "silent", None, None))
    told.intent("review_1", 0, right)


def reminders(told: Told) -> None:
    """Two Reviews 1 with defects of one head, each with its step of the planner. The first fix job waits for a session,
    and the hub tells of it again, also after the second review: that is no job for the second one, which waits for it;
    now and then the coordinator gives the second one a job of its own."""
    told.kinds = ("fix_review",)
    told.reviews.append(Review(1, A, _at(-6000), "defects"))
    told.status(-5990, "review1_defects")
    told.told.append((-9000, "observe", None, None, None))
    given = -5950 + told.some(1, 100)
    told.told.append((given, "fixing", None, "fix_review", A))
    told.intent("fix_review", -5990, {YES})
    told.reviews.append(Review(1, A, _at(-10), "defects"))
    again = told.some(-3000, 3000)
    told.told.append((again, "fixing", told.chance.choice(("undelivered", "session_ended")), "fix_review", A))
    own = told.odds(0.3)
    if own:
        told.told.append((max(again, 0) + told.some(1, 300), "fixing", None, "fix_review", A))
    told.intent("fix_review", 0, {YES} if own else {WHY})


def records(told: Told) -> None:
    """A hold the planner recorded, which the hub never writes itself, beside the compensation of its own Ready, which
    it does. Another path returns the pull request to draft, the head is left, or nothing happens at all; then the
    record alone is what the hub meant, and the write it reports as done still is a difference."""
    told.kinds = ("draft_hold",)
    told.status(-30, "held:label")
    own = told.odds(0.4)
    if told.odds(0.5):
        told.leave(told.some(1, 2 * HOUR), 10**6, told.chance.choice(("head", "closed")))
    gone, claimed = told.gone(0), told.some(1, 500)
    turned = told.some(claimed, 3000) if told.odds(0.4) else None
    if turned is not None and turned < gone - CLOCKS - 1:
        told.change("draft", turned, "false", "true")
        right = {YES}
    else:
        right = {WHY} if gone <= HOUR or not own else {NO}
    if own:
        told.intent("draft_hold", 0, right, "hub", "done", claimed)
        if right == {WHY} and gone > claimed + HOUR:
            told.intents["draft_hold", 0] = {NO}
        elif right != {YES} and abs(gone - claimed - HOUR) <= CLOCKS + 500:
            told.intents["draft_hold", 0] = {WHY, NO}
    else:
        told.intent("draft_hold", 0, right, told.chance.choice(("shadow", "live")))


class Setting:
    """What says when the hub led a workgroup: its one process, and each change of the workgroup's setting."""

    def __init__(self, changes: Sequence[int]) -> None:
        self.changes, self.found = changes, list[Any]()

    def execute(self, statement: str, params: Sequence[Any]) -> Setting:
        if statement == parity_led.CHANGES:  # on first, and then each time the other value
            self.found = [(_at(at), n % 2 == 0) for n, at in enumerate(self.changes)][::-1]
        else:  # and no row that proves the switch from before the setting
            assert statement in (parity_led.PROCESSES, parity_led.POSITION)
            self.found = [("start", _at(-(10**6)))] if statement == parity_led.PROCESSES else []
        return self

    def fetchone(self) -> None:
        assert not self.found

    def fetchall(self) -> list[Any]:
        return self.found


def settings(told: Told) -> None:
    """Nobody gives a Review 1 the planner ordered. The turn of the session holds it until it ends, while an admin
    switches on and off whether the hub leads the workgroup. A hub that leads keeps a row when the turn ends, and names
    anew within a pass what stands once it leads again; a hub that does not lead keeps none. So the order is a
    difference where the hub led while nothing held it, explained where the turn held it and the hub led all of the
    time, and else nobody knows it."""
    told.kinds = ("review_1",)
    told.status(0, "review1_missing")
    gone = told.some(HOUR + 300, 3 * HOUR)
    told.leave(gone, 10**6, "head")
    changes = sorted({told.some(-9000, 0) if told.odds(0.6) else told.some(0, 12000) for _ in range(told.some(0, 5))})
    over = told.some(1, 16000)
    """When the turn ended."""

    def leads(at: int) -> bool:
        return sum(change <= at for change in changes) % 2 == 1

    kept: str | None = "turn_open"
    told.told.append((-20000, "observe", kept, None, None))
    for at in range(-20000 + told.some(1, SWEEP), gone, SWEEP // 2):
        reason = "turn_open" if at < over else None
        if leads(at) and reason != kept:
            told.told.append((at, "observe", reason, None, None))
            kept = reason
    leading = parity_led.Leading(UUID(int=3), UUID(int=4), _at(-(10**5)), _at(10**5))
    told.led = leading.of(Setting(changes), UUID(int=3), UUID(int=4))
    owed = sum(leads(at) for at in range(max(over, 0), gone))
    led = all(leads(at) for at in range(gone))
    near = any(-2 * SWEEP - CLOCKS <= at <= gone and at >= -2 * SWEEP - CLOCKS for at in changes)
    if over >= gone:
        right = {WHY} if led and not near else {OPEN} if owed or not led else {WHY}
        if near:
            right = {WHY, OPEN}
    elif owed > 0:
        sure = led and not near and gone - over > 3 * SWEEP
        right = {NO} if sure else {NO, OPEN, WHY} if owed <= 3 * SWEEP else {NO, OPEN}
    else:
        right = {OPEN}
    told.intent("review_1", 0, right)


FAMILIES: tuple[Callable[[Told], None], ...] = (
    *(starts, refusals, reruns, cancels),
    *(readies, holds, merges, fixes, reviews, coordinators),
    *(acts, owners, retries, moves, reminders, records, settings),
)


def wrong(told: Told, *, lacks: bool = False) -> list[str]:
    """Where the comparison and the truth of the world disagree; `lacks`: the mirror lacks some of its runs (`hide`), so
    every case may be one that is not judged, but none may be judged wrong."""
    open_too = {OPEN} if lacks else set[str]()
    day, history = timedelta(days=1), told.history()
    every = parity.judge(history, AT - 3 * day, AT + day)
    # each day by itself has the cases of its time, and none is of no day
    assert every == [case for n in range(-3, 1) for case in parity.judge(history, AT + n * day, AT + (n + 1) * day)]
    left = [case for case in every if case.kind in told.kinds]
    found = []
    for (kind, at), right in told.intents.items():
        own = [case for case in left if (case.kind, case.at) == (kind, _at(at))]
        left = [case for case in left if case not in own]
        fits = right | open_too
        if kind in told.kinds and (len(own) != bool(right) or any(case.result not in fits for case in own)):
            said = [f"{case.result}/{case.cause}" for case in own]
            found.append(f"{kind} recorded at {at}: {said or 'no case'} instead of {sorted(right) or 'no case'}")
    for case in left:
        at = round((case.at - AT).total_seconds())
        allowed = told.steps.get((case.kind, at), {WHY, NO, OPEN} if told.loose else set()) | open_too
        if case.result not in allowed:
            found.append(f"{case.kind} at {at} without an intent: {case.result}/{case.cause}, right: {sorted(allowed)}")
    cases = {(case.kind, round((case.at - AT).total_seconds())) for case in left}
    if lacks:  # what is no difference any more is judged with its intent alone, and so not at all
        cases |= {(kind, at) for kind, at in told.steps if any(kind == of for of, _ in told.intents)}
    return found + [f"{kind} at {at} without an intent: no case" for kind, at in told.steps if (kind, at) not in cases]


def world(family: Callable[[Told], None], seed: int) -> Told:
    told = Told(random.Random(f"{family.__name__} {seed}"))
    family(told)
    return told


def hide(told: Told) -> None:
    """The mirror lacks when some runs were made, and some attempts before a later one it keeps."""
    for own in _by_run(told.tries):
        if told.odds(0.5):
            for one in own:
                one.dated = False
        for one in own[:-1]:
            if told.odds(0.35):
                told.tries.remove(one)


def _by_run(tries: Sequence[Try]) -> list[list[Try]]:
    ordered = sorted(tries, key=lambda one: one.attempt)
    own: dict[int, list[Try]] = {}
    for one in ordered:
        own.setdefault(one.ident, []).append(one)
    return list(own.values())


def completed(chance: random.Random, history: History) -> History:
    """One way in which what `history` lacks of its runs can have been: each has a begin, before the end of its first
    attempt that is kept, and every attempt before its last one. Most begins and ends are near the times that matter."""
    near = [*(i.sent for i in history.intents), *(c.at for c in history.changes), _at(0)]
    near += [run.ended for run in history.runs or ()] + [history.merged_at or _at(0)]

    def between(low: datetime, high: datetime) -> datetime:
        close = [at + timedelta(seconds=chance.choice((-200, -61, -30, -1, 1, 30, 61, 200)) + 0.3) for at in near]
        fit = [at for at in close if low < at < high]
        if fit and chance.random() < 0.7:
            return chance.choice(fit)
        return low + (high - low) * chance.uniform(0.01, 0.99)

    found: list[Run] = []
    for ident in dict.fromkeys(run.id for run in history.runs or ()):
        own = sorted((run for run in history.runs or () if run.id == ident), key=lambda run: run.attempt)
        first = own[0]
        made = first.created_at
        if made is None:
            made = between(first.ended - timedelta(seconds=chance.choice((60, 600, 7200, 90000))), first.ended)
        before = made
        for attempt in range(1, own[-1].attempt + 1):
            run = next((run for run in own if run.attempt == attempt), None)
            if run is None:
                ended = between(before, min(run.ended for run in own if run.attempt > attempt))
                lacks = replace(first, attempt=attempt, status="completed")
                run = replace(lacks, conclusion=chance.choice(ENDS), ended=ended)
            before = max(before, run.ended)
            found.append(replace(run, created_at=made))
    return replace(history, runs=None if history.runs is None else tuple(found))


ENDS = ("success", "failure", "cancelled")


def overclaimed(history: History, whole: History) -> list[str]:
    """The verdicts on `history` that do not hold for `whole`, one way in which what it lacks can have been. A step of
    the light runs without an intent is dated by what is kept of them, so it has no place of its own."""
    span = AT - timedelta(days=9), AT + timedelta(days=9)
    said = {(c.kind, c.head, c.at): c.result for c in parity.judge(whole, *span)}
    planned = {(i.kind, i.head, i.recorded) for i in history.intents}
    found = []
    for case in parity.judge(history, *span):
        about = (case.kind, case.head, case.at)
        placed = about in planned or case.kind not in parity.RUN_KINDS
        if placed and case.result not in (OPEN, said.get(about)):
            at = round((case.at - AT).total_seconds())
            found.append(f"{case.kind} at {at}: {case.result}/{case.cause}, but it can be {said.get(about)}")
    return found


def _since(chance: random.Random, run: Run, runs: Iterable[Run], seen: datetime) -> datetime:
    """Since when `run` can have gone at `seen`: a first attempt since it was made, any other one, or one nobody knows
    the begin of, since some time between what is known before it and its end, often near that."""
    last = min(run.ended, seen)
    if run.attempt == 1 and run.created_at is not None:
        return min(run.created_at, seen)
    ends = [one.ended for one in runs if one.id == run.id and one.attempt < run.attempt]
    low = min(max([run.created_at or last - timedelta(hours=2), *ends]), last)
    return max(low, last - timedelta(seconds=30)) if chance.random() < 0.3 else low + (last - low) * chance.random()


def compared_twice(told: Told) -> list[str]:
    """The differences of a first comparison that a later one took away. At the first one the mirror had each run whose
    newest state came later in an earlier state, or not at all."""
    span = AT - timedelta(days=9), AT + timedelta(days=9)
    history, seen = told.history(), _at(told.some(-600, 6000))
    runs: list[Run] = []
    then: list[Run] = []
    for run in history.runs or ():
        late = run.ended > seen or told.odds(0.4)
        runs.append(replace(run, written=seen + timedelta(seconds=1)) if late else run)
        went = run.created_at is None or run.created_at <= seen
        if not late:
            then.append(run)
        elif went and told.odds(0.5):
            low = _since(told.chance, run, history.runs or (), seen)
            then.append(replace(run, status="in_progress", conclusion=None, ended=low))
    if history.runs is not None:
        history = replace(history, runs=tuple(runs))
    first = parity._by(replace(history, runs=None if history.runs is None else tuple(then)), seen)
    again = {(c.kind, c.head, c.at): c.result for c in parity.judge_again(history, *span, seen)}
    return [
        f"{case.kind} at {(case.at - AT).total_seconds():.0f} was {case.cause}, seen at {seen - AT}, and now is {now}"
        for case in parity.judge(first, *span)
        if case.result == NO and case.at <= seen
        if (now := again.get((case.kind, case.head, case.at))) not in (NO, OPEN)
    ]


def rows(told: Told) -> str:
    """The rows of a world in their order, for a failure."""

    def ago(at: datetime | None) -> str:
        return "-" if at is None else f"{(at - AT).total_seconds():.0f}"

    lines = [
        (i.recorded, f"{i.kind} {i.head[0]} {i.mode} claimed {ago(i.claimed)} {dict(i.detail)} {[*i.outcomes]}")
        for i in told.planned
    ]
    lines += [(c.at, f"{c.kind} {(c.old or '')[:6]} {(c.new or '')[:6]}") for c in told.changes]
    lines += [(r.at, f"review {r.run} {r.result}") for r in told.reviews]
    lines += [(at, f"job {kind}") for kind, _, at in told.jobs]
    lines += [(_at(one.ended), f"end of {one}") for one in told.tries]
    lines += [(_at(row[0]), f"coordinator {row[1:]}") for row in told.told]
    lines += [(at, f"end of {what}") for what, at in told.lifted()]
    return "\n".join(f"  {ago(at)} {text}" for at, text in sorted(lines))


@pytest.mark.parametrize("family", FAMILIES)
def test_the_comparison_says_only_what_the_truth_of_the_world_allows(family: Callable[[Told], None]) -> None:
    for seed in range(WORLDS):
        told = world(family, seed)
        found = wrong(told)
        assert not found, f"{family.__name__} {seed}\n" + "\n".join([*found, rows(told)])


@pytest.mark.parametrize("family", FAMILIES)
def test_what_the_mirror_lacks_leaves_no_verdict_that_only_some_of_the_possible_worlds_hold(
    family: Callable[[Told], None],
) -> None:
    """Review 2 of #3766: a run nobody knows the begin of, and an attempt nobody kept, decided cases of every kind."""
    for seed in range(HIDDEN):
        told = world(family, seed)
        hide(told)
        found, history = wrong(told, lacks=True), told.history()
        for _ in range(WAYS):
            found += overclaimed(history, completed(told.chance, history))
        assert not found, f"{family.__name__} {seed}\n" + "\n".join([*found, rows(told)])


@pytest.mark.parametrize("family", FAMILIES)
def test_a_later_comparison_takes_no_difference_of_the_first_one_away(family: Callable[[Told], None]) -> None:
    for seed in range(HIDDEN):
        told = world(family, seed)
        if told.odds(0.5):
            hide(told)
        found = compared_twice(told)
        assert not found, f"{family.__name__} {seed}\n" + "\n".join([*found, rows(told)])
