"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, "What differs from the rules of before"): every combination
of the facts the stored state of a link is derived from (`agent_hub.contexts.linkstates.rows_of`), against an oracle in
plain rules: the ones the lists read by before this contract and exactly the differences the contract names.

A case is what a device reported of each link of a pull request - its outcome and the kept state of its conflict watch
-, what the hub holds of the pull request, and the order of the times of all these, equal ones among them. Each case of
one link is built with every state of its task (watched or not, an open obligation or not), from each of the hub's two
sources. Each case of two links is built with every pair of watched and unwatched links; which of the links the hub's
row is tied to, its source and the obligations go round over these cases, so each of them meets each fact, but not each
order of the times. The functions are called alone, without a database and without a time bound."""

from __future__ import annotations

import functools
import itertools
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import NamedTuple

import pytest

from agent_hub.contexts.linkstates import Fact, Row, rows_of
from tests.platform.hub.contexts.test_pr_link_states import CORE, FACT, NAMED, NOW

State = tuple[str, str | None]
OPEN: State = ("open", None)
CLOSED: State = ("ended", "closed")
MERGED: State = ("ended", "merged")


class Told(NamedTuple):
    """What a device reported of a link: its outcome and the kept state of its watch (`clean`: one that goes on)."""

    outcome: str | None
    watch: str | None

    @property
    def ended(self) -> bool:
        return self.outcome is not None or self.watch in ("merged", "closed")

    @property
    def merged(self) -> bool:
        return "merged" in self


class Link(NamedTuple):
    """A link of a case: what was told of it, the ranks of the two times, and its task."""

    told: Told
    outcome_at: int | None
    watch_at: int | None
    watched: bool
    obligated: bool

    @property
    def closes(self) -> list[int]:
        """The times of what says it is closed."""
        times = ((self.told.outcome, self.outcome_at), (self.told.watch, self.watch_at))
        return [at for state, at in times if state == "closed" and at is not None]


TOLD = [Told(*pair) for pair in itertools.product((None, "merged", "closed"), (None, "clean", "merged", "closed"))]
HUB = ("none", "unreadable", "open", "merged", "closed")
TIMED = ("open", "merged", "closed")
"""What the hub holds with the time of its read."""
PAIRS = list(itertools.product((False, True), repeat=2))
PLACES = ((True, True), (True, False), (False, True))
"""Which of two links the hub ties to its row of the pull request."""


# --- the oracle ------------------------------------------------------------------------------------------------------


def before(links: Sequence[Link]) -> tuple[list[bool], int | None]:
    """The rules of before the contract: which links the list of a task held as open (`store.OPEN_FILTER`, `same.
    not_ended`: no outcome, no kept `merged` or `closed`), and the one link the list and the figures of the workgroup
    held for the pull request (`same.counted_link`, `store.open_counts`): none once a link is merged (`same.merged`),
    else of those not ended a watched one, then the newest, which is the last of `links`."""
    going = [not link.told.ended for link in links]
    if any(link.told.merged for link in links) or not any(going):
        return going, None
    return going, max((place for place in range(len(links)) if going[place]), key=lambda at: (links[at].watched, at))


def expected(links: Sequence[Link], hub: str, hub_at: int | None) -> tuple[list[State], int | None]:
    """The state of each link, and the place of the counted one while the pull request goes on: `before` with the
    differences of the contract, each by its number there."""
    going, counted = before(links)
    # 1: a merge ends every link, whoever says it: before, a link beside a merged one stayed in the list of its task,
    # and a merge only the hub held ended nothing
    if hub == "merged" or any(link.told.merged for link in links):
        return [MERGED] * len(links), None
    # 2: so does a close the hub holds
    if hub == "closed":
        return [CLOSED] * len(links), None
    if not any(going):
        # 3: closed for every link, the pull request is open again once the hub read it as open after every close;
        # before, it stayed ended until a device reported it. All links are open then, and count by the same order
        newest = max(at for link in links for at in link.closes)
        if hub == "open" and hub_at is not None and hub_at > newest:
            return [OPEN] * len(links), max(range(len(links)), key=lambda at: (links[at].watched, at))
        return [CLOSED] * len(links), None
    # 4: open is only what the hub holds as open; before, every link that had not ended was
    goes = {"open": OPEN, "unreadable": ("unknown", "read_failed"), "none": ("unknown", "not_tied")}[hub]
    return [goes if mine else CLOSED for mine in going], counted


# --- the facts -------------------------------------------------------------------------------------------------------


@functools.cache
def orders(count: int) -> list[tuple[int, ...]]:
    """Every order of `count` times, equal ones among them, as the rank of each."""
    every = itertools.product(range(count), repeat=count)
    return [ranks for ranks in every if set(ranks) == set(range(max(ranks, default=-1) + 1))]


@functools.cache
def fact(place: int, link: Link, hub: str, hub_at: int | None, source: str) -> Fact:
    """The facts of a link, the later one of two the newer; `hub` is `none` for a link the hub ties to no row."""

    def at(rank: int | None) -> datetime | None:
        return None if rank is None else NOW + timedelta(minutes=rank)

    held = FACT
    if hub != "none" and source == "reader":
        held = replace(CORE, readable=False) if hub == "unreadable" else replace(CORE, core=hub, core_at=at(hub_at))
    elif hub != "none":
        failed = replace(NAMED, read_error="failed")
        held = failed if hub == "unreadable" else replace(NAMED, read=hub, read_at=at(hub_at))
    return replace(
        held,
        tag="ab"[place],
        created_at=FACT.created_at + timedelta(minutes=place),
        outcome=link.told.outcome,
        outcome_seen_at=at(link.outcome_at),
        watch=link.told.watch,
        watch_at=at(link.watch_at),
        worked=link.watched,
        obligated=link.obligated,
    )


def timed(told: Sequence[Told], hub: str) -> Iterator[tuple[list[tuple[int | None, int | None]], int | None]]:
    """Every order of the times of a case: those of each link's outcome and watch, and the one of the hub's read."""
    present = [value is not None for each in told for value in each] + [hub in TIMED]
    for ranks in orders(sum(present)):
        left = iter(ranks)
        times = [next(left) if there else None for there in present]
        yield list(zip(times[:-1:2], times[1:-1:2], strict=True)), times[-1]


def wrong(links: Sequence[Link], hub: str, hub_at: int | None, facts: Sequence[Fact]) -> str | None:
    """What the rows of a case show otherwise than the oracle, None for nothing."""
    rows = rows_of(facts, {}, NOW)
    states, counted = expected(links, hub, hub_at)
    found = [(row.state, row.reason) for row in rows]
    chosen = [place for place, row in enumerate(rows) if row.counted]
    whole: list[tuple[str, bool]] = [
        ("the state of each link", found == states),
        ("one link counts", len(chosen) == 1),
        ("the link that counts", counted is None or chosen == [counted]),
        ("the state of the pull request", counted is None or found[chosen[0]] == states[counted]),
        ("no list holds an ended pull request", counted is not None or found[chosen[0]][0] == "ended"),
        ("stale", [row.stale for row in rows] == [state == OPEN for state in states]),
        ("the obligation", [row.obligated for row in rows] == [link.obligated for link in links]),
        ("what only the counted open link has", all(_plain(row) for row in rows if not (row.counted and row.stale))),
        # the two sentences the reviews asked for, without the oracle
        ("a merge is never open", not any(link.told.merged for link in links) or OPEN not in found),
        ("an ended link beside one that goes on is not open", not _own_end_is_open(links, found)),
    ]
    broken = [name for name, holds in whole if not holds]
    return f"{', '.join(broken)}: {links} hub={hub}@{hub_at}: {found}, not {states}" if broken else None


def _plain(row: Row) -> bool:
    return (row.kept, row.untold, row.auto, row.rank) == (None, False, None, 5)


def _own_end_is_open(links: Sequence[Link], found: Sequence[State]) -> bool:
    beside = any(not link.told.ended for link in links)
    return beside and any(link.told.ended and state == OPEN for link, state in zip(links, found, strict=True))


# --- the table -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("hub", HUB)
def test_every_combination_of_the_facts_of_one_link(hub: str) -> None:
    broken = []
    for told, source in itertools.product(TOLD, ("reader", "name")):
        for [times], hub_at in timed([told], hub):
            for watched, obligated in PAIRS:
                link = Link(told, *times, watched, obligated)
                broken.append(wrong([link], hub, hub_at, [fact(0, link, hub, hub_at, source)]))
    assert [case for case in broken if case is not None][:5] == []


@pytest.mark.parametrize("hub", HUB)
@pytest.mark.parametrize("first", TOLD, ids=lambda told: f"{told.outcome}-{told.watch}")
def test_every_combination_of_the_facts_of_two_links_of_one_pull_request(first: Told, hub: str) -> None:
    broken = []
    turn = itertools.count()
    for second in TOLD:
        for times, hub_at in timed([first, second], hub):
            for watched in PAIRS:
                now = next(turn)
                owed, places, source = PAIRS[now // 4 % 4], PLACES[now % 3], ("reader", "name")[now // 12 % 2]
                links = [
                    Link(told, *times[place], watched[place], owed[place]) for place, told in enumerate((first, second))
                ]
                facts = [
                    fact(place, link, hub, hub_at, source) if places[place] else fact(place, link, "none", None, source)
                    for place, link in enumerate(links)
                ]
                broken.append(wrong(links, hub, hub_at, facts))
    assert [case for case in broken if case is not None][:5] == []


def test_the_table_holds_every_order_of_the_times() -> None:
    """1, 3, 13, 75 and 541 orders of one to five times: the numbers of the weak orders."""
    assert [len(orders(count)) for count in range(6)] == [1, 1, 3, 13, 75, 541]
