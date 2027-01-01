"""U-HUB-models (KONZEPT E-73, ADR-818 section 4): 100 sessions on ten subscriptions, decided by the real code against
the test database, spread as [E-73](docs/platform/KONZEPT.md#e-73) says.

Measured on 2026-12-31: almost all sessions ran on one subscription at a time, emptied its five-hour window within
minutes, got the `429` together and then waited hours for its release, while about forty others were free.

The bound no subscription may pass (`_bound`) follows from E-73 for sessions that start one after the other: a
subscription gets its part of the free quota of all that serve, and hardly a session more."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, occasions
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import LATER, _further, _read
from tests.platform.hub.models.test_deferral import _placed
from tests.platform.hub.models.test_limits import _effects, _held, _now, _observe, _wait
from tests.platform.hub.usage.support import window

SESSIONS = 100
USED = (5, 10, 20, 30, 40, 50, 60, 70, 80, 90)
"""How full the five-hour window of each of the ten subscriptions is, in percent."""
MINUTE = timedelta(seconds=60)
HOURS = 4 * 3600
"""The wait the provider names for the first used-up subscription."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the outbox handlers need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _orders(keys: Keys) -> dict[str, tuple[int, str, Any]]:
    """`(seq, subscription, wait)` of the current order of every session."""
    rows = keys.rows("SELECT session_id::text, seq, key, wait FROM hub.session_access")
    return {row[0]: (row[1], row[2], row[3]) for row in rows}


def _on(keys: Keys, key: str) -> list[str]:
    return sorted(session for session, order in _orders(keys).items() if order[1] == key)


def _bound(free: dict[str, float], key: str) -> float:
    return free[key] * (SESSIONS + len(free) - 1) / sum(free.values())


def _spread(keys: Keys, free: dict[str, float], *, moved_alone: int = 0) -> Counter[str]:
    """Every session runs, none waits, and no subscription has more than its bound; `moved_alone`: the sessions that
    could not take the best one because it had refused them alone. The sessions per subscription."""
    orders = _orders(keys)
    assert len(orders) == SESSIONS
    assert [session for session, order in orders.items() if order[2] is not None] == []
    found = Counter(order[1] for order in orders.values())
    assert set(found) <= set(free)
    for key, count in found.items():
        assert count <= _bound(free, key) + moved_alone, (free[key], count)
    return found


def _use_up(keys: Keys, key: str, session: str, seconds: int, seq: int = 1) -> datetime:
    """`session` gets the `429` of a used-up subscription; the end of the provider's wait."""
    assert _observe(keys, session, "429", seq=seq, retry_after=seconds) == ("ok", None)
    until = _now(keys) + timedelta(seconds=seconds)
    assert [row for row in _held(keys, key) if row[0] == "exhausted"] == [("exhausted", until, None)]
    return until


def _fresh(keys: Keys, key: str, but: Iterable[str]) -> str:
    """A session on the subscription since its start that was refused nowhere."""
    left = set(but)
    return next(session for session in _on(keys, key) if _orders(keys)[session][0] == 1 and session not in left)


@pytest.mark.timeout(600)
def test_a_hundred_starts_spread_evenly_over_equal_subscriptions_and_by_quota_over_unequal_ones(keys: Keys) -> None:
    owner = keys.bill.scene.writer.id
    equal = [_further(keys, owner, 20) for _ in range(10)]
    for _ in range(SESSIONS):
        _placed(keys)
        _wait(keys, 0.1)
    assert Counter(order[1] for order in _orders(keys).values()) == dict.fromkeys(equal, 10)

    # everybody went home; five of the ten have half as much left as the others and get half as many
    ended = set(_orders(keys))
    keys.execute("UPDATE hub.session SET state = 'stopped'")
    low = equal[5:]
    for record in low:
        windows = [window("five_hour", 60, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
        _read(keys, record, owner, windows, _now(keys))
    for _ in range(SESSIONS):
        _placed(keys)
        _wait(keys, 0.1)
    found = Counter(order[1] for session, order in _orders(keys).items() if session not in ended)
    assert sum(found.values()) == SESSIONS
    assert [found[record] in (13, 14) for record in equal[:5]] == [True] * 5, found
    assert [found[record] in (6, 7) for record in low] == [True] * 5, found


@pytest.mark.parametrize("state", ["working", "idle"])
def test_the_sessions_of_a_used_up_subscription_see_each_others_move(keys: Keys, state: str) -> None:
    """All sessions of one subscription leave it in one pass, whether their turn is still counted as work or the runner
    reported its end and when it goes on (`retry_wait_until`): each move is counted by the next, so they spread."""
    owner = keys.bill.scene.writer.id
    full = _further(keys, owner, 10)
    sessions = [_placed(keys)[0] for _ in range(12)]
    assert _on(keys, full) == sorted(sessions)
    others = [_further(keys, owner, 40) for _ in range(6)]
    _wait(keys, limits.GRACE.total_seconds() + 1)  # within the grace of its order a `429` marks nothing for anybody
    if state == "idle":
        keys.execute(
            "UPDATE hub.session SET state = 'idle', retry_wait_until = %s WHERE id = ANY(%s::uuid[])",
            _now(keys) + MINUTE,
            sessions,
        )
    _use_up(keys, full, sessions[0], HOURS)
    assert Counter(order[1] for order in _orders(keys).values()) == dict.fromkeys(others, 2)


@pytest.mark.timeout(600)
def test_a_hundred_sessions_spread_over_ten_subscriptions_and_leave_a_used_up_one_at_once(keys: Keys) -> None:
    owner = keys.bill.scene.writer.id
    free: dict[str, float] = {_further(keys, owner, used): 100.0 - used for used in USED}
    first, second = list(free)[:2]

    # 100 starts within ten seconds: each subscription takes its part, and none stays empty
    started = _now(keys)
    for _ in range(SESSIONS):
        _placed(keys)
        _wait(keys, 0.1)
    assert _now(keys) - started < MINUTE
    assert set(_spread(keys, free)) == set(free)

    # the fullest one is used up: one `429` with four hours of wait, past the grace of the orders. All its sessions
    # have an order for a free one right after the push, on several of them, and nobody else moved
    wave, before = _on(keys, first), _orders(keys)
    assert len(wave) > 10
    _wait(keys, limits.GRACE.total_seconds() + 1)
    ends = _use_up(keys, first, wave[0], HOURS)
    left = {key: value for key, value in free.items() if key != first}
    _spread(keys, left)
    after = _orders(keys)
    assert {session for session in after if after[session] != before[session]} == set(wave)
    assert {after[session][0] for session in wave} == {2}
    assert len({after[session][1] for session in wave}) >= 5

    # the `429` of the others' last requests arrive under their old orders: no second mark, nobody moves again
    for session in wave[1:]:
        seconds = int((ends - _now(keys)).total_seconds())
        assert _observe(keys, session, "429", retry_after=seconds) == ("ok", None)
    assert [row for row in _held(keys, first) if row[0] == "exhausted"] == [("exhausted", ends, None)]
    assert _orders(keys) == after

    # three such answers arrive under the new orders: they mark no new subscription, only these sessions move on
    late = wave[:3]
    for session in late:
        seconds = int((ends - _now(keys)).total_seconds())
        assert _observe(keys, session, "429", seq=2, retry_after=seconds) == ("ok", None)
        assert _effects(keys, session)[-1] == limits.LATE
    assert [_held(keys, key) for key in left] == [[]] * len(left)
    _spread(keys, left, moved_alone=len(late))
    now_on = _orders(keys)
    assert {session for session in now_on if now_on[session] != after[session]} == set(late)

    # a reading taken right after the refusal lags and still shows quota: nobody goes back, no start is placed there
    meter = keys.bill.meter
    meter.desk.online(meter.low)
    windows = [window("five_hour", 1, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    body = {**meter.quota_body(owner, *windows, fetched=format_time(_now(keys))), "subscription_id": first}
    assert meter.status("quota", body, meter.low) == ("ok", None)
    assert [row for row in _held(keys, first) if row[0] == "exhausted"] == [("exhausted", ends, None)]
    assert occasions.review(keys.hub) >= SESSIONS
    assert _orders(keys) == now_on

    # a short `429` on one that shows free quota moves the refused session alone, at once and to a free one
    crowded = _fresh(keys, second, wave)
    assert _observe(keys, crowded, "429", retry_after=37) == ("ok", None)
    moved = _orders(keys)
    assert {session for session in moved if moved[session] != now_on[session]} == {crowded}
    assert moved[crowded][1] not in (first, second)
    alone = len(late) + 1
    _spread(keys, left, moved_alone=alone)

    # the review of the next minutes moves nobody back and forth
    for _ in range(6):
        _wait(keys, 60)
        occasions.review(keys.hub)
        assert _orders(keys) == moved

    _use_up_one_by_one(keys, left, {*wave, crowded}, ends, alone)


def _use_up_one_by_one(keys: Keys, left: dict[str, float], refused: set[str], ends: datetime, alone: int) -> None:
    """The end of the test above. One after the other of `left` is used up, each for another time: as long as one is
    free, no session waits. `refused`: the sessions refused before; `ends`: the release of the one used up before."""
    releases = [ends]
    waits = {key: 3 * 3600 + 600 * place for place, key in enumerate(left)}
    soonest = list(left)[3]
    waits[soonest] = 2 * 3600
    for key in list(left):
        session = _fresh(keys, key, refused)
        refused.add(session)
        releases.append(_use_up(keys, key, session, waits[key]))
        del left[key]
        if left:
            _spread(keys, left, moved_alone=alone)

    # with none free every session waits for the true time of the first release, each with its own small offset
    release = min(releases)
    assert release == next(row[1] for row in _held(keys, soonest) if row[0] == "exhausted")
    for session, (_seq, key, wait) in _orders(keys).items():
        assert (key, wait["until"]) == (soonest, format_time(release + access.offset(session)))

    # and it runs again within a minute of that time
    _wait(keys, (release - _now(keys)).total_seconds())
    for _ in range(access.SPREAD // MINUTE + 1):
        occasions.review(keys.hub)
        due = {session for session in _orders(keys) if release + access.offset(session) <= _now(keys)}
        assert {session for session, order in _orders(keys).items() if order[2] is None} == due
        _wait(keys, 60)
    assert [order for order in _orders(keys).values() if order[1:] != (soonest, None)] == []
