"""U-HUB-models (ADR-818 amendment of 2026-12-31): the sessions of an organization are spread over its free
subscriptions, a used-up one is left at once by every session on it, and a wait names its true end.

Production, 2026-12-31: the sessions of many tasks ran on one subscription until its 5-hour limit and stopped together,
five times within 71 minutes, each time on another subscription, while at least ten others had most of their quota
left. Each start and each move took the highest figure of the last reading, and a placement only broke a tie. After such
a wave the refusals on the next subscription made no mark of it: those within `limits.GRACE` of the move were left out,
and those of a session whose refusal had only confirmed the first mark counted as a second act within `limits.ONE_ACT`.

The tests run the real path: the push of the observation, the decisions it leaves (`pending_support.drained`, as the
notification worker makes them) and - only where a test names it - the periodic review."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta

import pytest

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.models import access, limits, occasions
from agent_hub.notifications import signals
from agent_hub.scheduler import settings
from tests.platform.hub.models import programs
from tests.platform.hub.models.pending_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _decide, _settings, _task
from tests.platform.hub.models.test_deferral import _now

LONG = 4 * 3600
"""A provider's wait until the end of a used-up 5-hour window, in seconds."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def started(keys: Keys, program: programs.Program, count: int) -> list[str]:
    """`count` sessions of urgent tasks, placed one after the other as their starts place them."""
    found = []
    for _ in range(count):
        session = program.session(keys)
        _task(keys, session, urgency="urgent")
        assert _decide(keys, session, _now(keys), applied=True) is not None
        found.append(session)
    return found


def refused(keys: Keys, *sessions: str, wait: int | None = LONG) -> None:
    """The provider refuses a request of each of the sessions at one moment, on the orders they have then, with a
    `Retry-After` of `wait`; the pushes arrive one after the other, and the decisions they leave are made."""
    orders = {session: _current(keys, session)[0] for session in sessions}
    for session, seq in orders.items():
        body = {"session_id": session, "seq": seq, "status": "429", "at": format_time(_now(keys))}
        if wait is not None:
            body["retry_after"] = wait
        assert keys.status("access_observation", body, keys.device) == ("ok", None)
    signals.wait()
    drained(keys)


def running(keys: Keys, sessions: Sequence[str]) -> dict[str, str | None]:
    """The subscription each session runs on, None for one that waits or has none."""
    found = {session: _current(keys, session) for session in sessions}
    return {session: row[3] if row[1] is not None and row[4] is None else None for session, row in found.items()}


def waits(keys: Keys, session: str) -> datetime:
    """Until when the session's order waits."""
    wait = _current(keys, session)[4]
    assert isinstance(wait, dict)
    return parse_time(wait["until"])


def marked(keys: Keys, key: str) -> bool:
    """The hub counts the subscription as used up."""
    with keys.hub.pool.connection() as connection:
        found = limits.of(connection, key, _now(keys))
    return found is not None and found.kind == limits.EXHAUSTED


def past_grace(keys: Keys) -> None:
    keys.hub.clock.advance(limits.GRACE.total_seconds() + 1)


# --- where a session is placed ---


@programs.both
def test_sessions_started_together_are_spread(keys: Keys, program: programs.Program) -> None:
    """Every start took the highest figure of the last reading, so one subscription took them all."""
    _settings(keys, "subscription")
    shared = [program.shared(keys, used, 40) for used in (0, 2, 4, 6)]
    placed = Counter(running(keys, started(keys, program, 12)).values())
    assert set(placed) == set(shared)
    assert max(placed.values()) == 3


@programs.both
def test_a_subscription_close_to_its_limit_gets_no_new_session_while_another_is_free(
    keys: Keys, program: programs.Program
) -> None:
    """9 % of the week left with a whole 5-hour window is the higher figure than 25 % x 25 %, and still nearly used
    up. It serves when nothing else does, and who runs on it stays."""
    _settings(keys, "subscription")
    close = program.shared(keys, 0, 91)
    [first] = started(keys, program, 1)
    assert running(keys, [first]) == {first: close}
    free = program.shared(keys, 75, 75)
    later = started(keys, program, 3)
    assert set(running(keys, later).values()) == {free}
    occasions.review(keys.hub)
    assert running(keys, [first]) == {first: close}


# --- how a session leaves a used-up one ---


@programs.both
def test_a_refused_session_leaves_with_the_push_not_with_the_review(keys: Keys, program: programs.Program) -> None:
    """A `429` without a long wait only defers the subscription, and the push left no decision: the session stood until
    the next periodic review, up to `occasions.REVIEW_SECONDS` later. The others on it stay."""
    _settings(keys, "subscription")
    crowded = program.shared(keys, 10, 0)
    sessions = started(keys, program, 3)
    other = program.shared(keys, 20, 0)
    past_grace(keys)
    refused(keys, sessions[0], wait=None)
    assert running(keys, sessions) == {sessions[0]: other, sessions[1]: crowded, sessions[2]: crowded}


@programs.both
def test_the_next_used_up_subscription_after_a_wave_is_marked_as_well(keys: Keys, program: programs.Program) -> None:
    """Every session of the wave was refused on the first subscription. Only the first of these refusals made the mark,
    but each counted as the session's one act within `limits.ONE_ACT`: on the next subscription none of them could mark
    anything, so the sessions there left one by one."""
    _settings(keys, "subscription")
    first = program.shared(keys, 10, 0)
    sessions = started(keys, program, 6)
    second, third = program.shared(keys, 20, 0), program.shared(keys, 90.5, 0)  # the third one is close to its limit
    past_grace(keys)
    refused(keys, *sessions)
    assert marked(keys, first)
    assert set(running(keys, sessions).values()) == {second}
    past_grace(keys)
    refused(keys, *sessions[:2])  # the other four have not asked yet
    assert marked(keys, second)
    assert set(running(keys, sessions).values()) == {third}


@programs.both
def test_a_session_refused_right_after_its_move_leaves_again(keys: Keys, program: programs.Program) -> None:
    """A `429` within `limits.GRACE` of the move may be an answer of the subscription before, so it marks nothing. With
    a long wait it still ends the turn for hours: the session itself has to leave, at once."""
    _settings(keys, "subscription")
    first = program.shared(keys, 10, 0)
    [session, beside] = started(keys, program, 2)
    second = program.shared(keys, 20, 0)
    past_grace(keys)
    refused(keys, session)
    assert marked(keys, first)
    assert running(keys, [session, beside]) == {session: second, beside: second}
    third = program.shared(keys, 30, 0)
    refused(keys, session)
    assert running(keys, [session, beside]) == {session: third, beside: second}
    assert not marked(keys, second)


@programs.both
def test_a_long_wait_at_the_first_placement_marks_at_once(keys: Keys, program: programs.Program) -> None:
    """A session that ran on nothing before can carry no answer of another subscription: its refusal is a fact about
    this one also within `limits.GRACE`, so the next start does not run into it."""
    _settings(keys, "subscription")
    full = program.shared(keys, 10, 0)
    [session] = started(keys, program, 1)
    other = program.shared(keys, 80, 0)
    refused(keys, session)
    assert marked(keys, full)
    [later] = started(keys, program, 1)
    assert running(keys, [session, later]) == {session: other, later: other}


@programs.both
def test_one_session_alone_still_marks_one_subscription_within_the_act(keys: Keys, program: programs.Program) -> None:
    """The limit of the untrusted guest holds: a session that marked one subscription marks no second one within
    `limits.ONE_ACT`, whatever it reports. It only leaves the second one itself."""
    _settings(keys, "subscription")
    first = program.shared(keys, 10, 0)
    [forger, honest] = started(keys, program, 2)
    second = program.shared(keys, 20, 0)
    past_grace(keys)
    refused(keys, forger)
    assert marked(keys, first)
    third = program.shared(keys, 30, 0)
    past_grace(keys)
    refused(keys, forger)
    assert not marked(keys, second)
    assert running(keys, [forger, honest]) == {forger: third, honest: second}


# --- the acceptance test: 100 sessions, 12 subscriptions ---

SESSIONS = 100
FIGURES = [(0, 47), (1, 50), (2, 55), (3, 60), (4, 62), (5, 65), (6, 70), (2, 74), (0, 70), (6, 30), (3, 83), (0, 92)]
"""The used share of the 5-hour window and the week of the twelve subscriptions, as different as in production; the last
one has 8 % of its week left."""


def _fair(loads: Counter[str | None], figures: dict[str, float]) -> None:
    """No subscription is overfilled while another one is free: moving a session to any other one would give it no
    greater share there than it has now."""
    for key, count in loads.items():
        assert key is not None
        for other, figure in figures.items():
            if other != key:
                assert figures[key] / count >= figure / (1 + loads[other]) - 1e-9, (key, other, loads)


@programs.both
def test_a_hundred_sessions_on_twelve_subscriptions(keys: Keys, program: programs.Program) -> None:
    _settings(keys, "subscription")
    shared = {program.shared(keys, five, week): (100 - five) * (100 - week) / 100 for five, week in FIGURES}
    close = list(shared)[-1]
    figures = {key: figure for key, figure in shared.items() if key != close}
    sessions = started(keys, program, SESSIONS)
    loads = Counter(running(keys, sessions).values())
    assert loads[close] == 0
    _fair(loads, figures)

    # one is used up: its sessions are refused within a few seconds, and all of them run on several others - before the
    # periodic review, so within a minute of the first refusal
    past_grace(keys)
    [(full, count)] = loads.most_common(1)
    assert full is not None
    before = running(keys, sessions)
    left = [session for session in sessions if before[session] == full]
    at = _now(keys)
    refused(keys, *left)
    assert _now(keys) - at < timedelta(seconds=occasions.REVIEW_SECONDS)
    after = running(keys, sessions)
    taken = Counter(after[session] for session in left)
    assert taken[full] == taken[None] == taken[close] == 0
    assert len(taken) >= min(count, 5)
    assert max(taken.values()) <= 3
    assert all(after[session] == before[session] for session in sessions if session not in left)

    # one after the other is used up as well, the second one is free again before every other one
    past_grace(keys)
    soonest = _now(keys) + timedelta(seconds=LONG - 1800)
    used_up, acted = [full], {left[0]}
    while on := {key: sid for sid, key in running(keys, sessions).items() if key is not None and sid not in acted}:
        key, session = next(iter(on.items()))
        refused(keys, session, wait=LONG - 1800 if len(used_up) == 1 else LONG)
        assert marked(keys, key)
        used_up.append(key)
        acted.add(session)
        past_grace(keys)
    assert sorted(used_up) == sorted(shared)
    # nothing is free: every session waits until the first release, each with its own offset, and for no later one
    for session in sessions:
        assert timedelta(seconds=-60) <= waits(keys, session) - soonest <= access.SPREAD + timedelta(seconds=60)
    keys.hub.clock.advance((soonest - _now(keys)).total_seconds() + access.SPREAD.total_seconds() + 61)
    occasions.review(keys.hub)
    assert None not in running(keys, sessions).values()


@programs.both
def test_a_wait_ends_as_soon_as_something_is_free(keys: Keys, program: programs.Program) -> None:
    """A wait that ends earlier than the used-up window is not kept until that window's end."""
    _settings(keys, "subscription")
    only = program.shared(keys, 10, 0)
    sessions = started(keys, program, 3)
    past_grace(keys)
    refused(keys, sessions[0])
    assert set(running(keys, sessions).values()) == {None}
    keys.hub.clock.advance(600)
    other = program.shared(keys, 0, 0)
    occasions.review(keys.hub)
    assert set(running(keys, sessions).values()) == {other}
    assert marked(keys, only)


@programs.both
def test_sessions_whose_wait_ends_count_where_they_run_now(keys: Keys, program: programs.Program) -> None:
    """Sessions that waited on one subscription for longer than `PLACED_BEFORE_READING` are new placements when they
    run: they are spread like any other start instead of all finding it empty."""
    _settings(keys, "subscription")
    one, two = program.shared(keys, 10, 0), program.shared(keys, 10, 0)
    sessions = started(keys, program, 8)
    past_grace(keys)
    on = running(keys, sessions)
    for key in (one, two):
        refused(keys, next(session for session in sessions if on[session] == key), wait=3600)
    assert set(running(keys, sessions).values()) == {None}
    keys.hub.clock.advance(3600 + access.SPREAD.total_seconds())
    for key in (one, two):
        program.read(keys, key, programs.windows(10, 0, _now(keys)))
    occasions.review(keys.hub)
    assert Counter(running(keys, sessions).values()) == {one: 4, two: 4}


# --- the time of the move ---


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_a_hundred_sessions_leave_one_subscription_well_within_a_minute(keys: Keys) -> None:
    """From the push of the first refusal to the new order of the last session, on the clock of the wall: the
    decisions are made one after the other, each sees the placements before it."""
    program = programs.FIRST
    _settings(keys, "subscription")
    full = program.shared(keys, 10, 0)
    sessions = started(keys, program, SESSIONS)
    others = [program.shared(keys, five, week) for five, week in FIGURES]
    past_grace(keys)
    begun = time.perf_counter()
    refused(keys, sessions[0])
    took = time.perf_counter() - begun
    loads = Counter(running(keys, sessions).values())
    print(f"\n{SESSIONS} sessions left one used-up subscription in {took:.2f} s: {sorted(loads.values())}")
    assert loads[full] == loads[None] == 0
    assert set(loads) <= set(others)
    assert took < 20
