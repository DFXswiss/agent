"""U-HUB-models (KONZEPT E-73, ADR-818 section 6): a live session whose order names no access - also one that waits
for the next try of a subscription held for a time nobody knows - is decided again.
Such an order is no placement (`access.applies`), so it has no access key: no limit, no reading and no
observation of an access leads to its session, and before this it kept that order for good. Now the periodic job
looks at every live session without an access, and the occasions of a record and of a reading ask for those of the
organizations the access may serve: a limit whose time has passed, a new version of a record, and a reading that ends
a block each give the session its access again."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, occasions, pending
from agent_hub.models.access import FILE, SHARED, Order
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.pending_support import left
from tests.platform.hub.models.support import Keys, own_record
from tests.platform.hub.models.test_access import (
    LATER,
    OPUS,
    _current,
    _decide,
    _file,
    _further,
    _limit,
    _log,
    _session,
    _settings,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_occasions import _stored
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.models.test_reported import _report
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import window


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _placed(keys: Keys, device: Actor | None = None) -> tuple[str, Order]:
    """A session that runs `OPUS` on `device` whose order a runner carries out, decided now."""
    session = _session(keys, device, model_id=OPUS)
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    return session, order


def _again(keys: Keys, session: str) -> None:
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, [session], _now(keys), trigger=access.REFUSAL, effects=Effects())  # type: ignore[list-item]


def _unserved(keys: Keys, *access_keys: str) -> list[str]:
    with keys.hub.pool.connection() as connection, connection.transaction():
        return [str(found) for found in occasions.unserved(connection, access_keys, keys.hub.config)]


def test_the_periodic_job_gives_a_session_its_access_again_when_a_limit_has_passed(keys: Keys) -> None:
    reader = keys.bill.scene.reader.id
    _settings(keys, "subscription")
    first = _further(keys, reader, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    with keys.hub.pool.connection() as connection:
        assert limits.unserved(connection) is False
    # the runner of its device refuses the subscription for 300 s, which is no release: no access to start on, an
    # order that waits for the next try
    until = _now(keys) + timedelta(seconds=300)
    _limit(keys, first, "runner_refused", session, at=_now(keys), until=until)
    _again(keys, session)
    retry = {"until": format_time(_now(keys) + limits.PROBE), "dfx_choice": False}
    assert _current(keys, session)[:5] == (2, None, None, None, retry)
    with keys.hub.pool.connection() as connection:
        assert limits.unserved(connection) is True
        # the order is no placement: neither the limit nor the access leads to the session
        assert limits.undecided(connection, _now(keys)) == []
        assert limits.sessions_on(connection, [first]) == []
    # the job looks at the session in every pass; while the refusal holds its order stays
    assert occasions.review(keys.hub) == 1
    assert _current(keys, session)[0] == 2
    # the time of the limit has passed: the next pass gives it the subscription again
    keys.hub.clock.advance(300)
    assert occasions.review(keys.hub) == 1
    assert _current(keys, session)[:5] == (3, "subscription", SHARED, first, None)
    assert _log(keys, session)[-1][1] == "timer"
    # a session that ended is not looked at
    _limit(keys, first, "runner_refused", session, at=_now(keys), until=_now(keys) + timedelta(seconds=300))
    _again(keys, session)
    assert _current(keys, session)[:2] == (4, None)
    keys.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", session)
    assert occasions.review(keys.hub) == 0
    with keys.hub.pool.connection() as connection:
        assert limits.unserved(connection) is False


def test_a_new_version_of_a_record_serves_the_sessions_without_an_access_of_its_organizations(keys: Keys) -> None:
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _settings(keys, "subscription")
    first = _further(keys, writer, 20)
    # a session of another owner in the organization: the record's owner is not its owner
    session = _session(keys, model_id=OPUS)
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", reader, session)
    # the provider refused the record's version: blocked until a new version, without a release - no access to start
    # on, an order that waits for the next try
    _limit(keys, first, "blocked", session, identity="1", at=_now(keys) - timedelta(seconds=1))
    retry = _now(keys) + limits.PROBE
    assert _decide(keys, session, _now(keys), applied=True) == Order(wait_until=retry, reason=access.UNAVAILABLE)
    assert _current(keys, session)[:4] == (1, None, None, None)
    # a record released for another organization only is no occasion for the session
    elsewhere = _further(keys, writer, 5, orgs=[new_id()])
    assert session not in _stored(keys, writer, record=UUID(elsewhere))
    assert _current(keys, session)[0] == 1
    # the new login stores a new version: the block ends with it, and the record's write asks for the session
    keys.execute("UPDATE hub.credential SET version = 2 WHERE id = %s", first)
    assert session in _stored(keys, writer, record=UUID(first))
    assert _current(keys, session)[:5] == (2, "subscription", SHARED, first, None)
    assert _log(keys, session)[-1][1] == "release"


def test_a_reading_that_ends_a_block_serves_the_sessions_without_an_access(keys: Keys) -> None:
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _settings(keys, "subscription")

    def snapshot(*entries: Json) -> tuple[str, Json]:
        keys.hub.clock.advance(1)
        return "operator_quota", {"at": format_time(_now(keys)), "subscriptions": list(entries)}

    taken = format_time(_now(keys))
    assert _report(keys, device, snapshot(_file("max-01", 30, fetched_at=taken))) == [("ok", None)]
    holder = _session(keys, device, model_id=OPUS)
    # the provider refused the file: its label is blocked until a reading of it taken after the block
    _limit(keys, limits.operator_key("max-01"), "blocked", holder, at=_now(keys))
    session, order = _placed(keys, device)
    assert order == Order(wait_until=_now(keys) + limits.PROBE, reason=access.UNAVAILABLE)
    settings.unbind()  # the occasion binds the configuration itself
    # a snapshot that reads nothing new (the reading is older than the block) ends nothing: the session is looked at
    # without a lock and keeps its order
    assert _report(keys, device, snapshot(_file("max-01", 30, fetched_at=taken))) == [("ok", None)]
    assert _current(keys, session)[:2] == (1, None)
    # a reading taken after the block ends it - the file was read, so its content works - and the session, which no
    # access key names, gets the file
    keys.hub.clock.advance(1)
    fresh = format_time(_now(keys))
    assert _report(keys, device, snapshot(_file("max-01", 30, fetched_at=fresh))) == [("ok", None)]
    assert _current(keys, session)[:5] == (2, "subscription", FILE, "operator:max-01", None)
    assert _log(keys, session)[-1][1] == "reading"
    # while no live session is without an access a reading leaves nothing to decide
    before = [len(_log(keys, found)) for found in (holder, session)]
    assert _report(keys, device, snapshot(_file("max-01", 30, fetched_at=fresh))) == [("ok", None)]
    assert [len(_log(keys, found)) for found in (holder, session)] == before


def test_a_reading_of_an_own_subscription_asks_for_its_owners_sessions_alone(keys: Keys) -> None:
    """A subscription that serves its owner's own sessions, of either agent program, may serve the owner's sessions
    without an access; one of another member, or one that serves no own sessions, does not."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    session = _session(keys, model_id=OPUS)
    assert _decide(keys, session, _now(keys), applied=True) == Order(reason=access.UNAVAILABLE)
    for owner in (writer, reader):
        for kind in ("claude_subscription", "openai_subscription"):
            _record(keys, owner, kind)
    for program in ("claude", "openai"):
        mine = own_record(keys, writer, program)
        assert _unserved(keys, mine) == [session]
        assert _unserved(keys, own_record(keys, reader, program)) == []
        keys.execute("DELETE FROM hub.subscription_own_use WHERE credential_id = %s", mine)
        assert _unserved(keys, mine) == []


def test_a_reading_of_a_subscription_asks_for_the_sessions_it_may_serve(keys: Keys) -> None:
    meter, writer, reader = keys.bill.meter, keys.bill.scene.writer.id, keys.bill.scene.reader.id
    meter.desk.online(meter.low)
    _settings(keys, "subscription")
    # the only further subscription, refused by the runner of the session's device for a second: nothing to start
    # on, an order without an access that waits for the next try (a subscription used up without a known release is
    # waited on since 2026-12-14 and names its access)
    first = _further(keys, reader, 20, fetched=_now(keys))
    session = _session(keys, model_id=OPUS)
    _limit(keys, first, "runner_refused", session, at=_now(keys), until=_now(keys) + timedelta(seconds=1))
    retry = _now(keys) + limits.PROBE
    assert _decide(keys, session, _now(keys), applied=True) == Order(wait_until=retry, reason=access.UNAVAILABLE)
    # no session is without an access for these keys' owners and organizations
    assert _unserved(keys) == []
    assert _unserved(keys, new_id(), limits.operator_key("max-01")) == []
    # a subscription serves the organizations it is released for
    assert _unserved(keys, first) == [session]
    # token files serve the organizations the verified platform log grants the operator's subscriptions
    _grant_operator_subscriptions(keys)
    assert _unserved(keys, limits.operator_key("max-01")) == [session]
    # the refusal has passed and a reading reaches the hub: the session gets the subscription
    keys.hub.clock.advance(2)
    body = meter.quota_body(reader, window("five_hour", 40, format_time(LATER)), fetched=format_time(_now(keys)))
    settings.unbind()
    assert _report(keys, meter.low, ("quota", {**body, "subscription_id": first})) == [("ok", None)]
    assert _current(keys, session)[:5] == (2, "subscription", SHARED, first, None)
    assert _log(keys, session)[-1][1] == "reading"
    # without a session without an access nothing is asked, whatever the keys
    assert _unserved(keys, first, limits.operator_key("max-01")) == []
    now = _now(keys)
    assert (
        left(keys, lambda connection, effects: pending.accesses(connection, effects, [first], access.READING, now))
        == []
    )
    with keys.hub.pool.connection() as connection:
        assert limits.unserved(connection) is False
