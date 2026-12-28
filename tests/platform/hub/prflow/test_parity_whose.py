"""U-HUB-prflow parity (whose): of which pull request of a task a row of its coordinator is
(`agent_hub.prflow.parity_waits._Whose`, ADR-1417 section 3), against a reference that knows every pull request.

The reference repeats nothing of the code. It takes the coordinator's own rules, tries every way in which a row can have
come about and keeps the set of all states of the hand-backs that are left (`After`):

- Without a number the coordinator drives the newest one: the highest number of those the task is linked to and did not
  hand back. A row that names one by its number says that it drives a newer one beside it.
- A row has the time its pass began, so a link of the same pass may count or not, and so may one that another task may
  drive as well.
- A hand-back ends without a row. It lasts until a row can come only from its end, and then no more of them ended than
  that row needs (`_least`). The one closed just now is the newest no longer once a higher one can be taken again.

A row is of one pull request for certain only where every state says so. As the states are finite, `_Whose` is compared
over every state both can come to together, so over sequences of rows of whatever length, and in random longer ones."""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from itertools import combinations
from typing import Any, NamedTuple

import pytest

from agent_hub.coordinator import machine
from agent_hub.prflow import parity_waits
from agent_hub.prflow.parity_waits import PASS, UNREAD, Drive, Row
from tests.platform.hub.coordinator.test_machine import NOW

MINUTE = timedelta(minutes=1)
LINKED = -90.0
SHARED = "f" * 40
NOBODY = "0" * 40
"""A head none of them had."""


class Pull(NamedTuple):
    """A pull request of the task; times in minutes from `NOW`."""

    name: str
    number: int
    heads: tuple[str, ...]
    linked: float = LINKED
    rival: float | None = None

    def there(self, at: float) -> bool | None:
        """The task is linked to it and drives it alone at `at`; None: maybe."""
        if self.linked > at + PASS / MINUTE:
            return False
        return True if self.linked <= at and (self.rival is None or self.rival > at) else None


class After(NamedTuple):
    """What may be true after the rows so far: which are handed back, which was closed just now, and that the newest one
    is none of them."""

    handed: frozenset[Pull] = frozenset()
    closed: Pull | None = None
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


def _some(of: Iterable[Pull]) -> Iterator[frozenset[Pull]]:
    every = list(of)
    return (frozenset(some) for size in range(len(every) + 1) for some in combinations(every, size))


def _ways(pulls: Sequence[Pull], at: float) -> list[frozenset[Pull]]:
    """Each set of pull requests that can be the task's at `at`."""
    sure = {pull for pull in pulls if pull.there(at)}
    return [some | sure for some in _some(pull for pull in pulls if pull.there(at) is None)]


def _newest(of: Iterable[Pull]) -> set[Pull]:
    """The one with the highest number, or two where two repositories have it: no row says which is the newer one."""
    every = list(of)
    return {pull for pull in every if pull.number == max(one.number for one in every)}


Fits = Callable[[Pull, frozenset[Pull]], bool]


def _least(handed: frozenset[Pull], fits: Fits, of: Iterable[Pull]) -> set[Told]:
    """Each of `of` a row can be of, with the fewest ends of hand-backs with which it `fits`."""
    found: set[Told] = set()
    for pull in of:
        ends = [some for some in _some(handed) if fits(pull, handed - some)]
        found |= {(pull, After(handed - some)) for some in ends if not any(other < some for other in ends)}
    return found


def _newest_of(linked: frozenset[Pull]) -> Fits:
    return lambda pull, left: pull in _newest(linked - left)


def _plain(state: After, row: Asked, linked: frozenset[Pull]) -> set[Told]:
    if state.beyond:
        return {(None, state._replace(closed=None))}
    now = _newest(linked - state.handed)
    if row.step == machine.CLOSED:
        return {(pull, state._replace(closed=pull)) for pull in now}
    back = _least(state.handed, _newest_of(linked), state.handed & linked)
    stays: set[Told] = {(pull, After(state.handed)) for pull in now}
    if state.closed in now:
        higher = {one for one in back if one[0] is not None and one[0].number > state.closed.number}
        return higher | {one for one in stays if one[0] != state.closed} if higher else stays
    return stays or back


def _numbered(state: After, row: Asked, linked: frozenset[Pull], may: Iterable[Pull]) -> set[Told]:
    """The coordinator drives the one the row names, and another one that is newer."""

    def fits(pull: Pull, left: frozenset[Pull]) -> bool:
        newer = {one for one in linked - left if one.number >= pull.number and one != pull}
        return pull in linked and pull not in left and (state.beyond or bool(newer))

    ends = _least(state.handed, fits, may)
    return {(pull, after._replace(closed=state.closed, beyond=state.beyond)) for pull, after in ends}


def told(states: Iterable[After], row: Asked, pulls: Sequence[Pull], at: float, asked: Pull) -> set[Told]:
    """Every pull request the `row` can be of with what may be true after it, for the one that is `asked`: a head that
    none of them had is of another one than that, whose heads are all known."""
    near = [pull for pull in pulls if pull.there(at) is not False]
    ways = _ways(pulls, at)
    if row.number is not None:
        near = [pull for pull in near if pull.number == row.number]
        may = [pull for pull in near if row.head in pull.heads] if row.head is not None and len(near) > 1 else near
        found = set[Told]()
        for state in states:
            if row.step == machine.HANDED_BACK:
                found |= {
                    (pull, After(state.handed | {pull}, None if state.closed == pull else state.closed, state.beyond))
                    for pull in may
                }
                continue
            found |= {one for linked in ways for one in _numbered(state, row, linked, may)} or {
                (pull, state._replace(handed=state.handed - {pull}, beyond=True)) for pull in may
            }
        return found or {(None, state) for state in states}
    if row.head is None:
        every = {state: {one for linked in ways for one in _plain(state, row, linked)} for state in states}
        # nobody drives one: only the end of a pull request can have a row then
        return {one for state, some in every.items() for one in some or {(None, state._replace(closed=None))}}
    known = [pull for pull in near if row.head in pull.heads]
    had = known or [pull for pull in near if pull != asked]
    found = {one for state in states for linked in ways for one in _least(state.handed, _newest_of(linked), had)}
    if not known:
        return found or {(None, After(state.handed, beyond=True)) for state in states}
    # none can be the newest one: every newer one was handed back, and no row was kept of it
    lost: set[Told] = {
        (pull, After((state.handed | {one for one in near if one.there(at) and one.number > pull.number}) - {pull}))
        for state in states
        for pull in had
    }
    return found or lost


def _linked(states: Iterable[After], pulls: Sequence[Pull], since: float, at: float) -> frozenset[After]:
    """The task was linked to one more: that is its newest one, or the row before is no word on it."""
    fresh = any(since < pull.linked <= at for pull in pulls)
    return frozenset(state._replace(beyond=False) if fresh else state for state in states)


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
        for head in one.heads if one is not pull else ():
            beside.setdefault(head, set()).add(one.number)
    links = [
        (one.number, NOW + one.linked * MINUTE, None if one.rival is None else NOW + one.rival * MINUTE)
        for one in pulls
    ]
    return {"number": pull.number, "links": links, "beside": beside, "since": NOW + pull.linked * MINUTE}


def _whose(pull: Pull, pulls: Sequence[Pull]) -> parity_waits._Whose:
    own = _reads(pull, pulls)
    places = [parity_waits._Place(*link) for link in own["links"]]
    return parity_waits._Whose(pull.number, set(pull.heads), places, own["beside"], {}, own["since"])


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
    "two have it, and a newer one": _pulls(
        ("a", 7, True, LINKED, None), ("b", 7, False, LINKED + 1, None), ("c", 8, True, LINKED, None)
    ),
}
TIMES = (0.0, 9.0, 11.0)
"""Of the rows: long before, in the pass of, and right after the link of the one linked late, at 10."""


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
    times = TIMES if any(one.linked == 10 for one in pulls) else TIMES[:1]
    rows, known = rows_of(pulls), _known(pull, pulls)
    for node in todo:
        for time in range(node.time, min(node.time + 2, len(times))):
            at, before = times[time], times[node.time]
            states = _linked(node.states, pulls, before, at)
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
            chance.randint(0, 60) + 0.5 if chance.random() < 0.15 else None,
        )
        for index, (name, number) in enumerate(zip("abcd", numbers, strict=False))
    )


def test_longer_rows_are_told_as_every_state_says() -> None:
    """Up to four pull requests with links and rivals at any time, read as the job reads them (`Drive.of`)."""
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
                    found = told(_linked(states, pulls, before, at), row, known, at, pull)
                    states, before = frozenset(state for _, state in found), at
                    wanted[at] = proven(found, row, pull)
            kept = [row.at(at) for at, row in rows]
            drive = Drive.of(kept, own["number"], pull.heads, own["links"], beside=own["beside"], since=own["since"])
            stood = {one.at: one.step != UNREAD or None for one in drive.stood}
            assert {NOW + at * MINUTE: said for at, said in wanted.items() if said is not False} == stood, (pull, rows)
            seen |= {*wanted.values()}
    assert seen == {True, False, None}


BACK, NUMBER = machine.HANDED_BACK, "observe"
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
    assert len(whose.states) == count
