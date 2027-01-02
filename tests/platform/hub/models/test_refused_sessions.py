"""U-HUB-models (ADR-818 section 6, amendment of 2026-12-31): what a `429` of a subscription of the organization means
for the session it refused and for everybody else.

Measured on 2026-12-31: a wave of sessions emptied one subscription and got the `429` together. Within 60 s of an order
it counted for nobody, not even for the refused session; one of a session that had acted on another subscription within
600 s was ignored; a deferral decided nobody again; and any reading that did not show the whole subscription used up
ended the provider's wait. So sessions waited for hours, or were placed on the used-up subscription again, while others
were free.

Now the refused session leaves the subscription right after the push whatever the `429` means for everybody
(`limits.rate_limited`), a `429` within the grace of an order marks nothing for anybody - on a first placement too,
and however many sessions report it -, and only a settled reading without a full window ends a provider's wait. No test
here runs the periodic review unless it says so: every move is the worker's right after the push."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from itertools import product
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.models import access, limits, occasions
from agent_hub.models.access import SHARED, Order
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    FABLE,
    LATER,
    T0,
    _candidates,
    _child,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _read,
    _session,
    _settings,
)
from tests.platform.hub.models.test_deferral import _placed
from tests.platform.hub.models.test_limits import _effects, _held, _now, _observe, _record_reading, _wait
from tests.platform.hub.usage.support import window
from tests.platform.kind_cases import KINDS, each_kind

HOURS = 4 * 3600
"""The wait a provider names for a used-up five-hour window."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the outbox handlers need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _on(keys: Keys, *sessions: str) -> list[str | None]:
    """The subscription each session runs on; `None` for one that waits or has no access."""
    found = [_current(keys, session) for session in sessions]
    return [None if row[4] is not None else row[3] for row in found]


def _turned(keys: Keys, session: str, key: str) -> datetime | None:
    """Until when the subscription is none for the session after its own `429` (`limits.rate_limited`)."""
    with keys.hub.pool.connection() as connection:
        found = limits.rate_limited(connection, UUID(session), [key], _now(keys)).get(key)
    return None if found is None else found.until


def _moved(keys: Keys, count: int) -> tuple[list[str], str, str, str]:
    """`count` sessions that ran on a first subscription and got their second order, on another one, just now: the
    sessions, the former subscription (blocked), the one they run on and a further free one with little left."""
    _settings(keys, "subscription")
    writer = keys.bill.scene.writer.id
    former, now_on, spare = _further(keys, writer, 1), _further(keys, writer, 55), _further(keys, writer, 90)
    sessions = [_placed(keys)[0] for _ in range(count)]
    assert _on(keys, *sessions) == [former] * count
    _limit(keys, former, "blocked", sessions[0], at=_now(keys))
    for session in sessions:
        assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, now_on)
    return sessions, former, now_on, spare


# --- a first placement ---


@pytest.mark.parametrize("dated", [0, 700], ids=["now", "before-the-order"])
def test_a_first_placements_429_within_the_grace_marks_nothing_for_anybody(keys: Keys, dated: int) -> None:
    """The time of an observation is the device's word. A `429` with hours of wait seconds after a session's first
    order, or dated before that order (where no later refusal of the session falls within `ONE_ACT` of it), marks
    the subscription for nobody: no deferral, no used-up mark, nobody else moves and the next start is placed there.
    Only the refused session leaves. So a session cannot use its first refusal to mark one subscription and its
    next one to mark another."""
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 65)
    session, stayer = _placed(keys)[0], _placed(keys)[0]
    assert _on(keys, session, stayer) == [first, first]
    at = _wait(keys, 5) - timedelta(seconds=dated)
    body = {"session_id": session, "seq": 1, "status": "429", "at": format_time(at), "retry_after": HOURS}
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    assert _effects(keys, session) == ["grace"]
    assert _held(keys, first) == []
    assert _on(keys, session, stayer) == [second, first]
    assert _placed(keys)[1].key == first
    # past the grace of its new order the session's `429` there is its one act, as for every session
    _wait(keys, limits.GRACE.total_seconds() + 1)
    assert _observe(keys, session, "429", seq=2, retry_after=HOURS) == ("ok", None)
    assert _effects(keys, session) == ["grace", "deferred"]
    assert _held(keys, first) == []


@pytest.mark.parametrize(
    ("wait", "holds"), [(None, 300), (0, 60), (37, 60), (120, 120), (300, 300)], ids=["none", "0", "37", "120", "300"]
)
def test_a_deferral_ends_at_the_providers_time(keys: Keys, wait: int | None, holds: int) -> None:
    """A short `429` keeps new placements away until the time the provider named - at least `SHORTEST_WAIT`, so the
    decision right after the push cannot put the session back - and for `DEFER` without one. Only the refused session
    moves."""
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 65)
    session, stayer = _placed(keys)[0], _placed(keys)[0]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    named: dict[str, Any] = {} if wait is None else {"retry_after": wait}
    assert _observe(keys, session, "429", **named) == ("ok", None)
    until = _now(keys) + timedelta(seconds=holds)
    assert _held(keys, first) == [("deferred", until, None)]
    assert _turned(keys, session, first) == until
    assert _on(keys, session, stayer) == [second, first]
    assert _placed(keys)[1].key == second
    # at the end the subscription is a choice again, and nobody moves back
    _wait(keys, holds)
    assert _placed(keys)[1].key == first
    assert occasions.review(keys.hub) >= 1
    assert _on(keys, session, stayer) == [second, first]


# --- a session that moved, within the grace of its order ---


def test_an_ambiguous_long_wait_keeps_only_the_refused_session_away(keys: Keys) -> None:
    """Within `GRACE` of an order that moved the session its `429` may answer a request on the former access: it makes
    no limit for anybody. The session itself still leaves the subscription, until the provider's own time and not only
    for some minutes."""
    [session], _former, now_on, spare = _moved(keys, 1)
    _wait(keys, 5)
    assert _observe(keys, session, "429", seq=2, retry_after=HOURS) == ("ok", None)
    until = _now(keys) + timedelta(seconds=HOURS)
    assert _effects(keys, session) == ["grace"]
    assert _held(keys, now_on) == []
    assert _on(keys, session) == [spare]
    assert _turned(keys, session, now_on) == until
    assert _placed(keys)[1].key == now_on
    _wait(keys, 3600)
    assert _turned(keys, session, now_on) == until
    _wait(keys, HOURS - 3600)
    assert _turned(keys, session, now_on) is None


@pytest.mark.parametrize("same_task", [False, True])
def test_two_sessions_with_ambiguous_long_waits_take_no_subscription_away(keys: Keys, same_task: bool) -> None:
    """Two sessions report the same long wait on one subscription within their grace, of two tasks or of one: neither
    wait is an act, so nothing bounds how many subscriptions sessions that agree could mark with forged waits. The
    subscription stays a choice for everybody else, and only the two refused sessions leave it."""
    (one, two), _former, now_on, spare = _moved(keys, 2)
    if same_task:
        keys.execute(
            "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1',"
            " task_id = (SELECT task_id FROM hub.session WHERE id = %s) WHERE id = %s",
            one,
            one,
            two,
        )
    _wait(keys, 5)
    assert _observe(keys, one, "429", seq=2, retry_after=HOURS) == ("ok", None)
    assert _held(keys, now_on) == []
    assert _on(keys, two) == [now_on]
    assert _observe(keys, two, "429", seq=2, retry_after=HOURS) == ("ok", None)
    assert _effects(keys, two) == ["grace"]
    assert _held(keys, now_on) == []
    assert _on(keys, one, two) == [spare, spare]
    assert _placed(keys)[1].key == now_on


def test_an_ignored_long_wait_after_an_ambiguous_one_marks_nothing(keys: Keys) -> None:
    """The long wait of a session that acted on another subscription before (`limited`) marks nothing either, also when
    a session of another task reported an ambiguous long wait on the same subscription."""
    (one, two), _former, now_on, _spare = _moved(keys, 2)
    _wait(keys, 5)
    _observe(keys, one, "429", seq=2, retry_after=HOURS)
    # past its grace the second session acted on another subscription, so its long wait is ignored (`limited`)
    _wait(keys, limits.GRACE.total_seconds() + 1)
    other = _further(keys, keys.bill.scene.writer.id, 95)
    keys.execute(
        "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, effect, at,"
        " received_at) VALUES (gen_random_uuid(), %s, 1, %s, %s, %s, '429', 'deferred', %s, %s)",
        two,
        keys.org,
        keys.device.id,
        other,
        _now(keys),
        _now(keys),
    )
    _observe(keys, two, "429", seq=2, retry_after=HOURS)
    assert _effects(keys, two)[-1] == "limited"
    assert _held(keys, now_on) == []


def test_a_late_429_of_the_former_subscription_marks_nothing(keys: Keys) -> None:
    """A wave: one session's `429` uses the first subscription up and moves both, then the answers of requests that
    still ran there arrive under the new orders, with the same end. They are `late`: the new subscription stays free for
    everybody, also when two tasks report it, and is none for these sessions only for `DEFER`."""
    _settings(keys, "subscription")
    writer = keys.bill.scene.writer.id
    first, second, spare = _further(keys, writer, 1), _further(keys, writer, 55), _further(keys, writer, 90)
    sessions = [_placed(keys)[0] for _ in range(2)]
    assert _on(keys, *sessions) == [first, first]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    assert _observe(keys, sessions[0], "429", retry_after=HOURS) == ("ok", None)
    [ends] = [until for kind, until, _ended in _held(keys, first) if kind == "exhausted"]
    assert _on(keys, *sessions) == [second, second]
    for session in sessions:
        _wait(keys, 2)
        left = int((ends - _now(keys)).total_seconds())
        assert _observe(keys, session, "429", seq=2, retry_after=left) == ("ok", None)
        assert _effects(keys, session)[-1] == "late"
        assert _turned(keys, session, second) == _now(keys) + limits.DEFER
    assert _held(keys, second) == []
    assert _on(keys, *sessions) == [spare, spare]
    assert _placed(keys)[1].key == second


# --- the limit of the untrusted guest ---


def test_a_session_that_acted_elsewhere_leaves_the_next_subscription_too(keys: Keys) -> None:
    """The second subscription a session is refused on within `ONE_ACT` stays free for everybody (one session takes no
    second one away), but the session itself leaves it until the provider's time. A forged wait costs nobody else
    anything, and a later settled reading that shows the subscription free ends it for the session as well."""
    writer = keys.bill.scene.writer.id
    first, second, third = (_further(keys, writer, used) for used in (20, 30, 40))
    session = _placed(keys)[0]
    _wait(keys, 61)
    _observe(keys, session, "429")
    assert _on(keys, session) == [second]
    _wait(keys, 61)
    assert _observe(keys, session, "429", seq=2, retry_after=HOURS) == ("ok", None)
    refused, until = _now(keys), _now(keys) + timedelta(seconds=HOURS)
    assert _effects(keys, session) == ["deferred", "limited"]
    assert _held(keys, second) == []
    assert _on(keys, session) == [third]
    _wait(keys, limits.DEFER.total_seconds() + 60)
    _decide(keys, session, _now(keys))
    found = _candidates(keys, session)
    assert (found[second]["reason"], found[second]["until"]) == (access.RATE_LIMITED, format_time(until))
    assert found[first]["reason"] is None
    free = [window("five_hour", 10, format_time(LATER)), window("seven_day", 0, format_time(LATER))]
    for after, reason in ((limits.SETTLED - timedelta(seconds=1), access.RATE_LIMITED), (limits.SETTLED, None)):
        _read(keys, second, writer, free, refused + after)
        _decide(keys, session, _now(keys))
        assert _candidates(keys, session)[second]["reason"] == reason


def test_a_429_of_a_used_up_subscription_is_no_act_of_its_session(keys: Keys) -> None:
    """A wave: the first `429` marks the subscription used up; those of the others that still ran there tell nobody
    anything new. Red before: each was such a session's act, so its `429` on the next subscription was ignored
    and everybody else went on being placed there."""
    writer = keys.bill.scene.writer.id
    first, second, third = (_further(keys, writer, used) for used in (1, 55, 90))
    one, two = _placed(keys)[0], _placed(keys)[0]
    assert _on(keys, one, two) == [first, first]
    _wait(keys, 61)
    assert _observe(keys, one, "429", seq=1, retry_after=HOURS) == ("ok", None)
    marked = _held(keys, first)
    assert _observe(keys, two, "429", seq=1, retry_after=HOURS) == ("ok", None)
    assert _effects(keys, two) == ["counted"]
    assert _held(keys, first) == marked
    assert _on(keys, one, two) == [second, second]
    _wait(keys, 61)
    assert _observe(keys, two, "429", seq=2, retry_after=HOURS) == ("ok", None)
    assert _effects(keys, two) == ["counted", "deferred"]
    assert ("exhausted", _now(keys) + timedelta(seconds=HOURS), None) in _held(keys, second)
    assert _on(keys, one, two) == [third, third]


@each_kind()
def test_the_refusals_of_a_session_that_resumes_on_its_only_subscription_make_a_streak(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """A session without another subscription waits for its own one after each `429` and resumes there, each time by a
    new order. None of these orders puts it on another access, so none starts a new grace: its refusals right after
    each resumption count, and the third within the window marks the subscription used up for everybody. Red before:
    every refusal after the first was within the grace of the order that ended the wait, so no mark was ever made."""
    keys.kind = subscription_kind
    monkeypatch.setattr(access, "SPREAD", timedelta(0))  # the session resumes at the end of its wait, not later
    only = _further(keys, keys.bill.scene.writer.id, 20)
    session = _placed(keys)[0]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    for resumed in range(3):
        if resumed:
            _wait(keys, limits.SHORTEST_WAIT.total_seconds())
            occasions.review(keys.hub)
        seq = _current(keys, session)[0]
        assert seq == 1 + 2 * resumed
        assert _on(keys, session) == [only]
        assert _observe(keys, session, "429", seq=seq, retry_after=30) == ("ok", None)
        assert _current(keys, session)[0] == seq + 1
        assert _on(keys, session) == [None]
    assert _effects(keys, session) == ["deferred", "counted", "counted"]
    assert [row[0] for row in _held(keys, only)] == ["deferred", "exhausted"]
    assert _held(keys, only)[1][1] == _now(keys) + limits.PROBE


def _running_child(keys: Keys) -> str:
    """A subagent that runs on a subscription (its runner reported the access), with its first order decided now."""
    child = _child(keys, _session(keys), model_access="subscription")
    _decide(keys, child, _now(keys), applied=True)
    return child


def _stored(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(kind, key, applied)` of every order of the session, in order."""
    return [(row[2], row[4], row[7]) for row in _log(keys, session)]


def _put(keys: Keys, session: str, seq: int) -> tuple[Any, ...]:
    """`(key, number of the order the grace begins with, before)` of the order `seq` (`limits.ordered_before`)."""
    with keys.hub.pool.connection() as connection:
        found = limits.ordered_before(connection, UUID(session), seq)
    assert found is not None
    begun = "SELECT seq FROM hub.access_decision WHERE session_id = %s AND decided_at = %s"
    return found[0], [row[0] for row in keys.rows(begun, session, found[1])], found[2]


@each_kind()
def test_the_refusals_of_a_subagent_that_resumes_on_its_only_subscription_make_a_streak(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """A subagent waits with an order that names no access and is stored as not applied. It provisions nothing, so the
    order back onto the same subscription starts no new grace and no other access came before. Red before: that order
    was taken for another access, so every refusal after the first was graced and no mark was ever made."""
    keys.kind = subscription_kind
    monkeypatch.setattr(access, "SPREAD", timedelta(0))  # the session resumes at the end of its wait, not later
    only = _further(keys, keys.bill.scene.writer.id, 20)
    child = _running_child(keys)
    _wait(keys, limits.GRACE.total_seconds() + 1)
    for resumed in range(3):
        if resumed:
            _wait(keys, limits.SHORTEST_WAIT.total_seconds())
            occasions.review(keys.hub)
        seq = _current(keys, child)[0]
        assert seq == 1 + 2 * resumed
        assert _on(keys, child) == [only]
        assert _observe(keys, child, "429", seq=seq, retry_after=30) == ("ok", None)
        assert _current(keys, child)[1:4] == (None, None, None)
        assert _current(keys, child)[4] is not None
    assert _stored(keys, child) == [("subscription", only, True), (None, None, False)] * 3
    assert _effects(keys, child) == ["deferred", "counted", "counted"]
    assert [_put(keys, child, seq) for seq in (1, 3, 5)] == [(only, [1], False)] * 3
    # a waiting order itself names no access
    assert _put(keys, child, 2)[0] is None
    assert [row[0] for row in _held(keys, only)] == ["deferred", "exhausted"]
    assert _held(keys, only)[1][1] == _now(keys) + limits.PROBE


@each_kind()
@pytest.mark.parametrize("status", ["401", "403", "429"])
def test_a_move_after_a_wait_without_an_access_has_the_grace_of_its_own_order(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, status: str, subscription_kind: str
) -> None:
    """A subagent ran on a first subscription, waited 600 s with an order without an access and was put on a second
    one: a refusal some seconds after that move may still answer a request on the first. The grace is that of the order
    on the second, not of the wait before it."""
    keys.kind = subscription_kind
    monkeypatch.setattr(access, "SPREAD", timedelta(0))
    writer = keys.bill.scene.writer.id
    first = _further(keys, writer, 20)
    child = _running_child(keys)
    _wait(keys, limits.GRACE.total_seconds() + 1)
    assert _observe(keys, child, "429", retry_after=600) == ("ok", None)
    assert _on(keys, child) == [None]
    _wait(keys, 300)  # the second one is stored long before its refusal: no race with a renewal
    second = _further(keys, writer, 5)
    _wait(keys, 300)
    occasions.review(keys.hub)
    assert _stored(keys, child) == [("subscription", first, True), (None, None, False), ("subscription", second, True)]
    _wait(keys, 5)
    assert _observe(keys, child, status, seq=3) == ("ok", None)
    assert _effects(keys, child) == ["deferred", "grace"]
    assert _put(keys, child, 3) == (second, [3], True)
    assert _held(keys, second) == []


@each_kind()
@pytest.mark.parametrize("status", ["401", "403"])
def test_a_first_placement_after_an_order_without_an_access_blocks_a_dead_token(
    keys: Keys, status: str, subscription_kind: str
) -> None:
    """A session whose first order named no access, because its only subscription was blocked, ran on nothing before its
    first real placement: a refusal some seconds after that one is a fact about this subscription and blocks it. Red
    before: the order without an access counted as another one, so the refusal was graced."""
    keys.kind = subscription_kind
    only = _further(keys, keys.bill.scene.writer.id, 20)
    _limit(keys, only, "blocked", _session(keys), at=_now(keys), until=_now(keys) + timedelta(seconds=300))
    session, order = _placed(keys)
    assert order.kind is None
    _wait(keys, 600)
    occasions.review(keys.hub)
    assert _stored(keys, session) == [(None, None, False), ("subscription", only, True)]
    _wait(keys, 5)
    assert _observe(keys, session, status, seq=2) == ("ok", None)
    assert _effects(keys, session) == ["blocked"]
    assert _put(keys, session, 2) == (only, [2], False)
    assert ("blocked", None, None) in _held(keys, only)


def _model(keys: Keys, session: str) -> str:
    """The model the hub decides the session's access for."""
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, _now(keys), keys.hub.config.platform_root_key)
    assert facts is not None
    assert facts.model is not None
    return facts.model


@each_kind()
@pytest.mark.parametrize("dated", [59, 0, -700, 60], ids=["second-59", "first-order", "long-before", "past-the-grace"])
@pytest.mark.parametrize("status", ["401", "403", "model_not_in_plan", "429"])
def test_a_refusal_dated_long_before_the_order_it_names_means_what_it_meant(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, status: str, dated: int, subscription_kind: str
) -> None:
    """A subagent on its only subscription is told at once to wait for 240 s, waits without an access and resumes there.
    Its next refusal is dated `dated` s after its first order, so 181 s or more before the order it names. It ran on
    no other access, so a dead credential is blocked and a refused model kept, and the hub decides again for it at
    once. Red before: the read stopped at the first order because that was 240 s older than the third, and took it for
    a session that may have moved, so these refusals were graced and nobody was decided again. A `429` of a first
    placement is graced before and after."""
    keys.kind = subscription_kind
    monkeypatch.setattr(access, "SPREAD", timedelta(0))  # the session resumes at the end of its wait, not later
    if subscription_kind == KINDS[0]:
        _settings(keys, "subscription", FABLE)
    only = _further(keys, keys.bill.scene.writer.id, 20)
    _wait(keys, 1000)  # the record was written long before every refusal: no renewal race
    child = _running_child(keys)
    began = _now(keys)
    assert _observe(keys, child, "429", retry_after=240) == ("ok", None)
    assert _on(keys, child) == [None]
    _wait(keys, 240)
    occasions.review(keys.hub)
    assert _stored(keys, child) == [("subscription", only, True), (None, None, False), ("subscription", only, True)]
    assert _now(keys) - began > timedelta(seconds=240)
    body = {"session_id": child, "seq": 3, "status": status, "at": format_time(began + timedelta(seconds=dated))}
    if status == "model_not_in_plan":
        body["model"] = _model(keys, child)
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    if status == "429":
        past = dated >= limits.GRACE.total_seconds()
        assert sorted(_effects(keys, child)) == (["deferred", "grace"] if past else ["grace", "grace"])
        assert [row[0] for row in _held(keys, only)] == (["deferred"] if past else [])
        return
    effect = limits.REFUSED_MODEL if status == "model_not_in_plan" else limits.BLOCKED
    assert sorted(_effects(keys, child)) == sorted(["grace", effect])
    assert [row[0] for row in _held(keys, only)] == [effect]
    # the decision the push left was made: the child waits again and has no access
    assert _current(keys, child)[0] == 4
    assert _on(keys, child) == [None]


EARLIEST = "0001-01-01T00:00:00.000Z"
"""The earliest time a body can name; no span can be taken from it (`limits._before`)."""


def _earliest(keys: Keys, session: str, status: str, seq: int = 1, **fields: Any) -> Any:
    """Push an observation of the session dated `EARLIEST`; `(status, error)` of its receipt."""
    body = {"session_id": session, "seq": seq, "status": status, "at": EARLIEST, **fields}
    return keys.status("access_observation", body, keys.device)


@each_kind()
def test_a_429_dated_at_the_earliest_time_is_kept_and_the_next_item_is_judged(
    keys: Keys, subscription_kind: str
) -> None:
    """The time of an observation is the device's word, and the earliest one a body can name is a valid one. No grace
    can be taken from it, so the read has no cutoff and takes the whole log: the `429` is kept as one made before the
    order and marks nothing, and the next observation of the device is judged as every other. Red before: taking the
    grace from that time failed, so the item was never kept and its part failed again at every retry."""
    keys.kind = subscription_kind
    only = _further(keys, keys.bill.scene.writer.id, 20)
    session, other = _placed(keys)[0], _placed(keys)[0]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    assert _earliest(keys, session, "429") == ("ok", None)
    assert _effects(keys, session) == ["grace"]
    assert _held(keys, only) == []
    with keys.hub.pool.connection() as connection:
        found = limits.ordered_before(connection, UUID(session), 1, datetime.min.replace(tzinfo=_now(keys).tzinfo))
        assert found == limits.ordered_before(connection, UUID(session), 1)
    # the outbox goes on: the next item of the same device is kept with the effect it has
    assert _observe(keys, other, "429", retry_after=30) == ("ok", None)
    assert _effects(keys, other) == ["deferred"]
    assert [row[0] for row in _held(keys, only)] == ["deferred"]


@each_kind()
def test_an_impossible_date_is_refused_only_for_an_order_the_hub_made(keys: Keys, subscription_kind: str) -> None:
    """A body may name a date no calendar has. For an order the hub never made the answer stays `not_found`, as it was
    before the read of the order took the time of the observation; for an order it made the date is what is wrong.
    Neither is kept, and the next observation of the device is judged as every other. Red before: the date was read
    first, so the missing order was answered `request_invalid` too."""
    keys.kind = subscription_kind
    only = _further(keys, keys.bill.scene.writer.id, 20)
    session = _placed(keys)[0]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    body = {"session_id": session, "status": "429", "at": "2026-02-31T00:00:00.000Z"}
    assert keys.status("access_observation", {**body, "seq": 99}, keys.device) == ("rejected", "not_found")
    assert keys.status("access_observation", {**body, "seq": 1}, keys.device) == ("rejected", "request_invalid")
    assert _effects(keys, session) == []
    assert _held(keys, only) == []
    assert _observe(keys, session, "429", retry_after=30) == ("ok", None)
    assert _effects(keys, session) == ["deferred"]


@each_kind()
@pytest.mark.parametrize("named", [False, True], ids=["no-version", "its-version"])
@pytest.mark.parametrize("status", ["401", "403"])
@pytest.mark.parametrize("source", [SHARED, "own"])
def test_a_refused_login_dated_at_the_earliest_time_blocks_nothing_and_the_next_item_is_judged(
    keys: Keys, source: str, status: str, named: bool, subscription_kind: str
) -> None:
    """A first placement's `401`/`403` dated at the earliest time was made before the write of its record, as every very
    early one: it is no fact about the record of now, for a record of the organization (`limits._pool`) and for the
    owner's own one (`limits._subscription`), with and without the version it names. Red before: taking the guard of a
    renewal from that time failed, so the item was never kept and the outbox of its device stood still."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer
    if source == SHARED:
        key = _further(keys, writer.id, 20)
        [(version,)] = keys.rows("SELECT version FROM hub.credential WHERE id = %s", key)
    else:
        keys.bill.meter.subscribe(writer)
        key = keys.own_key(writer.id)
        [(version,)] = keys.rows("SELECT version FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)
    (session, order), (other, _order) = _placed(keys), _placed(keys)
    assert order.source == source
    _wait(keys, limits.GRACE.total_seconds() + 1)
    fields = {"record_version": version} if named else {}
    assert _earliest(keys, session, status, **fields) == ("ok", None)
    assert _effects(keys, session) == ["none"]
    assert _held(keys, key) == []
    assert _observe(keys, other, "429", retry_after=30) == ("ok", None)
    assert _effects(keys, other) == ["deferred" if source == SHARED else "counted"]


@each_kind()
@pytest.mark.parametrize("status", ["401", "403"])
def test_a_refusal_of_a_removed_record_dated_at_the_earliest_time_is_its_sessions_one_act(
    keys: Keys, status: str, subscription_kind: str
) -> None:
    """A removed record has no write, so a first placement's `401`/`403` of it blocks it whatever its date, and the next
    one of the session, dated as early, finds that act (`limits._ACTED`). Red before: taking `limits.ONE_ACT` from that
    time failed, so the item was never kept and the outbox of its device stood still."""
    keys.kind = subscription_kind
    only = _further(keys, keys.bill.scene.writer.id, 20)
    session, other = _placed(keys)[0], _placed(keys)[0]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", only)
    assert _earliest(keys, session, status) == ("ok", None)
    assert _effects(keys, session) == ["blocked"]
    assert _held(keys, only) == [("blocked", None, None)]
    assert _earliest(keys, session, status) == ("ok", None)
    assert sorted(_effects(keys, session)) == ["blocked", "limited"]
    assert _observe(keys, other, "429", retry_after=30) == ("ok", None)
    assert _effects(keys, other) == ["deferred"]
    assert [row[0] for row in _held(keys, only)] == ["blocked", "deferred"]


@each_kind()
def test_a_long_wait_dated_at_the_earliest_time_marks_nothing_and_the_next_item_is_judged(
    keys: Keys, subscription_kind: str
) -> None:
    """A `429` of a session that moved, with hours of wait and dated at the earliest time: no mark of its former access
    ends at the end of that wait, so it is graced and not `late` (`limits._late`). Red before: taking
    `limits.LONGEST_WAIT` from that time failed, so the item was never kept and the outbox of its device stood still."""
    keys.kind = subscription_kind
    (session, other), _former, now_on, _spare = _moved(keys, 2)
    _wait(keys, limits.GRACE.total_seconds() + 1)
    assert _earliest(keys, session, "429", seq=2, retry_after=HOURS) == ("ok", None)
    assert _effects(keys, session) == ["grace"]
    assert _held(keys, now_on) == []
    assert _observe(keys, other, "429", seq=2, retry_after=30) == ("ok", None)
    assert _effects(keys, other) == ["deferred"]
    assert [row[0] for row in _held(keys, now_on)] == ["deferred"]


@each_kind()
def test_a_reading_dated_at_the_earliest_time_ends_no_wait_and_the_next_reading_is_judged(
    keys: Keys, subscription_kind: str
) -> None:
    """A late reading of a subscription that has a newer one, free and dated at the earliest time, was taken before the
    refusal whose wait holds, so the mark stays; the device's next reading, settled after the refusal, ends it
    (`limits.read`). Red before: taking `limits.SETTLED` from that time failed, so the item was never kept and the
    outbox of its device stood still."""
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id)
    _record_reading(keys, record, _now(keys))
    until = _now(keys) + timedelta(seconds=HOURS)
    _limit(keys, record, "exhausted", _session(keys), at=_now(keys), until=until)
    keys.execute("UPDATE hub.access_limit SET reason = %s WHERE access_key = %s", limits.RETRY_AFTER, record)
    _record_reading(keys, record, parse_time(EARLIEST))
    assert _held(keys, record) == [("exhausted", until, None)]
    settled = _wait(keys, limits.SETTLED.total_seconds())
    _record_reading(keys, record, settled)
    assert _held(keys, record) == [("exhausted", until, settled)]


STEP = timedelta(seconds=50)
"""The time between two orders of `_histories`: two of them are within `limits.GRACE`, three are not."""
OFF = (60, 59, 0, -130, -700)
"""When an observation is made, in seconds after the order it names: also far beyond any clock's error."""


def _histories(keys: Keys, session: str, only: str, other: str) -> list[tuple[str | None, bool, datetime]]:
    """`(key, applied, decided_at)` of the orders of a session, in which every three kinds of order follow each other:
    on a subscription, without an access, on another one, and on the first one but not carried out."""
    named = {"stays": (only, True), "waits": (None, False), "other": (other, True), "not carried out": (only, False)}
    made = []
    for seq, name in enumerate([*["stays"] * 6, *(one for three in product(named, repeat=3) for one in three)], 1):
        key, applied = named[name]
        made.append((key, applied, _now(keys) + seq * STEP))
        keys.execute(
            "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen,"
            " candidates, applied, decided_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, 'start', %s, %s, %s, '[]',"
            " %s, %s)",
            session,
            seq,
            keys.org,
            keys.device.id,
            None if key is None else "subscription",
            None if key is None else SHARED,
            *made[-1],
        )
    return made


def _whole(orders: list[tuple[str | None, bool, datetime]]) -> tuple[str | None, datetime, bool]:
    """What `limits.ordered_before` gives for the last of `orders` when it reads every one of them."""
    key, applied, decided = orders[-1]
    others = [n for n, (one, done, _at) in enumerate(orders[:-1]) if one is not None and (not done or one != key)]
    after = orders[others[-1] + 1 :] if others else orders
    provisioned = min([decided, *(at for one, _done, at in after if one is not None)])
    return key if applied else None, provisioned, bool(others)


@each_kind()
def test_the_bounded_read_gives_every_observation_the_grace_of_the_whole_log(
    keys: Keys, subscription_kind: str
) -> None:
    """For every order of `_histories` and every time of `OFF`: within the grace the read gives exactly the time and
    the `before` of the whole log, and past the grace a time that is past it as well, where `before` is not asked
    (`limits._judge`). Without a time it gives what the whole log gives."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    session = _session(keys)
    orders = _histories(keys, session, _further(keys, writer, 20), _further(keys, writer, 65))
    differ = 0
    with keys.hub.pool.connection() as connection:
        for seq in range(1, len(orders) + 1):
            whole = _whole(orders[:seq])
            assert limits.ordered_before(connection, UUID(session), seq) == whole, seq
            for off in OFF:
                at = orders[seq - 1][2] + timedelta(seconds=off)
                found = limits.ordered_before(connection, UUID(session), seq, at)
                assert found is not None
                assert found[0] == whole[0]
                if at - whole[1] < limits.GRACE:
                    assert found == whole, (seq, off)
                else:
                    assert at - found[1] >= limits.GRACE, (seq, off)
                    differ += found != whole
    assert differ  # the read did end early for some


# --- the reading that ends a provider's wait ---


def test_a_reading_dated_after_the_hubs_time_ends_no_refusal() -> None:
    """A device whose clock runs ahead dates its reading later than it was taken, so it may be older than the refusal.
    Red before: such a reading ended the refusal at once and the session stayed where it was refused."""
    turned = limits.Turned(T0, T0 + timedelta(hours=1))
    free = [window("five_hour", 10, format_time(LATER))]
    read_at = T0 + limits.SETTLED
    assert turned.holds(free, read_at, read_at - timedelta(seconds=1))
    assert not turned.holds(free, read_at, read_at)


def test_the_full_windows_of_a_reading() -> None:
    later, past = format_time(LATER), format_time(T0 - timedelta(seconds=1))
    windows = [
        window("five_hour", 100, later),
        window("seven_day", 99.9, later),
        window("weekly:Fable", 100, past),
        window("weekly:Other", 120, None),
    ]
    assert limits.full_until(windows, T0) == [LATER, None]
    assert limits.full_until([], T0) == []
    # free: no full window, or only one that resets when the wait ends
    assert limits.frees([], LATER)
    assert limits.frees([LATER + limits.SAME_RESET], LATER)
    assert not limits.frees([LATER + limits.SAME_RESET + timedelta(seconds=1)], LATER)
    assert not limits.frees([LATER, None], LATER)


@pytest.mark.parametrize(
    ("after", "fable", "ends"),
    [
        (limits.SETTLED - timedelta(seconds=1), None, False),
        (limits.SETTLED, None, True),
        # the week of one model is full: the refusal was about that model when both end together, else it proves nothing
        (limits.SETTLED, timedelta(0), True),
        (limits.SETTLED, timedelta(hours=2), False),
    ],
    ids=["lagging", "settled", "one-models-week", "another-full-window"],
)
def test_only_a_settled_reading_without_a_full_window_ends_the_wait(
    keys: Keys, after: timedelta, fable: timedelta | None, ends: bool
) -> None:
    """Through the outbox: the figures lag behind a refusal, so a reading taken right after it still shows quota;
    before, it ended the mark and the sessions went back into the used-up subscription. A forged wait still ends at the
    first settled free reading. `fable`: the full week of one model resets this long after the wait's end."""
    meter, writer = keys.bill.meter, keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 65)
    session = _placed(keys)[0]
    _wait(keys, limits.GRACE.total_seconds() + 1)
    assert _observe(keys, session, "429", retry_after=HOURS) == ("ok", None)
    at = _now(keys)
    until = at + timedelta(seconds=HOURS)
    _wait(keys, limits.SETTLED.total_seconds() + 5)
    meter.desk.online(meter.low)
    windows = [window("five_hour", 5, format_time(LATER)), window("seven_day", 5, format_time(LATER))]
    if fable is not None:
        windows.append(window("weekly:Fable", 100, format_time(until + fable)))
    body = meter.quota_body(writer, *windows, fetched=format_time(at + after))
    assert meter.status("quota", {**body, "subscription_id": first}, meter.low) == ("ok", None)
    [ended] = [row[2] for row in _held(keys, first) if row[0] == "exhausted"]
    assert ended == (at + after if ends else None)
    assert _placed(keys)[1].key == (first if ends else second)
    assert _on(keys, session) == [second]


# --- no paid access because of a refusal ---


def test_a_refused_session_without_another_subscription_waits_and_never_pays(keys: Keys) -> None:
    """With no other subscription a refused session waits for its own one until the provider's time, also when that is
    used up: its first order bound it to the provider family (ADR-818 section 11), so free DFX access never takes it."""
    keys.bill.platform(keys.device)
    _settings(keys, "auto")
    only = _further(keys, keys.bill.scene.writer.id, 20)
    session, stayer = _placed(keys)[0], _placed(keys)[0]
    _wait(keys, 61)
    assert _observe(keys, session, "429", retry_after=90) == ("ok", None)
    until = _now(keys) + timedelta(seconds=90)
    current = _current(keys, session)
    assert current[1:4] == ("subscription", SHARED, only)
    assert current[4]["until"] == format_time(until + access.offset(session))
    assert _on(keys, stayer) == [only]
    assert _observe(keys, stayer, "429", retry_after=HOURS) == ("ok", None)
    release = _now(keys) + timedelta(seconds=HOURS)
    for found in (session, stayer):
        current = _current(keys, found)
        assert current[1:4] == ("subscription", SHARED, only)
        assert current[4]["until"] == format_time(release + access.offset(found))
