"""U-HUB ADR-1051: the hub's view of a GitHub budget across the central executors, its floors and its alarms.

Red on the old state: there was no view across the daemons (each kept its own 30 % and 5 % of its own figures), no
write reserve sized from the writes' rate, and no alarm before GitHub's 0.
"""

from __future__ import annotations

import dataclasses

import pytest

from agent_hub.github_budgets import view

LIMIT = 6750
NOW = 1000.0


def word(device: str, remaining: int, *, reset: float = 3600.0, at: float = NOW, limit: int = LIMIT) -> view.Word:
    return view.Word(device, at, limit, remaining, reset)


def test_the_write_reserve_is_what_writes_need_until_the_reset_and_a_margin() -> None:
    rates = {"write": 2400.0, "read": 3600.0}
    # a whole hour left: 15 % of the limit and the writes of an hour; background: and the reads of an hour
    assert view.floors(LIMIT, 3600.0, rates, 0.0) == {"read": 1013 + 2400, "background": 1013 + 2400 + 3600}
    # half the hour: 10 % and half of each
    assert view.floors(LIMIT, 3600.0, rates, 1800.0) == {"read": 675 + 1200, "background": max(2700, 1875 + 1800)}
    # at the reset: 5 %, nothing to foresee; background never below 40 %
    assert view.floors(LIMIT, 3600.0, rates, 3600.0) == {"read": 338, "background": 2700}
    assert view.floors(LIMIT, 3600.0, rates, 4000.0) == {"read": 338, "background": 2700}  # a reset passed: none left
    assert view.floors(LIMIT, 9000.0, rates, 0.0) == {"read": 1013 + 2400, "background": 1013 + 2400 + 3600}
    assert view.floors(LIMIT, 3600.0, {}, 0.0) == {"read": 1013, "background": 2700}
    # no rate of the reads measured: background starts at the read floor
    assert view.floors(LIMIT, 3600.0, {"write": 3000.0}, 0.0) == {"read": 4013, "background": 4013}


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
    assert found.floors == view.floors(LIMIT, 3600.0, found.rates, NOW)
    assert found.following == view.floors(LIMIT, 7200.0, found.rates, 3600.0)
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
    assert (two.limit, two.remaining, two.devices) == (7000, 20, 1)  # one word: 6 980 used, never 7000 with 10


def test_a_limit_raised_within_the_window_is_never_set_against_the_remaining_before_it() -> None:
    """Owner order of 2026-12-22 (ADR-1914 section 2c): GitHub raised the installation's limit from 6 750 to 12 500
    within the window. Daemon a still names its word from before (500 left, 6 250 used), daemon b GitHub's word after
    the raise (6 000 left, 6 500 used). The view takes the one word with the highest consumption - b's - so reads go
    on; the earlier view paired a's 500 with b's 12 500 and held every read below its floor until the reset. Red
    before."""
    words = [word("a", 500), word("b", 6000, limit=12500)]
    found = view.merge("installation:1", "core", words, [], sessions=0, now=NOW)
    assert found is not None
    assert (found.limit, found.remaining) == (12500, 6000)
    assert found.remaining >= found.floors["read"]
    # lowered within the window (12 500 to 6 750): the word after it names the higher consumption and wins as well
    lowered = view.merge("i", "core", [word("a", 6200, limit=12500), word("b", 400)], [], sessions=0, now=NOW)
    assert lowered is not None
    assert (lowered.limit, lowered.remaining) == (LIMIT, 400)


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


@pytest.mark.parametrize("name", ["BACKGROUND_SHARE", "WRITE_RESERVE_SHARE", "WRITE_RESERVE_END_SHARE", "LOW_SHARE"])
def test_the_shares_are_the_decided_ones(name: str) -> None:
    """ADR-1051 section 3 decides them from the measured hour; a change is a change of that decision."""
    assert (
        getattr(view, name)
        == {
            "BACKGROUND_SHARE": 0.4,
            "WRITE_RESERVE_SHARE": 0.15,
            "WRITE_RESERVE_END_SHARE": 0.05,
            "LOW_SHARE": 0.3,
        }[name]
    )
