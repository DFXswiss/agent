"""U-HUB-models (ADR-1882, "Built: the own sessions as a use"): the records a person uses for the own sessions besides
the marked one, for either agent program: which one a session gets, whom they serve and bar, and on which device."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID

import pytest

from agent_hub.device import runner_version
from agent_hub.device.features import MODEL_ACCESS_ORDER, OWN_RECORDS, PROGRAM_PERSONAL
from agent_hub.models import access, limits, occasions
from agent_hub.models.access import FREE, MISSING, REFUSED, SHARED, UNUSABLE, USED_UP, Order, Step
from agent_hub.scheduler import settings
from agent_hub.subscription_kinds import BY_KIND
from agent_hub.subscriptions import shared
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _account,
    _decide,
    _further,
    _limit,
    _own_login,
    _own_offered,
    _session,
    _settings,
)
from tests.platform.kind_cases import each_kind

OWN = Order("subscription", "own")


@pytest.fixture(autouse=True)
def unbound() -> Iterator[None]:
    """`_own_login` binds the settings of the scheduler."""
    yield
    settings.unbind()


def _login(keys: Keys, kind: str, *, marked: bool = True, takes: bool = True) -> str:
    """A session of the writer on the program of `kind`, whose device announced `subscriptions.own` when it `takes`
    them; `marked`: the writer holds a marked record as well."""
    opens = [MODEL_ACCESS_ORDER, PROGRAM_PERSONAL, *([OWN_RECORDS] if takes else [])]
    session, own = _own_login(keys, kind, *opens)
    if not marked:
        keys.execute("DELETE FROM hub.credential WHERE id = %s", own)
    return session


def _own(keys: Keys, kind: str, used: float, *orgs: str) -> str:
    """A further record of the writer that serves the own sessions, and the organizations `orgs`."""
    writer = keys.bill.scene.writer.id
    return _further(keys, writer, used, orgs=[writer, *orgs], kind=kind)


def _marked_key(keys: Keys, kind: str) -> str:
    entry = BY_KIND[kind]
    return limits.own_key(keys.bill.scene.writer.id, None if entry.family == "claude" else entry.family)


@each_kind()
def test_a_further_record_serves_the_own_sessions(keys: Keys, subscription_kind: str) -> None:
    """Without a marked record, in an organization its use does not name, before the organization's better one, and in
    the model picker; for nobody else, and on no device whose runner does not know the use."""
    session = _login(keys, subscription_kind, marked=False)
    pooled = _further(keys, keys.bill.scene.reader.id, 0, kind=subscription_kind)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    assert _own_offered(keys, subscription_kind) == {False}
    own = _own(keys, subscription_kind, 60)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, own)
    assert _own_offered(keys, subscription_kind) == {True}
    # the session of another member runs on the organization's
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", keys.bill.scene.reader.id, session)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", keys.bill.scene.writer.id, session)
    keys.execute("UPDATE hub.device SET features = array_remove(features, %s)", OWN_RECORDS)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    assert _own_offered(keys, subscription_kind) == {False}


@each_kind()
def test_another_persons_record_for_its_own_sessions_serves_nobody_else(keys: Keys, subscription_kind: str) -> None:
    session, reader = _login(keys, subscription_kind, marked=False), keys.bill.scene.reader.id
    _further(keys, reader, 0, orgs=[reader], kind=subscription_kind)
    found = _decide(keys, session, T0)
    assert found is not None
    assert (found.kind, found.key) == (None, None)


@each_kind()
def test_the_marked_record_and_the_others_serve_together(keys: Keys, subscription_kind: str) -> None:
    """A device that does not know the use runs on the marked record as before. Elsewhere a record with a figure comes
    before the marked one without a reading, a running session stays on it, a used-up one gives way, and with all used
    up the session waits for the one that is free again first. The organization's never serves meanwhile."""
    session = _login(keys, subscription_kind, takes=False)
    _further(keys, keys.bill.scene.reader.id, 0, kind=subscription_kind)
    own = _own(keys, subscription_kind, 50)
    assert _decide(keys, session, T0) == OWN
    keys.execute("UPDATE hub.device SET features = array_append(features, %s)", OWN_RECORDS)

    def again() -> Order | None:
        return _decide(keys, session, T0, again=True)

    assert again() == OWN  # it runs on the marked one, which is free
    marked = _marked_key(keys, subscription_kind)
    _limit(keys, marked, "exhausted", session, until=LATER)
    assert again() == Order("subscription", SHARED, own)
    keys.execute("UPDATE hub.access_limit SET ended_at = at WHERE access_key = %s", marked)
    assert again() == Order("subscription", SHARED, own)  # it stays
    better = _own(keys, subscription_kind, 10)
    _limit(keys, own, "exhausted", session, until=LATER)
    assert again() == Order("subscription", SHARED, better)
    for key, hours in ((marked, 3), (better, 2)):
        _limit(keys, key, "exhausted", session, until=T0 + timedelta(hours=hours))
    waits = again()
    assert waits is not None
    assert (waits.source, waits.key, waits.wait_until) == (SHARED, better, T0 + timedelta(hours=2))


@each_kind()
def test_a_blocked_record_of_the_own_sessions_bars_nothing(keys: Keys, subscription_kind: str) -> None:
    session = _login(keys, subscription_kind, marked=False)
    own = _own(keys, subscription_kind, 0)
    pooled = _further(keys, keys.bill.scene.reader.id, 40, kind=subscription_kind)
    _limit(keys, own, "blocked", session, identity="1")
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)


@each_kind()
def test_a_logout_of_any_own_subscription_bars_the_paid_access(keys: Keys, subscription_kind: str) -> None:
    """Of the marked one, and of one whose use names the own sessions; one released to an organization alone bars
    nothing."""
    writer = keys.bill.scene.writer.id

    def barred() -> bool:
        with keys.hub.pool.connection() as connection:
            return access.logged_out(connection, UUID(writer))

    marked = _own_login(keys, subscription_kind, MODEL_ACCESS_ORDER)[1]
    for record in (marked, _own(keys, subscription_kind, 0)):
        assert not barred()
        keys.execute("UPDATE hub.credential SET ended_version = version WHERE id = %s", record)
        assert barred()
        keys.execute("UPDATE hub.credential SET ended_version = NULL WHERE id = %s", record)
    released = _further(keys, writer, 0, kind=subscription_kind)
    keys.execute("UPDATE hub.credential SET ended_version = version WHERE id = %s", released)
    assert not barred()


@each_kind()
@pytest.mark.parametrize("pinned", [True, False])
def test_a_record_of_the_own_sessions_its_owner_logged_out_of_serves_nobody(
    keys: Keys, subscription_kind: str, *, pinned: bool
) -> None:
    """No device reports a logout. The next record of the own sessions serves, or else the organization's; the model
    picker and the placement take it for none as well. A login brings it back. A session of the first program without a
    pin is judged alike: its walk knows of a logout only what the step of the own records says."""
    session, writer = _login(keys, subscription_kind, marked=False), keys.bill.scene.writer.id
    if BY_KIND[subscription_kind].family == "claude" and not pinned:
        session = _session(keys)  # of a task without a pin: the hub never removes one
    out, other = _own(keys, subscription_kind, 0), _own(keys, subscription_kind, 50)
    pooled = _further(keys, keys.bill.scene.reader.id, 70, kind=subscription_kind)

    def serving() -> set[str]:
        with keys.hub.pool.connection() as connection:
            found = access.own_serving(connection, UUID(writer), subscription_kind, platform=None, now=T0)
            return {str(release.id) for release in found}

    assert _decide(keys, session, T0) == Order("subscription", SHARED, out)
    keys.execute("UPDATE hub.credential SET ended_version = version WHERE id = %s", out)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, other)
    assert (serving(), _own_offered(keys, subscription_kind)) == ({other}, {True})
    keys.execute("UPDATE hub.credential SET ended_version = version WHERE id = %s", other)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    assert (serving(), _own_offered(keys, subscription_kind)) == (set(), {False})
    keys.execute("UPDATE hub.credential SET ended_version = NULL WHERE id = %s", out)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, out)


@each_kind()
def test_a_doubled_marked_record_leaves_the_own_sessions_to_the_others(keys: Keys, subscription_kind: str) -> None:
    """The marked record's account already serves an organization (HOT-39), so it is skipped; the other own record
    still comes before the organization's."""
    session = _login(keys, subscription_kind)
    pooled = _further(keys, keys.bill.scene.reader.id, 0, kind=subscription_kind)
    [(marked,)] = keys.rows("SELECT id::text FROM hub.credential WHERE is_primary AND kind = %s", subscription_kind)
    _account(keys, marked, pooled)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, pooled)
    own = _own(keys, subscription_kind, 70)
    assert _decide(keys, session, T0) == Order("subscription", SHARED, own)


@each_kind()
def test_a_record_of_the_own_sessions_never_doubles_the_marked_one(keys: Keys, subscription_kind: str) -> None:
    """The owner's own ID in the use names no organization, so the same account there makes the marked record no
    duplicate."""
    session, own = _login(keys, subscription_kind, takes=False), _own(keys, subscription_kind, 0)
    [(marked,)] = keys.rows("SELECT id::text FROM hub.credential WHERE is_primary AND kind = %s", subscription_kind)
    _account(keys, marked, own)
    assert _decide(keys, session, T0) == OWN


@each_kind()
def test_a_record_of_the_own_sessions_is_an_occasion_of_its_owners_sessions(keys: Keys, subscription_kind: str) -> None:
    """A session without any access is asked again with a reading of such a record, wherever it runs."""
    session = _login(keys, subscription_kind, marked=False)
    _settings(keys, "subscription")
    found = _decide(keys, session, T0, applied=True)
    assert found is not None
    assert found.kind is None
    own, reader = _own(keys, subscription_kind, 0), keys.bill.scene.reader.id
    other = _further(keys, reader, 0, orgs=[reader], kind=subscription_kind)
    with keys.hub.pool.connection() as connection:
        assert [str(item) for item in occasions.unserved(connection, [own], keys.hub.config)] == [session]
        assert occasions.unserved(connection, [other], keys.hub.config) == []


def older_executor(keys: Keys, device: Any) -> None:
    """`device` is an active executor of the central relay whose runner does not know the use."""
    keys.bill.platform(device)
    keys.execute(
        "UPDATE hub.device SET features = %s, runner_version = %s, certified_seq = 1 WHERE id = %s",
        [shared.RELAY_EXECUTOR],
        runner_version.MINIMUM,
        device.id,
    )
    keys.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 2, %s, %s)",
        *(device.id, bytes(64), T0),
    )


def test_every_relay_executor_must_know_the_use(keys: Keys) -> None:
    """A platform device whose sessions the central relay serves takes such a record only while no active executor of
    the relay lacks `subscriptions.own`."""
    device, executor = keys.bill.platform(keys.device), keys.issuer
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [OWN_RECORDS, shared.RELAY_RUNNER], device.id)

    def takes() -> bool:
        with keys.hub.pool.connection() as connection:
            return shared.takes_own(connection, [UUID(device.id)]) == {device.id}

    assert takes()
    older_executor(keys, executor)
    assert not takes()
    keys.execute("UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", OWN_RECORDS, executor.id)
    assert takes()


def test_which_own_subscription_comes_first() -> None:
    """`best_own` over the steps alone."""
    first, second = Step(FREE, free=0.4), Step(FREE, SHARED, "b", free=0.6)
    assert access.best_own(first, second) is second
    assert access.best_own(second, first) is second
    assert access.best_own(Step(FREE, free=0.6), second).key is None  # a tie goes to the marked one
    assert access.best_own(first, replace(second, placements=1)) is first  # 0.6 / 2 against 0.4
    assert access.best_own(first, replace(second, close=True)) is first
    assert access.best_own(first, second, on_marked=True) is first
    lower = Step(FREE, SHARED, "b", free=0.1)
    assert access.best_own(first, lower, keep="b") is lower
    assert access.best_own(first, lower, keep="c") is first
    soon, late = Step(USED_UP, SHARED, "b", until=T0), Step(USED_UP, until=LATER)
    assert access.best_own(late, soon) is soon
    # no known release: the session waits on the other one and looks again at the next try, as with one the device
    # cannot open now
    for other in (Step(USED_UP, SHARED, "b", until=T0, probe=True), Step(UNUSABLE, until=T0)):
        assert access.best_own(late, other) == replace(late, again=T0)
    order = [Step(state) for state in (FREE, USED_UP, UNUSABLE, REFUSED, MISSING)]
    for better, worse in pairwise(order):
        assert access.best_own(better, worse) is better
        assert access.best_own(worse, better) is better
