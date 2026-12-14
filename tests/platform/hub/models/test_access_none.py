"""U-HUB-models (2026-12-14): when nothing of a session's family is free the hub orders a wait, spreads the waits of
the sessions over `access.SPREAD` past the release so they do not resume together, and tells the organization's
admins once per outage (`model.access_none`, `agent_hub.notifications.rules.no_access_rule`)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits
from agent_hub.models.access import FILE, Order
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _child, _current, _decide, _files, _session, _settings
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.usage.support import window


SPREAD = access.SPREAD
"""The real bound: the hub suites set it to 0 (`waits_at_the_release` of `tests/platform/hub/conftest.py`)."""


@pytest.fixture(autouse=True)
def spread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(access, "SPREAD", SPREAD)


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _used_up(keys: Keys, release: datetime) -> None:
    """The organization's only subscription: a token file of the scene's device (a platform device, `_platform`) at
    100 % until `release`."""
    used = window("five_hour", 100, format_time(release))
    _files(keys, keys.device, _subscription("herni", "usable", windows=[used], fetched_at=format_time(T0)))


def _platform(keys: Keys) -> None:
    """The scene's device is a platform device, and the platform log grants the organization the operator's files."""
    keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _settings(keys, "subscription")


def _notices(keys: Keys) -> list[tuple[str, str, str]]:
    rows = keys.rows(
        "SELECT recipient_id::text, org_id::text, ref FROM hub.notification WHERE kind = 'model.access_none'"
        " ORDER BY created_at, recipient_id"
    )
    return [(str(recipient), str(org), str(ref)) for recipient, org, ref in rows]


def _admins(keys: Keys) -> list[str]:
    rows = keys.rows(
        "SELECT principal_id::text FROM hub.org_member WHERE org_id = %s AND kind = 'user' AND role = 'admin'"
        " AND removed_seq IS NULL ORDER BY principal_id",
        keys.org,
    )
    return [str(row[0]) for row in rows]


def test_the_offset_of_a_session_is_its_own_and_bounded() -> None:
    sessions = [f"0193002d-0000-7000-8000-{index:012d}" for index in range(200)]
    offsets = [access.offset(session) for session in sessions]
    assert all(timedelta(0) <= found <= access.SPREAD for found in offsets)
    assert len(set(offsets)) == len(offsets)
    assert access.offset(sessions[0]) == offsets[0]  # the same session, the same offset
    order = Order("subscription", FILE, "operator:herni", T0)
    assert access.spread(sessions[0], order) == Order("subscription", FILE, "operator:herni", T0 + offsets[0])
    assert access.spread(sessions[0], Order("subscription", FILE, "operator:herni")) == Order(
        "subscription", FILE, "operator:herni"
    )


def test_many_sessions_on_one_used_up_access_resume_spread_after_its_release(keys: Keys) -> None:
    _platform(keys)
    release = T0 + timedelta(hours=1)
    _used_up(keys, release)
    parent = _session(keys, keys.device)
    sessions = [parent, *(_child(keys, parent, keys.device) for _ in range(9))]
    waits = []
    for session in sessions:
        order = _decide(keys, session, T0, trigger=access.CHILD if session != parent else access.START)
        assert order is not None
        assert order.wait_until is not None
        assert release <= order.wait_until <= release + access.SPREAD
        waits.append(order.wait_until)
    assert len(set(waits)) == len(waits)
    # the candidates of the log keep the true release
    log = keys.rows("SELECT candidates FROM hub.access_decision WHERE session_id = %s", parent)
    assert log[-1][0][0]["until"] == format_time(release)
    # decided again, the session keeps its time: the order stays as it is
    seq = _current(keys, parent)[0]
    _decide(keys, parent, T0 + timedelta(minutes=5), again=True)
    assert _current(keys, parent)[0] == seq


def test_a_time_of_the_next_try_is_spread_and_stands_when_decided_again(keys: Keys) -> None:
    """A subscription used up without a known release: the time of the next try is spread like a release, and a
    decision made again within it keeps the order (the offset is taken off before `recheck` compares)."""
    _platform(keys)
    used = window("five_hour", 100, None)
    _files(keys, keys.device, _subscription("herni", "usable", windows=[used], fetched_at=format_time(T0)))
    session = _session(keys, keys.device)
    order = _decide(keys, session, T0, applied=True)
    retry = T0 + limits.PROBE + access.offset(session)
    assert order == Order("subscription", FILE, "operator:herni", retry)
    seq = _current(keys, session)[0]
    assert _decide(keys, session, T0 + timedelta(minutes=5), again=True) == order
    assert _current(keys, session)[0] == seq


def test_the_admins_are_told_once_per_outage(keys: Keys) -> None:
    _platform(keys)
    release = T0 + timedelta(hours=1)
    _used_up(keys, release)
    admins = _admins(keys)
    assert admins
    parent = _session(keys, keys.device)
    for session in [parent, *(_child(keys, parent, keys.device) for _ in range(5))]:
        _decide(keys, session, T0, trigger=access.CHILD if session != parent else access.START)
    # many waiting sessions of one outage: one row per admin, with the true release
    first = [(admin, keys.org, format_time(release)) for admin in admins]
    assert _notices(keys) == first
    # still the same outage (its release has not passed), also when the rows were read
    keys.execute("UPDATE hub.notification SET read_at = created_at WHERE kind = 'model.access_none'")
    _decide(keys, _session(keys, keys.device), release - timedelta(minutes=1))
    assert _notices(keys) == first
    # the release passed and a new outage starts: told again, with its release
    later = release + timedelta(hours=5)
    _used_up(keys, later)
    _decide(keys, _session(keys, keys.device), release + timedelta(minutes=1))
    assert _notices(keys) == [*first, *[(admin, keys.org, format_time(later)) for admin in admins]]
    # a session with an access tells nobody
    _used_up(keys, T0)
    _decide(keys, _session(keys, keys.device), later + timedelta(minutes=1))
    assert len(_notices(keys)) == 2 * len(admins)
