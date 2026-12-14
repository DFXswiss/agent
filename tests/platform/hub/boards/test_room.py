"""U-HUB-boards (ADR-906 section 3, "A spread"; work package WM-05): a move of several tasks fits whenever its gap holds
as many ranks, and `409 conflict` (`rank`) means no room.

The second review on c70e9d6a: after a spread the midpoint of the widened gap was a prefix of the rank above it, so
the next rank above that midpoint needed 41 characters and a move of two or more tasks was refused for good although
the gap was 36^16 wide. `agent_hub.boards.ranks.fill` now takes `agent_hub.boards.rank.place` where the midpoints do
not fit: the shortest rank in each of `count + 1` equal parts of the gap, which fits whenever the gap holds `count`
ranks (`rank.room`, the values of 40 digits between less the heads among them)."""

from __future__ import annotations

import random

import pytest

from agent_hub.boards import rank, ranks
from tests.platform.hub.boards.support import capture, move, order, rank_many, rank_of, refusal
from tests.platform.hub.tasks.support import Desk

# ------------------------------------------------------------------------------------------------ the pure placement


def _counted(low: str, high: str) -> int:
    """`rank.room` by counting: every value between, less those whose text is a head (small gaps only)."""
    return sum(1 for found in range(rank.value(low) + 1, rank.value(high)) if not rank.insert_form(rank.text(found)))


def _valid(low: str, high: str, found: list[str], count: int) -> bool:
    return (
        len(found) == count
        and all(rank.valid(value) and not rank.insert_form(value) for value in found)
        and [low, *found] == sorted({low, *found})
        and (not found or found[-1] < high)
    )


def _gaps(chooser: random.Random) -> list[tuple[str, str]]:
    """Random gaps of every length, adjacent values, values one unit of every length apart, and heads around."""
    found: list[tuple[str, str]] = []
    for _ in range(150):
        length = chooser.randint(1, rank.MAX)
        low = "".join(chooser.choice(rank.DIGITS) for _ in range(length - 1)) + chooser.choice(rank.DIGITS[1:])
        for distance in (1, 2, 3, 50, 101, rank.BASE ** chooser.randint(0, 30), chooser.randint(1, rank.BASE**20)):
            top = rank.value(low) + distance
            if top < rank.BASE**rank.MAX:
                found.append((low, rank.text(top)))
        unit = rank.BASE ** (rank.MAX - length)
        if rank.value(low) + unit < rank.BASE**rank.MAX:
            found.append((low, rank.text(rank.value(low) + unit)))  # one unit of its own length above
    for number in (0, 5, 10**15, rank.HEADS - 1):
        head = rank.value(rank.head(number))
        found += [(rank.text(head - 2), rank.text(head + 2)), (rank.text(head - 1), rank.text(head + 1))]
    found.append(("", rank.text(1)))
    found.append(("", rank.text(4)))
    return [(low, high) for low, high in found if low < high]


def test_place_and_fill_fit_whenever_the_gap_has_room() -> None:
    chooser = random.Random(1076)
    for low, high in _gaps(chooser):
        room = rank.room(low, high)
        if rank.value(high) - rank.value(low) < 5000:
            assert room == _counted(low, high), (low, high)
        for count in (1, 2, 3, chooser.randint(4, 99), 100):
            placed = rank.place(low, high, count)
            filled = ranks.fill(low, high, count)
            if room >= count:
                assert placed is not None, (low, high, count)
                assert _valid(low, high, placed, count), (low, high, count, placed)
                assert _valid(low, high, filled, count), (low, high, count, filled)
            else:
                assert placed is None, (low, high, count)
                assert not _valid(low, high, filled, count), (low, high, count)
                assert _counted(low, high) < count, (low, high, count)


def _edges() -> list[tuple[str, str]]:
    """At every length 1..`MAX`: a rank of that length and the value right above it, two above it, one unit of its own
    length above it, and a head one value above it - the gaps where the room is smallest or a prefix is near."""
    chooser = random.Random(906)
    found: list[tuple[str, str]] = []
    for length in range(1, rank.MAX + 1):
        low = "".join(chooser.choice(rank.DIGITS) for _ in range(length - 1)) + chooser.choice(rank.DIGITS[1:])
        start = rank.value(low)
        for distance in (1, 2, 3, rank.BASE ** (rank.MAX - length), rank.BASE ** (rank.MAX - length) + 1):
            if start + distance < rank.BASE**rank.MAX:
                found.append((low, rank.text(start + distance)))
    return [(low, high) for low, high in found if low < high]


@pytest.mark.parametrize("count", range(1, ranks.MOVE_MAX + 1))
def test_fill_fits_every_count_at_every_length_or_the_gap_has_no_room(count: int) -> None:
    """`fill` answers `count` ranks strictly increasing inside the gap and within `MAX`, or the gap holds fewer than
    `count` ranks - counted value by value wherever `rank.room` says so."""
    for low, high in _edges():
        filled = ranks.fill(low, high, count)
        if rank.room(low, high) >= count:
            assert _valid(low, high, filled, count), (low, high, count, filled)
        else:
            assert _counted(low, high) < count, (low, high, count)
            assert rank.place(low, high, count) is None, (low, high, count)


def test_place_takes_the_shortest_ranks_of_equal_parts() -> None:
    assert rank.place("", "1", 0) == []
    assert rank.place("1", "2", 1) == ["1i"]
    assert rank.place("", "1", 2) == ["0c", "0o"]
    # the case of the review: the rank above stands one unit above the gap's lower end plus the shift
    low = "0" * 10 + "i"
    high = rank.text(rank.value(low) + rank.SHIFT + 1)
    assert not ranks._fits(rank.spread(low, high, 2))
    found = rank.place(low, high, 2)
    assert found is not None
    assert _valid(low, high, found, 2)
    assert max(len(value) for value in found) <= 25


def test_place_steps_over_a_head_and_never_takes_one() -> None:
    head = rank.value(rank.head(7))
    # the only value of a part is a head: the first ranks above the gap's lower end are taken instead
    assert rank.place(rank.text(head - 1), rank.text(head + 2), 1) == [rank.text(head + 1)]
    assert rank.place(rank.text(head - 2), rank.text(head + 1), 1) == [rank.text(head - 1)]
    assert rank.place(rank.text(head - 1), rank.text(head + 1), 1) is None
    # two ranks between one below a head and three above it: the first part holds only the head, so the two ranks
    # are the first two above the lower end that are no head
    assert rank.place(rank.text(head - 1), rank.text(head + 3), 2) == [rank.text(head + 1), rank.text(head + 2)]
    assert rank.room(rank.text(head - 1), rank.text(head + 1)) == 0
    # where a shorter candidate of a part is a head, a longer one is taken
    found = rank._shortest(head, head + rank.BASE**5)
    assert found is not None
    assert not rank.insert_form(found)
    assert rank.value(found) > head
    assert rank._shortest(head, head + 1) is None


# ----------------------------------------------------------------------------------------- through the routes


def _ok(answer: object) -> None:
    assert getattr(answer, "status_code", None) == 200, getattr(answer, "text", answer)


@pytest.mark.parametrize("count", [2, 3, 10, 100])
def test_a_move_of_several_after_a_neighbour_one_unit_above_fits(desk: Desk, count: int) -> None:
    """The reviewer's deterministic case: `b` stands one unit of the 40th digit above `a`; a move of 2, 3, 10 or
    100 tasks after `a` spreads and is answered 200 with the order kept - also again afterwards."""
    a, b = capture(desk), capture(desk)
    movers = [capture(desk) for _ in range(count)]
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", rank_of(desk, a).ljust(39, "0") + "1", b)
    _ok(rank_many(desk, movers, after=a))
    assert order(desk, [a, b, *movers]) == [a, *movers, b]
    _ok(rank_many(desk, list(reversed(movers)), after=a))
    assert order(desk, [a, b, *movers]) == [a, *reversed(movers), b]
    _ok(move(desk, movers[0], after=a))


def test_moves_of_many_fit_before_the_smallest_rank(desk: Desk) -> None:
    """Single moves of the last task before the first until the first holds the smallest rank of 40 digits; then
    moves of 2, 3 and 100 tasks before it are answered 200 and keep the order named."""
    tasks = [capture(desk) for _ in range(rank.MAX)]
    smallest = rank.text(1)
    first = min(tasks, key=lambda task: rank_of(desk, task))
    for _ in range(600):
        if rank_of(desk, first) == smallest:
            break
        last = max(tasks, key=lambda task: rank_of(desk, task))
        _ok(move(desk, last, before=first))
        first = last
    assert rank_of(desk, first) == smallest
    more = [capture(desk) for _ in range(ranks.MOVE_MAX + 5)]
    for named in (more[:2], more[2:5], more[5:]):
        _ok(rank_many(desk, named, before=first))
        assert order(desk, [*named, first]) == [*named, first]
        first = named[0]


def test_the_reviewers_loop_of_4000_requests_is_never_refused(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route-only loop of the review: 30 tasks; each request moves the last task before the first, every tenth
    one moves the last three before it with `POST /v1/tasks/rank` - 4000 requests, none refused. (The hub's limit of
    600 signed requests a minute per browser key is lifted for this test: it is not what the test is about.)"""
    monkeypatch.setattr(desk.hub.app.state.hub.limiter, "hit", lambda _kind, _identity: None)
    tasks = [capture(desk) for _ in range(30)]
    current = list(tasks)  # the order the requests make
    refused = []
    for step in range(4000):
        if step % 10 == 9:
            named = current[-3:]
            answer = rank_many(desk, named, before=current[0])
            current = [*named, *current[:-3]]
        else:
            answer = move(desk, current[-1], before=current[0])
            current = [current[-1], *current[:-1]]
        if answer.status_code != 200:
            refused.append((step, answer.status_code, answer.text))
    assert refused == []
    assert order(desk, tasks) == current


def test_alternating_moves_of_ten_are_never_refused(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """32 tasks, 300 requests of `POST /v1/tasks/rank` with ten tasks each, alternating: the last ten after the first
    task, then the ten after the first before the last task - two gaps filled again and again, none refused."""
    monkeypatch.setattr(desk.hub.app.state.hub.limiter, "hit", lambda _kind, _identity: None)
    tasks = [capture(desk) for _ in range(32)]
    current = order(desk, tasks)
    refused = []
    for step in range(300):
        if step % 2 == 0:
            named, anchor = current[-10:], current[0]
            answer = rank_many(desk, named, after=anchor)
            current = [anchor, *named, *current[1:-10]]
        else:
            named, anchor = current[1:11], current[-1]
            answer = rank_many(desk, named, before=anchor)
            current = [current[0], *current[11:-1], *named, anchor]
        if answer.status_code != 200:
            refused.append((step, answer.status_code, answer.text))
    assert refused == []
    assert order(desk, tasks) == current


def test_a_move_without_room_is_still_refused(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """409 keeps its meaning: two tasks into a gap without room whose neighbours admit no shift (`SPREAD_MAX` 0) -
    nothing moves."""
    a, b, one, two = (capture(desk) for _ in range(4))
    desk.execute("UPDATE hub.task SET rank = %s WHERE id = %s", rank_of(desk, a).ljust(39, "0") + "1", b)
    before = [rank_of(desk, task) for task in (a, b, one, two)]
    monkeypatch.setattr(ranks, "SPREAD_MAX", 0)
    assert refusal(rank_many(desk, [one, two], after=a)) == (409, "conflict", {"reason": "rank"})
    assert [rank_of(desk, task) for task in (a, b, one, two)] == before
