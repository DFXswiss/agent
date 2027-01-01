"""U-HUB-prflow parity (whose): of which pull request of a task a row of its coordinator is
(`agent_hub.prflow.parity_waits._Whose`, ADR-1417 section 3), against a reference that knows every pull request.

The reference repeats nothing of the code. It takes the coordinator's own rules from `agent_hub.coordinator`, tries
every way in which a row can have come about and keeps the set of all states that are left (`After`). The rules and
where each stands (`store` and `machine` are the coordinator's):

1. A pull request is the task's by a link of its own or by its title (`store._TASK_LINK`), and a row can only be of one
   that was linked by then.
2. The newest one is the one with the highest number that is not handed back, open or not: `store._PULL` has no
   condition on the state (`_newest`). A row without a number is of it, a row of each other one has its number
   (`store.step`: `Decision(None, ...)` and `store.others`). So a row that names one by its number says that the task
   has a newer one beside it (`_numbered`).
3. While a pull request is open, one task alone drives it (`store.SOLE`), and no row says which: from the link of
   another task with the mode on it is the task's or not. A closed one stays with every task (the same condition), which
   makes it more certain; that is not used.
4. A task hands an open one back by a row with its number (`store.hand_backs`), and the hand-back lasts
   (`store.UNHANDED`) until the coordinator can drive it again (`store._DRIVABLE`), or until it is closed or merged
   (`store._INVOLVED` keeps the open ones alone). No row says either. So it lasts until a row can come only from its
   end, and then no more of them ended than that row needs (`_least`).
5. The close is told once, by the row `closed` (`machine._closed`; `store._closed` for one that is not the newest). By
   rules 2 and 4 one that was handed back can be the newest one then, so the row of its close has no number. The hub
   keeps when each was closed last and reopened last: the row is of one that was closed by then, and of one whose close
   was told already only when it was reopened after that. Then a second close is told once a pass saw it open: another
   task that drives it then lets `store._closed` drop what the first one left (`_since`). As only the last reopening is
   kept, there may have been one before it (`_ending`).
6. After its close no row of it comes, unless it is reopened: then the coordinator starts over (`machine._observed`).
   So a row without a number is never of one that is closed for good where a higher one can be taken again.
7. A row has the time its pass began (`store.step`, `now`), and every fact is read after that: a link, another task's
   link and a close of the same pass may count or not (`Pull.there`, `Pull.shut`).
8. A row names a head only with its job (`store._job`), which is the head of its pull request then.

`test_parity.test_the_coordinator_itself_drives_the_one_the_reference_names` asks the coordinator's own statement about
rules 2 to 4, and its own step about rule 5.

A row is of one pull request for certain only where every state says so. As the states are finite, `_Whose` is compared
over every state both can come to together, so over sequences of rows of whatever length, and in random longer ones.

The same few states come back in many sets of states. What a row can be of after one state depends on nothing but the
arguments of `_plain`, `_numbered` and `_headed`, so each answer is worked out once (`REMEMBERED`)."""

from __future__ import annotations

import random
import tracemalloc
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from itertools import combinations
from typing import Any, NamedTuple

import pytest

from agent_hub.coordinator import machine
from agent_hub.prflow import parity_waits
from agent_hub.prflow.parity_waits import PASS, UNREAD, Drive, Link, Row
from tests.platform.hub.coordinator.test_machine import NOW

MINUTE = timedelta(minutes=1)
LINKED = -90.0
SHARED = "f" * 40
NOBODY = "0" * 40
"""A head none of them had."""
LONG = PASS / MINUTE
"""A pass in minutes."""
REMEMBERED = 2**16
"""So many answers of each function of the reference are kept; nobody changes a set or a list it gave."""


class Pull(NamedTuple):
    """A pull request of the task; times in minutes from `NOW`."""

    name: str
    number: int
    heads: tuple[str, ...]
    linked: float = LINKED
    rival: float | None = None
    ended: float | None = None
    """When it was closed for good, and when it was reopened last."""
    reopened: float | None = None

    def there(self, at: float) -> bool | None:
        """The task is linked to it and drives it alone in the pass that began at `at`; None: maybe."""
        if self.linked > at + LONG:
            return False
        return True if self.linked <= at and (self.rival is None or self.rival > at + LONG) else None

    def shut(self, at: float) -> bool:
        """It may be closed in the pass that began at `at`: for good, or until it was reopened."""
        return (self.ended is not None and self.ended <= at + LONG) or (
            self.reopened is not None and self.reopened >= at
        )

    def over(self, at: float) -> bool:
        """It is closed for good when the pass begins."""
        return self.ended is not None and self.ended <= at


class After(NamedTuple):
    """What may be true after the rows so far: which are handed back, of whose close a row told without a later row of
    it, and that the newest one is none of them."""

    handed: frozenset[Pull] = frozenset()
    closed: frozenset[Pull] = frozenset()
    beyond: bool = False


Told = tuple[Pull | None, After]
START = frozenset({After()})


class Asked(NamedTuple):
    """A row; without a head and a number it is of the newest one."""

    step: str = "observe"
    number: int | None = None
    head: str | None = None

    def at(self, at: float) -> Row:
        job = "review_1" if self.head is not None else None
        return Row(NOW + at * MINUTE, self.step, None, job, self.head, self.number)

    def of(self, pull: Pull, state: After, ends: frozenset[Pull] = frozenset()) -> Told:
        """The row is of `pull` where the hand-backs of `ends` are over."""
        closed = state.closed | {pull} if self.step == machine.CLOSED else state.closed - {pull}
        return pull, state._replace(handed=state.handed - ends - {pull}, closed=closed)


def _some(of: Iterable[Pull]) -> Iterator[frozenset[Pull]]:
    every = list(of)
    return (frozenset(some) for size in range(len(every) + 1) for some in combinations(every, size))


@lru_cache(maxsize=REMEMBERED)
def _ways(pulls: tuple[Pull, ...], at: float) -> list[frozenset[Pull]]:
    """Each set of pull requests that can be the task's at `at`."""
    sure = {pull for pull in pulls if pull.there(at)}
    return [some | sure for some in _some(pull for pull in pulls if pull.there(at) is None)]


@lru_cache(maxsize=REMEMBERED)
def _newest(of: frozenset[Pull]) -> set[Pull]:
    """The one with the highest number, or two where two repositories have it: no row says which is the newer one."""
    highest = max((one.number for one in of), default=None)
    return {pull for pull in of if pull.number == highest}


Fits = Callable[[Pull, frozenset[Pull]], bool]


def _least(row: Asked, state: After, fits: Fits, of: Iterable[Pull]) -> set[Told]:
    """Each of `of` the `row` can be of, with the fewest ends of hand-backs with which it `fits`."""
    found: set[Told] = set()
    for pull in of:
        ends = [some for some in _some(state.handed) if fits(pull, state.handed - some)]
        found |= {row.of(pull, state, some) for some in ends if not any(other < some for other in ends)}
    return found


def _newest_of(linked: frozenset[Pull]) -> Fits:
    return lambda pull, left: pull in _newest(linked - left)


def _above(of: Iterable[Told], state: After, told: Iterable[Pull]) -> set[Told]:
    """Those `of` that were handed back and are higher than one whose close was `told`."""
    low = min((pull.number for pull in told), default=None)
    return {one for one in of if low is not None and one[0] in state.handed and one[0].number > low}


@lru_cache(maxsize=REMEMBERED)
def _plain(state: After, row: Asked, linked: frozenset[Pull], at: float) -> set[Told]:
    if state.beyond:
        return {(None, state)}
    now = _newest(linked - state.handed)
    back = _least(row, state, _newest_of(linked), state.handed & linked)
    higher = _above(back, state, now & state.closed)
    silent = {pull for pull in now & state.closed if pull.over(at)} if higher else set()
    return {row.of(pull, state) for pull in now - silent} | higher or back


def _ending(states: Iterable[After], row: Asked, ways: Iterable[frozenset[Pull]], at: float) -> set[Told]:
    """Rule 5; where no state has one that can have been closed then, what the hub keeps of the closes says nothing."""
    of = {
        (pull, state)
        for state in states
        if not state.beyond
        for linked in ways
        for left in (state.handed, *(state.handed - {one} for one in state.handed & linked))
        for pull in _newest(linked - left)
    }
    later = {pull for pull, _ in of if pull.reopened is not None and pull.reopened >= at}
    new = {(pull, state) for pull, state in of if pull not in state.closed or pull in later}
    shut = {(pull, state) for pull, state in of if pull.shut(at)}
    some = (new & shut) or shut or new or of
    return {row.of(pull, state) for pull, state in some} | {(None, one) for one in states if one.beyond}


@lru_cache(maxsize=REMEMBERED)
def _numbered(state: After, row: Asked, linked: frozenset[Pull], may: tuple[Pull, ...]) -> set[Told]:
    """The coordinator drives the one the row names, and another one that is newer."""

    def fits(pull: Pull, left: frozenset[Pull]) -> bool:
        newer = {one for one in linked - left if one.number >= pull.number and one != pull}
        return pull in linked and pull not in left and (state.beyond or bool(newer))

    return _least(row, state, fits, may)


@lru_cache(maxsize=REMEMBERED)
def _headed(state: After, row: Asked, linked: frozenset[Pull], had: tuple[Pull, ...], at: float) -> set[Told]:
    found = {(pull, after._replace(beyond=False)) for pull, after in _least(row, state, _newest_of(linked), had)}
    told = {pull for pull, _ in found if pull in state.closed and pull.over(at)}
    return {one for one in found if one[0] not in told or not _above(found, state, {one[0]})}


def told(states: Iterable[After], row: Asked, pulls: tuple[Pull, ...], at: float, asked: Pull) -> set[Told]:
    """Every pull request the `row` can be of with what may be true after it, for the one that is `asked`: a head that
    none of them had is of another one than that, whose heads are all known."""
    near = [pull for pull in pulls if pull.there(at) is not False]
    ways = _ways(pulls, at)
    if row.number is not None:
        near = [pull for pull in near if pull.number == row.number]
        several = row.head is not None and len(near) > 1
        may = tuple(pull for pull in near if not several or row.head in pull.heads)
        found = set[Told]()
        for state in states:
            if row.step == machine.HANDED_BACK:
                back = [(pull, state.handed | {pull}, state.closed - {pull}) for pull in may]
                found |= {(pull, After(handed, closed, state.beyond)) for pull, handed, closed in back}
                continue
            found |= {one for linked in ways for one in _numbered(state, row, linked, may)} or {
                row.of(pull, state._replace(beyond=True)) for pull in may
            }
        return found or {(None, state) for state in states}
    if row.head is None:
        if row.step == machine.CLOSED:
            return _ending(states, row, ways, at) or {(None, state) for state in states}
        every = {state: {one for linked in ways for one in _plain(state, row, linked, at)} for state in states}
        return {one for state, some in every.items() for one in some or {(None, state)}}
    known = [pull for pull in near if row.head in pull.heads]
    had = tuple(known or (pull for pull in near if pull != asked))
    found = {one for state in states for linked in ways for one in _headed(state, row, linked, had, at)}
    if not known:
        return found or {(None, state._replace(beyond=True)) for state in states}
    # none can be the newest one: every newer one was handed back, and no row was kept of it
    lost: set[Told] = set()
    for state in states:
        for pull in had:
            newer = {one for one in near if one.there(at) and one.number > pull.number}
            lost.add(row.of(pull, After(state.handed | newer, state.closed - newer)))
    return found or lost


def _since(states: Iterable[After], pulls: Sequence[Pull], since: float, at: float) -> frozenset[After]:
    """What the `states` became from the row before to the one `at`. The task was linked to one more: that is its newest
    one, or the row before is no word on it. One was reopened: a close told before that is over once a pass saw it open
    (`store._closed`). A pass takes only so many tasks (`jobs.SWEEP_LIMIT`), so nobody knows whether one did, however
    long it was open. `pulls` are those of the states (`_known`)."""
    fresh = any(since < pull.linked <= at for pull in pulls)
    found = {state._replace(beyond=False) if fresh else state for state in states}
    for pull in pulls:
        if pull.reopened is not None and since <= pull.reopened < at:
            found |= {state._replace(closed=state.closed - {pull}) for state in found}
    return frozenset(found)


def proven(found: Iterable[Told], row: Asked, pull: Pull) -> bool | None:
    """The `row` is of `pull`, None where only some states say so. No row with a head it never had is, whatever number
    the row names."""
    owners = {owner for owner, _ in found}
    if pull not in owners or (row.head is not None and row.head not in pull.heads):
        return False
    return True if len(owners) == 1 else None


def _known(pull: Pull, pulls: Sequence[Pull]) -> tuple[Pull, ...]:
    """The pull requests as the job knows them for `pull`: of two others with one number each has the heads of both."""

    def heads(of: Pull) -> tuple[str, ...]:
        return tuple(head for one in pulls if one.number == of.number and one != pull for head in one.heads)

    return tuple(one if one == pull else one._replace(heads=heads(one)) for one in pulls)


def _reads(pull: Pull, pulls: Sequence[Pull]) -> dict[str, Any]:
    """What the job reads for `pull`: the numbers of the others that had each head, never of which repository."""
    beside: dict[str, set[int]] = {}
    for one in pulls:
        for head in one.heads if one != pull else ():
            beside.setdefault(head, set()).add(one.number)
    links = [
        Link(one.number, *(None if at is None else NOW + at * MINUTE for at in one[3:]))._replace(  # type: ignore[arg-type]
            own=one == pull
        )
        for one in pulls
    ]
    return {"number": pull.number, "links": links, "beside": beside, "since": NOW + pull.linked * MINUTE}


def _whose(pull: Pull, pulls: Sequence[Pull]) -> parity_waits._Whose:
    own = _reads(pull, pulls)
    return parity_waits._Whose(pull.number, set(pull.heads), own["links"], own["beside"], {}, own["since"])


def _pulls(*more: tuple[str, int, bool, float, float | None]) -> tuple[Pull, ...]:
    """Each with a head of its own, and with the shared one where it says so."""
    return tuple(
        Pull(name, number, (name * 40, *((SHARED,) if shares else ())), linked, rival)
        for name, number, shares, linked, rival in more
    )


def _three(*sharing: int, late: int = 0, rival: int = 0) -> tuple[Pull, ...]:
    return _pulls(
        *(
            (name, number, number in sharing, 10.0 if number == late else LINKED, LINKED if number == rival else None)
            for name, number in (("a", 7), ("b", 8), ("c", 9))
        )
    )


def _but(pulls: tuple[Pull, ...], number: int, **fields: Any) -> tuple[Pull, ...]:
    """The `pulls` with other times of the one with the `number`."""
    return tuple(pull._replace(**fields) if pull.number == number else pull for pull in pulls)


WORLDS: dict[str, tuple[Pull, ...]] = {
    "each has heads of its own": _three(),
    "7 and 8 share a head": _three(7, 8),
    "8 and 9 share a head": _three(8, 9),
    "7 and 9 share a head": _three(7, 9),
    "all share a head": _three(7, 8, 9),
    "the newest one is linked in a pass": _three(8, 9, late=9),
    "the middle one is linked in a pass": _three(7, 8, late=8),
    "another task may drive the newest one": _three(7, 9, rival=9),
    "another task may drive the middle one": _three(7, 8, rival=8),
    "two repositories have the number 7": _pulls(("a", 7, True, LINKED, None), ("b", 7, True, LINKED + 1, None)),
    "two have it, linked at the same time": _pulls(("a", 7, True, LINKED, None), ("b", 7, True, LINKED, None)),
    "two have it, linked at the same time, and one is closed": (
        Pull("a", 7, ("a" * 40, SHARED), ended=10),
        Pull("b", 7, ("b" * 40, SHARED)),
    ),
    "two have it, and a newer one": _pulls(
        ("a", 7, True, LINKED, None), ("b", 7, False, LINKED + 1, None), ("c", 8, True, LINKED, None)
    ),
    "another task's link comes in a pass": _but(_three(7, 8), 8, rival=10),
    "the middle one is closed in a pass": _but(_three(7, 8), 8, ended=10),
    "the lowest one is closed in a pass": _but(_three(7, 8), 7, ended=10),
    "two are closed in a pass": _but(_but(_three(7, 9), 7, ended=10), 9, ended=10),
    "one is closed as the next one is linked": _but(_three(8, 9, late=9), 8, ended=10),
    "one is closed for good, a higher one was reopened": _but(_but(_three(7, 8), 7, ended=10), 8, reopened=10),
    "one is closed for good, another task may drive a higher one": _but(_three(7, 8, rival=8), 7, ended=10),
    "one was reopened and closed again": _but(_three(8, 9), 9, reopened=5, ended=10),
}
TIMES = (0.0, 9.0, 11.0)
"""Of the rows: long before, in the pass of, and right after what happens at 10."""


def rows_of(pulls: Sequence[Pull]) -> list[Asked]:
    """Every kind of row that says something of its own."""
    numbers = sorted({pull.number for pull in pulls})
    heads = sorted({head for pull in pulls for head in pull.heads})
    return [
        Asked(),
        Asked(machine.CLOSED),
        *(Asked("review_1", None, head) for head in (*heads, NOBODY)),
        *(Asked(machine.HANDED_BACK, number) for number in numbers),
        *(Asked("observe", number) for number in numbers),
        *(Asked("review_1", pull.number, pull.heads[0]) for pull in pulls),
    ]


@dataclass(frozen=True)
class Node:
    """What the reference and the code hold for a pull request after some rows, the last of them at a time."""

    time: int
    states: frozenset[After]
    kept: frozenset[parity_waits._State]


Path = tuple[tuple[float, Asked], ...]


def _compare(pull: Pull, pulls: tuple[Pull, ...]) -> tuple[int, dict[tuple[bool | None, bool | None], Path]]:
    """Every row after every state the two can come to together, asked for `pull`: how many those are, and where they
    differ (what the code says, what is proven), each with the shortest rows that lead there."""
    first = Node(0, START, frozenset({parity_waits._State()}))
    paths: dict[Node, Path] = {first: ()}
    todo, count = [first], 0
    differ: dict[tuple[bool | None, bool | None], Path] = {}
    times = TIMES if any(10 in one[3:] for one in pulls) else TIMES[:1]
    rows, known = rows_of(pulls), _known(pull, pulls)
    for node in todo:
        for time in range(node.time, min(node.time + 2, len(times))):
            at, before = times[time], times[node.time]
            states = _since(node.states, known, before, at)
            for row in rows:
                count += 1
                found = told(states, row, known, at, pull)
                whose = _whose(pull, pulls)
                whose.states, whose.seen = set(node.kept), NOW + before * MINUTE
                said, wanted = whose.says(row.at(at)), proven(found, row, pull)
                path = (*paths[node], (at, row))
                if said is not wanted:
                    differ.setdefault((said, wanted), path)
                after = Node(time, frozenset(state for _, state in found), frozenset(whose.states))
                if after not in paths:
                    paths[after] = path
                    todo.append(after)
    return count, differ


@pytest.mark.parametrize("name", WORLDS)
def test_a_row_is_of_a_pull_request_for_certain_exactly_where_every_state_says_so(name: str) -> None:
    """Three reviews of #3903 found one sequence each in which one was named that no row proves."""
    for pull in WORLDS[name]:
        count, differ = _compare(pull, WORLDS[name])
        assert count > 100
        assert differ == {}, pull.name


def _drawn(chance: random.Random) -> tuple[Pull, ...]:
    numbers = [chance.choice((6, 7, 8, 9, 10)) for _ in range(chance.randint(1, 4))]
    return tuple(
        Pull(
            name,
            number,
            (name * 40, *((SHARED,) if chance.random() < 0.5 else ())),
            LINKED + index if chance.random() < 0.6 else chance.randint(0, 40) + index / 10,
            *(chance.randint(0, 60) + 0.5 if chance.random() < odds else None for odds in (0.15, 0.4, 0.2)),
        )
        for index, (name, number) in enumerate(zip("abcd", numbers, strict=False))
    )


def test_longer_rows_are_told_as_every_state_says() -> None:
    """Up to four pull requests with links, rivals and closes at any time, read as the job reads them
    (`Drive.of`)."""
    chance = random.Random(3903)
    seen: set[bool | None] = set()
    for _ in range(600):
        pulls = _drawn(chance)
        kinds = rows_of(pulls)
        rows = [(float(at), chance.choice(kinds)) for at in sorted(chance.sample(range(60), 25))]
        for pull in pulls:
            own, known = _reads(pull, pulls), _known(pull, pulls)
            states, before = START, LINKED - 1
            wanted: dict[float, bool | None] = {}
            for at, row in rows:
                if any(one.there(at) is not False for one in pulls):
                    found = told(_since(states, known, before, at), row, known, at, pull)
                    states, before = frozenset(state for _, state in found), at
                    wanted[at] = proven(found, row, pull)
            kept = [row.at(at) for at, row in rows]
            drive = Drive.of(kept, own["number"], pull.heads, own["links"], beside=own["beside"], since=own["since"])
            stood = {one.at: one.step != UNREAD or None for one in drive.stood}
            assert {NOW + at * MINUTE: said for at, said in wanted.items() if said is not False} == stood, (pull, rows)
            seen |= {*wanted.values()}
    assert seen == {True, False, None}


BACK, NUMBER, CLOSED = machine.HANDED_BACK, "observe", machine.CLOSED
JOB = "review_1"
TWO = _three(7, 8)[:2]
FOUND: dict[str, tuple[tuple[Pull, ...], list[tuple[float, Asked]], dict[int, bool | None]]] = {
    # the pull requests, the rows, and whose the last one is: True, False or unclear for each
    "a number proves that a higher one is back, not which": (
        _three(8, 9),
        [
            *((1, Asked(BACK, 7)), (2, Asked(NUMBER, 7)), (3, Asked(BACK, 9)), (4, Asked(BACK, 8))),
            *((5, Asked("checks", 7)), (6, Asked("review_1", None, SHARED))),
        ],
        {7: False, 8: None, 9: None},
    ),
    "a head says it after a row that says nothing": (
        _pulls(("a", 6, False, LINKED, None), ("b", 7, False, LINKED, None)),
        [
            *((1, Asked(BACK, 6)), (2, Asked(BACK, 7)), (3, Asked()), (4, Asked(NUMBER, 6)), (5, Asked(BACK, 7))),
            *((6, Asked("review_1", None, "a" * 40)), (7, Asked())),
        ],
        {6: True, 7: False},
    ),
    "one linked while the pass went had the head too": (
        _pulls(("a", 7, True, LINKED, None), ("b", 8, True, 6.0, None)),
        [(5, Asked("review_1", None, SHARED))],
        {7: None, 8: None},
    ),
    "one linked after the pass did not": (
        _pulls(("a", 7, True, LINKED, None), ("b", 8, True, 7.5, None)),
        [(5, Asked("review_1", None, SHARED))],
        {7: True, 8: False},
    ),
    # Review 2 at 1e01107a: `store.SOLE` is read after the pass began
    "another task's link came 30 seconds after the pass began": (
        _but(TWO, 8, rival=12.5),
        [(12, Asked(JOB, None, SHARED))],
        {7: None, 8: None},
    ),
    "another task's link came 121 seconds after the pass began": (
        _but(TWO, 8, rival=12 + 121 / 60),
        [(12, Asked(JOB, None, SHARED))],
        {7: False, 8: True},
    ),
    # Review 1 at 1e01107a: a close ends a hand-back as well
    "one was closed while it was handed back": (
        _but(TWO, 8, ended=19),
        [(1, Asked(BACK, 8)), (2, Asked()), (20, Asked(CLOSED))],
        {7: False, 8: True},
    ),
    "one was closed while it was handed back, and the next one is linked in that pass": (
        (*_but(TWO, 8, ended=19), Pull("c", 9, ("c" * 40,), 21)),
        [(1, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: False, 8: True, 9: False},
    ),
    "the lower one was closed, and the one handed back stays open": (
        _but(TWO, 7, ended=19),
        [(1, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: True, 8: False},
    ),
    "the lower one was closed and reopened later": (
        _but(TWO, 7, reopened=60),
        [(1, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: True, 8: False},
    ),
    "both were closed in the pass": (
        _but(_but(TWO, 7, ended=19), 8, ended=19.5),
        [(1, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: None, 8: None},
    ),
    "the close of the lower one was told long before": (
        _but(_but(TWO, 7, ended=1), 8, linked=5, ended=19),
        [(1, Asked(CLOSED)), (6, Asked()), (7, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: False, 8: True},
    ),
    # Review 1 at 7344f3d9: a second close is told as well
    "one was reopened while another task drove it, and closed again": (
        _but(_but(TWO, 7, rival=9, reopened=10, ended=19), 8, linked=5),
        [(1, Asked(CLOSED)), (7, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: True, 8: False},
    ),
    # Review 2 at ab138286: a reopening before the told close lets no second one be told
    "one was reopened before its close was told, and another one is closed": (
        _but(_but(TWO, 7, reopened=0.5, ended=1), 8, linked=5, ended=19),
        [(1, Asked(CLOSED)), (6, Asked()), (7, Asked(BACK, 8)), (20, Asked(CLOSED))],
        {7: False, 8: True},
    ),
    "one was reopened in the pass that told its close, and closed for good": (
        _but(TWO, 7, reopened=2, ended=2.5),
        [(0.5, Asked(BACK, 8)), (1, Asked(CLOSED)), (5, Asked())],
        {7: None, 8: None},
    ),
    # Review 1 at 053c4ba1: the coordinator tells no second close of one that no pass of it saw open again
    "one was reopened and closed again within a pass, and a row names nothing": (
        _but(TWO, 7, reopened=10, ended=10.5),
        [(0.5, Asked(BACK, 8)), (1, Asked(CLOSED)), (20, Asked())],
        {7: None, 8: None},
    ),
    "one was reopened and closed again within a pass, and a job names a head of both": (
        _but(TWO, 7, reopened=10, ended=10.5),
        [(0.5, Asked(BACK, 8)), (1, Asked(CLOSED)), (20, Asked(JOB, None, SHARED))],
        {7: None, 8: None},
    ),
    # Review 2 at 70f9aa1b: with many tasks a pass comes to each only now and then
    "one was reopened for longer than a pass and closed again": (
        _but(TWO, 7, reopened=10, ended=12.5),
        [(0.5, Asked(BACK, 8)), (1, Asked(CLOSED)), (20, Asked())],
        {7: None, 8: None},
    ),
    "one is closed for good, and a higher one is handed back": (
        _but(TWO, 7, ended=2),
        [(1, Asked(BACK, 8)), (3, Asked(CLOSED)), (5, Asked(JOB, None, SHARED))],
        {7: False, 8: True},
    ),
    "one is closed for good, and another task may drive the higher one that was handed back": (
        _but(_but(TWO, 7, ended=2), 8, rival=6),
        [(1, Asked(BACK, 8)), (3, Asked(CLOSED)), (8, Asked(JOB, None, SHARED))],
        {7: None, 8: None},
    ),
    "one was closed and reopened, and a higher one is handed back": (
        _but(TWO, 7, reopened=4),
        [(1, Asked(BACK, 8)), (3, Asked(CLOSED)), (5, Asked(JOB, None, SHARED))],
        {7: None, 8: None},
    ),
}


@pytest.mark.parametrize("name", FOUND)
def test_whose_the_last_row_is_that_a_review_asked_for(name: str) -> None:
    pulls, rows, expected = FOUND[name]
    for pull in pulls:
        whose = _whose(pull, pulls)
        assert [whose.says(row.at(at)) for at, row in rows][-1] is expected[pull.number], pull.number


def test_beyond_the_bound_only_a_number_or_a_head_of_one_alone_says_whose_a_row_is() -> None:
    """All were handed back, and a row without a number says that any one of them was taken again."""
    count = parity_waits.STATES + 1
    pulls = tuple(Pull(str(n), n, (f"{n:040x}", *((SHARED,) if n < 3 else ()))) for n in range(1, count + 1))
    rows = [
        *(Asked(BACK, pull.number) for pull in pulls),
        *(Asked(), Asked(), Asked(NUMBER, 1), Asked("review_1", None, f"{1:040x}"), Asked("review_1", None, SHARED)),
        *(Asked("review_1", None, f"{2:040x}"), Asked()),
    ]
    whose = _whose(pulls[0], pulls)
    said = [whose.says(row.at(at / 100)) for at, row in enumerate(rows)][count:]
    assert said == [None, None, True, True, None, False, None]
    assert whose.states == set()


@pytest.mark.parametrize(("count", "kept"), [(6, parity_waits.STATES), (7, 0), (200, 0)])
def test_reopenings_that_leave_too_many_states_end_them(count: int, kept: int) -> None:
    """Each one that was reopened doubles the states."""
    pulls = tuple(Pull(str(n), n, (f"{n:040x}",), reopened=2) for n in range(1, count + 1))
    whose = _whose(pulls[0], pulls)
    whose.states, whose.seen = {parity_waits._State(closed=frozenset(range(count)))}, NOW + MINUTE
    whose._reopen(NOW + 5 * MINUTE)
    assert len(whose.states) == kept


def _wide(count: int, first: int) -> tuple[Pull, ...]:
    """`count` pull requests; the `first` ones share one head, all others another one."""
    return tuple(Pull(str(n), n, (SHARED if n <= first else NOBODY,)) for n in range(1, count + 1))


@pytest.mark.parametrize("asked", [1, 256])
def test_a_row_that_leaves_too_many_states_builds_none_beyond_the_bound(
    asked: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 at 1e01107a: 256 pull requests handed back, a job at the head of 64 of them, then one at the head of
    the others. Before, the second one built 12,288 states."""
    pulls = _wide(256, parity_waits.STATES)
    whose = _whose(pulls[asked - 1], pulls)
    built: list[int] = []
    told_of = parity_waits._Whose._told

    def counted(self: parity_waits._Whose, *args: Any) -> Iterator[Any]:
        built.append(0)
        for one in told_of(self, *args):
            built[-1] += 1
            yield one

    monkeypatch.setattr(parity_waits._Whose, "_told", counted)
    for pull in pulls:
        assert whose.says(Asked(BACK, pull.number).at(pull.number / 100)) is (pull.number == asked)
    ours = asked <= parity_waits.STATES
    assert whose.says(Asked(JOB, None, SHARED).at(5)) is (None if ours else False)
    assert len(whose.states) == parity_waits.STATES
    tracemalloc.start()
    try:
        assert whose.says(Asked(JOB, None, NOBODY).at(8)) is (False if ours else None)
        assert tracemalloc.get_traced_memory()[1] < 2**21
    finally:
        tracemalloc.stop()
    assert built[-2:] == [parity_waits.STATES, parity_waits.STATES + 1]
    assert whose.states == set()
    # and it stays so: a row asks no state any more, and guesses no owner
    later = [Asked(), Asked(JOB, None, SHARED), Asked(CLOSED), Asked(NUMBER, asked), Asked(NUMBER, 100), Asked()]
    said = [whose.says(row.at(9 + at)) for at, row in enumerate(later)]
    assert said == [None, None if ours else False, None, True, False, None]
    assert len(built) == len(pulls) + 2


def test_a_row_that_takes_too_much_work_ends_the_states_as_well() -> None:
    """Few states over very many pull requests: each is walked through for every row."""
    pulls = _wide(1_000, 60)
    whose = _whose(pulls[0], pulls)
    for pull in pulls:
        whose.says(Asked(BACK, pull.number).at(pull.number / 1_000))
    assert whose.says(Asked(JOB, None, SHARED).at(5)) is None
    assert len(whose.states) == 60
    assert whose.says(Asked().at(8)) is None
    assert whose.states == set()
    assert parity_waits.WORK < whose.work <= parity_waits.WORK + len(pulls)
