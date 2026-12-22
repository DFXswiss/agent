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


INCIDENT_LIMIT = 7850
INCIDENT_RATES = {"write": 6000.0, "read": 2500.0, "background": 8000.0}
"""Incident of 2026-12-22, identity installation:189561978 (the DFX Agent App), core: about 1 000 writes and 400 reads
counted per 10 minutes; 2 704 of 7 850 left at 13:20-13:30 with about half the window to the reset."""


def incident(remaining: int, spent: int) -> dict[str, int]:
    """The hub's floors of the incident's budget, half its window left, with `remaining` left and `spent` reads
    counted in the window."""
    return view.floors(INCIDENT_LIMIT, 3600.0, INCIDENT_RATES, 1800.0, remaining=remaining, spent_reads=spent)


def test_the_read_floor_leaves_the_reads_their_share_when_the_budget_cannot_cover_both_lanes() -> None:
    """Red on the old state: the read floor reserved the writes' whole projected demand - 785 + 3 000 = 3 785 above the
    2 704 left - and every read of a session, the reads of a finished pull request's Ready and merge among them, was
    held (828 holds in ten minutes, one for 34 minutes). Now the reads keep their share of the window: (7 850 - 1 178)
    x 2 500 / 8 500 = 1 962 reads; with 1 200 counted so far they may spend 762 more (floor 2 704 - 762 + 1 = 1 943)."""
    reset, now = 3600.0, 1800.0
    assert view.read_share(INCIDENT_LIMIT, INCIDENT_RATES) == 1962
    assert view.floors(INCIDENT_LIMIT, reset, INCIDENT_RATES, now)["read"] == 785 + 3000  # without the remaining: whole
    shared = incident(2704, 1200)
    assert shared["read"] == 1943
    assert shared["read"] <= 2704  # a read goes
    assert shared["background"] == max(3140, 1943 + 1250)
    assert shared["background"] > 2704  # background work still yields first
    # the margin stays the write reserve: at it, or below, the floor is the margin and every read waits
    assert incident(785, 1200)["read"] == 785
    assert incident(100, 0)["read"] == 785
    # while the budget covers both lanes the writes' whole demand stays reserved, as before
    assert incident(7000, 1200)["read"] == 785 + 3000
    found = view.merge(
        "installation:189561978",
        "core",
        [view.Word("a", now, INCIDENT_LIMIT, 2704, reset)],
        [view.Count(now - 1740, {"write": 3000, "read": 1200})],
        sessions=40,
        now=now,
    )
    assert found is not None
    assert found.floors["read"] <= found.remaining
    # the following window starts with the whole limit: the reads keep their share there too
    assert found.following["read"] < INCIDENT_LIMIT


def test_reads_that_spent_their_share_are_held_above_the_margin_while_the_writes_keep_the_rest() -> None:
    """Review 1 of #2043: a share of what is left falls with every read, so the reads drained the budget to the margin
    view by view. The share of the window does not: once the reads counted in the window reach it, the floor is above
    the remaining and holds them, while far more than the margin is left for the writes."""
    remaining, spent = 2704, 1200
    for _ in range(20):  # successive views every ten seconds: the reads spend whatever the floor lets them
        floor = incident(remaining, spent)["read"]
        if remaining < floor:
            break
        used = remaining - floor + 1
        remaining, spent = remaining - used, spent + used
    assert spent == view.read_share(INCIDENT_LIMIT, INCIDENT_RATES)  # exactly their share, never more
    assert remaining > 785  # the writes keep the rest above the margin
    assert incident(remaining, spent)["read"] > remaining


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
    assert found.floors == view.floors(LIMIT, 3600.0, found.rates, NOW, remaining=2500)
    assert found.following == view.floors(LIMIT, 7200.0, found.rates, 3600.0, remaining=LIMIT)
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
    assert (two.limit, two.remaining, two.devices) == (7000, 10, 1)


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
