"""U-HUB-models (ADR-818 sections 2, 3 and 6): a time of the next try is no release. An own record the device cannot
open and a deferral nobody named the end of are tried again after a fixed time; read anew that time would move with
every look, and every pass of the hub would record a new order for a session that waits for it. So the time the
session's order waits until stands while it lies ahead (`access.recheck`). And an own subscription that is used up
without a known end names no release at all - nothing waits until a time that has passed."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits
from agent_hub.models.access import FILE, FREE, SHARED, USED_UP, Order, Step
from agent_hub.scheduler import settings
from tests.platform.hub.models import programs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _current,
    _decide,
    _file,
    _files,
    _limit,
    _log,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions

SECOND = timedelta(seconds=1)


@pytest.fixture
def bound(keys: Keys) -> Iterator[None]:
    """The decision reads the configuration it is bound to: without one a pinned session's program is off."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def test_the_time_of_the_next_try_stands_while_the_session_waits_for_it() -> None:
    span = access.RECHECK
    inside = T0 + timedelta(seconds=120)
    assert access.recheck(T0, span) == T0 + span
    assert access.recheck(T0, span, inside) == inside
    assert access.recheck(T0, span, T0 + span) == T0 + span
    # a time that has passed, and a wait for something later than a next try, give the try its own time
    assert access.recheck(T0, span, T0) == T0 + span
    assert access.recheck(T0, span, T0 - SECOND) == T0 + span
    assert access.recheck(T0, span, T0 + span + SECOND) == T0 + span
    # a deferral without an end is such a time; one with an end keeps its end
    assert access.deferral({"until": None}, T0) == T0 + limits.DEFER
    assert access.deferral({"until": None}, T0, T0 + SECOND) == T0 + SECOND
    assert access.deferral({"until": format_time(LATER)}, T0, T0 + SECOND) == LATER


@programs.both
def test_two_passes_inside_the_recheck_time_record_nothing(keys: Keys, bound: None, program: programs.Program) -> None:
    """A session without an access whose owner's own record the device cannot open: its order waits for the next
    try. Every look inside that time gives the same order - no new `seq`, no new row of the log."""
    writer = keys.bill.scene.writer.id
    program.own(keys)
    _settings(keys, "subscription")
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", writer)
    session = program.session(keys)
    first = Order(wait_until=T0 + access.RECHECK, reason=access.UNAVAILABLE)
    assert _decide(keys, session, T0, applied=True) == first
    for seconds in (1, 150, 299):
        assert _decide(keys, session, T0 + timedelta(seconds=seconds), applied=True, again=True) == first
    assert (_current(keys, session)[0], len(_log(keys, session))) == (1, 1)
    # the time has come: the next try gets its own time, once
    at = T0 + access.RECHECK
    again = Order(wait_until=at + access.RECHECK, reason=access.UNAVAILABLE)
    assert _decide(keys, session, at, applied=True, again=True) == again
    assert _decide(keys, session, at + SECOND, applied=True, again=True) == again
    assert (_current(keys, session)[0], len(_log(keys, session))) == (2, 2)


@programs.both
def test_an_own_subscription_no_device_opens_still_asks_for_the_consent(
    keys: Keys, bound: None, program: programs.Program
) -> None:
    """An own subscription no device can open serves nothing, but its owner still has one: a free subscription of the
    organization serves only with the setting `fallback_own_to_dfx` or the task's consent. Until then the session waits
    for the next try and is offered the choice."""
    program.own(keys)
    shared = program.shared(keys)
    _settings(keys, "subscription")
    keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", keys.bill.scene.writer.id)
    session, now = program.session(keys), keys.hub.clock()
    waits = Order(wait_until=now + access.RECHECK, dfx_choice=True, reason=access.UNAVAILABLE)
    crossed = Order("subscription", SHARED, shared)
    assert _decide(keys, session, now) == waits
    _task(keys, session, model_consent=True)
    assert _decide(keys, session, now) == crossed
    _task(keys, session, model_consent=False)
    assert _decide(keys, session, now) == waits
    _settings(keys, "subscription", own_to_dfx=True)
    assert _decide(keys, session, now) == crossed


@pytest.mark.parametrize("cause", ["token_expired", "token_refused", "renewal_failed"])
@programs.both
def test_an_own_subscription_that_needs_a_login_leaves_the_session_to_the_organizations(
    keys: Keys, bound: None, program: programs.Program, cause: str
) -> None:
    """`access.LOGIN_CAUSES`, one rule for both programs: an own subscription whose device reported a dead login -
    expired, refused, or its renewal refused - since its version was stored is no access, and the session takes the
    organization's without a consent. A login that only ends soon, and a report about an earlier version, leave it in
    service."""
    program.own(keys)
    shared = program.shared(keys)
    _settings(keys, "subscription")
    session, now = program.session(keys), keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, since, fetched_at, device_id)"
        " SELECT id, owner_id, 'token_expiring', updated_at, updated_at, %s FROM hub.credential"
        " WHERE owner_id = %s AND kind = %s",
        keys.device.id,
        keys.bill.scene.writer.id,
        program.kind,
    )
    own = Order("subscription", "own")
    assert _decide(keys, session, now) == own
    keys.execute("UPDATE hub.subscription_need SET cause = %s", cause)
    assert _decide(keys, session, now) == Order("subscription", SHARED, shared)
    keys.execute(
        "UPDATE hub.subscription_need SET since = since - interval '1 hour',"
        " fetched_at = fetched_at - interval '1 hour'"
    )
    assert _decide(keys, session, now) == own


def test_two_passes_inside_a_deferral_without_an_end_record_nothing(keys: Keys) -> None:
    """The only candidate of a session is a token file its device reports deferred without an end: the session waits
    on it until the longest a deferral lasts, and a look inside that time keeps that end."""
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _settings(keys, "subscription")
    _files(keys, device, _file("deferred", 5, "deferred"))
    session = _session(keys, device)
    first = Order("subscription", FILE, "operator:deferred", T0 + limits.DEFER, False)
    assert _decide(keys, session, T0, applied=True) == first
    for seconds in (1, 60):
        assert _decide(keys, session, T0 + timedelta(seconds=seconds), applied=True, again=True) == first
    assert (_current(keys, session)[0], len(_log(keys, session))) == (1, 1)


def test_an_own_subscription_used_up_without_a_known_end_names_no_release(keys: Keys) -> None:
    """`quotas.own_release` answers `now` for a limit without a known end. That is no release: the step is used up
    and names no time, as a candidate of the organization and the model picker read it."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    _settings(keys, "subscription")
    session = _session(keys)
    hub = keys.hub

    def step() -> Step:
        with hub.pool.connection() as connection:
            facts = access.facts_of(connection, session, T0, hub.config.platform_root_key)
            assert facts is not None
            return access.own_step(connection, facts, "subscription")

    assert step() == Step(FREE)
    # the measuring device reported a limit and no time it ends
    keys.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, false, %s, %s)",
        writer,
        T0,
        keys.device.id,
        T0,
    )
    retry = T0 + limits.PROBE
    assert step() == Step(USED_UP, until=retry, probe=True)
    # no wait until a time that has passed, and no session without access (2026-12-14): it waits on it until the time
    # of the next try, and its order stands within that time
    waits = Order("subscription", "own", None, retry)
    assert _decide(keys, session, T0, applied=True) == waits
    assert _decide(keys, session, T0 + SECOND, applied=True, again=True) == waits
    assert (_current(keys, session)[0], len(_log(keys, session))) == (1, 1)
    # a known end is a release
    keys.execute("UPDATE hub.quota_limit SET until = %s WHERE owner_id = %s", LATER, writer)
    assert step() == Step(USED_UP, until=LATER)
    # refused by its provider besides: no access for any session (ADR-818 amendment 2026-12-16), with the release it
    # has besides the refusal - and when nobody knows it the time of its next try (Review 2 at 1429e0b: never no wait)
    _limit(keys, limits.own_key(writer), "blocked", session)
    assert step() == Step(access.REFUSED, until=LATER, why=access.BLOCKED)
    keys.execute("UPDATE hub.quota_limit SET until = NULL WHERE owner_id = %s", writer)
    assert step() == Step(access.REFUSED, until=retry, lasting=True, probe=True, why=access.BLOCKED)
    keys.execute("DELETE FROM hub.quota_limit WHERE owner_id = %s", writer)
    assert step() == Step(access.REFUSED, why=access.BLOCKED)
