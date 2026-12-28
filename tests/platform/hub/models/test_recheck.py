"""U-HUB-models (ADR-818 sections 2, 3 and 6): a time of the next try is no release. An own record the device cannot
open and a deferral nobody named the end of are tried again after a fixed time; read anew that time would move with
every look, and every pass of the hub would record a new order for a session that waits for it. So the time the
session's order waits until stands while it lies ahead (`access.recheck`). And an own subscription that is used up
without a known end names no release at all - nothing waits until a time that has passed."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits
from agent_hub.models.access import FREE, SHARED, USED_UP, Order, Step
from agent_hub.scheduler import settings
from tests.platform.hub.models import programs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _candidates,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.usage.support import window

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


@programs.both
def test_a_duplicate_own_subscription_serves_from_the_organizations(
    keys: Keys, bound: None, program: programs.Program
) -> None:
    """HOT-39, one rule for both programs: the account of the owner's own subscription already is a subscription of one
    of the owner's organizations, so the session takes that one without any crossing consent."""
    program.own(keys)
    shared = program.shared(keys)
    session, now = program.session(keys), keys.hub.clock()
    assert _decide(keys, session, now) == Order("subscription", "own")
    keys.execute(
        "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
        " SELECT id, owner_id, %s, %s, 'measured' FROM hub.credential WHERE kind = %s",
        "ab" * 32,
        now,
        program.kind,
    )
    assert _decide(keys, session, now) == Order("subscription", SHARED, shared)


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


@programs.both
@pytest.mark.parametrize("device", ["cannot-open", "runner-refused"])
@pytest.mark.parametrize("dead", ["blocked", "login"])
def test_a_dead_own_subscription_bars_nothing_where_the_device_cannot_use_it_either(
    keys: Keys, bound: None, program: programs.Program, dead: str, device: str
) -> None:
    """An own subscription its provider refused, or that needs a login, is no access on whatever device: on one that
    cannot open the record, or whose runner refused it, it leaves the session to the organization's as well, without a
    consent. With nothing else free the session waits there for the next try, also one that runs on the record: it
    keeps no order its device cannot carry out."""
    writer = keys.bill.scene.writer.id
    program.own(keys)
    _settings(keys, "subscription")
    session, now = program.session(keys), keys.hub.clock()
    running = Order("subscription", "own")
    assert _decide(keys, session, now, applied=True) == running
    retry = now + access.RECHECK
    if device == "cannot-open":
        keys.execute("UPDATE hub.org_member SET consented = false WHERE principal_id = %s", writer)
    else:
        retry = now + limits.RUNNER_REFUSED_TIME
        _limit(keys, program.key(writer), limits.RUNNER_REFUSED, session, at=now, until=retry)
    if dead == "blocked":
        _limit(keys, program.key(writer), limits.BLOCKED, session, at=now)
    else:
        keys.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, since, fetched_at, device_id)"
            " SELECT id, owner_id, 'token_refused', updated_at, updated_at, %s FROM hub.credential"
            " WHERE owner_id = %s AND kind = %s",
            keys.device.id,
            writer,
            program.kind,
        )
    waits = Order(wait_until=retry, reason=access.UNAVAILABLE)
    assert _decide(keys, session, now, applied=True, again=True) == waits
    shared = program.shared(keys)
    assert _decide(keys, session, now, applied=True, again=True) == Order("subscription", SHARED, shared)
    assert _decide(keys, program.session(keys), now) == Order("subscription", SHARED, shared)


def test_two_passes_inside_a_deferral_record_nothing(keys: Keys) -> None:
    """The only candidate of a session is a deferred subscription of the organization: the session waits on it until
    the deferral ends, and a look inside that time keeps that end."""
    _settings(keys, "subscription")
    record = _further(keys, keys.bill.scene.reader.id, 5)
    session = _session(keys)
    _limit(keys, record, "deferred", session, at=T0, until=T0 + limits.DEFER)
    first = Order("subscription", SHARED, record, T0 + limits.DEFER, False)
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


# --- known and unknown releases, and limits that hold at the same time (Review 2 of #3641) ---


UNKNOWN = [window("five_hour", 100, None)]
"""A reading whose window is used up and names no reset: used up for a time nobody knows."""


def _reasons(keys: Keys, session: str) -> dict[str, tuple[str | None, str | None]]:
    """`(reason, until)` of each candidate of the session's newest decision, as the log keeps them."""
    return {key: (item["reason"], item["until"]) for key, item in _candidates(keys, session).items()}


def _exhausted(keys: Keys, key: str, session: str, now: datetime, until: datetime | None) -> None:
    _limit(keys, key, "exhausted", session, at=now, until=until)


@programs.both
def test_a_known_release_is_waited_on_and_an_unknown_one_tried_again_before_it(
    keys: Keys, bound: None, program: programs.Program
) -> None:
    """Two subscriptions of the organization are used up, one for a time nobody knows and one for an hour: the session
    waits on the second one, whose release the log names alone, and looks again at the next try of the first one, 15
    minutes from now, so it does not sleep past the time the first one is free. An earlier release comes first."""
    unknown, known = program.shared(keys, found=UNKNOWN), program.shared(keys)
    _settings(keys, "subscription")
    session, now = program.session(keys), keys.hub.clock()
    later, retry = now + timedelta(hours=1), now + limits.PROBE
    _exhausted(keys, known, session, now, later)
    assert _decide(keys, session, now, applied=True) == Order("subscription", SHARED, known, retry)
    assert _reasons(keys, session) == {unknown: (USED_UP, None), known: (USED_UP, format_time(later))}
    # a look before that time moves nothing; at that time the next try gets its own
    assert _decide(keys, session, now + SECOND) == Order("subscription", SHARED, known, retry)
    assert _decide(keys, session, retry) == Order("subscription", SHARED, known, retry + limits.PROBE)
    soon = now + timedelta(minutes=5)
    keys.execute("UPDATE hub.access_limit SET until = %s WHERE access_key = %s", soon, known)
    assert _decide(keys, session, now + SECOND) == Order("subscription", SHARED, known, soon)
    # the first one is free again before the release of the second one: the session takes it
    keys.execute("UPDATE hub.access_limit SET until = %s WHERE access_key = %s", later, known)
    program.read(keys, unknown, programs.windows(5, 0, now))
    assert _decide(keys, session, retry) == Order("subscription", SHARED, unknown)


@programs.both
@pytest.mark.parametrize("released", [True, False], ids=["known", "unknown"])
def test_of_equal_releases_the_lowest_record_is_waited_on(
    keys: Keys, bound: None, program: programs.Program, released: bool
) -> None:
    """The same record for both programs, whether the subscriptions share a known release or none is known."""
    records = [program.shared(keys, found=None if released else UNKNOWN) for _ in range(3)]
    _settings(keys, "subscription")
    session, now = program.session(keys), keys.hub.clock()
    later = now + timedelta(hours=1)
    if released:
        for record in records:
            _exhausted(keys, record, session, now, later)
    until = later if released else now + limits.PROBE
    assert _decide(keys, session, now) == Order("subscription", SHARED, min(records), until)


@programs.both
def test_a_used_up_subscription_is_waited_on_before_a_blocked_one(
    keys: Keys, bound: None, program: programs.Program
) -> None:
    """`access.HELD`: of two without a known release the session waits on the used-up one, whatever their IDs."""
    first, second = program.shared(keys), program.shared(keys)
    blocked, used = sorted((first, second))
    _settings(keys, "subscription")
    session, now = program.session(keys), keys.hub.clock()
    _limit(keys, blocked, "blocked", session, at=now)
    _exhausted(keys, used, session, now, None)
    assert _decide(keys, session, now) == Order("subscription", SHARED, used, now + limits.PROBE)
    assert _reasons(keys, session) == {blocked: (access.BLOCKED, None), used: (USED_UP, None)}


@programs.both
def test_a_known_release_counts_before_a_next_try_between_the_steps_as_well(
    keys: Keys, bound: None, program: programs.Program
) -> None:
    """The owner's own subscription and the organization's, the setting letting the session cross: it waits on the one
    with the known release and looks again at the next try of the other one; on equal releases on the own one."""
    program.own(keys)
    shared, own = program.shared(keys), program.key(keys.bill.scene.writer.id)
    _settings(keys, "subscription", own_to_dfx=True)
    now = keys.hub.clock()
    later, retry = now + timedelta(hours=1), now + limits.PROBE
    for own_until, shared_until, expected in (
        (None, later, Order("subscription", SHARED, shared, retry)),
        (later, None, Order("subscription", "own", None, retry)),
        (later, later, Order("subscription", "own", None, later)),
        (None, None, Order("subscription", "own", None, retry)),
    ):
        keys.execute("UPDATE hub.access_limit SET ended_at = at")
        session = program.session(keys)
        _exhausted(keys, own, session, now, own_until)
        _exhausted(keys, shared, session, now, shared_until)
        assert _decide(keys, session, now) == expected, (own_until, shared_until)
        release = None if shared_until is None else format_time(shared_until)
        assert _reasons(keys, session) == {shared: (USED_UP, release)}


@programs.both
@pytest.mark.parametrize("own", [True, False], ids=["own", "organization"])
def test_the_state_of_the_whole_subscription_counts_before_a_refusal_of_the_model(
    keys: Keys, bound: None, program: programs.Program, own: bool
) -> None:
    """A subscription that is used up and also refuses the session's model waits for the end of the first alone, and
    an unknown end stays unknown beside the refusal's known one - the owner's own subscription as the organization's,
    in the order and in the log. The refusal decides while the subscription is not used up."""
    if own:
        program.own(keys)
        key, source, named = program.key(keys.bill.scene.writer.id), "own", None
    else:
        key = named = program.shared(keys)
        source = SHARED
    _settings(keys, "subscription")
    now = keys.hub.clock()
    soon, later = now + timedelta(minutes=5), now + timedelta(hours=1)
    cases: list[tuple[list[datetime | None], datetime, tuple[str, str | None]]] = [
        ([soon], soon, (USED_UP, format_time(soon))),
        ([None], now + limits.PROBE, (USED_UP, None)),
        ([], later, (access.REFUSES_MODEL, format_time(later))),
    ]
    for ends, until, logged in cases:
        keys.execute("UPDATE hub.access_limit SET ended_at = at")
        session = program.session(keys)
        _task(keys, session, model_id=program.model)
        _limit(keys, key, "refused_model", session, at=now, until=later, model=program.model)
        for end in ends:
            _exhausted(keys, key, session, now, end)
        assert _decide(keys, session, now) == Order("subscription", source, named, until), ends
        assert _reasons(keys, session) == ({} if own else {key: logged}), ends


@programs.both
def test_an_unknown_reset_beside_a_timed_limit_names_no_release(
    keys: Keys, bound: None, program: programs.Program
) -> None:
    """The reading names a used-up window without a reset, and the hub keeps a limit of an hour besides: the release
    stays unknown (`quotas.subscription_state`), in the order and in the log."""
    record = program.shared(keys, found=UNKNOWN)
    _settings(keys, "subscription")
    session, now = program.session(keys), keys.hub.clock()
    _exhausted(keys, record, session, now, now + timedelta(hours=1))
    assert _decide(keys, session, now) == Order("subscription", SHARED, record, now + limits.PROBE)
    assert _reasons(keys, session) == {record: (USED_UP, None)}


@programs.both
def test_the_work_over_a_pool_of_blocked_subscriptions_grows_with_their_number(
    keys: Keys, bound: None, program: programs.Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every subscription of the organization is blocked: each is logged once, the session gets the time of the next
    try, and a decision reads the candidates a fixed number of times each - three times as many cost at most three
    times the reads, where a search of all of them for each one cost nine times."""
    reads = [0]

    class Counted(access.Candidate):
        def __getattribute__(self, name: str) -> Any:
            if name == "key":
                reads[0] += 1
            return super().__getattribute__(name)

    monkeypatch.setattr(access, "Candidate", Counted)
    _settings(keys, "subscription")
    now = keys.hub.clock()
    records: list[str] = []
    counted: list[int] = []
    for number in (4, 12):
        session = program.session(keys)
        while len(records) < number:
            records.append(program.shared(keys))
            _limit(keys, records[-1], "blocked", session, at=now)
        reads[0] = 0
        assert _decide(keys, session, now) == Order(wait_until=now + limits.PROBE, reason=access.UNAVAILABLE)
        counted.append(reads[0])
        assert [item["key"] for item in _log(keys, session)[-1][8]] == sorted(records)
        assert set(_reasons(keys, session).values()) == {(access.BLOCKED, None)}
    assert 0 < counted[1] <= 3 * counted[0], counted
