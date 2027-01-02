"""U-HUB ADR-1051: the hub's view of a GitHub budget across the central executors, its floors and its alarms.

Red on the old state: there was no view across the daemons (each kept its own 30 % and 5 % of its own figures), no
write reserve sized from the writes' rate, and no alarm before GitHub's 0.
"""

from __future__ import annotations

import dataclasses
import math

import pytest

from agent_hub.github_budgets import view
from agent_hub.pulls.github_app import PAUSE_BELOW

LIMIT = 6750
NOW = 1000.0


def word(device: str, remaining: int, *, reset: float = 3600.0, at: float = NOW, limit: int = LIMIT) -> view.Word:
    return view.Word(device, at, limit, remaining, reset)


def test_the_write_reserve_is_what_writes_need_until_the_reset_and_a_margin() -> None:
    rates = {"write": 2400.0, "read": 3600.0}
    # a whole hour left: 15 % of the limit and the writes of an hour; background: and the reads of an hour; the fair
    # share: and the reads of an hour with a quarter on top
    assert view.floors(LIMIT, 3600.0, rates, 0.0) == {
        "read": 1013 + 2400,
        "fair": 1013 + 2400 + 4500,
        "background": 1013 + 2400 + 3600,
    }
    # half the hour: 10 % and half of each
    assert view.floors(LIMIT, 3600.0, rates, 1800.0) == {
        "read": 675 + 1200,
        "fair": 1875 + 2250,
        "background": max(2700, 1875 + 1800),
    }
    # at the reset: 5 %, nothing to foresee; background never below 40 %
    assert view.floors(LIMIT, 3600.0, rates, 3600.0) == {"read": 338, "fair": 338, "background": 2700}
    passed = view.floors(LIMIT, 3600.0, rates, 4000.0)  # a reset passed: none left
    assert passed == {"read": 338, "fair": 338, "background": 2700}
    assert view.floors(LIMIT, 9000.0, rates, 0.0) == {
        "read": 1013 + 2400,
        "fair": 1013 + 2400 + 4500,
        "background": 1013 + 2400 + 3600,
    }
    assert view.floors(LIMIT, 3600.0, {}, 0.0) == {"read": 1013, "fair": 1013, "background": 2700}
    # no rate of the reads measured: background starts at the read floor
    assert view.floors(LIMIT, 3600.0, {"write": 3000.0}, 0.0) == {"read": 4013, "fair": 4013, "background": 4013}


def test_the_fair_share_floor_is_the_read_floor_and_the_reads_demand_until_the_reset() -> None:
    """ADR-1051 addendum of 2026-12-23: in the hour from 11:00 UTC the DFX App installation (`core`, 7 850) had at
    most 4 495 used, yet 365 reads were held by the fair share, up to 565 s. Its floor `fair` is never below the read
    floor, equals it while no read was measured, falls with the time left and is the reads' demand above it."""
    rates = {"write": 1400.0, "read": 2300.0, "background": 2100.0}
    reset = TURN + 3600
    previous: int | None = None
    for minutes in range(0, 61, 5):
        now = TURN + minutes * 60
        named = view.floors(DFX, reset, rates, now)
        part = (reset - now) / 3600
        assert named["fair"] >= named["read"]
        assert named["fair"] == named["read"] + math.ceil(2300.0 * part * view.FAIR_DEMAND_FACTOR)
        assert previous is None or named["fair"] <= previous  # falls with the time left
        previous = named["fair"]
        quiet = view.floors(DFX, reset, {"write": 1400.0}, now)
        assert quiet["fair"] == quiet["read"]  # no read measured: the read floor
    # half the window left with 3 355 of 7 850 (4 495 used, the day's highest): the reads' demand is covered
    half = view.floors(DFX, reset, rates, TURN + 1800)
    assert half == {"read": 785 + 700, "fair": 1485 + 1438, "background": max(3140, 1485 + 1150)}
    left = DFX - 4495  # 3 355: below half and behind (43 % left, 50 % of the window), held before
    assert half["fair"] < left < DFX * 0.5  # above the floor of the fair share: not held now
    # the following window starts with the whole hour's demand
    found = view.merge(
        "installation:189561978",
        "core",
        [word("a", 3355, reset=reset, at=TURN + 1800, limit=DFX)],
        [view.Count(TURN + 1800 - 3540, {"write": 1400, "read": 2300, "background": 2100})],
        sessions=29,
        now=TURN + 1800,
    )
    assert found is not None
    assert found.floors == view.floors(DFX, reset, found.rates, TURN + 1800, reserved=True)
    assert found.following["fair"] == found.following["read"] + math.ceil(found.rates["read"] * 1.25)
    answered = found.answer()
    assert answered["floors"] == found.floors
    assert answered["following"] == found.following
    assert {"write", "read", "fair", "background"} == set(found.floors) == set(found.following)


def test_a_session_s_write_stops_above_what_the_hub_keeps_for_its_merges() -> None:
    """ADR-1051 addendum of 2027-01-02: the floor of the writes of an App installation's hourly budgets lies above the
    writer's reserve of the hub's guard, and no other floor lies below it. Red on the old state: no floor was named,
    and the sessions' writes went on down to GitHub's 0."""
    assert view.WRITE_FLOOR > PAUSE_BELOW
    end = view.floors(DFX, 3600.0, {}, 3600.0, reserved=True)
    assert end == {"write": view.WRITE_FLOOR, "read": 393, "fair": 393, "background": 3140}
    low = view.floors(5000, 3600.0, {}, 3600.0, reserved=True)  # 5 % of 5 000 is 250: never below the writes' floor
    assert low == {"write": view.WRITE_FLOOR, "read": view.WRITE_FLOOR, "fair": view.WRITE_FLOOR, "background": 2000}
    assert "write" not in view.floors(DFX, 3600.0, {}, 3600.0)
    for identity, resource, reserved in (
        ("installation:189561978", "core", True),
        ("installation:189561978", "graphql", True),
        ("installation:189561978", "search", False),
        ("account:7", "core", False),
        ("app:5", "core", False),
    ):
        found = view.merge(identity, resource, [word("a", 3000)], [], sessions=0, now=NOW)
        assert found is not None
        assert ("write" in found.floors, "write" in found.following) == (reserved, reserved), (identity, resource)


def test_the_low_alarm_fires_below_30_percent_more_than_15_minutes_before_the_reset() -> None:
    assert view.low(LIMIT, 2024, 3600.0, 3600.0 - 901)
    assert not view.low(LIMIT, 2025, 3600.0, 3600.0 - 901)  # 30 % of 6 750 is 2 025
    assert not view.low(LIMIT, 2024, 3600.0, 3600.0 - 900)
    assert not view.low(LIMIT, 0, 3600.0, 3600.0 - 899)


def test_the_rates_are_per_hour_of_the_time_the_counts_cover() -> None:
    counts = [view.Count(NOW - 600, {"write": 100, "read": 50}), view.Count(NOW - 60, {"write": 20})]
    assert view.rates(counts, NOW) == {"write": 120 * 6.0, "read": 50 * 6.0, "background": 0.0}
    assert view.rates([view.Count(NOW, {"read": 10})], NOW) == {"write": 0.0, "read": 600.0, "background": 0.0}
    old = [view.Count(NOW - 3600, {"read": 999}), view.Count(NOW - 1800, {"read": 30})]
    assert view.rates(old, NOW) == {"write": 0.0, "read": 60.0, "background": 0.0}
    assert view.rates([view.Count(NOW + 60, {"read": 5})], NOW)["read"] == 0.0  # a minute not yet begun
    assert view.rates([], NOW) == {"write": 0.0, "read": 0.0, "background": 0.0}


def test_the_lowest_remaining_and_the_earliest_reset_of_the_daemons_win() -> None:
    words = [word("a", 3000), word("b", 2500), word("c", 4000, reset=7200.0), word("d", 100, at=NOW - 121)]
    found = view.merge("installation:1", "core", words, [], sessions=7, now=NOW)
    assert found is not None
    assert (found.limit, found.remaining, found.reset, found.sessions, found.devices) == (LIMIT, 2500, 3600.0, 7, 3)
    assert found.floors == view.floors(LIMIT, 3600.0, found.rates, NOW, reserved=True)
    assert found.following == view.floors(LIMIT, 7200.0, found.rates, 3600.0, reserved=True)
    assert found.answer() == {
        "identity": "installation:1",
        "resource": "core",
        "limit": LIMIT,
        "remaining": 2500,
        "reset": 3600,
        "sessions": 7,
        "floors": found.floors,
        "following": found.following,
        "low": False,
    }


def test_a_word_of_an_ended_window_a_stale_or_a_future_word_counts_for_nothing() -> None:
    assert view.merge("i", "core", [word("a", 10, reset=NOW)], [], sessions=0, now=NOW) is None
    assert view.merge("i", "core", [word("a", 10, at=NOW - 121)], [], sessions=0, now=NOW) is None
    assert view.merge("i", "core", [word("a", 10, at=NOW + 1)], [], sessions=0, now=NOW) is None
    assert view.merge("i", "core", [word("a", 10, limit=0)], [], sessions=0, now=NOW) is None
    assert view.merge("i", "core", [word("a", 10, at=NOW - 120)], [], sessions=0, now=NOW) is not None
    two = view.merge("i", "core", [word("a", 10), word("a", 20, limit=7000)], [], sessions=0, now=NOW)
    assert two is not None
    assert (two.limit, two.remaining, two.devices) == (7000, 20, 1)  # the word with the most used: 6 980 of 7 000


def test_a_limit_that_changes_within_a_window_is_paired_with_its_own_remaining() -> None:
    """An App installation's limit grows with its repositories (5 000 and 50 per repository: the DFX App's 7 850 is 57
    repositories); GitHub keeps what was used in the window. Red on the old state: the highest limit was paired with the
    lowest remaining of a word before the change (7 850 with 200 left), and the read floor held every read."""
    raised_at = NOW - 30
    before = view.Word("a", NOW, 5000, 200, 3600.0, seen=raised_at - 5)  # 4 800 used of the old limit
    after = view.Word("b", NOW, DFX, 3040, 3600.0, seen=raised_at + 5)  # 4 810 used of the new one
    found = view.merge("installation:189561978", "core", [before, after], [], sessions=0, now=NOW)
    assert found is not None
    assert (found.limit, found.remaining) == (DFX, 3040)
    assert found.remaining >= found.floors["read"]  # reads go on: 3 040 left above the read floor of the new limit
    # a limit that falls: the new limit with its own remaining, never the old limit's reserve for it
    lowered = view.Word("c", NOW, 5000, 140, 3600.0, seen=raised_at + 9)  # 4 860 used of the lower limit
    found = view.merge("installation:189561978", "core", [before, after, lowered], [], sessions=0, now=NOW)
    assert found is not None
    assert (found.limit, found.remaining) == (5000, 140)
    # equally used (a 304 counts nothing): the newer reading wins, also when it arrived first; without `seen` the
    # hub's receipt, and then the higher limit
    same = view.Word("b", NOW, DFX, 3050, 3600.0, seen=raised_at + 5)  # 4 800 used, as `before`
    for words in ([before, same], [same, before]):
        found = view.merge("installation:189561978", "core", words, [], sessions=0, now=NOW)
        assert found is not None
        assert (found.limit, found.remaining) == (DFX, 3050)
    assert view.limit_and_remaining([word("a", 200, limit=5000), word("b", 3050, limit=DFX)]) == (DFX, 3050)
    # while the limit stays, the word with the most used is the one with the lowest remaining
    assert view.limit_and_remaining([word("a", 3000), word("b", 2500)]) == (LIMIT, 2500)


def test_holds_of_a_read_or_a_write_in_the_last_15_minutes_are_the_hard_alarm() -> None:
    counts = [
        view.Count(NOW - 900, {"read": 1}, {"read": 5}, {"read": 900.0}),
        view.Count(NOW - 840, {}, {"background": 3}, {"background": 3000.0}),
    ]
    found = view.merge("i", "core", [word("a", 3000)], counts, sessions=0, now=NOW)
    assert found is not None
    assert found.held == {"write": 0, "read": 0, "background": 3}
    assert not found.person_held
    counts.append(view.Count(NOW - 60, {}, {"write": 1}, {"write": 171.7}))
    found = view.merge("i", "core", [word("a", 3000)], counts, sessions=0, now=NOW)
    assert found is not None
    assert found.person_held
    assert found.longest == {"write": 171.7, "read": 0.0, "background": 3000.0}
    counts = [view.Count(NOW - 60, {}, {"read": 2}, {"read": 10.0})]
    found = view.merge("i", "core", [word("a", 3000)], counts, sessions=0, now=NOW)
    assert found is not None
    assert found.person_held
    sparse = dataclasses.replace(found, held={"background": 1})  # a lane without holds named is no hold
    assert not sparse.person_held
    counts = [view.Count(NOW, {}, {"read": 1}, {})]  # this very second, a hold without its seconds
    found = view.merge("i", "core", [word("a", 3000)], counts, sessions=0, now=NOW)
    assert found is not None
    assert found.held["read"] == 1
    assert found.longest == {"write": 0.0, "read": 0.0, "background": 0.0}


def test_a_budget_of_one_request_is_a_budget() -> None:
    found = view.merge("i", "core", [word("a", 0, limit=1)], [], sessions=0, now=NOW)
    assert found is not None
    assert (found.limit, found.remaining) == (1, 0)
    assert found.longest == {"write": 0.0, "read": 0.0, "background": 0.0}  # nothing counted: nothing held


def test_the_view_raises_the_low_alarm() -> None:
    found = view.merge("i", "core", [word("a", 2000)], [], sessions=0, now=NOW)
    assert found is not None
    assert found.low
    found = view.merge("i", "core", [word("a", 2000, at=2700.0)], [], sessions=0, now=2700.0)
    assert found is not None
    assert not found.low


# -- 2026-12-22: the DFX App installation 189561978, `core`, limit 7 850 per hour --------------------------------------

DFX = 7850
TURN = 36000.0
"""The turn of a window (as 15:57:20); the next window ends an hour later."""


def test_background_no_longer_takes_a_third_of_the_hour_at_the_turn_of_a_window() -> None:
    """At 13:55 and 14:55 background work counted 1 852 and 2 679 requests within five minutes of a new window: its
    floor was 40 % of the limit (3 140), so 4 710 were open to it at once, before the reads held to the reset got
    theirs. Red on the old state: the floor stayed 3 140 while 5 171 of 7 850 were left."""
    now = TURN + 300  # five minutes into the window
    burst = [view.Count(TURN + 60, {"background": 2679})]
    found = view.merge(
        "installation:189561978",
        "core",
        [word("a", DFX - 2679, reset=TURN + 3600, at=now, limit=DFX)],
        burst,
        sessions=0,
        now=now,
    )
    assert found is not None
    assert found.remaining == 5171
    assert found.floors["background"] == DFX  # paced: 25 % of the hour, 5 minutes of it is 164
    assert found.remaining < found.floors["background"]  # background waits
    assert found.remaining > found.floors["read"]  # the reads held to the reset go
    # a paced share left: background goes again
    calm = [view.Count(TURN + 60, {"background": 900})]
    later = TURN + 1800  # half the window: 25 % of 7 850 times a half is 982
    found = view.merge(
        "i", "core", [word("a", 5000, reset=TURN + 3600, at=later, limit=DFX)], calm, sessions=0, now=later
    )
    assert found is not None
    assert found.floors["background"] == max(math.ceil(DFX * view.BACKGROUND_SHARE), found.floors["read"])
    # the floors of the following window start unpaced for its first view
    assert found.following["background"] < DFX


def test_the_minute_the_window_turns_in_counts_against_the_pace() -> None:
    """A window turns at any second (as 15:57:20), and the hub counts per minute from the minute's start: what
    background sent in the minute of the turn counts for the new window in full. Red before: that minute's bucket began
    before the window and was left out, so background went unpaced for up to a minute after every turn."""
    turn = TURN + 20  # the window ends an hour later, at hh:57:20 as on the day
    burst = [view.Count(TURN, {"background": 1852})]  # the minute 15:57:00, the turn at 15:57:20 inside it
    found = view.merge(
        "i",
        "core",
        [word("a", DFX - 1852, reset=turn + 3600, at=turn + 30, limit=DFX)],
        burst,
        sessions=0,
        now=turn + 30,
    )
    assert found is not None
    assert found.floors["background"] == DFX  # 1 852 counted, more than a minute's paced share (33)
    assert found.remaining < found.floors["background"]


def test_a_quiet_quarter_hour_keeps_the_writes_reserve_of_the_hour() -> None:
    """The write reserve stays the writes' demand at the hour's rate (ADR-1051 section 3), also after a quiet quarter
    hour: reads that spent it would leave writes resuming at the hour's pace to meet GitHub's 0, which the replay of
    section 4 does not run and the addendum of 2026-12-22 on the hub's orders rejects. At 14:10 (3 299 of 7 850 left, 47
    minutes to the reset) writes went on at 247 and 251 per five minutes, about 3 000 an hour: the reads' wait there is
    the writes' real demand, not a stale rate."""
    now = TURN + 13 * 60
    quiet = [view.Count(now - 3000, {"write": 3000}), view.Count(now - 600, {"write": 30})]
    found = view.merge("i", "core", [word("a", 3299, reset=TURN + 3600, at=now, limit=DFX)], quiet, sessions=0, now=now)
    assert found is not None
    left = (TURN + 3600 - now) / 3600
    margin = view.WRITE_RESERVE_END_SHARE + (view.WRITE_RESERVE_SHARE - view.WRITE_RESERVE_END_SHARE) * left
    assert found.floors["read"] == math.ceil(DFX * margin) + math.ceil(found.rates["write"] * left)
    assert found.floors["read"] > 3299


def test_the_window_of_the_newest_word_sets_the_floors_not_a_stale_one() -> None:
    """Two windows of the same installation were reported at once (resets 16:19 and 16:57); the earliest reset took
    the floors. Red on the old state: the window of the older word won."""
    now = 60000.0
    stale = view.Word("a", now, DFX, 120, now + 780, seen=now - 2400)  # as 16:19, read 40 minutes ago
    newest = view.Word("b", now, DFX, 5200, now + 3060, seen=now - 5)  # as 16:57, read now
    found = view.merge("installation:189561978", "core", [stale, newest], [], sessions=0, now=now)
    assert found is not None
    assert (found.reset, found.remaining, found.devices) == (now + 3060, 5200, 2)
    assert view.window_of([stale, newest]) == now + 3060
    # a Word built without `seen`: the hub's receipt counts and the earliest reset of equally new words wins
    assert view.window_of([word("a", 1, reset=2000.0), word("b", 1, reset=3000.0)]) == 2000.0


@pytest.mark.parametrize(
    "name", ["BACKGROUND_SHARE", "WRITE_RESERVE_SHARE", "WRITE_RESERVE_END_SHARE", "LOW_SHARE", "FAIR_DEMAND_FACTOR"]
)
def test_the_shares_are_the_decided_ones(name: str) -> None:
    """ADR-1051 section 3 decides them from the measured hour; a change is a change of that decision."""
    assert (
        getattr(view, name)
        == {
            "BACKGROUND_SHARE": 0.4,
            "WRITE_RESERVE_SHARE": 0.15,
            "WRITE_RESERVE_END_SHARE": 0.05,
            "LOW_SHARE": 0.3,
            "FAIR_DEMAND_FACTOR": 1.25,
        }[name]
    )
