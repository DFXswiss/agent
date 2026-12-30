"""U-HUB-contexts (contracts/changes/PULLS-LINK-STATES.md, "What differs from the rules of before"): the combinations
of the facts the stored state of a link is derived from (`agent_hub.contexts.linkstates.rows_of`), against an oracle in
plain rules: the ones the lists read by before this contract and exactly the differences the contract names.

A case is what a device reported of each link of a pull request - its outcome and the kept state of its conflict watch
-, what the hub holds of the pull request in both of its sources, and the order of the times of all these, equal ones
among them. The two sources are the row of the hub's reader (`core`, in a repository whose reader is in one of the
states `READERS`) and the hub's own read of the named pull request (`name`).

- One link: both sources with every order of the times, and every state of its task (watched or not, an open obligation
  or not).
- Two links, one source: every order of the times and every pair of watched and unwatched links.
- Two links, both sources: every order of up to four times; of five and six times each case takes `SAMPLE` orders, which
  go round over the cases.
- Two links that each say for themselves which pull request they are of, by the hub's tie or by a name alone (`CLAIMS`),
  the same one or another: every pair of these, each with `FEW` orders of its up to six times.

Which of two links the hub's rows are tied to, the obligations and - with both sources - the watched links go round over
these cases, so each of them meets each fact, but not each order of the times. The functions are called alone, without a
database and without a time bound; `test_pr_link_states.py` reads the facts of each of `READERS` from the database."""

from __future__ import annotations

import functools
import itertools
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import NamedTuple

import pytest

from agent_hub.contexts.linkstates import Fact, Row, _ends, rows_of
from tests.platform.hub.contexts.test_pr_link_states import CORE, FACT, NOW, READERS

State = tuple[str, str | None]
OPEN: State = ("open", None)
CLOSED: State = ("ended", "closed")
MERGED: State = ("ended", "merged")
SAMPLE = 25
"""The orders of the times a case of two links takes when it has more than four times."""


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


class Hub(NamedTuple):
    """What the hub holds of the pull request of a link: the state of its reader's row (`none`: the repository has no
    row of it) with the state of that repository's reader, None for a link tied to no pull request of a reader; the
    state of its own read of the named pull request (`none`: not named; `failed after ...`: the newest read failed, the
    one before said that state; `older ...`: a state of before GitHub's last change by the reader's row, as a late
    delivery brings it); and the ranks of the times of the two."""

    core: str = "none"
    reader: str | None = None
    name: str = "none"
    core_at: int | None = None
    name_at: int | None = None
    by_name: bool = False
    """The hub's own record does not tie the link: only its name in the clear says the pull request."""
    pull: str = "R#1"
    """The pull request all of this is of."""

    @property
    def tied(self) -> bool:
        return self.reader is not None and not self.by_name

    @property
    def says(self) -> str | None:
        """The pull request the link is of by the hub's record or by its name; None for a link with neither."""
        return self.pull if self.tied or self.name != "none" else None

    @property
    def seen(self) -> list[tuple[str, int]]:
        """The evidence of the state of the pull request, each with its time. An open row of a repository the reader
        does not keep says nothing any more; an end it saw once stays true. The same of the own read: a failed read
        after it takes an open state back and leaves an end as it was. A state GitHub changed since by the reader's row
        says nothing but a merge."""
        found = []
        if self.core_at is not None and (self.core != "open" or self.reader in ("current", "read_failure")):
            found.append((self.core, self.core_at))
        if self.name_at is not None:
            found.append((self.name.split()[-1], self.name_at))
        return found

    @property
    def why(self) -> str:
        """Why the state is unknown where nothing is seen: what stands in the way of a read."""
        failed = self.name.startswith("failed")
        if self.reader is None:
            return "read_failed" if failed else "not_tied" if self.name == "none" else "not_read_yet"
        if self.reader == "unlisted":
            return "not_core"
        return "read_failed" if failed or self.reader == "read_error" else "not_read_yet"


TOLD = [Told(*pair) for pair in itertools.product((None, "merged", "closed"), (None, "clean", "merged", "closed"))]
TIMED = ("open", "merged", "closed")
"""What a source holds with the time of its read."""
CORES = ("none", *TIMED)
ENDS = ("failed after merged", "failed after closed", "older merged")
"""The own reads whose state counts, with the time of the read that said it, although a newer one failed or GitHub
changed the pull request since."""
NAMES = ("none", *TIMED, *ENDS, "older closed", "older open")
ONE_SOURCE = [
    *(Hub(core, "current") for core in TIMED),
    Hub("open", "read_error"),
    *(Hub(name=name) for name in ("none", *TIMED, "failed after open", "failed after closed")),
]
PAIRS = list(itertools.product((False, True), repeat=2))
PLACES = ((True, True), (True, False), (False, True))
"""Which of two links the hub ties to its row of the pull request."""
SPLITS = (("both", "both"), ("both", "neither"), ("neither", "both"), ("reader", "name"), ("name", "reader"))
"""Which of the hub's two sources each of two links has."""
ROWS = ("none", *TIMED)
CLAIMS = [
    Hub(),
    *(Hub(core, "current") for core in ROWS),
    *(Hub(core, "current", "unread", by_name=True) for core in ROWS),
    *(Hub(name=name) for name in ("unread", *TIMED)),
]
"""What one link of two says of its pull request: nothing; tied by the hub's own record, or only named, each with the
row of the reader; only named, with the hub's own read (`unread`: none yet)."""
FEW = 3
"""The orders of the times a case of two links takes when each of them has what the hub holds for itself."""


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


def holds(hubs: Sequence[Hub]) -> tuple[str, int] | None:
    """What the hub holds of the pull request: a merge, whichever source says it; else the row of its reader while that
    is current; else its newest evidence, whichever source and link it is from. An end is final against older or equally
    old evidence."""
    seen = [each for hub in hubs for each in hub.seen]
    if not seen:
        return None
    for state, at in seen:
        if state == "merged":
            return "merged", at
    seen = [(hub.core, hub.core_at) for hub in hubs if hub.reader == "current" and hub.core_at is not None] or seen
    newest = max(at for _state, at in seen)
    return ("closed" if ("closed", newest) in seen else "open"), newest


def candidates(hubs: Sequence[Hub]) -> list[str]:
    """5: the pull requests the links can be: those the hub's own records tie them to, and only without a tie those
    their names say."""
    tied = {hub.pull for hub in hubs if hub.tied}
    return sorted(tied or {hub.pull for hub in hubs if hub.says is not None} or {"unknown to the hub"})


def expected(links: Sequence[Link], hubs: Sequence[Hub]) -> tuple[list[State], int | None]:
    """The state of each link, and the place of the counted one while the pull request goes on. Of several pull requests
    the links can be, the one that goes on decides, an open one before one the hub knows nothing of; the group has ended
    only where each of them has, by a merge only where each is merged."""
    verdicts = [expected_as(links, hubs, pull) for pull in candidates(hubs)]
    going = [verdict for verdict in verdicts if verdict[1] is not None]
    for state in (OPEN, *(("unknown", reason) for reason in ("read_failed", "not_read_yet", "not_core", "not_tied"))):
        for states, counted in going:
            if state in states:
                return states, counted
    return next((verdict for verdict in verdicts if CLOSED in verdict[0]), verdicts[0])


def expected_as(links: Sequence[Link], hubs: Sequence[Hub], pull: str) -> tuple[list[State], int | None]:
    """The state of each link if they are the pull request `pull`, and the place of the counted one while it goes on:
    `before` with the differences of the contract, each by its number there."""
    # 5: what the hub holds of another pull request, by the name of one of the links, says nothing of this one. That
    # name can also be where the end on the link's own watch comes from: it ends this link alone. Of a link that says
    # another one of the pull requests they can be, a merge does so too; a close is a report like any other, but its
    # time is one of the other pull request
    pulls = candidates(hubs)
    strays = [hub.says not in (None, pull) for hub in hubs]
    ends = [("merged",) if hub.says in pulls else ("merged", "closed") for hub in hubs]
    alone = [stray and link.told.watch in own for link, stray, own in zip(links, strays, ends, strict=True)]
    merged = [own and link.told.watch == "merged" for link, own in zip(links, alone, strict=True)]
    told = [
        link._replace(told=Told(link.told.outcome, None)) if own else link._replace(watch_at=None) if stray else link
        for link, own, stray in zip(links, alone, strays, strict=True)
    ]
    hubs = [Hub() if stray else hub for hub, stray in zip(hubs, strays, strict=True)]
    held = holds(hubs)
    # 1: a merge ends every link, whoever says it: before, a link beside a merged one stayed in the list of its task,
    # and a merge only the hub held ended nothing
    if (held is not None and held[0] == "merged") or any(link.told.merged for link in told):
        return [MERGED] * len(links), None
    # 2: so does a close the hub holds
    if held is not None and held[0] == "closed":
        return [MERGED if own else CLOSED for own in merged], None
    if any(alone):
        # the other link of two decides, with the close a device reported of this one; this one shows its own end
        own_end = alone.index(True)
        place = 1 - own_end
        [state], still = decided([told[place]], [hubs[place]], held, told[own_end].closes)
        states = [state, state]
        states[own_end] = MERGED if merged[own_end] else CLOSED
        return states, None if still is None else place
    return decided(told, hubs, held)


def stored(links: Sequence[Link], hubs: Sequence[Hub]) -> dict[int, str]:
    """The links whose watch rows take an end, by their places: those no device reported as ended, of a pull request
    that has. Where the links say more than one, only a link of the one they are, and only an end the hub holds of
    exactly that one. A close only a failed read says is stored on none."""

    def end(hubs: Sequence[Hub]) -> str | None:
        states, counted = expected(links, hubs)
        return None if counted is not None else "closed" if CLOSED in states else "merged"

    sure = [hub._replace(name="unread", name_at=None) if hub.name == "failed after closed" else hub for hub in hubs]
    ending = end(hubs)
    if ending is None or end(sure) != ending:
        return {}
    places = [place for place, link in enumerate(links) if not link.told.ended]
    if len({hub.says for hub in hubs} - {None}) > 1:
        pulls = candidates(hubs)
        mine = [hub for hub in sure if hub.says == pulls[0]]
        held = holds(mine)
        known = len(pulls) == 1 and held is not None and held[0] == ending
        places = [place for place in places if known and hubs[place].says == pulls[0]]
    return dict.fromkeys(places, ending)


def decided(
    links: Sequence[Link], hubs: Sequence[Hub], held: tuple[str, int] | None, besides: Sequence[int] = ()
) -> tuple[list[State], int | None]:
    """The rest of `expected_as`: the hub holds no end of the pull request, and nobody says it is merged. `besides`: the
    times of the closes of a link that is not among `links`."""
    going, counted = before(links)
    if not any(going):
        # 3: closed for every link, the pull request is open again once the hub read it as open after every close. All
        # links are open then, and count by the same order. Before, only a kept `closed` of a closed task's link
        # without an outcome went back to `checking` (`pulls.linked`); every other one stayed ended until a device
        # reported it as open
        if held is not None and held[1] > max([*besides, *(at for link in links for at in link.closes)]):
            return [OPEN] * len(links), max(range(len(links)), key=lambda at: (links[at].watched, at))
        return [CLOSED] * len(links), None
    # 4: open is only what the hub holds as open; before, every link that had not ended was. The reason is the best one
    # of the links
    reasons = [hub.why for hub in hubs]
    best = next(reason for reason in ("read_failed", "not_read_yet", "not_core", "not_tied") if reason in reasons)
    goes: State = OPEN if held is not None else ("unknown", best)
    return [goes if mine else CLOSED for mine in going], counted


# --- the facts -------------------------------------------------------------------------------------------------------


@functools.cache
def orders(count: int) -> list[tuple[int, ...]]:
    """Every order of `count` times, equal ones among them, as the rank of each."""
    every = itertools.product(range(count), repeat=count)
    return [ranks for ranks in every if set(ranks) == set(range(max(ranks, default=-1) + 1))]


def fact(place: int, link: Link, hub: Hub) -> Fact:
    """The facts of a link, the later one of two the newer. A state of the own read that says nothing any more has here
    a time after all others, which must count as little as any."""

    def at(rank: int | None) -> datetime | None:
        return None if rank is None else NOW + timedelta(minutes=rank)

    listed, readable, current = (False, False, False) if hub.reader is None else READERS[hub.reader]
    core = None if hub.core == "none" else hub.core
    failed = hub.name.startswith("failed")
    return replace(
        FACT,
        pull=hub.says,
        tied=hub.tied,
        listed=listed,
        readable=readable,
        current=current and core is not None,
        outdated=hub.name.startswith("older"),
        core=core,
        core_at=at(hub.core_at),
        opened_at=None if core is None else CORE.opened_at,
        named=hub.name != "none",
        read=None if hub.name in ("none", "unread") else hub.name.split()[-1],
        read_at=at(9 if hub.name_at is None else hub.name_at),
        read_error="failed" if failed else None,
        tag="ab"[place],
        created_at=FACT.created_at + timedelta(minutes=place),
        outcome=link.told.outcome,
        outcome_seen_at=at(link.outcome_at),
        watch=link.told.watch,
        watch_at=at(link.watch_at),
        worked=link.watched,
        obligated=link.obligated,
    )


def of(hub: Hub, sources: str) -> Hub:
    """What of `hub` a link holds that is tied to `both` sources, to the `reader`, to the `name` or to `neither`."""
    if sources == "reader":
        return hub._replace(name="none", name_at=None)
    if sources == "name":
        return Hub(name=hub.name, name_at=hub.name_at)
    return hub if sources == "both" else Hub()


def timed(
    told: Sequence[Told], hub: Hub, turn: int | None = None
) -> Iterator[tuple[list[tuple[int | None, int | None]], Hub]]:
    """Every order of the times of a case: those of each link's outcome and watch, and those of the hub's two reads.
    With `turn`, of more than four times `SAMPLE` of the orders, other ones for each turn."""
    present = [value is not None for each in told for value in each] + [hub.core in TIMED, hub.name in (*TIMED, *ENDS)]
    every = orders(sum(present))
    if turn is not None and sum(present) > 4:
        step = len(every) // SAMPLE
        every = every[turn % step :: step][:SAMPLE]
    for ranks in every:
        left = iter(ranks)
        times = [next(left) if there else None for there in present]
        yield (
            list(zip(times[:-2:2], times[1:-2:2], strict=True)),
            hub._replace(core_at=times[-2], name_at=times[-1]),
        )


def each_timed(told: Sequence[Told], hubs: Sequence[Hub], turn: int) -> Iterator[tuple[list[Link], list[Hub]]]:
    """`FEW` orders of the times of a case whose links each have what the hub holds for themselves, other ones for each
    turn, with the watched links and the obligations going round."""
    present = [value is not None for each in told for value in each]
    present += [source in TIMED for hub in hubs for source in (hub.core, hub.name)]
    count = sum(present)
    for place in range(FEW):
        now = turn * FEW + place
        mixed = now * 2654435761 % 2**32  # a rank for each time from the digits of one number, equal ones among them
        left = iter([mixed // count**at % count for at in range(count)])
        times = [next(left) if there else None for there in present]
        watched, owed = PAIRS[now % 4], PAIRS[now // 4 % 4]
        yield (
            [Link(each, times[2 * at], times[2 * at + 1], watched[at], owed[at]) for at, each in enumerate(told)],
            [hub._replace(core_at=times[4 + 2 * at], name_at=times[5 + 2 * at]) for at, hub in enumerate(hubs)],
        )


def wrong(links: Sequence[Link], hubs: Sequence[Hub]) -> str | None:
    """What the rows of a case show otherwise than the oracle, None for nothing."""
    facts = [fact(place, link, hubs[place]) for place, link in enumerate(links)]
    rows = rows_of(facts, {}, NOW)
    states, counted = expected(links, hubs)
    settled = {facts[place].key: end for place, end in stored(links, hubs).items()}
    found = [(row.state, row.reason) for row in rows]
    chosen = [place for place, row in enumerate(rows) if row.counted]
    whole: list[tuple[str, bool]] = [
        ("the state of each link", found == states),
        ("one link counts", len(chosen) == 1),
        ("the link that counts", counted is None or chosen == [counted]),
        ("the state of the pull request", counted is None or found[chosen[0]] == states[counted]),
        ("no list holds an ended pull request", counted is not None or found[chosen[0]][0] == "ended"),
        ("the ends for the watch rows", _ends(facts) == settled),
        ("stale", [row.stale for row in rows] == [state == OPEN for state in states]),
        ("the obligation", [row.obligated for row in rows] == [link.obligated for link in links]),
        ("what only the counted open link has", all(_plain(row) for row in rows if not (row.counted and row.stale))),
        # the two sentences the reviews asked for, without the oracle
        ("a merge is never open", OPEN not in [found[at] for at, link in enumerate(links) if link.told.merged]),
        ("an ended link beside one that goes on is not open", not _own_end_is_open(links, found)),
    ]
    broken = [name for name, holds in whole if not holds]
    return f"{', '.join(broken)}: {links} {hubs}: {found}, not {states}" if broken else None


def _plain(row: Row) -> bool:
    return (row.kept, row.untold, row.auto, row.rank) == (None, False, None, 5)


def _own_end_is_open(links: Sequence[Link], found: Sequence[State]) -> bool:
    beside = any(not link.told.ended for link in links)
    return beside and any(link.told.ended and state == OPEN for link, state in zip(links, found, strict=True))


# --- the table -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("core", "reader"), [("none", None), *itertools.product(CORES, READERS)])
def test_every_combination_of_the_facts_of_one_link(core: str, reader: str | None) -> None:
    """Both sources together, each alone and none."""
    broken = []
    for told, name in itertools.product(TOLD, NAMES):
        if core == "none" and name.startswith("older"):
            continue  # older than the reader's row, which there is none of
        for [times], hub in timed([told], Hub(core, reader, name)):
            for watched, obligated in PAIRS:
                broken.append(wrong([Link(told, *times, watched, obligated)], [hub]))
    assert [case for case in broken if case is not None][:5] == []


@pytest.mark.parametrize("held", ONE_SOURCE, ids=lambda hub: f"{hub.core}-{hub.reader}-{hub.name}")
@pytest.mark.parametrize("first", TOLD, ids=lambda told: f"{told.outcome}-{told.watch}")
def test_every_combination_of_the_facts_of_two_links_of_one_pull_request(first: Told, held: Hub) -> None:
    broken = []
    turn = itertools.count()
    for second in TOLD:
        for times, hub in timed([first, second], held):
            for watched in PAIRS:
                now = next(turn)
                owed, places = PAIRS[now // 4 % 4], PLACES[now % 3]
                links = [
                    Link(told, *times[place], watched[place], owed[place]) for place, told in enumerate((first, second))
                ]
                broken.append(wrong(links, [hub if tied else Hub() for tied in places]))
    assert [case for case in broken if case is not None][:5] == []


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("first", TOLD, ids=lambda told: f"{told.outcome}-{told.watch}")
def test_the_two_sources_of_the_hub_together_for_two_links_of_one_pull_request(first: Told, reader: str) -> None:
    broken = []
    case = itertools.count()
    turn = itertools.count()
    for second, core, name in itertools.product(TOLD, CORES, NAMES[1:]):
        if core == "none" and name.startswith("older"):
            continue
        for times, hub in timed([first, second], Hub(core, reader, name), next(case)):
            now = next(turn)
            watched, owed, split = PAIRS[now % 4], PAIRS[now // 4 % 4], SPLITS[now % 5]
            links = [
                Link(told, *times[place], watched[place], owed[place]) for place, told in enumerate((first, second))
            ]
            broken.append(wrong(links, [of(hub, sources) for sources in split]))
    assert [found for found in broken if found is not None][:5] == []


@pytest.mark.parametrize("pull", ["R#1", "R#2"], ids=["the same", "another"])
@pytest.mark.parametrize("first", TOLD, ids=lambda told: f"{told.outcome}-{told.watch}")
def test_two_links_whose_tie_or_name_says_the_same_or_another_pull_request(first: Told, pull: str) -> None:
    """What each link is tied to or named as, its pull request being the one of the other link or not."""
    broken = []
    turn = itertools.count()
    for second, mine, other in itertools.product(TOLD, CLAIMS, CLAIMS):
        if pull != "R#1" and None in (mine.says, other.says):
            continue  # a link that says nothing contradicts nothing: the cases of "the same"
        for links, hubs in each_timed([first, second], [mine, other._replace(pull=pull)], next(turn)):
            broken.append(wrong(links, hubs))
            if pull != "R#1":  # without the oracle: which of the two pull requests is named first decides nothing
                turned = [hub._replace(pull="R#2" if hub.pull == "R#1" else "R#1") for hub in hubs]
                broken.append(None if shown(links, hubs) == shown(links, turned) else f"turned: {links} {hubs}")
    assert [case for case in broken if case is not None][:5] == []


def shown(links: Sequence[Link], hubs: Sequence[Hub]) -> list[tuple[str, str | None, bool]]:
    """The state of each link and whether it is the counted one."""
    rows = rows_of([fact(place, link, hubs[place]) for place, link in enumerate(links)], {}, NOW)
    return [(row.state, row.reason, row.counted) for row in rows]


@pytest.mark.parametrize("by_name", [False, True], ids=["ties", "names"])
@pytest.mark.parametrize("pulls", [("R#1", "R#2"), ("R#2", "R#1")], ids=["in order", "turned"])
def test_a_kept_close_ends_no_link_alone_where_ties_or_names_contradict_each_other(
    pulls: tuple[str, str], by_name: bool
) -> None:
    """The case of the review of 95fa00f2: each watch kept a close at 0, and each pull request was read as open at 1."""
    links = [Link(Told(None, "closed"), None, 0, False, False)] * 2
    hubs = [Hub("open", "current", "unread", core_at=1, by_name=by_name, pull=pull) for pull in pulls]
    assert wrong(links, hubs) is None
    assert shown(links, hubs) == [(*OPEN, False), (*OPEN, True)]
    # the close of the one read as open before it is the last word on that one, and the other one is open all the same
    links[0] = links[0]._replace(watch_at=2)
    assert wrong(links, hubs) is None
    assert shown(links, hubs) == [(*OPEN, False), (*OPEN, True)]


ELSEWHERE = Hub("merged", "current", "unread", 3, by_name=True, pull="R#2")
"""The reader's row of a merged pull request, found by the name of a link alone."""


@pytest.mark.parametrize(
    ("core", "beside", "state"),
    [
        # the case of the review: the other link is named by a member as another, merged pull request
        ("open", ELSEWHERE, OPEN),
        # the hub's own read of that name says it
        ("open", Hub(name="merged", name_at=3, pull="R#2"), OPEN),
        # a name of the same pull request ends both, as before
        ("open", ELSEWHERE._replace(pull="R#1"), MERGED),
        # two ties that contradict each other: the open one goes on, and a merge of each ends the group
        ("open", ELSEWHERE._replace(by_name=False), OPEN),
        ("merged", ELSEWHERE._replace(by_name=False), MERGED),
    ],
    ids=["another by name", "another by its own read", "the same", "two ties", "two merged ties"],
)
def test_a_name_of_another_pull_request_never_ends_a_group(core: str, beside: Hub, state: State) -> None:
    """A closed task's link nobody watches, tied to an open pull request, whose watch kept a conflict, beside a watched
    link of an open task."""
    links = [Link(Told(None, "conflict"), None, 1, False, False), Link(Told(None, None), None, None, True, False)]
    hubs = [Hub(core, "current", core_at=2), beside]
    assert wrong(links, hubs) is None
    rows = rows_of([fact(place, link, hubs[place]) for place, link in enumerate(links)], {}, NOW)
    assert [(row.state, row.reason, row.counted) for row in rows] == [(*state, False), (*state, True)]


def test_a_merge_the_watch_kept_by_a_wrong_name_ends_its_own_link_alone() -> None:
    """`pulls.linked.settle` stores the end of the named pull request on the watch row of a closed task's link."""
    links = [Link(Told(None, "clean"), None, 1, False, False), Link(Told(None, "merged"), None, 4, True, False)]
    hubs = [Hub("open", "current", core_at=2), ELSEWHERE]
    assert wrong(links, hubs) is None
    rows = rows_of([fact(place, link, hubs[place]) for place, link in enumerate(links)], {}, NOW)
    assert [(row.state, row.reason, row.counted) for row in rows] == [(*OPEN, True), (*MERGED, False)]


def test_a_close_the_watch_kept_by_a_wrong_name_is_none_of_the_group() -> None:
    """The tied link was reported closed at 0 and its pull request read as open at 1. The later close is on the watch of
    the link named as another pull request: that link has ended for itself, the pull request is open again."""
    links = [Link(Told("closed", None), 0, None, False, False), Link(Told(None, "closed"), None, 2, False, False)]
    hubs = [Hub("open", "current", core_at=1), Hub("closed", "current", "unread", 2, by_name=True, pull="R#2")]
    assert wrong(links, hubs) is None
    rows = rows_of([fact(place, link, hubs[place]) for place, link in enumerate(links)], {}, NOW)
    assert [(row.state, row.reason, row.counted) for row in rows] == [(*OPEN, True), (*CLOSED, False)]


@pytest.mark.parametrize(
    ("core", "name", "fails", "current"),
    [
        # the case of the review: the reader fails, its row still says open, the hub's own read saw the close
        (("open", 2), ("closed", 3), CLOSED, OPEN),
        (("open", 2), ("closed", 2), CLOSED, OPEN),
        (("open", 2), ("merged", 3), MERGED, MERGED),
        (("open", 2), ("merged", 1), MERGED, MERGED),
        # a later read that failed takes nothing from it, and the time of the read that saw it still counts
        (("open", 2), ("failed after closed", 3), CLOSED, OPEN),
        (("open", 2), ("failed after closed", 1), OPEN, OPEN),
        (("open", 2), ("failed after merged", 1), MERGED, MERGED),
        # a late delivery: read last, and of before the change of GitHub the reader's row holds
        (("open", 2), ("older closed", None), OPEN, OPEN),
        (("closed", 2), ("older open", None), CLOSED, CLOSED),
        # no newer evidence against it: the row the reader left counts on, after the close the watch kept
        (("open", 2), ("none", None), OPEN, OPEN),
        # opened again since, by either source; the reader's row alone decides while it is current
        (("open", 4), ("closed", 3), OPEN, OPEN),
        (("closed", 2), ("open", 3), OPEN, CLOSED),
        (("closed", 2), ("open", 2), CLOSED, CLOSED),
        (("closed", 3), ("open", 2), CLOSED, CLOSED),
        (("merged", 2), ("open", 3), MERGED, MERGED),
    ],
)
def test_the_own_read_decides_only_while_the_reader_fails(
    core: tuple[str, int], name: tuple[str, int | None], fails: State, current: State
) -> None:
    """One link of a closed task without an outcome, whose watch kept a close at 1."""
    link = Link(Told(None, "closed"), None, 1, False, False)
    for reader, state in (("read_failure", fails), ("current", current)):
        hub = Hub(core[0], reader, name[0], core[1], name[1])
        assert wrong([link], [hub]) is None
        [row] = rows_of([fact(0, link, hub)], {}, NOW)
        assert (row.state, row.reason) == state


def test_the_table_holds_every_order_of_the_times() -> None:
    """1, 3, 13, 75 and 541 orders of one to five times: the numbers of the weak orders."""
    assert [len(orders(count)) for count in range(6)] == [1, 1, 3, 13, 75, 541]
