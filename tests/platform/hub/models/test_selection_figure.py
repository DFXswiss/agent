"""U-HUB-models (ADR-818 amendment 2026-12-16, the owner's rule): at every selection of a subscription - a main
session, a child session such as a review, a retry, the end of a wait - the hub takes the eligible subscription with
the highest product of the share left of its 5-hour window and the share left of its week, across the owner's own
subscription, the organization's further subscriptions and the operator's token files. No owner, parent, current
access, source or placement outweighs a higher figure; ties go by placements, then key; a subscription without a
reading never outranks a measured one; refused, login-required and used-up ones never compete. Authorization, the
crossing rules, the pinned combination and the catalog stay as they are, and a running session is never moved for a
higher figure."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits
from agent_hub.models.access import FILE, SHARED, Order
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    OPUS,
    _candidates,
    _child,
    _current,
    _decide,
    _files,
    _further,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _quota, _record
from tests.platform.hub.models.test_occasions import (
    _again,
    _mark,
    _now,
    _wait,
    bound,  # noqa: F401 - the decisions made again need it bound
)
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.usage.support import window

SUBSCRIPTION = "claude_subscription"


def _windows(five: float, week: float, now: datetime) -> list[Json]:
    """A reading's 5-hour window and week, `five` and `week` percent used, both resetting later."""
    later = format_time(now + timedelta(hours=3))
    return [window("five_hour", five, later), window("seven_day", week, later)]


def _own(keys: Keys, owner: str, five: float, week: float) -> None:
    """The owner's own primary subscription with a reading of its 5-hour window and week."""
    _record(keys, owner, SUBSCRIPTION)
    for name, used in (("five_hour", five), ("seven_day", week)):
        _quota(keys, owner, name, used, _now(keys) + timedelta(hours=3))


def _own_week(keys: Keys, owner: str, used: float) -> None:
    """A new reading of the week of the owner's own subscription."""
    keys.execute("DELETE FROM hub.quota_snapshot WHERE owner_id = %s AND \"window\" = 'seven_day'", owner)
    _quota(keys, owner, "seven_day", used, _now(keys) + timedelta(hours=3))


def _shared(keys: Keys, five: float | None = None, week: float | None = None) -> str:
    """A further subscription of the organization (owned by the scene's reader), read now - or never."""
    reader = keys.bill.scene.reader.id
    if five is None or week is None:
        return _further(keys, reader)
    return _further(keys, reader, windows=_windows(five, week, _now(keys)), fetched=_now(keys))


def _token_file(name: str, five: float, week: float, now: datetime) -> Json:
    return _subscription(name, "usable", windows=_windows(five, week, now), fetched_at=format_time(now))


def _figure(keys: Keys, session: str, key: str) -> float:
    found = _candidates(keys, session)[key]
    assert found["free"] == found["rank"]  # the log shows the figure the choice compares
    return float(found["rank"])


def test_the_highest_product_wins_across_own_shared_and_operator(keys: Keys) -> None:
    """80 % x 40 % = 32 % loses to 60 % x 60 % = 36 %, whatever the source; the higher figure always wins."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _settings(keys, "auto", own_to_dfx=True)
    _own(keys, writer, 20, 60)  # 80 % x 40 % = 32 %
    shared = _shared(keys, 40, 40)  # 60 % x 60 % = 36 %
    _files(keys, device, _token_file("max-01", 30, 50, _now(keys)))  # 70 % x 50 % = 35 %
    first = _session(keys, device)
    assert _decide(keys, first, _now(keys), applied=True) == Order("subscription", SHARED, shared)
    assert _figure(keys, first, shared) == pytest.approx(36.0)
    assert _figure(keys, first, "operator:max-01") == pytest.approx(35.0)
    assert _figure(keys, first, access.OWN_CANDIDATE) == pytest.approx(32.0)
    # the shared one is used further: 35 % for the token file now beats it and the own 32 %
    _shared_reading(keys, shared, 50, 40)  # 50 % x 60 % = 30 %
    second = _session(keys, device)
    assert _decide(keys, second, _now(keys), applied=True) == Order("subscription", FILE, "operator:max-01")
    # the own subscription is the freest: it wins - no source is preferred or passed over
    _own_week(keys, writer, 0)
    third = _session(keys, device)
    assert _decide(keys, third, _now(keys), applied=True) == Order("subscription", "own")  # 80 % x 100 %
    # the candidates are the other subscriptions: the own one the order names is not among them
    assert access.OWN_CANDIDATE not in _candidates(keys, third)
    own = _candidates(keys, first)[access.OWN_CANDIDATE]  # it competed and lost there
    assert (own["source"], own["eligible"], own["reason"]) == ("own", True, None)
    # the crossing rule stays: without the setting or the task's consent the own subscription is the only one - it
    # competed with nothing, so it is no candidate either
    _settings(keys, "auto")
    _own_week(keys, writer, 90)  # 80 % x 10 % = 8 %
    barred = _session(keys, device)
    assert _decide(keys, barred, _now(keys), applied=True) == Order("subscription", "own")
    assert access.OWN_CANDIDATE not in _candidates(keys, barred)


def test_the_own_subscription_is_no_candidate_when_its_catalog_does_not_serve_the_model(keys: Keys) -> None:
    """A required model the subscriptions' catalog does not allow: the own free subscription was never compared, so
    the decision log lists it nowhere - and the pool is not looked at for it either (`access._higher_pool`)."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "auto", own_to_dfx=True)
    _own(keys, writer, 0, 0)
    _shared(keys, 40, 40)
    session = _session(keys, device)
    _task(keys, session, model_id=DEEPSEEK, model_by_role=False)  # a model only DFX access runs
    order = _decide(keys, session, _now(keys), applied=True)
    assert order == Order("platform")
    assert access.OWN_CANDIDATE not in _candidates(keys, session)


def _shared_reading(keys: Keys, record: str, five: float, week: float) -> None:
    keys.execute(
        "UPDATE hub.subscription_quota SET windows = %s::jsonb, fetched_at = %s WHERE credential_id = %s",
        _json(_windows(five, week, _now(keys))),
        _now(keys),
        record,
    )


def _json(value: object) -> str:
    import json  # noqa: PLC0415 - only this helper writes JSON text

    return json.dumps(value)


def test_a_child_is_not_bound_to_its_parents_lower_subscription(keys: Keys) -> None:
    """A review child of a parent that runs on a subscription takes the highest figure, not its parent's; the parent
    keeps running where it is - no forced interruption."""
    _settings(keys, "subscription")
    parent_on, higher = _shared(keys, 10, 10), _shared(keys, 50, 50)  # 81 % and 25 %
    parent = _session(keys)
    assert _decide(keys, parent, _now(keys), applied=True) == Order("subscription", SHARED, parent_on)
    # the parent's subscription is used further: 81 % becomes 9 %, the other one is the highest now
    _shared_reading(keys, parent_on, 70, 70)
    children = [_child(keys, parent, model_id=OPUS) for _ in range(3)]
    for child in children:
        assert _decide(keys, child, _now(keys), trigger=access.CHILD, applied=True) == Order(
            "subscription", SHARED, higher
        )
    # the parent decided again keeps its subscription while it stays eligible
    _again(keys, parent, access.READING)
    assert _current(keys, parent)[1:4] == ("subscription", SHARED, parent_on)


def test_placements_in_flight_never_invert_the_order_of_the_figures(keys: Keys) -> None:
    """Many concurrent starts land on the subscription with the higher figure until a reading changes it: the old
    penalty of 10 points per placement would have sent the third start to the lower one."""
    _settings(keys, "subscription")
    high, low = _shared(keys, 40, 40), _shared(keys, 20, 60)  # 36 % and 32 %
    sessions = [_session(keys, keys.issuer if n % 2 else None) for n in range(6)]
    for n, session in enumerate(sessions):
        assert _decide(keys, session, _now(keys) + timedelta(seconds=n + 1), applied=True) == Order(
            "subscription", SHARED, high
        )
    found = _candidates(keys, sessions[-1])
    assert (found[high]["placements"], found[high]["rank"]) == (5, pytest.approx(36.0))
    assert (found[low]["placements"], found[low]["rank"]) == (0, pytest.approx(32.0))


def test_equal_figures_tie_by_placements_then_key(keys: Keys) -> None:
    _settings(keys, "subscription")
    one, two = sorted([_shared(keys, 40, 40), _shared(keys, 40, 40)])
    first = _session(keys)
    at = _now(keys)
    assert _decide(keys, first, at + timedelta(seconds=1), applied=True) == Order("subscription", SHARED, one)  # key
    second = _session(keys)
    # the same figure: the one without a placement since its reading
    assert _decide(keys, second, at + timedelta(seconds=2), applied=True) == Order("subscription", SHARED, two)


def test_a_subscription_without_a_reading_never_outranks_a_measured_one(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    _settings(keys, "auto", own_to_dfx=True)
    _record(keys, writer, SUBSCRIPTION)  # the own subscription, never read
    unread = _shared(keys)
    measured = _shared(keys, 99, 99)  # 1 % x 1 % = 0.01 %
    session = _session(keys)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, measured)
    found = _candidates(keys, session)
    assert (found[unread]["rank"], found[access.OWN_CANDIDATE]["rank"]) == (None, None)


def test_a_partial_reading_is_measured_with_its_missing_window_whole(keys: Keys) -> None:
    """ADR-818 amendment of 2026-12-21: the provider reports a window only while one is open, so a readable reading
    without its 5-hour window or without its week is one nobody used there - the missing window is whole, as "My
    subscriptions" counts it. A 5-hour window 10 % used alone and a week 10 % used alone both rank 90 % and beat a
    complete 60 % x 60 %; a subscription never read stays unmeasured behind them."""
    _settings(keys, "subscription")
    reader = keys.bill.scene.reader.id
    later = format_time(_now(keys) + timedelta(hours=3))
    five_only = _further(keys, reader, windows=[window("five_hour", 10, later)], fetched=_now(keys))
    week_only = _further(keys, reader, windows=[window("seven_day", 10, later)], fetched=_now(keys))
    complete = _shared(keys, 40, 40)  # 60 % x 60 % = 36 %
    unread = _shared(keys)
    session = _session(keys)
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    assert order.key in (five_only, week_only)
    found = _candidates(keys, session)
    assert found[five_only]["rank"] == pytest.approx(90.0)
    assert found[week_only]["rank"] == pytest.approx(90.0)
    assert found[complete]["rank"] == pytest.approx(36.0)
    assert found[unread]["rank"] is None
    # both partial ones used up: the complete one serves next, before the unmeasured one
    for key in (five_only, week_only):
        _mark(keys, key, "exhausted", session, until=_now(keys) + timedelta(hours=1))
    _wait(keys, 1)
    nxt = _session(keys)
    assert _decide(keys, nxt, _now(keys), applied=True) == Order("subscription", SHARED, complete)


def test_a_refused_own_subscription_opens_the_free_pool_but_no_paid_dfx_access(keys: Keys) -> None:
    """The owner's order of 2026-12-16 opened the free subscriptions for an expired login, no paid access: on a
    platform device whose DFX access would serve, a session of an owner whose own subscription is refused gets the
    organization's free subscription; without one, or with it used up, no DFX access without the owner's setting or
    the task's consent - and with either of them the DFX access serves as before."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "auto")
    _own(keys, writer, 0, 0)
    probe = _session(keys, device)
    _mark(keys, limits.own_key(writer), "blocked", probe)
    _wait(keys, 1)
    pooled = _shared(keys, 40, 40)
    assert _decide(keys, _session(keys, device), _now(keys), applied=True) == Order("subscription", SHARED, pooled)
    # the pool used up: the session waits for its release - never DFX access itself
    _mark(keys, pooled, "exhausted", probe, until=_now(keys) + timedelta(hours=1))
    _wait(keys, 1)
    waits = _decide(keys, _session(keys, device), _now(keys), applied=True)
    assert waits is not None
    assert (waits.kind, waits.key) == ("subscription", pooled)
    assert waits.wait_until is not None
    # no subscription of the organization at all: no access, never an implicit charge
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", pooled)
    session = _session(keys, device)
    assert _decide(keys, session, _now(keys), applied=True) == Order(reason=access.UNAVAILABLE)
    # the task's consent, or the owner's setting, is the explicit opt-in: DFX access serves
    _task(keys, session, model_consent=True)
    assert _decide(keys, session, _now(keys), applied=True) == Order("platform")
    _settings(keys, "auto", own_to_dfx=True)
    assert _decide(keys, _session(keys, device), _now(keys), applied=True) == Order("platform")


def test_the_highest_figure_is_skipped_while_expired_refused_or_used_up(keys: Keys) -> None:
    """A subscription whose token expired, one its provider refused and one that is used up never compete, however
    much their windows say is left; the next highest wins, and they compete again once they are usable."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "auto", own_to_dfx=True)
    _own(keys, writer, 0, 0)  # 100 %, but refused below
    expired, used_up, next_best = _shared(keys, 0, 0), _shared(keys, 0, 0), _shared(keys, 50, 50)  # 100, 100, 25
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " VALUES (%s, %s, 'token_expired', NULL, %s, %s, %s)",
        expired,
        keys.bill.scene.reader.id,
        _now(keys),
        _now(keys) + timedelta(seconds=1),
        keys.device.id,
    )
    probe = _session(keys)
    _mark(keys, limits.own_key(writer), "blocked", probe)
    _mark(keys, used_up, "exhausted", probe, until=_now(keys) + timedelta(hours=1))
    _wait(keys, 2)
    session = _session(keys)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, next_best)
    found = _candidates(keys, session)
    assert {key: found[key]["reason"] for key in (expired, used_up, access.OWN_CANDIDATE)} == {
        expired: access.TOKEN,
        used_up: access.USED_UP,
        access.OWN_CANDIDATE: access.BLOCKED,
    }
    # the renewed login of the expired one ends its need: it is the highest again
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", _now(keys), expired)
    _wait(keys, 1)
    again = _session(keys)
    assert _decide(keys, again, _now(keys), applied=True) == Order("subscription", SHARED, expired)


def test_a_main_session_a_review_child_and_a_retry_choose_alike(keys: Keys) -> None:
    """The same rule at every selection: a main session's start, a review child's creation, the end of a wait and a
    move after the access was refused all take the highest figure."""
    _settings(keys, "subscription")
    high, low = _shared(keys, 40, 40), _shared(keys, 20, 60)  # 36 % and 32 %
    main = _session(keys)
    assert _decide(keys, main, _now(keys), applied=True) == Order("subscription", SHARED, high)
    review = _child(keys, main, model_id=OPUS)
    assert _decide(keys, review, _now(keys), trigger=access.CHILD, applied=True) == Order("subscription", SHARED, high)
    # a retry: the refused subscription of the review is left, and the next choice is the highest of the rest
    _mark(keys, high, "blocked", review)
    _again(keys, review, access.OBSERVATION)
    assert _current(keys, review)[1:4] == ("subscription", SHARED, low)
    # a session that waits on a used-up subscription takes the highest figure when its wait ends, not the one it
    # waited on
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", _now(keys), high)
    waiting = _session(keys)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'shared', %s, %s::jsonb, '{}', true, %s)",
        waiting,
        low,
        # its wait and its own offset (at most `access.SPREAD`) have passed
        _json({"until": format_time(_now(keys) - timedelta(minutes=10)), "dfx_choice": False}),
        _now(keys) - timedelta(minutes=15),
    )
    _again(keys, waiting, access.TIMER)
    assert _current(keys, waiting)[1:5] == ("subscription", SHARED, high, None)
