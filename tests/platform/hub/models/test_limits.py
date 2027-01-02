"""U-HUB-models (KONZEPT E-73, ADR-818 section 6): the runner reports what a session's gateway observed
(`access_observation`), the hub keeps the limits centrally with the rules the runner had - a streak of three `429`
within 300 s without a success uses an access up for 900 s, a `401`/`403` blocks a subscription of the organization, a
`429` defers it for up to 300 s for new placements, 60 s of grace after an order, one act per session within 600 s, a
refused model for 6 hours, the `402` of a DFX key for 120 s - and decides again for the sessions on a limited access.
"My subscriptions", the model picker and the decision read one state. Nothing is deleted."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.agents import combinations
from agent_hub.agents.programs import FAMILY_DEFAULTS
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.models import access, limits, moves, pending, quotas
from agent_hub.models.access import SHARED, Order
from agent_hub.models.limits import Limit
from agent_hub.outbox import bodies
from agent_hub.scheduler import settings
from agent_hub.subscription_kinds import BY_KIND
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    FABLE,
    LATER,
    OPUS,
    T0,
    _candidates,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _session,
    _settings,
)
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.hub.usage.support import window
from tests.platform.kind_cases import KINDS, each_kind


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration the decisions of the outbox handlers need, bound."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _wait(keys: Keys, seconds: float) -> datetime:
    keys.hub.clock.advance(seconds)
    return _now(keys)


def _placed(keys: Keys, device: Actor | None = None) -> tuple[str, Order]:
    """A session on `device` whose order a runner carries out, decided now."""
    session = _session(keys, device)
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    return session, order


def _model_unavailable(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(to_access, until, cause)` of the audit rows `session.model_switched` of a session that waits for its model
    (`moves.MODEL_UNAVAILABLE`), in order."""
    return keys.rows(
        "SELECT detail->>'to_access', detail->>'until', detail->>'cause' FROM hub.audit WHERE action = %s"
        " AND session_id = %s AND detail->>'cause' = %s ORDER BY seq",
        moves.ACTION,
        session,
        moves.MODEL_UNAVAILABLE,
    )


def _observe(keys: Keys, session: str, status: str, seq: int = 1, device: Actor | None = None, **fields: Any) -> Any:
    """Push one observation a second later (the push itself takes the last 0.3 s, `Outbox.push`), observed at the
    time the hub receives it; `(status, error)` of its receipt."""
    at = _wait(keys, 0.7) + timedelta(seconds=0.3)
    body = {"session_id": session, "seq": seq, "status": status, "at": format_time(at), **fields}
    return keys.status("access_observation", body, device or keys.device)


def _effects(keys: Keys, session: str) -> list[str]:
    rows = keys.rows(
        "SELECT effect FROM hub.access_observation WHERE session_id = %s ORDER BY received_at, at, id", session
    )
    return [row[0] for row in rows]


def _held(keys: Keys, key: str) -> list[tuple[Any, ...]]:
    """`(kind, until, ended_at)` of every limit ever made for an access, oldest first."""
    return keys.rows(
        "SELECT kind, until, ended_at FROM hub.access_limit WHERE access_key = %s ORDER BY created_at, at, id", key
    )


def _ended_by(keys: Keys, key: str) -> list[str | None]:
    """The newer fact that ended each limit ever made for an access (`ended_by`), oldest first."""
    rows = keys.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s ORDER BY created_at, at, id", key)
    return [row[0] for row in rows]


def _state(keys: Keys, key: str) -> Limit | None:
    with keys.hub.pool.connection() as connection:
        return limits.of(connection, key, _now(keys))


def _mine(keys: Keys, record: str, actor: Actor | None = None) -> Json:
    """The record's row of `GET /v1/me/subscriptions` of its owner (default: `writer`)."""
    response = (actor or keys.bill.scene.writer).browser.get("/v1/me/subscriptions", params={"list": "one"})
    assert response.status_code == 200, response.text
    [row] = [item for item in response.json()["subscriptions"] if item["id"] == record]
    return dict(row)


def _figure(keys: Keys, key: str) -> Json:
    """The subscription's entry of `GET /v1/me/subscriptions/summary` of `writer` (the general variant)."""
    response = keys.bill.scene.writer.browser.get("/v1/me/subscriptions/summary")
    assert response.status_code == 200, response.text
    [row] = [item for item in response.json()["general"]["subscriptions"] if item["key"] == key]
    return dict(row)


def _picker(keys: Keys, kind: str, model: str | None = None) -> tuple[bool, str | None, str | None]:
    """`(available, reason, until)` of one access of a model (default: the one a session of the kind runs) in
    `GET /v1/orgs/{org}/models` of `writer`."""
    model = model or FAMILY_DEFAULTS.get(BY_KIND[keys.kind].family) or OPUS
    response = stored_models(keys.hub, keys.bill.scene.writer, keys.org)
    assert response.status_code == 200, response.text
    [entry] = [item for item in response.json()["models"] if item["model_id"] == model]
    [found] = [item for item in entry["access"] if item["kind"] == kind]
    return found["available"], found["reason"], found["until"]


@each_kind()
def test_a_streak_uses_a_subscription_up_and_a_central_decision_moves_its_session(
    keys: Keys, subscription_kind: str
) -> None:
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    # 80 and 35 free: also the second session has more left on the first one
    first, second = _further(keys, writer, 20), _further(keys, writer, 65)
    (session, order), (stayer, placed) = _placed(keys), _placed(keys)
    assert order == placed == Order("subscription", SHARED, first)
    _wait(keys, 60)
    # one `429` defers the subscription for new placements for 300 s; the other session on it stays, and the refused
    # session itself leaves it for the next by the figure right after the push (`limits.rate_limited`)
    assert _observe(keys, session, "429") == ("ok", None)
    deferred = _now(keys) + timedelta(seconds=300)
    assert _held(keys, first) == [("deferred", deferred, None)]
    other, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, second)
    assert _candidates(keys, other)[first]["reason"] == "deferred"
    assert len(_log(keys, stayer)) == 1
    assert _current(keys, session)[:5] == (2, "subscription", SHARED, second, None)
    assert _candidates(keys, session)[first]["reason"] == "rate_limited"
    # "My subscriptions" and the picker show it as the decision sees it: not usable until the deferral ends
    assert _mine(keys, first)["state"] == {"usable": False, "binding": "five_hour", "release": format_time(deferred)}
    # the third `429` within 300 s without a success (late answers of requests sent under its first order): used up
    # for 900 s
    assert _observe(keys, session, "429") == ("ok", None)
    assert _observe(keys, session, "429") == ("ok", None)
    until = _now(keys) + timedelta(seconds=900)
    assert _effects(keys, session) == ["deferred", "counted", "counted"]
    assert _held(keys, first) == [("deferred", deferred, None), ("exhausted", until, None)]
    # the hub decides again for the session on it: a central decision moves it to the other subscription
    assert _current(keys, stayer)[:7] == (
        2,
        "subscription",
        SHARED,
        second,
        None,
        # with what the session ran on and until when that is used up, for the runner's continuation sentence
        {
            "trigger": "observation",
            "reason": None,
            "former": {"access": "operator", "why": "exhausted", "until": format_time(until)},
        },
        True,  # the runner of the session's device obeys the orders: the new one is a placement as well
    )
    moved = _log(keys, stayer)[1]
    assert moved[:5] == (2, "observation", "subscription", SHARED, second)
    found = _candidates(keys, stayer)[first]
    assert (found["reason"], found["until"], found["free"]) == ("used_up", format_time(until), 0.0)
    # one state for the page, the summary, the picker and the decision
    assert _mine(keys, first)["state"] == {"usable": False, "binding": "five_hour", "release": format_time(until)}
    # the figure for the model with a week of its own is one of its provider alone
    fable = _mine(keys, first)["fable_state"]
    assert fable is None if subscription_kind != KINDS[0] else fable["usable"] is False
    assert _mine(keys, second)["state"]["usable"] is True
    figure = _figure(keys, first)
    assert (figure["state"], figure["figure"]["free_percent"], figure["release"]) == (
        "exhausted",
        0.0,
        format_time(until),
    )
    assert _picker(keys, "operator") == (True, None, None)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", second)
    assert _picker(keys, "operator") == (False, "quota_used_up", format_time(until))
    # an access that is marked is not marked again by a streak
    for _ in range(3):
        assert _observe(keys, session, "429") == ("ok", None)
    assert [row[0] for row in _held(keys, first)] == ["deferred", "exhausted"]
    # after 900 s the mark has ended by its time: nothing was deleted, the subscription is a choice again
    _wait(keys, 900)
    assert _state(keys, first) is None
    assert _mine(keys, first)["state"]["usable"] is True
    assert _placed(keys)[1] == Order("subscription", SHARED, first)
    assert len(_held(keys, first)) == 2
    assert keys.rows("SELECT count(*) FROM hub.access_observation WHERE session_id = %s", session) == [(6,)]


@each_kind()
def test_a_long_retry_after_uses_the_subscription_up_at_once_and_moves_its_session(
    keys: Keys, subscription_kind: str
) -> None:
    """Review 2 of #903: the runner continues a turn a rate limit ended not before the provider's `Retry-After`, so a
    wait longer than the streak window never lets three `429` come together within it, and the access would be left
    only after the next quota reading (every 900 s). Such a wait marks the access used up until it ends at once, and
    the hub decides again for its session; a short wait only counts towards the streak, as before."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 65)
    (session, order), (stayer, placed) = _placed(keys), _placed(keys)
    assert order == placed == Order("subscription", SHARED, first)
    _wait(keys, 60)
    # a short wait (within the streak window): only the deferral, until the provider's time but at least
    # `SHORTEST_WAIT` - the other session stays, the refused one takes the next right after the push
    # (`limits.rate_limited`)
    assert _observe(keys, session, "429", retry_after=37) == ("ok", None)
    deferred = _now(keys) + limits.SHORTEST_WAIT
    assert _held(keys, first) == [("deferred", deferred, None)]
    assert (_current(keys, stayer)[3], _current(keys, session)[3]) == (first, second)
    # exactly the window is no longer wait either
    assert _observe(keys, session, "429", retry_after=300) == ("ok", None)
    assert [row[0] for row in _held(keys, first)] == ["deferred"]
    # a wait of an hour: used up until it ends, at once - the session moves to the other subscription
    assert _observe(keys, session, "429", retry_after=3600) == ("ok", None)
    until = _now(keys) + timedelta(seconds=3600)
    assert _held(keys, first) == [("deferred", deferred, None), ("exhausted", until, None)]
    assert _effects(keys, session) == ["deferred", "counted", "counted"]
    assert keys.rows("SELECT retry_after FROM hub.access_observation WHERE session_id = %s ORDER BY at", session) == [
        (37,),
        (300,),
        (3600,),
    ]
    current = _current(keys, stayer)
    assert current[:4] == (2, "subscription", SHARED, second)
    assert current[5]["former"] == {"access": "operator", "why": "exhausted", "until": format_time(until)}
    # an access marked already is not marked again, neither by a long wait nor by a streak (a late answer of the
    # request sent under the first order)
    assert _observe(keys, session, "429", seq=1, retry_after=7200) == ("ok", None)
    assert [row[0] for row in _held(keys, first)] == ["deferred", "exhausted"]


@each_kind()
def test_a_retry_after_mark_is_capped_and_ends_at_a_free_reading(keys: Keys, subscription_kind: str) -> None:
    """Review 2 of #903: the wait is the untrusted guest's word. A huge `retry_after` marks the subscription used up
    for at most `LONGEST_WAIT` (8 days, the longest limit of a subscription), and a reading that shows the
    subscription free ends that mark - since 2026-12-31 not one taken right after the refusal, whose figures lag, but
    one taken `SETTLED` later; a streak mark keeps its probe time over a free reading, as before."""
    keys.kind = subscription_kind
    meter, reader = keys.bill.meter, keys.bill.scene.writer
    meter.desk.online(meter.low)
    first = _further(keys, reader.id, 20, fetched=_now(keys))
    second = _further(keys, reader.id, 25, fetched=_now(keys))
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    _wait(keys, 60)
    assert _observe(keys, session, "429", retry_after=999_999_999) == ("ok", None)
    capped = _now(keys) + limits.LONGEST_WAIT
    assert limits.LONGEST_WAIT.days == 8
    assert ("exhausted", capped, None) in _held(keys, first)  # made in the same push as the deferral
    assert keys.rows("SELECT reason FROM hub.access_limit WHERE access_key = %s AND kind = 'exhausted'", first) == [
        ("retry_after",)
    ]
    assert _current(keys, session)[3] == second
    later = format_time(LATER)

    def reading(fetched: datetime) -> datetime:
        """A reading of the first subscription taken at `fetched` that shows it free."""
        meter.desk.online(meter.low)  # the polling device is online at its reading
        body = meter.quota_body(reader.id, window("five_hour", 10, later), fetched=format_time(fetched))
        assert meter.status("quota", {**body, "subscription_id": first}, meter.low) == ("ok", None)
        return fetched

    # one taken right after the refusal may lag behind it: the mark holds and nobody goes back
    reading(_wait(keys, 1))
    assert ("exhausted", capped, None) in _held(keys, first)
    assert _current(keys, session)[3] == second
    # one taken `SETTLED` after it ends the mark: the subscription is a choice again
    fetched = reading(_wait(keys, limits.SETTLED.total_seconds()))
    assert ("exhausted", capped, fetched) in _held(keys, first)
    assert _state(keys, first) is None
    # a streak mark is not ended by a free reading
    other, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, first)
    _wait(keys, 61)
    for _ in range(3):
        assert _observe(keys, other, "429", device=keys.issuer) == ("ok", None)
    probe = _now(keys) + timedelta(seconds=900)
    assert _held(keys, first)[-1] == ("exhausted", probe, None)
    reading(_wait(keys, limits.SETTLED.total_seconds()))
    assert _held(keys, first)[-1] == ("exhausted", probe, None)


@each_kind()
def test_the_grace_after_an_order_the_window_of_a_streak_and_a_success(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)
    # the session ran on another subscription before its order on the first
    former = _further(keys, writer, 5)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, former)
    _limit(keys, former, "blocked", session, at=_now(keys))
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, first)
    # within 60 s after the order the request may still have carried the access before: it counts against nothing
    _wait(keys, 58)
    assert _observe(keys, session, "429", seq=2) == ("ok", None)
    assert _effects(keys, session) == ["grace"]
    assert _held(keys, first) == []
    assert _observe(keys, session, "429", seq=2) == ("ok", None)  # exactly 60 s after the order
    start = _now(keys)
    # two more within 301 s of the first: the first has left the window of 300 s, no mark
    _wait(keys, 199)
    _observe(keys, session, "429", seq=2)
    _wait(keys, 100)
    _observe(keys, session, "429", seq=2)
    assert _now(keys) - start == timedelta(seconds=301)
    assert _effects(keys, session) == ["grace", "deferred", "counted", "counted"]
    assert [row[0] for row in _held(keys, first)] == ["deferred"]
    # the next one has three within its 300 s
    _observe(keys, session, "429", seq=2)
    assert [row[0] for row in _held(keys, first)] == ["deferred", "exhausted"]
    # a success ends a streak: an answered request (a usage item with output tokens) of a session on the access
    other, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, second)
    meter = keys.bill.meter
    assert meter.usage(other, keys.issuer, output_tokens=7) == ("ok", None)  # no streak is open: nothing is kept
    _wait(keys, 61)
    _observe(keys, other, "429", device=keys.issuer)
    _observe(keys, other, "429", device=keys.issuer)
    assert meter.usage(other, keys.issuer, output_tokens=0) == ("ok", None)  # a request without an answer
    assert _effects(keys, other) == ["deferred", "counted"]
    _wait(keys, 1)
    assert meter.usage(other, keys.issuer, output_tokens=7) == ("ok", None)
    assert _effects(keys, other) == ["deferred", "counted", "success"]
    _observe(keys, other, "429", device=keys.issuer)
    assert [row[0] for row in _held(keys, second)] == ["deferred"]
    _observe(keys, other, "429", device=keys.issuer)
    _observe(keys, other, "429", device=keys.issuer)
    assert [row[0] for row in _held(keys, second)] == ["deferred", "exhausted"]
    # a session without an order a runner carries out, and one on an access that cannot run out, end nothing
    plain = _session(keys)
    assert meter.usage(plain, keys.device, output_tokens=7) == ("ok", None)
    keys.kind = KINDS[0]  # a session no subscription is pinned for, on a key
    _settings(keys, "api_key")
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    keys.execute(
        "UPDATE hub.credential SET kind = 'anthropic_api_key', address = NULL, address_epoch = NULL"
        " WHERE owner_id = %s AND is_primary",
        writer,
    )
    keyed, order = _placed(keys)
    assert order == Order("api_key", "own")
    assert meter.usage(keyed, keys.device, output_tokens=7) == ("ok", None)
    assert keys.rows("SELECT count(*) FROM hub.access_observation WHERE status = 'success'") == [(1,)]


@each_kind()
def test_a_refusal_of_a_first_placement_counts_within_the_grace(keys: Keys, subscription_kind: str) -> None:
    """ADR-818 amendment of 2026-12-17: a token that dies before a measuring device reports it and before a session
    older than `GRACE` is refused is hit only by new sessions, each failing within seconds (on 2026-12-16 review
    children exited about 20 s after their start with 0 tokens). Their refusals fell within `GRACE` of their first
    order and were taken for a request that still carried an access before - but a first placement has none. Now a
    `401`/`403` of a session that ran on no other access before counts at once: it blocks the record, the next session
    is placed elsewhere, and "My subscriptions" asks the owner for a login. A session that moved from another access
    keeps the grace; a record written just before the refusal (a renewal race) is not blocked."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer
    keys.bill.meter.subscribe(writer)
    own = keys.own_key(writer.id)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    _wait(keys, 120)
    # a renewal race: the record is written 10 s before a first placement's refusal - the request may still have
    # carried the token the renewal revoked, so the refusal blocks nothing, also within the grace
    racer, order = _placed(keys)
    assert order == Order("subscription", "own")
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND is_primary", _now(keys), writer.id)
    _wait(keys, 9)
    assert _observe(keys, racer, "401") == ("ok", None)
    assert (_effects(keys, racer), _held(keys, own)) == (["none"], [])
    _wait(keys, 120)  # the records were written long before: no renewal race
    child, order = _placed(keys)
    assert order == Order("subscription", "own")
    _wait(keys, 15)
    assert _observe(keys, child, "401") == ("ok", None)
    assert _effects(keys, child) == ["blocked"]
    assert _held(keys, own) == [("blocked", None, None)]
    # the next child is not placed on the refused record: the organization's free subscription serves it
    assert _placed(keys)[1] == Order("subscription", SHARED, pooled)
    # the owner sees it on "My subscriptions": the primary record needs a login
    [(primary,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)
    assert _mine(keys, primary)["need"]["cause"] == "provider_refused"
    # a record of the organization is blocked by a first placement's refusal the same way
    first, _order = _placed(keys, keys.issuer)
    assert _current(keys, first)[3] == pooled
    _wait(keys, 5)
    assert _observe(keys, first, "401", device=keys.issuer) == ("ok", None)
    assert _effects(keys, first) == ["blocked"]
    assert _held(keys, pooled) == [("blocked", None, None)]


@each_kind()
def test_a_session_that_moved_keeps_the_grace_for_a_refusal(keys: Keys, subscription_kind: str) -> None:
    """A session that ran on another access before its order may still send a request with that access within
    `GRACE`: its `401` is no fact about the new one (`Observed.before`). A `429`: `test_refused_sessions.py`."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)
    _wait(keys, 120)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    # the session moves to the second subscription; a refusal within the grace of that order counts against nothing
    _limit(keys, first, "blocked", session, at=_now(keys))
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, second)
    _wait(keys, 5)
    assert _observe(keys, session, "401", seq=2) == ("ok", None)
    assert _effects(keys, session)[-1] == "grace"
    assert _held(keys, second) == []
    with keys.hub.pool.connection() as connection:
        found = [limits.ordered_before(connection, UUID(session), seq) for seq in (1, 2, 3)]
    assert [None if item is None else (item[0], item[2]) for item in found] == [
        (first, False),
        (second, True),
        None,
    ]
    # after the grace the refusal of the second blocks it, as before
    _wait(keys, 60)
    assert _observe(keys, session, "401", seq=2) == ("ok", None)
    assert _effects(keys, session)[-1] == "blocked"

    def orders(*earlier: tuple[str | None, str | None, bool]) -> bool | None:
        """`before` of the order after `earlier` (`(kind, key, applied)` each) on `second` for a new session. An order
        without a kind is never applied (`access.applies`)."""
        fresh = _session(keys)
        rows = [*earlier, ("subscription", second, True)]
        for seq, (kind, key, applied) in enumerate(rows, start=1):
            keys.execute(
                "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source,"
                " chosen, candidates, applied, decided_at)"
                " VALUES (%s, %s, %s, %s, %s, 'start', %s, %s, %s, '[]', %s, %s)",
                uuid7(),
                fresh,
                seq,
                keys.org,
                keys.device.id,
                kind,
                None if kind is None else SHARED,
                key,
                applied,
                _now(keys),
            )
        with keys.hub.pool.connection() as connection:
            found = limits.ordered_before(connection, UUID(fresh), len(rows))
        return None if found is None else found[2]

    # an earlier order without a kind (no access, a wait) provisioned nothing; the same access is no other one
    nothing = (None, None, False)
    assert orders(nothing) is False
    assert orders(nothing, ("subscription", second, True), nothing) is False
    # an earlier order for an access no runner carried out: that runner chose its access itself
    assert orders(("subscription", second, False)) is True
    # an order without a kind hides neither that one nor an order on another access
    assert orders(("subscription", second, False), nothing) is True
    assert orders(("subscription", first, True), nothing) is True


@each_kind()
def test_one_session_acts_against_one_subscription_within_600_seconds(keys: Keys, subscription_kind: str) -> None:
    """The guest that reports is untrusted (ADR-052 section 6): a forged refusal cannot take the whole pool away."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    first, second, third = _further(keys, writer, 20), _further(keys, writer, 25), _further(keys, writer, 30)
    session, _order = _placed(keys)
    _wait(keys, 60)
    _observe(keys, session, "429")
    acted = _now(keys)
    # the session has moved to the second subscription right after the push and reports refusals of it
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    _wait(keys, 60)
    _observe(keys, session, "401", seq=2)
    _observe(keys, session, "403", seq=2)
    _observe(keys, session, "429", seq=2)
    assert _effects(keys, session) == ["deferred", "limited", "limited", "limited"]
    assert _held(keys, second) == []
    # a further `429` of the subscription it deferred still counts towards that one's streak
    _observe(keys, session, "429", seq=1)
    assert _effects(keys, session)[-1] == "counted"
    # 600 s after its act it may act again: the refused credential blocks the second
    _wait(keys, (acted + timedelta(seconds=600) - _now(keys)).total_seconds() - 1)
    _observe(keys, session, "401", seq=2)
    assert _now(keys) - acted == timedelta(seconds=600)
    assert _effects(keys, session)[-1] == "blocked"
    assert _held(keys, second) == [("blocked", None, None)]
    # ... and nothing else within the next 600 s
    _observe(keys, session, "401", seq=1)
    assert _effects(keys, session)[-1] == "limited"
    # another session has its own act (the deferral of the first has ended by its time)
    other = _session(keys, keys.issuer)
    assert _decide(keys, other, _now(keys), applied=True) == Order("subscription", SHARED, first)
    _wait(keys, 60)
    _observe(keys, other, "403", device=keys.issuer)
    assert [row[0] for row in _held(keys, first)] == ["deferred", "blocked"]
    assert _held(keys, third) == []


@each_kind()
def test_a_blocked_subscription_until_a_new_login(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20)
    session, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, record)
    _wait(keys, 60)
    assert _observe(keys, session, "403") == ("ok", None)
    assert _held(keys, record) == [("blocked", None, None)]
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE access_key = %s", record) == [("1",)]
    # the decision, the page and the picker: not usable, no known release - the session waits until the time of the
    # next try (2026-12-14: no access only where nothing serves it)
    current = _current(keys, session)
    assert current[1:6] == (
        None,
        None,
        None,
        {"until": format_time(current[7] + limits.PROBE), "dfx_choice": False},
        {
            "trigger": "observation",
            "reason": access.UNAVAILABLE,
            "former": {"access": "operator", "why": "unusable", "until": None},
        },
    )
    assert _candidates(keys, session)[record]["reason"] == "blocked"
    assert _mine(keys, record)["state"] == {"usable": False, "binding": "five_hour", "release": None}
    assert _picker(keys, "operator") == (False, "no_access", None)
    # a new login is a new version of the record: the block has ended, without a write
    keys.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", record)
    assert _state(keys, record) is None
    assert _mine(keys, record)["state"]["usable"] is True
    assert _picker(keys, "operator") == (True, None, None)


def _on_file(keys: Keys) -> str:
    """A session whose current order, one of before 2026-12-27, names the token file `max-01` (`access.FILE`)."""
    session = _session(keys)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'file', 'operator:max-01', '{}', true, %s)",
        session,
        _now(keys),
    )
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) VALUES (%s, %s, 1, %s, %s, 'start', 'subscription', 'file',"
        " 'operator:max-01', NULL, NULL, '[]'::jsonb, true, %s)",
        new_id(),
        session,
        keys.org,
        keys.device.id,
        _now(keys),
    )
    return session


@each_kind()
def test_an_observation_on_a_token_file_makes_no_limit(keys: Keys, subscription_kind: str) -> None:
    """ADR-538 as amended on 2026-12-27: a token file is no access any more. What the gateway of a session whose order
    still names one observes is kept as an observation and makes no limit, whatever the answer was. An answered request
    (a `usage` item: no runner reports a success as an observation) finds no open streak and leaves no row."""
    keys.kind = subscription_kind
    _settings(keys, "subscription")
    session = _on_file(keys)
    _wait(keys, 60)
    for _ in range(3):
        assert _observe(keys, session, "429") == ("ok", None)
    assert keys.bill.meter.usage(session, keys.device, output_tokens=7) == ("ok", None)
    assert _observe(keys, session, "401", record_version=1) == ("ok", None)
    assert _observe(keys, session, "403") == ("ok", None)
    assert _effects(keys, session) == ["none"] * 5
    kept = keys.rows("SELECT DISTINCT access_key FROM hub.access_observation WHERE session_id = %s", session)
    assert kept == [("operator:max-01",)]
    assert keys.rows("SELECT count(*) FROM hub.access_limit") == [(0,)]


@each_kind()
def test_a_refusal_right_after_a_renewal_does_not_block_a_record_of_the_organization(
    keys: Keys, subscription_kind: str
) -> None:
    """A renewal revokes the former token at once and makes no new order, so a request that still carried the former
    token is refused under the session's unchanged order, after the grace of that order. A `401`/`403` of a record of
    the organization written within 60 s before the refusal or after it is no fact about the record of now (as for an
    own subscription): it blocks nothing, is kept as an observation and is no act of the session. A `429` counts as
    before, and a refusal of a record written long before it, or of a removed record, blocks it."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record, other = _further(keys, writer, 20), _further(keys, writer, 25)

    def renew(version: int) -> None:
        keys.execute(
            "UPDATE hub.credential SET version = %s, updated_at = %s WHERE id = %s", version, _now(keys), record
        )

    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    # renewed 30 s before the refusals: they may still have carried the token the renewal revoked
    _wait(keys, 120)
    renew(2)
    _wait(keys, 30)
    assert _observe(keys, session, "401") == ("ok", None)
    assert _observe(keys, session, "403") == ("ok", None)
    assert _effects(keys, session) == ["none", "none"]
    assert _held(keys, record) == []
    assert _state(keys, record) is None
    assert _current(keys, session)[:4] == (1, "subscription", SHARED, record)
    # they were no act of the session, and a `429` stays as it is: it defers the record, also within that minute
    assert _observe(keys, session, "429") == ("ok", None)
    assert _effects(keys, session)[-1] == "deferred"
    deferred = _now(keys) + timedelta(seconds=300)
    assert _held(keys, record) == [("deferred", deferred, None)]
    # renewed after the refusal: the refusal reaches the hub after the write
    _wait(keys, 620)
    refused = _now(keys)
    _wait(keys, 20)
    renew(3)
    assert _observe(keys, session, "401", at=format_time(refused)) == ("ok", None)
    assert _effects(keys, session)[-1] == "none"
    assert _held(keys, record) == [("deferred", deferred, None)]
    # written long before the refusal: it blocks the record until its next version, as before
    _wait(keys, 61)
    assert _observe(keys, session, "401") == ("ok", None)
    assert _effects(keys, session) == ["none", "none", "deferred", "none", "blocked"]
    assert _held(keys, record) == [("deferred", deferred, None), ("blocked", None, None)]
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE kind = 'blocked' AND access_key = %s", record) == [
        ("3",)
    ]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, other)
    # a removed record has no write and no version: a refusal of it blocks it as before, also one that names a version
    third, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, other)
    _wait(keys, 90)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", other)
    _wait(keys, 30)
    assert _observe(keys, third, "403", device=keys.issuer, record_version=1) == ("ok", None)
    assert _effects(keys, third) == ["blocked"]
    assert keys.rows("SELECT kind, identity FROM hub.access_limit WHERE access_key = %s", other) == [("blocked", None)]


def _record_reading(keys: Keys, record: str, fetched: datetime, *, unavailable: bool = False) -> None:
    """A reading of the further subscription `record` of `writer` taken at `fetched`, pushed now by the polling
    device: readable with a five-hour window 20 % full, or one the usage endpoint refused."""
    meter, owner = keys.bill.meter, keys.bill.scene.writer.id
    meter.desk.online(meter.low)  # the polling device is online at its reading
    if unavailable:
        body: Json = {"owner_id": owner, "unavailable": True, "fetched_at": format_time(fetched)}
    else:
        body = meter.quota_body(owner, window("five_hour", 20, format_time(LATER)), fetched=format_time(fetched))
    assert meter.status("quota", {**body, **meter.named, "subscription_id": record}, meter.low) == ("ok", None)


def _answered(keys: Keys, session: str, device: Actor, at: datetime | None, record: str | None = None) -> None:
    """A `usage` item of an answered request (output tokens) of the session, made at `at` (None: an older runner that
    names no time) on the record `record` (None: the item names none)."""
    body = usage_body(session, output_tokens=7)
    if at is not None:
        body["at"] = format_time(at)
    if record is not None:
        body["subscription_id"] = record
    assert keys.bill.meter.status("usage", body, device) == ("ok", None)


@each_kind()
def test_a_block_of_a_record_ends_at_a_reading_that_shows_its_version_works(keys: Keys, subscription_kind: str) -> None:
    """Measured 2026-12-11 to 2026-12-14: 54 blocks of records of the organization, each from one `401` of a request
    that still carried the token a renewal had just revoked, held for hours while the record had free quota, until a
    person logged in again. A readable reading of the record taken after the block and after its current version was
    written ends the block by itself (`ended_by` `reading`), and the hub places the session without an access on the
    record again. A reading taken before the block, one the usage endpoint refused and one taken before the record's
    last write end nothing."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    session, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, record)
    _wait(keys, 120)
    before = _now(keys)
    assert _observe(keys, session, "401", device=device) == ("ok", None)
    blocked = _now(keys)
    assert _held(keys, record) == [("blocked", None, None)]
    assert _current(keys, session)[1:4] == (None, None, None)
    # a reading taken before the block, pushed after it: the block is newer
    _wait(keys, 30)
    _record_reading(keys, record, before)
    # a reading the usage endpoint refused is no working reading
    _record_reading(keys, record, _wait(keys, 30), unavailable=True)
    # a reading taken after the block but before a later write of the record (that kept its version) is not of the
    # record as it is now
    taken = _wait(keys, 30)
    _wait(keys, 1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", _now(keys), record)
    _record_reading(keys, record, taken)
    assert _held(keys, record) == [("blocked", None, None)]
    assert _ended_by(keys, record) == [None]
    assert _state(keys, record) is not None
    assert _current(keys, session)[1:4] == (None, None, None)
    # a readable reading taken after the block and after the write: the block ends, the session is placed again
    fetched = _wait(keys, 30)
    _record_reading(keys, record, fetched)
    assert fetched > blocked
    assert _held(keys, record) == [("blocked", None, fetched)]
    assert _ended_by(keys, record) == ["reading"]
    assert _state(keys, record) is None
    assert _mine(keys, record)["state"]["usable"] is True
    assert _current(keys, session)[1:4] == ("subscription", SHARED, record)
    assert _log(keys, session)[-1][1] == "reading"


@each_kind()
def test_a_block_of_an_older_version_is_not_ended_by_a_reading(keys: Keys, subscription_kind: str) -> None:
    """A block holds only while its record has the version it was made for; a reading taken between the block and a
    new version is about the version the block named and ends nothing: the block's row keeps no end of a reading."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record, _other = _further(keys, writer, 20), _further(keys, writer, 25)
    session, _order = _placed(keys)
    _wait(keys, 120)
    assert _observe(keys, session, "401") == ("ok", None)
    taken = _wait(keys, 10)
    _wait(keys, 10)
    keys.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", _now(keys), record)
    _record_reading(keys, record, taken)
    assert _held(keys, record) == [("blocked", None, None)]
    assert _state(keys, record) is None  # the new version ended it, without a write


@each_kind()
def test_a_block_of_a_record_ends_at_an_answered_request_after_it(keys: Keys, subscription_kind: str) -> None:
    """An answered request (a `usage` item with output tokens and the time of its request) of a session whose order in
    effect at that time named the record, made after the block and after the record's current version was written,
    ends the block (`ended_by` `success`) and the hub decides again with the trigger `observation`. A request made
    before the block, an item without the time of its request, an item of a session the hub never ordered onto the
    record, and a request made after the hub moved the session off the record end nothing."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    refused, _order = _placed(keys, device)
    session, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, record)
    stranger = _session(keys, device)
    blocked = _wait(keys, 120)
    # the refusal reaches the hub a second after it was observed: the hub moves both sessions off the record then
    assert _observe(keys, refused, "401", device=device, at=format_time(blocked)) == ("ok", None)
    moved = _now(keys)
    assert _current(keys, session)[1:4] == (None, None, None)
    second = timedelta(milliseconds=500)
    _wait(keys, 5)
    _answered(keys, session, device, blocked - second, record)  # a late report of a request made before the block
    _answered(keys, session, device, None, record)  # an older runner: the time of the request is unknown
    _answered(keys, stranger, device, blocked + second, record)  # never ordered onto the record
    _answered(keys, session, device, moved + second, record)  # made after the hub moved it off the record
    _answered(keys, session, device, _now(keys))  # names no record: the session runs on none now
    assert _held(keys, record) == [("blocked", None, None)]
    # a request of the session on the record after the block, before its move: the record works
    _answered(keys, session, device, blocked + second, record)
    assert _held(keys, record) == [("blocked", None, blocked + second)]
    assert _ended_by(keys, record) == ["success"]
    assert _state(keys, record) is None
    assert _log(keys, session)[-1][1] == "observation"
    # an end by a success puts the record on probation as well: one of the two sessions runs on it, the other waits
    [tried] = [found for found in (refused, session) if _current(keys, found)[4] is None]
    [waiting] = [found for found in (refused, session) if found != tried]
    assert _current(keys, tried)[1:4] == ("subscription", SHARED, record)
    assert _current(keys, waiting)[3] == record
    assert _current(keys, waiting)[4] is not None
    # the request that ended the block does not end the probation; the next answer on the record does
    assert keys.rows("SELECT 1 FROM hub.access_observation WHERE status = 'success'") == []
    _answered(keys, tried, device, _wait(keys, 5), record)
    assert _current(keys, waiting)[1:5] == ("subscription", SHARED, record, None)


def test_a_block_and_its_end_are_announced_without_a_live_session(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The number of waiting subscriptions depends on a block as well (`agent_hub.health.signals`, ADR-4753): the push
    that stored it, or its end, announces it also when no live session is on the record any more."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    refused, _order = _placed(keys, device)
    session, _order = _placed(keys, device)
    monkeypatch.setattr(limits, "sessions_on", lambda *_args, **_options: [])
    told: list[str] = []
    emit = signals.emit

    def heard(name: str, **ids: Any) -> int:
        told.append(name)
        return emit(name, **ids)

    monkeypatch.setattr(signals, "emit", heard)
    blocked = _wait(keys, 120)
    assert _observe(keys, refused, "401", device=device, at=format_time(blocked)) == ("ok", None)
    assert _held(keys, record) == [("blocked", None, None)]
    assert pending.SIGNAL in told
    told.clear()
    _wait(keys, 5)
    worked = blocked + timedelta(milliseconds=500)
    _answered(keys, session, device, worked, record)
    assert _held(keys, record) == [("blocked", None, worked)]
    assert pending.SIGNAL in told


@each_kind()
def test_a_session_still_on_the_record_answers_in_the_push_of_the_block(keys: Keys, subscription_kind: str) -> None:
    """An older runner names no record in its `usage` item: the access the session runs on counts. In one push the
    refusal of one session blocks the record and an answered request of another session still on it ends the block
    (the decision for the sessions on it runs after the push). The request's time is the device's, never later than
    the hub's."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    refused, _order = _placed(keys, device)
    other, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, record)
    outbox = keys.bill.meter.outbox
    seq = outbox.position(device)
    at = _wait(keys, 120)
    observed = {"session_id": refused, "seq": 1, "status": "401", "at": format_time(at)}
    used = {**usage_body(other, output_tokens=7), "at": format_time(at + timedelta(hours=1))}
    pushed = outbox.statuses(item(seq + 1, "access_observation", observed), item(seq + 2, "usage", used), device=device)
    assert pushed == [(seq + 1, "ok", None), (seq + 2, "ok", None)]
    assert _held(keys, record) == [("blocked", None, _now(keys))]
    assert _ended_by(keys, record) == ["success"]
    assert _current(keys, other)[1:4] == ("subscription", SHARED, record)


@each_kind()
def test_a_block_of_the_same_version_after_a_reading_ended_one_is_confirmed(keys: Keys, subscription_kind: str) -> None:
    """The usage endpoint may answer while the provider refuses the record's model requests: a reading would end
    each block, and the next session placed there would be refused again. A block made within 24 hours after a reading
    ended a block of the same version is confirmed: neither a reading nor an answered request ends it. A block of a new
    version or exactly 24 hours later is not confirmed."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    session, _order = _placed(keys, device)
    assert limits.CONFIRMED_WITHIN.total_seconds() == 24 * 3600

    def refused() -> datetime:
        """A `401` of the session on the record, 600 s after its last act, reaching the hub a second later; the time
        it was observed."""
        seq = _current(keys, session)[0]
        assert _current(keys, session)[3] == record
        at = _wait(keys, 600)
        assert _observe(keys, session, "401", seq=seq, device=device, at=format_time(at)) == ("ok", None)
        assert _held(keys, record)[-1] == ("blocked", None, None)
        return at

    refused()
    ended = _wait(keys, 60)
    _record_reading(keys, record, ended)
    assert _ended_by(keys, record) == ["reading"]
    # exactly 24 hours after the reading's end a block of the same version is no longer confirmed by it
    _wait(keys, (ended + limits.CONFIRMED_WITHIN - _now(keys)).total_seconds() - 600)
    blocked = refused()
    assert blocked - ended == limits.CONFIRMED_WITHIN
    _record_reading(keys, record, _wait(keys, 1))
    assert _ended_by(keys, record) == ["reading", "reading"]
    # a block of a new version within 24 hours after a reading ended one of the former version is not confirmed
    keys.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", _now(keys), record)
    _wait(keys, 61)
    refused()
    _record_reading(keys, record, _wait(keys, 1))
    assert _ended_by(keys, record) == ["reading", "reading", "reading"]
    # the same version refused again within 24 hours: neither a reading nor an answered request ends the block
    confirmed = refused()
    _answered(keys, session, device, confirmed + timedelta(milliseconds=500), record)
    _record_reading(keys, record, _wait(keys, 60))
    assert _held(keys, record)[-1] == ("blocked", None, None)
    assert _ended_by(keys, record)[-1] is None
    assert _state(keys, record) is not None
    assert _current(keys, session)[1:4] == (None, None, None)
    # a new version ends it
    keys.execute("UPDATE hub.credential SET version = 3, updated_at = %s WHERE id = %s", _now(keys), record)
    assert _state(keys, record) is None


@each_kind()
def test_a_stale_token_of_an_older_order_does_not_confirm_a_block(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: a renewal writes a new version; a session that still holds the revoked token is refused
    after the grace (the first block), and a reading ends that block. A second session that runs on an order made
    before that end may still hold the revoked token: its refusal is no fact about the current version, so it makes an
    ordinary block that the next reading ends - only a session placed on the record since the end confirms a block."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record, other = _further(keys, writer, 10), _further(keys, writer, 60)
    first, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    second, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, record)
    _wait(keys, 120)
    keys.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", _now(keys), record)
    _wait(keys, 70)
    assert _observe(keys, first, "401") == ("ok", None)
    # both sessions move to the other record by orders made before the end
    assert [_current(keys, session)[3] for session in (first, second)] == [other, other]
    ended = _wait(keys, 60)
    _record_reading(keys, record, ended)
    assert _ended_by(keys, record) == ["reading"]
    # ten minutes later the second session's request with the revoked token is refused under its former order
    _wait(keys, 600)
    assert _observe(keys, second, "401", seq=1, device=keys.issuer) == ("ok", None)
    assert _held(keys, record)[-1] == ("blocked", None, None)
    # a new order of the second session after its block is not the one it was refused under
    assert _decide(keys, second, _wait(keys, 30)) is not None
    [(newest,)] = keys.rows("SELECT max(decided_at) FROM hub.access_decision WHERE session_id = %s", second)
    assert newest > ended
    # it is no confirmed block: the next reading ends it
    fetched = _wait(keys, 60)
    _record_reading(keys, record, fetched)
    assert _ended_by(keys, record) == ["reading", "reading"]
    assert _state(keys, record) is None


@each_kind()
def test_an_order_made_at_the_end_of_a_block_confirms_the_next_one(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: a reading the hub receives at the moment it was taken ends the block then and places the
    session on the record by an order of the same moment. That order is made since the end: the session's refusal
    under it makes a confirmed block that the next reading does not end."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    session, _order = _placed(keys, device)
    at = _wait(keys, 120)
    assert _observe(keys, session, "401", device=device, at=format_time(at)) == ("ok", None)
    assert _current(keys, session)[1:4] == (None, None, None)
    # the push takes 0.3 s (`Outbox.push`): the reading taken then ends the block at the time of the new order
    ended = _wait(keys, 60) + timedelta(seconds=0.3)
    _record_reading(keys, record, ended)
    assert _held(keys, record) == [("blocked", None, ended)]
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    [(decided,)] = keys.rows("SELECT max(decided_at) FROM hub.access_decision WHERE session_id = %s", session)
    assert decided == ended
    at = _wait(keys, 600)
    seq = _current(keys, session)[0]
    assert _observe(keys, session, "401", seq=seq, device=device, at=format_time(at)) == ("ok", None)
    _record_reading(keys, record, _wait(keys, 60))
    assert _ended_by(keys, record) == ["reading", None]
    assert _state(keys, record) is not None


@each_kind()
def test_a_later_block_of_an_older_version_does_not_end_a_probation(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: the probation of the record's current version is about that version alone. A block of an
    older version that a late report makes after the end does not end it; a later block of the current version holds
    the record `blocked` while it holds, and its own end starts the probation anew."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    session, _order = _placed(keys, device)
    at = _wait(keys, 120)
    assert _observe(keys, session, "401", device=device, at=format_time(at)) == ("ok", None)
    ended = _wait(keys, 30)
    _record_reading(keys, record, ended)
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record], _now(keys)) == {record: ended}
    # a late block of the former version, made after the end
    _limit(keys, record, "blocked", session, at=_wait(keys, 10), identity="0")
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record], _now(keys)) == {record: ended}


@each_kind()
def test_forged_answers_cost_a_bounded_number_of_sessions_per_version(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: an answered request is the untrusted guest's word. A forged answer that ends a real block
    puts the record on probation as an end by a reading does: one session tries it, and its refusal makes a block that
    is confirmed - neither a further forged answer nor a reading ends it, the other sessions are never placed on the
    record, and only a new version ends the block."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    sessions = [_placed(keys, device)[0] for _ in range(3)]
    first = sessions[0]
    at = _wait(keys, 120)
    assert _observe(keys, first, "401", device=device, at=format_time(at)) == ("ok", None)
    # the guest of the refused session forges an answer within the moment its order still named the record
    _answered(keys, first, device, at + timedelta(milliseconds=500), record)
    assert _ended_by(keys, record) == ["success"]
    running = [session for session in sessions if _current(keys, session)[4] is None]
    assert running == [first]
    # the one session on probation is refused: the block is confirmed
    at = _wait(keys, 600)
    seq = _current(keys, first)[0]
    assert _observe(keys, first, "401", seq=seq, device=device, at=format_time(at)) == ("ok", None)
    _answered(keys, first, device, at + timedelta(milliseconds=500), record)
    _record_reading(keys, record, _wait(keys, 60))
    assert _ended_by(keys, record) == ["success", None]
    refused = keys.rows("SELECT DISTINCT session_id::text FROM hub.access_limit WHERE access_key = %s", record)
    assert refused == [(first,)]
    for session in sessions:
        assert _current(keys, session)[1:4] == (None, None, None)
    # only a new version ends it
    keys.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", _now(keys), record)
    assert _state(keys, record) is None


@each_kind()
def test_a_record_on_probation_takes_one_session_at_a_time(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: a reading that ends a block decides again for every session it may serve, so several could
    be placed on a record whose model requests the provider refuses, each refused in turn. After a reading ended its
    block the record is on probation: one session at a time is placed on it, a further one finds it deferred until
    600 s after the newest placement, and an answered request on it ends the probation (kept as a row `success`), after
    which every session is placed on it again."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    sessions = [_placed(keys, device)[0] for _ in range(3)]
    at = _wait(keys, 120)
    assert _observe(keys, sessions[0], "401", device=device, at=format_time(at)) == ("ok", None)
    assert [_current(keys, session)[1:4] for session in sessions] == [(None, None, None)] * 3
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record, "operator:max-01"], _now(keys)) == {}
    ended = _wait(keys, 30)
    _record_reading(keys, record, ended)
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record], _now(keys)) == {record: ended}
    # one session tries the record; the others wait until 600 s after its placement
    [tried] = [session for session in sessions if _current(keys, session)[4] is None]
    assert _current(keys, tried)[1:4] == ("subscription", SHARED, record)
    placed = _current(keys, tried)[7]
    others = [session for session in sessions if session != tried]
    for session in others:
        assert _current(keys, session)[3] == record
        assert _current(keys, session)[4]["until"] == format_time(placed + limits.PROBATION_SPACING)
        assert _candidates(keys, session)[record]["reason"] == "deferred"
    # the session on probation made no request within those 600 s: a second one may try it, the third waits for that
    _wait(keys, 601)
    second = others[0]
    assert _decide(keys, second, _now(keys)) == Order("subscription", SHARED, record)
    third = _decide(keys, others[1], _now(keys))
    assert third is not None
    assert (third.key, third.wait_until) == (record, _now(keys) + limits.PROBATION_SPACING)
    # an answered request on the record after the reading's end ends the probation: the third is placed at once
    answered = _wait(keys, 5)
    _answered(keys, tried, device, answered, record)
    received = _now(keys)
    assert received > answered
    # kept with the request's time and the hub's time of receipt
    assert keys.rows(
        "SELECT session_id::text, effect, at, received_at FROM hub.access_observation WHERE access_key = %s"
        " AND status = 'success'",
        record,
    ) == [(tried, "success", answered, received)]
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record], _now(keys)) == {}
    assert _current(keys, others[1])[1:5] == ("subscription", SHARED, record, None)
    # a further answer keeps no row: the probation has ended
    _answered(keys, tried, device, _wait(keys, 5), record)
    assert len(keys.rows("SELECT 1 FROM hub.access_observation WHERE status = 'success'")) == 1


@each_kind()
def test_the_probation_of_a_record_ends_24_hours_after_the_end_of_its_block(keys: Keys, subscription_kind: str) -> None:
    """A record on probation that no answered request proves - its sessions made no request - is placed again freely
    24 hours after the end of its block: a session decided a second later is placed at once, also within 600 s of the
    newest placement on it."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    sessions = [_placed(keys, device)[0] for _ in range(3)]
    at = _wait(keys, 120)
    assert _observe(keys, sessions[0], "401", device=device, at=format_time(at)) == ("ok", None)
    ended = _wait(keys, 30)
    _record_reading(keys, record, ended)
    waiting = [session for session in sessions if _current(keys, session)[4] is not None]
    assert len(waiting) == 2
    # 100 s before the end of the probation one more session tries the record (600 s after the first have passed)
    _wait(keys, (ended + limits.CONFIRMED_WITHIN - _now(keys)).total_seconds() - 100)
    assert _decide(keys, waiting[0], _now(keys)) == Order("subscription", SHARED, record)
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record], _now(keys)) == {record: ended}
    # a second after the end of the probation the last one is placed at once
    _wait(keys, 101)
    with keys.hub.pool.connection() as connection:
        assert limits.probation(connection, [record], _now(keys)) == {}
    assert _decide(keys, waiting[1], _now(keys)) == Order("subscription", SHARED, record)


def _row(
    keys: Keys,
    record: str,
    kind: str,
    session: str,
    at: datetime,
    *,
    identity: str = "1",
    ended: datetime | None = None,
) -> None:
    """A limit of `kind` the session's refusal or streak made on the record at `at` for its version `identity`, ended
    by a reading at `ended` (None: it holds)."""
    _limit(keys, record, kind, session, at=at, identity=identity)
    if ended is not None:
        keys.execute(
            "UPDATE hub.access_limit SET ended_at = %s, ended_by = 'reading' WHERE access_key = %s AND at = %s",
            ended,
            record,
            at,
        )


def _read(keys: Keys, record: str, fetched: datetime) -> int:
    """A readable reading of the record taken at `fetched` that shows it free (`limits.read`): the limits it ended."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        return limits.read(connection, record, fetched, full=False)


def _unproven(keys: Keys, record: str) -> dict[str, datetime]:
    """`limits.probation` of the record now."""
    with keys.hub.pool.connection() as connection:
        return limits.probation(connection, [record], _now(keys))


def _seen(keys: Keys, session: str, record: str, status: str, at: datetime) -> None:
    """An observation of the session's gateway on the record (its order 1) made and received at `at`."""
    keys.execute(
        "INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, effect, at,"
        " received_at) VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(),
        session,
        keys.org,
        keys.device.id,
        record,
        status,
        "success" if status == "success" else "deferred",
        at,
        at,
    )


def _probation(keys: Keys) -> tuple[str, str, datetime]:
    """A record whose block of its current version a reading ended 30 s ago, with the session it refused: `(record,
    session, the end)`."""
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)
    _decide(keys, session, _wait(keys, 60))
    blocked = _wait(keys, 60)
    ended = blocked + timedelta(seconds=30)
    _row(keys, record, "blocked", session, blocked, ended=ended)
    _wait(keys, 60)
    return record, session, ended


@each_kind()
def test_an_ended_streak_mark_does_not_confirm_a_block(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: only the end of a block of the version confirms a later block. A streak mark `exhausted` of
    the record (it carries the version as well) that a reading ended, followed by an order of the refused session made
    since that end, confirms nothing: the next reading ends the block."""
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)
    marked = _wait(keys, 60)
    _row(keys, record, "exhausted", session, marked, ended=marked + timedelta(seconds=10))
    _decide(keys, session, _wait(keys, 20))
    _row(keys, record, "blocked", session, _wait(keys, 10))
    assert _read(keys, record, _wait(keys, 10)) == 1
    assert _ended_by(keys, record) == ["reading", "reading"]


@each_kind()
def test_an_ended_block_of_another_record_does_not_confirm_a_block(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: the confirmation is about one record. An ended block of another record with the same version
    number, followed by an order of the refused session made since that end, confirms nothing: the next reading ends
    the block."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record, other = _further(keys, writer, 20), _further(keys, writer, 25)
    session = _session(keys)
    blocked = _wait(keys, 60)
    _row(keys, other, "blocked", session, blocked, ended=blocked + timedelta(seconds=10))
    _decide(keys, session, _wait(keys, 20))
    _row(keys, record, "blocked", session, _wait(keys, 10))
    assert _read(keys, record, _wait(keys, 10)) == 1
    assert _ended_by(keys, record) == ["reading"]


@each_kind()
def test_an_order_of_another_session_does_not_confirm_a_block(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: a block confirms only when the refused session itself ran on an order made since the end. A
    session on an order made before the end is refused while another session got an order since then: its block is
    ordinary, and the next reading ends it."""
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session, peer = _session(keys), _session(keys)
    _decide(keys, session, _wait(keys, 60))
    blocked = _wait(keys, 60)
    _row(keys, record, "blocked", peer, blocked, ended=blocked + timedelta(seconds=10))
    _decide(keys, peer, _wait(keys, 20))
    _row(keys, record, "blocked", session, _wait(keys, 10))
    assert _read(keys, record, _wait(keys, 10)) == 1
    assert _ended_by(keys, record) == ["reading", "reading"]


@each_kind()
def test_an_ended_streak_mark_starts_no_probation(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: only the end of a block puts a record on probation, not a streak mark `exhausted` of its
    version that a reading ended."""
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)
    marked = _wait(keys, 60)
    _row(keys, record, "exhausted", session, marked, ended=marked + timedelta(seconds=30))
    _wait(keys, 60)
    assert _unproven(keys, record) == {}


@each_kind()
def test_an_ended_block_of_an_older_version_starts_no_probation(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: the probation is about the record's current version; the end of a block of an older version
    is no fact about it."""
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)
    blocked = _wait(keys, 60)
    _row(keys, record, "blocked", session, blocked, identity="0", ended=blocked + timedelta(seconds=30))
    _wait(keys, 60)
    assert _unproven(keys, record) == {}


@each_kind()
def test_a_refusal_after_the_end_does_not_end_the_probation(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: only an answered request ends the probation, not another observation on the record after
    the end (a `429`)."""
    keys.kind = subscription_kind
    record, session, ended = _probation(keys)
    _seen(keys, session, record, "429", ended + timedelta(seconds=10))
    assert _unproven(keys, record) == {record: ended}


@each_kind()
def test_an_answer_before_the_end_does_not_end_the_probation(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: an answered request made before the end of the block is no proof of the version after it."""
    keys.kind = subscription_kind
    record, session, ended = _probation(keys)
    _seen(keys, session, record, "success", ended - timedelta(seconds=10))
    assert _unproven(keys, record) == {record: ended}
    _seen(keys, session, record, "success", ended + timedelta(seconds=10))
    assert _unproven(keys, record) == {}


@each_kind()
def test_an_answer_on_another_record_does_not_end_the_probation(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: an answered request on another record after the end proves nothing about this one."""
    keys.kind = subscription_kind
    record, session, ended = _probation(keys)
    other = _further(keys, keys.bill.scene.writer.id, 25)
    _seen(keys, session, other, "success", ended + timedelta(seconds=10))
    assert _unproven(keys, record) == {record: ended}


@each_kind()
def test_the_probation_runs_from_the_newest_end_of_its_blocks(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: of two ended blocks of the current version, the probation runs from the newer end - the
    version was refused again after the first one."""
    keys.kind = subscription_kind
    record, session, first = _probation(keys)
    assert _unproven(keys, record) == {record: first}
    blocked = _wait(keys, 60)
    second = blocked + timedelta(seconds=30)
    _row(keys, record, "blocked", session, blocked, ended=second)
    _wait(keys, 60)
    assert _unproven(keys, record) == {record: second}


@each_kind()
def test_a_forged_answer_naming_another_record_ends_no_block(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: an answered request is the guest's word, so it ends a block only of the record the session's
    order in effect at its time named. A session placed on another record that names the blocked one in its item ends
    nothing; the same item of a session placed on the blocked record ends the block."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 60, fetched=_now(keys))
    other = _further(keys, writer, 10, fetched=_now(keys))
    session, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, other)
    blocked = _wait(keys, 120)
    _row(keys, record, "blocked", session, blocked)
    _answered(keys, session, device, _wait(keys, 5), record)
    assert _ended_by(keys, record) == [None]
    assert _state(keys, record) is not None


@each_kind()
def test_an_answer_under_an_order_not_carried_out_ends_no_block(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: an order the session's runner did not carry out (`applied` false) puts no token of the
    record into its gateway, so its answered request naming the record ends no block of it."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    session = _session(keys, device)
    assert _decide(keys, session, _now(keys), applied=False) == Order("subscription", SHARED, record)
    assert _current(keys, session)[6] is False
    blocked = _wait(keys, 120)
    _row(keys, record, "blocked", session, blocked)
    _answered(keys, session, device, _wait(keys, 5), record)
    assert _ended_by(keys, record) == [None]
    assert _state(keys, record) is not None


def _tried(keys: Keys, count: int) -> tuple[str, list[str], str, Any]:
    """`count` sessions on one record, the first refused, a reading that ends the block: `(record, the sessions, the
    one placed on the record on probation, the device)`."""
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, keys.bill.scene.writer.id, 20, fetched=_now(keys))
    sessions = [_placed(keys, device)[0] for _ in range(count)]
    at = _wait(keys, 120)
    assert _observe(keys, sessions[0], "401", device=device, at=format_time(at)) == ("ok", None)
    _record_reading(keys, record, _wait(keys, 30))
    [tried] = [session for session in sessions if _current(keys, session)[4] is None]
    assert _current(keys, tried)[1:4] == ("subscription", SHARED, record)
    return record, sessions, tried, device


@each_kind()
def test_a_stopped_session_on_a_record_on_probation_defers_no_other(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: the one session placed on a record on probation defers further sessions only while it lives;
    once it stopped, a new session is placed on the record at once."""
    keys.kind = subscription_kind
    record, _sessions, tried, device = _tried(keys, 1)
    newcomer = _session(keys, device)
    deferred = _decide(keys, newcomer, _wait(keys, 5))
    assert deferred is not None
    assert (deferred.key, deferred.wait_until) == (record, _current(keys, tried)[7] + limits.PROBATION_SPACING)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", tried)
    assert _decide(keys, newcomer, _wait(keys, 5)) == Order("subscription", SHARED, record)


@each_kind()
def test_waiting_sessions_on_a_record_on_probation_defer_no_other(keys: Keys, subscription_kind: str) -> None:
    """Review 1 of #1206: only a session that runs on a record on probation defers further ones; sessions whose orders
    wait for the record do not. Once the one that ran on it stopped, a new session is placed at once although the
    others still wait for the record."""
    keys.kind = subscription_kind
    record, sessions, tried, device = _tried(keys, 3)
    waiting = [session for session in sessions if session != tried]
    assert all(_current(keys, session)[4] is not None for session in waiting)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", tried)
    newcomer = _session(keys, device)
    assert _decide(keys, newcomer, _wait(keys, 5)) == Order("subscription", SHARED, record)


@each_kind()
def test_a_record_on_probation_that_is_blocked_again_keeps_its_block(keys: Keys, subscription_kind: str) -> None:
    """Review 2 of #1206: the probation only defers a record no other reason excludes. A record on probation that is
    blocked again while the one session placed on it still runs is `blocked` for a further session, not deferred until
    600 s after that placement."""
    keys.kind = subscription_kind
    record, _sessions, tried, device = _tried(keys, 1)
    _row(keys, record, "blocked", tried, _wait(keys, 5))
    assert _unproven(keys, record) != {}
    newcomer = _session(keys, device)
    _decide(keys, newcomer, _wait(keys, 5))
    assert _now(keys) < _current(keys, tried)[7] + limits.PROBATION_SPACING
    found = _candidates(keys, newcomer)[record]
    assert (found["reason"], found["until"]) == ("blocked", None)


@each_kind()
def test_a_reading_from_the_future_ends_a_block_at_the_hubs_time(keys: Keys, subscription_kind: str) -> None:
    """Review 2 of #1206: the clock of the polling device may run ahead of the hub's. A reading taken in the hub's
    future counts at the hub's time when it is received: the block it ends ends then, not at the device's time."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    record = _further(keys, writer, 20, fetched=_now(keys))
    session, _order = _placed(keys, device)
    _wait(keys, 120)
    assert _observe(keys, session, "401", device=device) == ("ok", None)
    _wait(keys, 30)
    _record_reading(keys, record, _now(keys) + timedelta(minutes=10))
    assert _held(keys, record) == [("blocked", None, _now(keys))]
    assert _ended_by(keys, record) == ["reading"]


@each_kind()
def test_an_answered_request_on_a_token_file_ends_nothing(keys: Keys, subscription_kind: str) -> None:
    """Review 2 of #1206: only a record of the organization ends a block by an answered request. A block an earlier hub
    kept under the key of a token file stays as it is (history nothing reads), and an answered request with its time of
    a session whose order still names the file is taken without an error."""
    keys.kind = subscription_kind
    _settings(keys, "subscription")
    session = _on_file(keys)
    _limit(keys, "operator:max-01", "blocked", session, at=_wait(keys, 60))
    _answered(keys, session, keys.device, _wait(keys, 5))
    assert _held(keys, "operator:max-01") == [("blocked", None, None)]


@each_kind()
def test_a_refusal_of_an_own_subscription_is_judged_by_the_record_version_its_gateway_held(
    keys: Keys, subscription_kind: str
) -> None:
    """ADR-818 amendment 2026-12-16 (`limits._own_replaced`): a `401`/`403` of the owner's own subscription that names
    another version than the owner's primary record holds now blocks nothing - also a late refusal of a token a
    rotation replaced, long after the time guard; the current version blocks; without a primary record the refusal is
    judged by the time guard as before."""
    keys.kind = subscription_kind
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    meter.subscribe(writer)
    own = keys.own_key(writer.id)
    session, order = _placed(keys)
    assert order == Order("subscription", "own")
    [(version,)] = keys.rows("SELECT version FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)
    _wait(keys, 200)  # beyond `REACH` of the record's write
    # a version the hub does not hold: nothing
    assert _observe(keys, session, "401", record_version=version + 1) == ("ok", None)
    assert (_effects(keys, session), _held(keys, own)) == (["none"], [])
    # the current version: blocked
    assert _observe(keys, session, "403", record_version=version) == ("ok", None)
    assert _effects(keys, session)[-1] == "blocked"
    assert _held(keys, own) == [("blocked", None, None)]
    # a rotation stores the next version and ends the block; a late refusal of the former token, long after the time
    # guard of `GRACE`, blocks nothing
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", _now(keys), own)
    keys.execute(
        "UPDATE hub.credential SET version = %s, updated_at = %s WHERE owner_id = %s AND is_primary",
        version + 1,
        _now(keys),
        writer.id,
    )
    _wait(keys, 400)
    assert _observe(keys, session, "401", record_version=version) == ("ok", None)
    assert _effects(keys, session)[-1] == "none"
    assert [row for row in _held(keys, own) if row[2] is None] == []
    # the current version within `REACH` of its write: nothing; later: blocked
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND is_primary", _now(keys), writer.id)
    _wait(keys, 60)
    assert _observe(keys, session, "401", record_version=version + 1) == ("ok", None)
    assert _effects(keys, session)[-1] == "none"
    _wait(keys, 200)
    assert _observe(keys, session, "401", record_version=version + 1) == ("ok", None)
    assert _effects(keys, session)[-1] == "blocked"
    # the owner holds no primary record any more: the version names nothing, the time guard judges
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", _now(keys), own)
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s AND is_primary", writer.id)
    _wait(keys, 200)
    assert _observe(keys, session, "401", record_version=version) == ("ok", None)
    assert _effects(keys, session)[-1] == "blocked"


@each_kind()
def test_a_block_of_an_own_subscription_ends_by_its_record_or_a_reading_never_by_an_answer(
    keys: Keys, subscription_kind: str
) -> None:
    """The block of an owner's own subscription counts for every session of the owner since the amendment of
    2026-12-16 of ADR-818, so one wrong `401` must not keep the owner away until the next renewal: a readable reading
    of the current version, taken after the block, ends it - the usage endpoint accepted that token. An answered
    request, the untrusted guest's word, ends nothing."""
    keys.kind = subscription_kind
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    meter.subscribe(writer)
    own = keys.own_key(writer.id)
    session, order = _placed(keys)
    assert order == Order("subscription", "own")
    _wait(keys, 120)
    assert _observe(keys, session, "401") == ("ok", None)
    assert _held(keys, own) == [("blocked", None, None)]
    [(primary,)] = keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND is_primary", writer.id)
    # the key names the owner, the block the record it was made for
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE access_key = %s", own) == [(primary,)]
    _answered(keys, session, keys.device, _wait(keys, 5))
    _answered(keys, session, keys.device, _wait(keys, 5), primary)
    assert _held(keys, own) == [("blocked", None, None)]
    # a reading taken before the block ends nothing
    meter.desk.online(meter.low)
    before, full = format_time(_now(keys) - timedelta(minutes=10)), window("five_hour", 20, format_time(LATER))
    assert meter.quota(writer.id, full, fetched=before, family=meter.family) == ("ok", None)
    assert _held(keys, own) == [("blocked", None, None)]
    # a reading after it does: the block ends with the reading's time and the cause `reading`
    at = _wait(keys, 5)
    assert meter.quota(writer.id, full, fetched=format_time(at), family=meter.family) == ("ok", None)
    assert _held(keys, own) == [("blocked", None, at)]
    ended = keys.rows("SELECT ended_by FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked'", own)
    assert ended == [("reading",)]


@each_kind()
def test_a_confirmed_block_of_an_own_subscription_ends_only_by_the_next_version(
    keys: Keys, subscription_kind: str
) -> None:
    """Bounded flapping of an own subscription (Review 2 of #1426, the rule of a record of the organization,
    `limits._OWN_WORKS`): a block of the same version made within `CONFIRMED_WITHIN` after an end by a reading - an end
    since the record's current version was written - by a session placed since that end is confirmed; a reading does
    not end it, the next version does. Each condition decides one step below."""
    keys.kind = subscription_kind
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    meter.subscribe(writer)
    own = keys.own_key(writer.id)

    def placed() -> str:
        """A session placed on the own subscription now, past `GRACE` of its order."""
        found, order = _placed(keys)
        assert order == Order("subscription", "own")
        _wait(keys, 120)
        return found

    def refused(session: str, status: str = "401") -> None:
        """The session's refusal blocks the own subscription."""
        assert _observe(keys, session, status) == ("ok", None)
        assert _held(keys, own)[-1] == ("blocked", None, None)

    def reading() -> datetime:
        """A readable reading of the own subscription by its measuring device; its time."""
        meter.desk.online(meter.low)
        at = _wait(keys, 5)
        full = window("five_hour", 20, format_time(LATER))
        assert meter.quota(writer.id, full, fetched=format_time(at), family=meter.family) == ("ok", None)
        return at

    session = placed()
    refused(session)
    at = reading()
    assert _held(keys, own) == [("blocked", None, at)]
    # a refusal of a session on an order older than that end may still carry a revoked token - its block is
    # ordinary, the next reading ends it
    _wait(keys, 120)
    refused(session)
    again = reading()
    assert _held(keys, own)[-1] == ("blocked", None, again)
    # a session placed on it since that end confirms the block of the same version within `CONFIRMED_WITHIN`: the
    # next reading does not end it, only the next version does
    refused(placed())
    reading()
    assert _held(keys, own)[-1] == ("blocked", None, None)
    # the next version (a renewal): its stored record ends the block (an end without a cause), and a block of the new
    # version by a session placed since the renewal is ended by a reading again - neither the ends by readings before
    # the version was written nor the end by the renewal itself confirm anything of the new version
    keys.execute(
        "UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE owner_id = %s AND is_primary",
        _wait(keys, 1),
        writer.id,
    )
    with keys.hub.pool.connection() as connection, connection.transaction():
        limits.renewed(connection, writer.id, _now(keys), meter.family)
    assert all(row[2] is not None for row in _held(keys, own))
    refused(placed(), "403")
    fresh = reading()
    assert _held(keys, own)[-1] == ("blocked", None, fresh)
    # more than `CONFIRMED_WITHIN` after that end, a block by a session placed since the end is ordinary again
    _wait(keys, limits.CONFIRMED_WITHIN.total_seconds() + 60)
    refused(placed())
    last = reading()
    assert _held(keys, own)[-1] == ("blocked", None, last)


@each_kind()
def test_a_refusal_is_judged_by_the_record_version_its_gateway_held(keys: Keys, subscription_kind: str) -> None:
    """ADR-818 section 6, amendment 2026-12-14: a renewal of a record of the organization revokes the former token at
    once, and requests that still carry it are refused - measured on production from 91 s before the hub's write of
    the renewed record to 138 s after it, on the renewing device and on others. The observation names the record
    version the session's gateway held (`record_version`), and the hub judges by it, not by a time window: an older
    version than the record's current one is the refusal of a token a later write replaced - nothing, no limit, no
    act, the session keeps its order; the current version blocks nothing within `REACH` (180 s) of the record's write
    and blocks that version only later, and the write of the renewal ends the block; a version the hub does not hold
    yet blocks nothing."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record, other = _further(keys, writer, 20), _further(keys, writer, 65)

    def renew(version: int) -> None:
        keys.execute(
            "UPDATE hub.credential SET version = %s, updated_at = %s WHERE id = %s", version, _now(keys), record
        )

    def named(session: str) -> list[tuple[Any, ...]]:
        return keys.rows(
            "SELECT status, record_version, effect FROM hub.access_observation WHERE session_id = %s"
            " ORDER BY received_at, at, id",
            session,
        )

    (session, order), (elsewhere, placed) = _placed(keys), _placed(keys, keys.issuer)
    assert order == placed == Order("subscription", SHARED, record)
    _wait(keys, 120)
    renew(2)
    written = _now(keys)
    # (1) 0 to 28 s after the write, on the renewing device and on another one: the token of version 1
    _wait(keys, 20)
    assert _observe(keys, session, "401", record_version=1) == ("ok", None)
    assert _observe(keys, elsewhere, "403", device=keys.issuer, record_version=1) == ("ok", None)
    # a request sent with the former token just before the gateway got version 2 and journaled after it names version
    # 2 (the guest's clock against the host's): within `REACH` of the write it blocks nothing either (Review 1 of #1213)
    assert _observe(keys, elsewhere, "401", device=keys.issuer, record_version=2) == ("ok", None)
    # (2) 138 s after the write on another device, which the time guard of an older runner does not cover - also when
    # the late device's request names the new version
    _wait(keys, (written + timedelta(seconds=137) - _now(keys)).total_seconds())
    assert _observe(keys, elsewhere, "401", device=keys.issuer, record_version=1) == ("ok", None)
    assert _now(keys) - written == timedelta(seconds=138)
    assert _observe(keys, session, "403", record_version=2) == ("ok", None)
    # a version the hub does not hold yet (the renewing device holds the new token before the hub's write)
    assert _observe(keys, session, "401", record_version=3) == ("ok", None)
    # later than `REACH` after the write, an older version and a version the hub does not hold yet still block nothing:
    # they are judged by the version, not by the time
    _wait(keys, (written + timedelta(seconds=190) - _now(keys)).total_seconds())
    assert _observe(keys, session, "401", record_version=1) == ("ok", None)
    assert _observe(keys, session, "401", record_version=3) == ("ok", None)
    assert named(session) == [
        ("401", 1, "none"),
        ("403", 2, "none"),
        ("401", 3, "none"),
        ("401", 1, "none"),
        ("401", 3, "none"),
    ]
    assert named(elsewhere) == [("403", 1, "none"), ("401", 2, "none"), ("401", 1, "none")]
    assert (_held(keys, record), _state(keys, record)) == ([], None)
    kept = (1, "subscription", SHARED, record)
    assert (_current(keys, session)[:4], _current(keys, elsewhere)[:4]) == (kept, kept)
    # nothing of it was an act of the session: its `429` defers the record as before
    assert _observe(keys, session, "429") == ("ok", None)
    assert _effects(keys, session)[-1] == "deferred"
    deferred = _now(keys) + timedelta(seconds=300)
    # (3) a refusal of the current version before the hub's write of the renewal: it blocks version 2 only, and the
    # write of version 3 seconds later ends the block by itself. The session meanwhile got another order.
    _wait(keys, 600)
    assert _observe(keys, elsewhere, "401", device=keys.issuer, record_version=2) == ("ok", None)
    assert _effects(keys, elsewhere)[-1] == "blocked"
    assert _held(keys, record) == [("deferred", deferred, None), ("blocked", None, None)]
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE kind = 'blocked' AND access_key = %s", record) == [
        ("2",)
    ]
    assert _state(keys, record) is not None
    assert _current(keys, elsewhere)[:4] == (2, "subscription", SHARED, other)
    _wait(keys, 5)
    renew(3)
    assert _state(keys, record) is None
    # (5) the current version, no write near it: blocks, with the version it names
    _wait(keys, 61)
    assert _observe(keys, elsewhere, "403", seq=2, device=keys.issuer, record_version=1) == ("ok", None)
    assert _effects(keys, elsewhere)[-1] == "limited"  # one act of the session within 600 s
    _wait(keys, 600)
    assert _observe(keys, elsewhere, "403", seq=2, device=keys.issuer, record_version=1) == ("ok", None)
    assert _effects(keys, elsewhere)[-1] == "blocked"
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE kind = 'blocked' AND access_key = %s", other) == [
        ("1",)
    ]


@each_kind()
def test_a_refusal_of_the_current_version_blocks_after_reach_only(keys: Keys, subscription_kind: str) -> None:
    """The boundary of `REACH` (180 s): a refusal of the current version just inside it after the record's write
    blocks nothing, one just after it blocks that version."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    _wait(keys, 120)
    keys.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", _now(keys), record)
    written = _now(keys)
    # `_observe` takes one second: the refusal 179 s after the write
    _wait(keys, (written + timedelta(seconds=178) - _now(keys)).total_seconds())
    assert _observe(keys, session, "401", record_version=2) == ("ok", None)
    assert (_now(keys) - written, _effects(keys, session)) == (timedelta(seconds=179), ["none"])
    _wait(keys, 1)
    assert _observe(keys, session, "401", record_version=2) == ("ok", None)
    assert (_now(keys) - written, _effects(keys, session)) == (timedelta(seconds=181), ["none", "blocked"])
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE access_key = %s", record) == [("2",)]


@each_kind()
def test_a_renewal_committed_while_a_refusal_is_judged_never_gets_the_block(
    keys: Keys, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1213: the outbox handler reads at READ COMMITTED without a lock of the record, so a renewal can
    commit after the hub judged a refusal of version 1 and before it writes the block. The block carries the version
    the refusal names (1), which the committed version 2 ends at once - never the version at the time of the write of
    the block (2), which would block the renewed record (the original defect). The renewal commits right after the
    last read of the judgment, the time guard (a renewal committed before it makes the refusal nothing)."""
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    _wait(keys, 600)
    guard = limits._renewed_since

    def renewed_meanwhile(connection: Any, key: str, since: datetime) -> bool:
        found = guard(connection, key, since)
        if key == record:
            keys.execute("UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", _now(keys), record)
        return found

    monkeypatch.setattr(limits, "_renewed_since", renewed_meanwhile)
    assert _observe(keys, session, "401", record_version=1) == ("ok", None)
    assert _effects(keys, session) == ["blocked"]
    assert keys.rows("SELECT identity FROM hub.access_limit WHERE access_key = %s", record) == [("1",)]
    assert _state(keys, record) is None


def test_a_refused_model_excludes_the_access_for_that_model_for_six_hours(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 90)
    _settings(keys, "auto", FABLE)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    _wait(keys, 60)
    assert _observe(keys, session, "model_not_in_plan", model=FABLE) == ("ok", None)
    until = _now(keys) + timedelta(hours=6)
    assert _held(keys, first) == [("refused_model", until, None)]
    assert keys.rows("SELECT model, identity FROM hub.access_limit WHERE access_key = %s", first) == [(FABLE, "1")]
    # the session moves by a central decision; the subscription stays usable for everybody else
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert _candidates(keys, session)[first]["reason"] == "refuses_model"
    assert _mine(keys, first)["state"]["usable"] is True
    _settings(keys, "auto", OPUS)
    assert _placed(keys)[1] == Order("subscription", SHARED, first)
    # a `402` of a subscription means nothing
    assert _observe(keys, session, "402") == ("ok", None)
    assert _effects(keys, session) == ["refused_model", "none"]
    # it ends after six hours, or with a new version of the record
    _settings(keys, "auto", FABLE)
    probe = _session(keys)
    assert _decide(keys, probe, _now(keys)) == Order("subscription", SHARED, second)
    keys.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", first)
    assert _decide(keys, probe, _now(keys)) == Order("subscription", SHARED, first)
    keys.execute("UPDATE hub.credential SET version = 1 WHERE id = %s", first)
    assert _decide(keys, probe, until - timedelta(seconds=1)) == Order("subscription", SHARED, second)
    # both windows have reset by then, so the figures no longer tell which one it takes: the first is a choice again
    _decide(keys, probe, until)
    assert _candidates(keys, probe)[first]["reason"] is None


def test_a_model_refused_at_the_start_of_a_first_placement_counts_within_the_grace(keys: Keys) -> None:
    """Review 1 of #3768, for the first program as for the second (`test_program_limits`): a `model_not_in_plan` of a
    session that ran on no other access before is a fact about this access and its model also within `GRACE`
    (`limits.FIRST_PLACEMENT_FACTS`), so the refusal at the session's start makes the `refused_model` limit at once,
    the session moves by a central decision, and the next session of that model is not placed on the refused access. A
    session that moved from another access keeps the grace for it, as for a `401`."""
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)
    _settings(keys, "auto", FABLE)
    _wait(keys, 120)  # the records were written long before: no renewal race
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    _wait(keys, 5)  # well within the grace of the first order
    assert _observe(keys, session, "model_not_in_plan", model=FABLE) == ("ok", None)
    until = _now(keys) + timedelta(hours=6)
    assert _effects(keys, session) == ["refused_model"]
    assert _held(keys, first) == [("refused_model", until, None)]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert _candidates(keys, session)[first]["reason"] == "refuses_model"
    # the next session of that model is placed elsewhere, one of another model still on the refused access
    assert _placed(keys)[1] == Order("subscription", SHARED, second)
    _settings(keys, "auto", OPUS)
    assert _placed(keys)[1] == Order("subscription", SHARED, first)
    # the session that moved to the second subscription keeps the grace there for a refusal of its model
    _settings(keys, "auto", FABLE)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, second)
    _wait(keys, 5)
    assert _observe(keys, session, "model_not_in_plan", seq=2, model=FABLE) == ("ok", None)
    assert _effects(keys, session)[-1] == "grace"
    assert _held(keys, second) == []


def test_the_own_subscription_a_streak_a_refused_model_and_a_reading(keys: Keys) -> None:
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    meter.subscribe(writer)
    meter.desk.online(meter.low)
    own = keys.own_key(writer.id)
    later = format_time(LATER)
    assert meter.quota(writer.id, window("five_hour", 20, later), fetched=format_time(_now(keys))) == ("ok", None)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", "own")
    _wait(keys, 60)
    # a `402` of a subscription means nothing; three `429` use the subscription up
    assert _observe(keys, session, "402") == ("ok", None)
    for _ in range(3):
        assert _observe(keys, session, "429") == ("ok", None)
    until = _now(keys) + timedelta(seconds=900)
    assert _effects(keys, session) == ["none", "counted", "counted", "counted"]
    assert _held(keys, own) == [("exhausted", until, None)]
    # the session waits on it, by a central decision; the page and the picker show the same release
    assert _current(keys, session)[:5] == (
        2,
        "subscription",
        "own",
        None,
        {"until": format_time(until), "dfx_choice": True},
    )
    [primary] = [row for row in writer.browser.get("/v1/me/subscriptions").json()["subscriptions"] if row["primary"]]
    assert primary["state"] == {"usable": False, "binding": "five_hour", "release": format_time(until)}
    assert _picker(keys, "subscription") == (False, "quota_used_up", format_time(until))

    # a reading that does not show it used up leaves the streak mark its probe time: the figures may lag
    def reading(used: float) -> datetime:
        meter.desk.online(meter.low)
        fetched = _wait(keys, 1)
        found = meter.quota(writer.id, window("five_hour", used, later), fetched=format_time(fetched))
        assert found == ("ok", None)
        return fetched

    reading(30)
    assert _held(keys, own) == [("exhausted", until, None)]
    # a reading that shows it used up carries the provider's own release: it replaces the streak mark
    fetched = reading(100)
    assert _held(keys, own) == [("exhausted", until, fetched)]
    assert _picker(keys, "subscription") == (False, "quota_used_up", later)
    # a reading the endpoint refused is no reading
    unreadable = {"owner_id": writer.id, "unavailable": True, "fetched_at": format_time(_wait(keys, 1))}
    assert meter.status("quota", unreadable, meter.low) == ("ok", None)
    # a model the own subscription does not cover: used up for that model for six hours
    reading(30)
    _settings(keys, "auto", FABLE)
    other, order = _placed(keys)
    assert order == Order("subscription", "own")
    _wait(keys, 60)
    assert _observe(keys, other, "model_not_in_plan", model=FABLE) == ("ok", None)
    refused = _now(keys) + timedelta(hours=6)
    assert _held(keys, own)[-1] == ("refused_model", refused, None)
    assert _current(keys, other)[:5] == (
        2,
        "subscription",
        "own",
        None,
        {"until": format_time(refused), "dfx_choice": True},
    )
    # the wait names the refused model, as on a subscription of the organization that refuses it (amendment of
    # 2026-12-28): not a used-up subscription with a release
    assert _current(keys, other)[5]["former"] == {"access": "subscription", "why": "model", "until": None}
    assert _model_unavailable(keys, other) == [("subscription", None, "model_unavailable")]
    _settings(keys, "auto", OPUS)
    assert _placed(keys)[1] == Order("subscription", "own")
    assert pooled in _candidates(keys, other)


def test_the_limit_of_a_per_device_dfx_key(keys: Keys) -> None:
    _settings(keys, "platform")
    keys.issuer_ready()
    keys.bill.add_prices()
    keys.issued()
    key = limits.dfx_key(keys.device.id)
    session, order = _placed(keys)
    assert order == Order("platform")
    _wait(keys, 60)
    # only a `402` limits the key: for 120 s
    assert _observe(keys, session, "429") == ("ok", None)
    assert _observe(keys, session, "402") == ("ok", None)
    until = _now(keys) + timedelta(seconds=120)
    assert _effects(keys, session) == ["none", "exhausted"]
    assert _held(keys, key) == [("exhausted", until, None)]
    assert _current(keys, session)[:5] == (
        2,
        "platform",
        None,
        None,
        {"until": format_time(until), "dfx_choice": False},
    )
    # again at each further one
    assert _observe(keys, session, "402") == ("ok", None)
    assert [row[0] for row in _held(keys, key)] == ["exhausted", "exhausted"]
    _wait(keys, 121)
    assert _placed(keys)[1] == Order("platform")
    # the platform key of a platform device has no limit, and neither has an order no runner carried out
    on_platform, order = _placed(keys, keys.issuer)
    assert order == Order("platform")
    idle = _session(keys)
    assert _decide(keys, idle, _now(keys), applied=False) == Order("platform")
    _wait(keys, 60)
    assert _observe(keys, on_platform, "402", device=keys.issuer) == ("ok", None)
    assert _observe(keys, idle, "402") == ("ok", None)
    assert _effects(keys, on_platform) + _effects(keys, idle) == ["none", "none"]
    assert keys.rows("SELECT access_key FROM hub.access_observation WHERE session_id = %s", idle) == [(None,)]


@each_kind()
def test_a_new_reading_decides_again_for_the_sessions_on_the_subscription(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind
    meter, reader = keys.bill.meter, keys.bill.scene.writer
    meter.desk.online(meter.low)
    first = _further(keys, reader.id, 20, fetched=_now(keys))
    second = _further(keys, reader.id, 25, fetched=_now(keys))
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    later = format_time(LATER)

    def reading(record: str, used: float) -> None:
        body = meter.quota_body(reader.id, window("five_hour", used, later), fetched=format_time(_wait(keys, 1)))
        assert meter.status("quota", {**body, **meter.named, "subscription_id": record}, meter.low) == ("ok", None)

    # a reading that changes no state moves nobody
    reading(first, 50)
    assert len(_log(keys, session)) == 1
    # a reading that shows the subscription used up: the session on it moves by a central decision
    reading(first, 100)
    assert _current(keys, session)[:6] == (
        2,
        "subscription",
        SHARED,
        second,
        None,
        {"trigger": "reading", "reason": None, "former": {"access": "operator", "why": "exhausted", "until": later}},
    )
    assert _candidates(keys, session)[first]["reason"] == "used_up"
    # a session that waits on a used-up subscription is released by the reading that shows it free again
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", second)
    waiting, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, first, LATER, False)
    assert _current(keys, waiting)[6] is True
    reading(first, 40)
    assert _current(keys, waiting)[:5] == (2, "subscription", SHARED, first, None)
    # a session keeps its subscription while that stays eligible, also when another one has more free now
    stays, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    better = _further(keys, reader.id, 1, fetched=_now(keys))
    reading(first, 50)
    assert _decide(keys, stays, _now(keys), again=True) == Order("subscription", SHARED, first)
    assert len(_log(keys, stays)) == 1  # the same order: no new one
    assert _decide(keys, stays, _now(keys)) == Order("subscription", SHARED, better)  # a new choice takes the best
    # deciding again for a session without an order is its first decision
    fresh = _session(keys)
    assert _decide(keys, fresh, _now(keys), again=True) == Order("subscription", SHARED, better)
    assert [row[0] for row in _log(keys, fresh)] == [1]


@each_kind()
def test_without_a_bound_configuration_nothing_is_decided_again(
    keys: Keys, subscription_kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session, _order = _placed(keys)
    settings.unbind()

    def again(*keys_: str, waiting: bool = False) -> list[UUID]:
        """Decide again for the sessions on some accesses, as the handlers of the facts do after their push."""
        with keys.hub.pool.connection() as connection, connection.transaction():
            sessions = limits.sessions_on(connection, keys_, waiting=waiting)
            return access.decide_again(connection, sessions, _now(keys), trigger=access.READING, effects=None)

    assert again(record) == []
    assert again() == []
    assert f"access.undecided session={session} trigger=reading reason=unbound" in caplog.text
    settings.bind(keys.hub.config)
    assert again(record) == [UUID(session)]
    assert again(record, waiting=True) == []
    with keys.hub.pool.connection() as connection:
        assert limits.active(connection, [], _now(keys)) == {}
    # a session that ended is no longer asked
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert again(record) == []


@each_kind()
def test_only_the_content_of_an_item_refuses_it(
    keys: Keys, subscription_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session, _order = _placed(keys)
    _wait(keys, 60)
    # a session the hub does not know, a session of another device, an order the hub never made
    assert _observe(keys, new_id(), "429") == ("rejected", "not_found")
    assert _observe(keys, session, "429", device=keys.issuer) == ("rejected", "forbidden")
    assert _observe(keys, session, "429", seq=2) == ("rejected", "not_found")
    # a body outside the contract
    body = {"session_id": session, "seq": 1, "at": format_time(_now(keys))}
    for wrong in (
        {**body, "status": "500"},
        {**body, "status": 429},
        {**body, "status": "429", "model": FABLE},
        {**body, "status": "429", "model": None},
        {**body, "status": "model_not_in_plan"},
        {**body, "status": "429", "seq": 0},
        {**body, "status": "429", "seq": "1"},
        {**body, "status": "429", "at": "2026-02-31T12:00:00.000Z"},
        {"session_id": session, "status": "429", "at": body["at"]},
        # the provider's wait goes only with a 429, as whole seconds (FIX-02 amendment 2026-12-11)
        {**body, "status": "401", "retry_after": 37},
        {**body, "status": "429", "retry_after": None},
        {**body, "status": "429", "retry_after": -1},
        {**body, "status": "429", "retry_after": "37"},
        {**body, "status": "429", "retry_after": True},
        # the record version goes only with a refusal, within the record's column (ADR-818 section 6, 2026-12-14):
        # an absurd version is refused, never a database error
        {**body, "status": "429", "record_version": 1},
        {**body, "status": "model_not_in_plan", "model": FABLE, "record_version": 1},
        {**body, "status": "401", "record_version": 0},
        {**body, "status": "401", "record_version": 2**31},
        {**body, "status": "401", "record_version": None},
        {**body, "status": "401", "record_version": "1"},
        {**body, "status": "401", "record_version": True},
    ):
        assert keys.raw_status("access_observation", wrong, keys.device) == ("rejected", "request_invalid"), wrong
    assert keys.rows("SELECT count(*) FROM hub.access_observation") == [(0,)]
    assert [row["item_kind"] for row in keys.bill.meter.outbox.rejected_audit()] == ["access_observation"] * 24
    # the body itself bounds the version, before the record's column would
    for version in (0, 2**31):
        with pytest.raises(HubError):
            bodies.parse("access_observation", {**body, "status": "401", "record_version": version})
    assert bodies.parse("access_observation", {**body, "status": "401", "record_version": 2**31 - 1}) is not None
    # the device's time never counts later than the hub's
    ahead = {**body, "status": "429", "at": format_time(_now(keys) + timedelta(days=1))}
    assert keys.status("access_observation", ahead, keys.device) == ("ok", None)
    assert keys.rows("SELECT at, until FROM hub.access_limit WHERE access_key = %s", record) == [
        (_now(keys), _now(keys) + timedelta(seconds=300))
    ]

    # an error of the hub itself fails the push: the item is not acknowledged, the runner sends it again
    def broken(*_args: object) -> list[str]:
        raise RuntimeError("the hub's own state")

    monkeypatch.setattr(limits, "observe", broken)
    failed = keys.bill.meter.push("access_observation", {**body, "status": "429"}, keys.device)
    assert failed.status_code == 503
    monkeypatch.undo()
    assert keys.rows("SELECT count(*) FROM hub.access_observation") == [(1,)]
    assert keys.rows("SELECT count(*) FROM hub.outbox_receipt WHERE item_kind = 'access_observation'") == [(25,)]


@each_kind()
def test_a_record_whose_token_expired_is_no_choice(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    expiring, expired = _further(keys, writer, 5), _further(keys, writer, 1)
    for record, cause in ((expiring, "token_expiring"), (expired, "token_expired")):
        keys.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " VALUES (%s, %s, %s, NULL, %s, %s, %s)",
            record,
            writer,
            cause,
            T0,
            T0,
            keys.device.id,
        )
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, expiring)
    assert _candidates(keys, session)[expired]["reason"] == "token"
    keys.execute("UPDATE hub.subscription_need SET cause = 'token_refused' WHERE credential_id = %s", expiring)
    # a session whose task names its program is told that this combination has no login
    pinned = Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)
    nothing = Order(reason=access.UNAVAILABLE) if subscription_kind == KINDS[0] else pinned
    assert _decide(keys, session, _now(keys)) == nothing
    # a new login stored a new version of the record after that report: the report is about the token before it,
    # so the record is a choice again until its measuring device reports the new token as well
    keys.execute(
        "UPDATE hub.credential SET version = 2, updated_at = %s WHERE id = %s", T0 + timedelta(minutes=1), expired
    )
    assert _decide(keys, session, _now(keys)) == Order("subscription", SHARED, expired)
    assert _candidates(keys, session)[expired]["reason"] is None
    assert _candidates(keys, session)[expiring]["reason"] == "token"
    # ... and a report of the new version counts again
    keys.execute(
        "UPDATE hub.subscription_need SET fetched_at = %s WHERE credential_id = %s", T0 + timedelta(minutes=2), expired
    )
    assert _decide(keys, session, _now(keys)) == nothing


@each_kind()
def test_the_state_of_a_subscription_is_its_strongest_limit(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind

    def limit(kind: str, until: datetime | None, device: UUID | None = None, model: str | None = None) -> Limit:
        return Limit("key", kind, T0, until, model, device or UUID(keys.device.id))

    soon, later = T0 + timedelta(minutes=5), T0 + timedelta(hours=1)
    assert limits.state([]) is None
    assert limits.state([limit("refused_model", later, model=FABLE), limit("runner_refused", None)]) is None
    assert limits.state([limit("deferred", soon), limit("exhausted", later)]) == limit("exhausted", later)
    assert limits.state([limit("exhausted", later), limit("blocked", None)]) == limit("blocked", None)
    assert limits.state([limit("exhausted", soon), limit("exhausted", later)]) == limit("exhausted", later)
    assert limits.state([limit("blocked", soon), limit("blocked", None)]) == limit("blocked", None)
    assert (limits.own_key("a"), limits.dfx_key("c")) == ("own:a", "dfxkey:c")
    # what holds for one session only: a refusal of its device's runner before a model the access refused
    record = _further(keys, keys.bill.scene.writer.id, 20)
    session = _session(keys)
    _limit(keys, record, "refused_model", session, model=FABLE, until=LATER)
    with keys.hub.pool.connection() as connection:

        def marks(model: str | None, device: str) -> dict[str, str]:
            return limits.marks(connection, [record], T0, model=model, device=UUID(device))

        assert marks(FABLE, keys.device.id) == {record: "refuses_model"}
        assert marks(OPUS, keys.device.id) == {}
        assert marks(None, keys.device.id) == {}
        _limit(keys, record, "runner_refused", session)
        assert marks(FABLE, keys.device.id) == {record: "runner_refused"}
        assert marks(OPUS, keys.issuer.id) == {}
        assert marks(FABLE, keys.issuer.id) == {record: "refuses_model"}
        # a limit that starts later, one that ended and one a newer fact ended do not hold
        assert limits.active(connection, [record], T0 - timedelta(hours=2)) == {}
        assert limits.marks(connection, [record], LATER, model=FABLE, device=UUID(keys.issuer.id)) == {}
        connection.execute("UPDATE hub.access_limit SET ended_at = %s WHERE kind = 'runner_refused'", (T0,))
        assert marks(FABLE, keys.device.id) == {record: "refuses_model"}
    # the runner's refusal excludes the subscription for the sessions of that device
    keys.execute("UPDATE hub.access_limit SET ended_at = NULL")
    # ... and the session waits until the time of the next try: a refusal names no release, nothing to start on
    assert _decide(keys, session, T0) == Order(wait_until=T0 + limits.PROBE, reason=access.UNAVAILABLE)
    assert _candidates(keys, session)[record]["reason"] == "runner_refused"
    other = _session(keys, keys.issuer)
    assert _decide(keys, other, T0) == Order("subscription", SHARED, record)


@each_kind()
def test_the_picker_reads_the_limits_of_the_further_subscriptions(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    record = _further(keys, writer, 20)
    session = _session(keys)
    now = _now(keys)
    soon, later, before = now + timedelta(minutes=5), now + timedelta(hours=1), now - timedelta(hours=1)
    assert _picker(keys, "operator") == (True, None, None)
    # deferred: no choice for a new session until the deferral ends - a start with nothing
    # else waits for that end, and the picker names the same time
    _limit(keys, record, "deferred", session, at=before, until=soon)
    assert _picker(keys, "operator") == (False, "quota_used_up", format_time(soon))
    assert _decide(keys, session, now) == Order("subscription", SHARED, record, soon, False)
    assert _candidates(keys, session)[record]["reason"] == "deferred"
    assert _candidates(keys, session)[record]["until"] == format_time(soon)
    # used up until its end
    _limit(keys, record, "exhausted", session, at=before, until=later)
    assert _picker(keys, "operator") == (False, "quota_used_up", format_time(later))
    assert _decide(keys, session, now) == Order("subscription", SHARED, record, later, False)
    # blocked: offers nothing
    _limit(keys, record, "blocked", session, at=before)
    assert _picker(keys, "operator") == (False, "no_access", None)
    assert _picker(keys, "operator", DEEPSEEK) == (False, "not_offered", None)


@each_kind()
def test_stored_samples_keep_the_state_they_were_stored_with(keys: Keys, subscription_kind: str) -> None:
    """REVIEW.md "A new formula, old data": the figure's formula is unchanged, the state it reads now includes the
    limits the hub keeps. A sample stored before a limit keeps its state; a sample taken while a limit holds is
    stored with it - the course shows what the page showed then."""
    keys.kind = subscription_kind
    meter, reader = keys.bill.meter, keys.bill.scene.writer
    meter.desk.online(meter.low)
    record = _further(keys, reader.id)
    later = format_time(LATER)

    def reading() -> None:
        meter.desk.online(meter.low)
        body = meter.quota_body(reader.id, window("five_hour", 20, later), fetched=format_time(_wait(keys, 1)))
        assert meter.status("quota", {**body, **meter.named, "subscription_id": record}, meter.low) == ("ok", None)

    def samples() -> list[tuple[bool, bool]]:
        rows = keys.rows(
            "SELECT state->>'usable', fable_state->>'usable' FROM hub.subscription_sample WHERE credential_id = %s"
            " ORDER BY bucket",
            record,
        )
        return [(row[0] == "true", row[1] == "true") for row in rows]

    reading()
    assert samples() == [(True, True)]
    _limit(keys, record, "blocked", _session(keys), at=_now(keys))
    _wait(keys, 600)
    reading()
    assert samples() == [(True, True), (False, False)]
    # a reader of another person's subscription sees the same state (`shared` of the list and of the summary)
    response = keys.bill.scene.admin.browser.get("/v1/me/subscriptions")
    assert response.status_code == 200, response.text
    [shared] = [row for row in response.json()["shared"] if row["id"] == record]
    assert (shared["state"]["usable"], shared["fable_state"]["usable"]) == (False, False)
    assert _figure(keys, record)["state"] == "exhausted"
    assert _mine(keys, record, reader)["state"]["usable"] is False


@each_kind()
def test_the_log_line_of_a_decision_made_again(
    keys: Keys, subscription_kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    keys.kind = subscription_kind
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)
    session, _order = _placed(keys)
    _wait(keys, 60)
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        _observe(keys, session, "403")
    [line] = [record.getMessage() for record in caplog.records if "access.chosen" in record.getMessage()]
    assert line == (
        f"access.chosen session={session} device={keys.device.id} trigger=observation seq=2 kind=subscription"
        f" source=shared key={second} wait=- reason=- applied=yes candidates="
        + ",".join(f"{key}={'blocked' if key == first else '75.0'}" for key in sorted([first, second]))
    )


@each_kind()
def test_a_limited_subscription_without_a_reading_shows_the_state_the_decision_uses(
    keys: Keys, subscription_kind: str
) -> None:
    keys.kind = subscription_kind
    writer, reader = keys.bill.scene.writer, keys.bill.scene.reader
    never = _further(keys, writer.id)  # released for the organization, never read
    other = _further(keys, writer.id, 50, fetched=_now(keys))
    _session(keys)  # a device of the organization runs sessions on the records of the kind
    # the figure for the model with a week of its own is one of its provider alone
    parts = ("state", "fable_state") if subscription_kind == KINDS[0] else ("state",)

    def states(row: Json) -> list[Json | None]:
        return [row[part] for part in parts]

    def shared(record: str) -> Json:
        response = reader.browser.get("/v1/me/subscriptions")
        assert response.status_code == 200, response.text
        [row] = [item for item in response.json()["shared"] if item["id"] == record]
        return dict(row)

    # nothing is known of it: no state on the page, no state in the summary, and the decision may still choose it
    assert states(_mine(keys, never)) == states(shared(never)) == [None for _ in parts]
    assert _figure(keys, never)["state"] is None
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, other)
    assert _candidates(keys, session)[never]["reason"] is None
    # the provider refused its login before any reading: the decision excludes it, and every page shows that state
    _limit(keys, never, "blocked", session, at=_now(keys) - timedelta(minutes=1))
    blocked = {"usable": False, "binding": None, "release": None}
    assert states(_mine(keys, never)) == states(shared(never)) == [blocked for _ in parts]
    assert _figure(keys, never)["state"] == "exhausted"
    assert _candidates(keys, _placed(keys)[0])[never]["reason"] == "blocked"
    # a limit with an end names it as the release
    until = _now(keys) + timedelta(minutes=10)
    keys.execute("UPDATE hub.access_limit SET kind = 'exhausted', until = %s WHERE access_key = %s", until, never)
    used_up = {"usable": False, "binding": None, "release": format_time(until)}
    assert (_mine(keys, never)["state"], shared(never)["state"]) == (used_up, used_up)
    assert _candidates(keys, _placed(keys)[0])[never]["reason"] == "used_up"
    assert quotas.further_state(None, _now(keys), None) is None
    assert quotas.further_state([], _now(keys), None) == {"usable": True, "binding": None, "release": None}
