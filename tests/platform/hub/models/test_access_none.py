"""U-HUB-models (2026-12-14): when nothing of a session's family is free the hub orders a wait, spreads the waits of
the sessions over `access.SPREAD` past the release so they do not resume together, and - when every subscription of
the organization is used up as a whole (`access.org_outage`) - tells the organization's admins once per outage
(`model.access_none`, `agent_hub.notifications.rules.no_access_rule`)."""

from __future__ import annotations

import threading
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.features import Switches
from agent_hub.models import access, limits, occasions, pending, quotas
from agent_hub.models.access import FILE, READING, Order, Outage
from agent_hub.notifications import rules
from agent_hub.notifications import signals as notification_signals
from agent_hub.notifications.rules import Notification
from agent_hub.orgs.logs import platform_state
from agent_hub.push import sender
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import summary
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.models.candidate_support import PROGRAM, ended, pin
from tests.platform.hub.models.pending_support import left
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    FABLE,
    LATER,
    T0,
    _child,
    _current,
    _decide,
    _file,
    _files,
    _further,
    _limit,
    _session,
    _settings,
    _task,
    org_further,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_logs_kept import _read
from tests.platform.hub.models.test_org_program_records import _announce
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions, _subscription
from tests.platform.hub.usage.support import window

PROGRAMS = ("claude_subscription", PROGRAM)
"""The kinds of a subscription of an organization: the first and the second agent program's."""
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


def _held(
    keys: Keys, program: str, used: float | None = None, *, windows: list[Any] | None = None, forged: bool = False
) -> str:
    """A subscription of the organization of either program with a reading: one a member released for it, or one of the
    second program it holds (the first of them its primary record); `forged`: the hub does not verify it."""
    scene = keys.bill.scene
    if program != PROGRAM:
        return _further(keys, scene.writer.id, used, windows=windows, forged=forged)
    held = keys.rows("SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary", keys.org, program)
    author = scene.reader if forged else scene.admin
    return org_further(keys, author, used, program, primary=not held, windows=windows)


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


def _notices(keys: Keys) -> list[tuple[str, str, str | None]]:
    rows = keys.rows(
        "SELECT recipient_id::text, org_id::text, ref FROM hub.notification WHERE kind = 'model.access_none'"
        " ORDER BY created_at, recipient_id"
    )
    return [(str(recipient), str(org), ref) for recipient, org, ref in rows]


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
    # decided again over several times of the next try: still one
    for tries in range(1, 4):
        _decide(keys, parent, T0 + tries * (limits.PROBE + timedelta(minutes=1)), again=True)
    assert _notices(keys) == first
    # still the same outage, also when the rows were read and after its release passed: only an order on one of the
    # organization's subscriptions without a wait ends it
    keys.execute("UPDATE hub.notification SET read_at = created_at WHERE kind = 'model.access_none'")
    later = release + timedelta(hours=5)
    _used_up(keys, later)
    _decide(keys, _session(keys, keys.device), release + timedelta(minutes=1))
    assert _notices(keys) == first
    # a session runs on the organization's subscription again: the outage has ended, and the next one is told
    _used_up(keys, T0)
    free = _decide(keys, _session(keys, keys.device), later + timedelta(minutes=1))
    assert free == Order("subscription", FILE, "operator:herni")
    assert _notices(keys) == first
    last = later + timedelta(hours=5)
    _used_up(keys, last)
    _decide(keys, _session(keys, keys.device), later + timedelta(minutes=2))
    assert _notices(keys) == [*first, *[(admin, keys.org, format_time(last)) for admin in admins]]


def test_an_unknown_release_is_told_once_and_never_as_a_time(keys: Keys) -> None:
    """2026-12-14, Review 1: the time of the next try is no end of an outage - a subscription used up for a time nobody
    knows is told once, without a release, however many tries pass."""
    _platform(keys)
    used = window("five_hour", 100, None)
    _files(keys, keys.device, _subscription("herni", "usable", windows=[used], fetched_at=format_time(T0)))
    session = _session(keys, keys.device)
    for tries in range(4):
        at = T0 + tries * (limits.PROBE + timedelta(minutes=1))
        assert _decide(keys, session, at, again=tries > 0) is not None
        assert _current(keys, session)[0] == tries + 1  # a new time of the next try each time
        _decide(keys, _session(keys, keys.device), at)
    assert _notices(keys) == [(admin, keys.org, None) for admin in _admins(keys)]


def test_a_wait_that_is_no_outage_of_the_organization_tells_nobody(keys: Keys) -> None:
    """The notice concerns the organization's subscriptions, never one session's walk: a member's own subscription
    used up while the organization's are free, a task that read production logs while they are free, and an
    organization without any subscription for the session tell nobody; its subscriptions used up tell once."""
    _platform(keys)
    _used_up(keys, T0)  # its reset has passed at every time below: free
    # a task that read production logs, the organization's subscription free: it runs there
    logs = _session(keys, keys.device)
    _read(keys, logs, "ok")
    assert _decide(keys, logs, T0 + timedelta(minutes=1)) == Order("subscription", FILE, "operator:herni")
    # the member's own subscription used up: the session waits on it, the organization's subscription is free
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 100, %s, NULL, %s, %s)",
        writer,
        T0 + timedelta(hours=1),
        T0,
        keys.device.id,
    )
    session = _session(keys, keys.device)
    own = _decide(keys, session, T0 + timedelta(minutes=1))
    assert own is not None
    assert own.wait_until is not None
    assert (own.kind, own.source) == ("subscription", "own")
    assert own.wait_until - access.offset(session) == T0 + timedelta(hours=1)
    assert _notices(keys) == []
    # the organization's subscription used up: one notice
    _used_up(keys, T0 + timedelta(hours=2))
    _decide(keys, _session(keys, keys.device), T0 + timedelta(minutes=2))
    assert _notices(keys) == [(admin, keys.org, format_time(T0 + timedelta(hours=2))) for admin in _admins(keys)]


def test_a_deferred_subscription_is_no_outage(keys: Keys) -> None:
    """Review 1 at 5445fcf: a start whose only subscription is deferred waits for the end of the deferral - the
    subscription is usable, so nobody is told."""
    _platform(keys)
    _files(keys, keys.device, _file("herni", 5))
    session = _session(keys, keys.device)
    _limit(keys, limits.operator_key("herni"), "deferred", session, until=T0 + limits.DEFER)
    order = _decide(keys, session, T0)
    assert order is not None
    assert order.wait_until is not None
    assert _notices(keys) == []


def test_a_used_up_week_of_one_model_is_no_outage(keys: Keys) -> None:
    """Review 1 at 5445fcf: one file free as a whole (10 % of its five hours) whose week of Fable is used up - a Fable
    session waits, a session of another model runs on it, again and again: nobody is told, because the organization's
    subscription is usable."""
    _platform(keys)
    windows = [window("five_hour", 10, format_time(LATER)), window("weekly:Fable", 100, format_time(LATER))]
    _files(keys, keys.device, _subscription("herni", "usable", windows=windows, fetched_at=format_time(T0)))
    for minutes in range(0, 60, 10):
        fable = _session(keys, keys.device)
        _task(keys, fable, model_id=FABLE)
        waits = _decide(keys, fable, T0 + timedelta(minutes=minutes))
        assert waits is not None
        assert waits.wait_until is not None
        assert _decide(keys, _session(keys, keys.device), T0 + timedelta(minutes=minutes + 1)) == Order(
            "subscription", FILE, "operator:herni"
        )
    assert _notices(keys) == []


@pytest.mark.parametrize("program", PROGRAMS)
def test_the_state_of_the_organizations_subscriptions_as_a_whole(keys: Keys, program: str) -> None:
    """`org_outage`: every further subscription and token file of the organization used up as a whole or exhausted or
    blocked by a limit the hub keeps; the earliest release when every one has a known release, else none -
    whichever agent program they are of."""
    session = _session(keys)
    _announce(keys, keys.device)

    def outage(granted: bool = False) -> Outage | None:
        with keys.hub.pool.connection() as connection:
            platform = platform_state(connection, keys.hub.config.platform_root_key) if granted else None
            return access.org_outage(connection, UUID(keys.org), T0, platform)

    assert outage() is None  # no subscription at all
    held = [_held(keys, program, 100, forged=True)]  # the hub's verdict does not verify it: none of the organization's
    assert outage() is None
    first = _held(keys, program, 100)  # used up until LATER
    assert outage() == Outage(LATER)
    second = _held(keys, program, 5)
    assert outage() is None  # one is free
    # a deferral, a refused model and a refusal of a runner are no outage
    for kind in ("deferred", "refused_model", "runner_refused"):
        _limit(keys, second, kind, session, until=LATER, model=FABLE if kind == "refused_model" else None)
    assert outage() is None
    # exhausted by the hub: the earliest of both releases; the later of window and limit for one subscription
    _limit(keys, second, "exhausted", session, until=T0 + timedelta(hours=1))
    assert outage() == Outage(T0 + timedelta(hours=1))
    _limit(keys, first, "exhausted", session, until=LATER + timedelta(hours=1))
    _limit(keys, second, "exhausted", session, until=LATER + timedelta(hours=2))
    assert outage() == Outage(LATER + timedelta(hours=1))
    # a limit without an end, a block, or a window without a known reset: no known release
    unknown = _held(keys, program, windows=[window("seven_day", 100, None)])
    _limit(keys, unknown, "exhausted", session, until=LATER)
    assert outage() == Outage(None)
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", T0, unknown)
    assert outage() == Outage(None)  # the window alone
    ended(keys, program, UUID(unknown))
    _limit(keys, second, "blocked", session)
    assert outage() == Outage(None)
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE kind = 'blocked'", T0)
    _limit(keys, second, "exhausted", session)
    assert outage() == Outage(None)
    for record in (*held, first, second):
        ended(keys, program, UUID(record))
    assert outage() is None
    # the token files the organization is granted: a file its device cannot read is none
    keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _files(keys, keys.device, _file("ignored", state="ignored"))
    assert (outage(), outage(granted=True)) == (None, None)
    _files(keys, keys.device, _file("ignored", state="ignored"), _file("used", 100))
    assert outage(granted=True) == Outage(LATER)
    _limit(keys, limits.operator_key("blocked"), "blocked", session)
    _files(keys, keys.device, _file("used", 100), _file("blocked", 5), _file("unknown", state="exhausted"))
    assert outage(granted=True) == Outage(None)
    for state in ("usable", "deferred"):
        _files(keys, keys.device, _file("used", 100), _file("free", 5, state))
        assert outage(granted=True) is None


@pytest.mark.parametrize("family_key", [False, True])
def test_one_outage_over_the_subscriptions_of_both_programs(keys: Keys, family_key: bool) -> None:
    """The organization is in an outage only when every subscription of either agent program is used up, with the
    earliest true release of all; a limit of the primary record of the second program counts under its ID and under the
    family's key of the organization alike. A further record of the second program no device of the organization opens
    serves nobody, and neither does one while the switch `multi_agent` is off: neither hides nor makes an outage."""
    session = _session(keys)

    def outage() -> Outage | None:
        with keys.hub.pool.connection() as connection:
            return access.org_outage(connection, UUID(keys.org), T0, None)

    _held(keys, "claude_subscription", 100)
    primary = _held(keys, PROGRAM, 5)
    assert outage() is None  # the second program's is free
    release = T0 + timedelta(hours=1)
    key = limits.own_key(UUID(keys.org), "openai") if family_key else primary
    _limit(keys, key, "exhausted", session, until=release)
    assert outage() == Outage(release)
    _held(keys, PROGRAM, 5)
    assert outage() == Outage(release)  # no device opens the free one
    _announce(keys, keys.device)
    assert outage() is None
    settings.bind(replace(keys.hub.config, features=Switches("stg")))
    assert outage() == Outage(LATER)  # the first program's alone


@pytest.mark.parametrize("program", PROGRAMS)
def test_the_outage_of_an_organization_with_one_program_alone_is_told_once_and_ends(keys: Keys, program: str) -> None:
    """An organization that holds subscriptions of one agent program only: its admins are told once, whichever program
    it is; the next order on it without a wait ends the outage, so the next one is told again."""
    _settings(keys, "subscription")
    record = _held(keys, program, 5)

    def decided(at: datetime) -> Order | None:
        session = _session(keys)
        if program == PROGRAM:
            pin(keys, session)
        return _decide(keys, session, at)

    def exhausted(at: datetime, until: datetime) -> None:
        _limit(keys, record, "exhausted", _session(keys), at=at, until=until)

    release = T0 + timedelta(hours=1)
    exhausted(T0 - timedelta(minutes=1), release)
    told = [(admin, keys.org, format_time(release)) for admin in _admins(keys)]
    for minutes in range(3):
        order = decided(T0 + timedelta(minutes=minutes))
        assert order is not None
        assert (order.key, order.wait_until is None) == (record, False)
        assert _notices(keys) == told
    served = release + timedelta(minutes=5)
    assert decided(served) == Order("subscription", access.SHARED, record)
    again = served + timedelta(hours=2)
    exhausted(served + timedelta(minutes=1), again)
    assert decided(served + timedelta(minutes=2)) is not None
    assert _notices(keys) == [*told, *[(admin, keys.org, format_time(again)) for admin in _admins(keys)]]


def test_a_further_subscription_used_up_without_a_known_reset_is_one_state_everywhere(keys: Keys) -> None:
    """Review 1 at c93031a: a further subscription whose five hours read 100 % without a reset is used up for an
    unknown time for the decision, "My subscriptions" and the state of the organization alike - no session gets an
    order on it without a wait while the organization is in an outage, and the admins are told once."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    open_ended = [window("five_hour", 100, None)]
    record = _further(keys, writer, windows=open_ended)
    assert quotas.further_usage(open_ended, T0, None) == {"usable": False, "binding": "five_hour", "release": None}
    with keys.hub.pool.connection() as connection:
        assert access.org_outage(connection, UUID(keys.org), T0, None) == Outage(None)
    parent = _session(keys)
    for minutes in range(0, 60, 20):
        at = T0 + timedelta(minutes=minutes)
        # a main session waits on it, a child waits with no access to start on
        for session, trigger, key in (
            (_session(keys), access.START, record),
            (_child(keys, parent), access.CHILD, None),
        ):
            order = _decide(keys, session, at, trigger=trigger)
            assert order is not None
            assert order.wait_until is not None  # never an order without a wait on it
            assert order.key == key
    assert _notices(keys) == [(admin, keys.org, None) for admin in _admins(keys)]


def test_the_periodic_job_frees_the_sessions_of_one_release_at_their_own_times(keys: Keys) -> None:
    """Review 2 at 1429e0b: the periodic job looks at every session on a subscription of the organization and every
    session without an access in each pass; right after the release it found the subscription free for all of them
    at once. A session whose own offset has not passed keeps its waiting order, so the job frees each at its own
    time, in the order of their offsets."""
    _platform(keys)
    now = keys.hub.clock()
    release = now + timedelta(hours=1)
    _used_up(keys, release)
    parent = _session(keys, keys.device)
    mains = [_session(keys, keys.device) for _ in range(3)]
    for session in mains:
        assert _decide(keys, session, now, applied=True) is not None
    children = [_child(keys, parent, keys.device) for _ in range(3)]
    for child in children:
        assert _decide(keys, child, now, applied=True, trigger=access.CHILD) is not None
    sessions = [*mains, *children]
    keys.hub.clock.advance((release - now).total_seconds())
    freed: list[str] = []
    for _ in range(0, int(SPREAD.total_seconds()) + 10, 5):
        occasions.review(keys.hub)
        elapsed = keys.hub.clock() - release
        free = [session for session in sessions if _current(keys, session)[4] is None]
        assert sorted(free) == sorted(session for session in sessions if access.offset(session) <= elapsed)
        # sessions freed within one step of 5 s are ordered by their offsets as well (Review 1 at f23a538)
        freed += sorted((session for session in free if session not in freed), key=access.offset)
        keys.hub.clock.advance(5)
    assert freed == sorted(sessions, key=access.offset)


def test_the_notice_of_a_placement_and_of_a_new_child_is_published(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at 1429e0b: the decision of a placement (`START`) and of a new child (`CHILD`) gets no list of rows;
    its notice goes out after the commit as a `notification` frame and a push all the same."""
    published: list[Notification] = []
    pushed: list[Notification] = []
    original = rules.publish_rows

    def publish_rows(rows: Iterable[Notification], pool: Any) -> None:
        found = list(rows)
        published.extend(found)
        original(found, pool)

    monkeypatch.setattr(rules, "publish_rows", publish_rows)
    monkeypatch.setattr(sender, "deliver", pushed.extend)
    monkeypatch.setitem(notification_signals._context, "hub", keys.hub)
    _platform(keys)
    _used_up(keys, LATER)
    parent = _session(keys, keys.device)
    admins = _admins(keys)
    for session, trigger in ((parent, access.START), (_child(keys, parent, keys.device), access.CHILD)):
        keys.execute("DELETE FROM hub.notification WHERE kind = 'model.access_none'")
        published.clear()
        pushed.clear()
        effects = Effects()
        with keys.hub.pool.connection() as connection, connection.transaction():
            access.decide_placed(connection, session, T0, trigger=trigger, effects=effects)
        assert published == []  # nothing before the commit
        effects.flush()
        notification_signals.wait()
        assert sorted(str(row.recipient_id) for row in published) == admins, trigger
        assert [row.kind for row in pushed] == [rules.MODEL_ACCESS_NONE] * len(admins)
        assert published[0].frame()["detail"] == {"until": format_time(LATER)}


def test_an_own_subscription_used_up_for_an_unknown_time_and_blocked_is_no_access(keys: Keys) -> None:
    """ADR-818 amendment 2026-12-16: the owner's own subscription, used up for a time nobody knows and refused by its
    provider besides, is no access for any session - a new main session, a new child and a child decided again get
    no access, never a start or a wait on a record whose current version its provider refused. The incident of
    2026-12-16: three review children waited on and then started on such a record, and each failed with `401`."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    _settings(keys, "subscription")
    keys.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, true, %s, %s)",
        writer,
        T0,
        keys.device.id,
        T0,
    )
    parent = _session(keys)
    _limit(keys, limits.own_key(writer), "blocked", parent)
    main = _decide(keys, parent, T0)
    assert main == Order(reason=access.UNAVAILABLE)
    child = _child(keys, parent)
    order = _decide(keys, child, T0, trigger=access.CHILD)
    assert order == Order(reason=access.UNAVAILABLE)
    # the child decided again, after the time the record would have been tried again: still no access
    later = T0 + limits.PROBE + timedelta(minutes=5)
    assert _decide(keys, child, later, again=True) == Order(reason=access.UNAVAILABLE)


def test_an_organization_without_subscriptions_for_the_session_has_no_outage(keys: Keys) -> None:
    """The own subscription used up and the organization has no subscription at all: the session waits, nobody is
    told - there is no subscription of the organization that could be usable again."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription", own_to_dfx=True)
    _record(keys, writer, "claude_subscription")
    keys.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, 'five_hour', 100, %s, NULL, %s, %s)",
        writer,
        T0 + timedelta(hours=1),
        T0,
        keys.device.id,
    )
    session = _session(keys)
    order = _decide(keys, session, T0)
    assert order is not None
    assert order.wait_until == T0 + timedelta(hours=1) + access.offset(session)
    assert _notices(keys) == []


def test_a_sample_stored_before_the_rule_gives_the_same_figure_as_a_new_one() -> None:
    """2026-12-15, Review 2 (REVIEW.md, a new formula and old data): a sample stored before a whole window at 100 %
    counted as used up holds the state `usable` - for a record in `hub.subscription_sample` (`history.record_reading`)
    and for a token file in `hub.operator_sample` (`history.record_operator`). The figure "net free" of such a sample is
    0 % under the old and the new state alike, so the course of "My subscriptions" shows the same; no stored sample
    is rewritten (E-66)."""
    full = [window("five_hour", 100, None)]
    now = summary.ms_of(T0)
    reading = summary.reading_of({"fetched_at": format_time(T0), "unreadable": False, "windows": full})
    old_state = {"usable": True, "binding": "five_hour", "release": None}
    new_state = quotas.subscription_usage(full, T0)
    assert new_state["usable"] is False
    entry = {
        "name": "herni",
        "state": "usable",
        "readable": True,
        "windows": full,
        "limited_at": None,
        "until": None,
        "fetched_at": format_time(T0),
    }
    old_file = summary.file_row(quotas.operator_entry(entry, T0))
    new_file = summary.file_row(quotas.operator_entry(quotas.used_up_file(entry, T0), T0))
    assert new_file.usage is not None
    assert new_file.usage.state == "exhausted"
    old_record = replace(old_file, reading=reading, usage=summary.usage_of(old_state), fable_usage=None)
    new_record = replace(old_file, reading=reading, usage=summary.usage_of(new_state), fable_usage=None)
    for old, new in ((old_record, new_record), (old_file, new_file)):
        assert summary.part_free(old, now) == summary.part_free(new, now) == 0.0


def test_a_file_on_two_devices_is_judged_by_its_newest_reading(keys: Keys) -> None:
    """2026-12-15, Review 2: a token file on two platform devices is one subscription, judged by its newest reading
    as the decision judges it - an older snapshot of the other device that still reads it free is no subscription
    that serves."""
    _platform(keys)
    keys.bill.platform(keys.issuer)
    release = T0 + timedelta(hours=1)
    used = window("five_hour", 100, format_time(release))
    older = window("five_hour", 95, format_time(release))
    _files(keys, keys.device, _subscription("herni", "usable", windows=[used], fetched_at=format_time(T0)))
    stale = format_time(T0 - timedelta(minutes=10))
    _files(keys, keys.issuer, _subscription("herni", "usable", windows=[older], fetched_at=stale))
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        assert access.org_outage(connection, UUID(keys.org), T0, platform) == Outage(release)
    order = _decide(keys, _session(keys, keys.device), T0)
    assert order is not None
    assert order.wait_until is not None
    assert _notices(keys) == [(admin, keys.org, format_time(release)) for admin in _admins(keys)]


def test_an_outage_seen_only_later_is_told_by_the_periodic_job(keys: Keys) -> None:
    """2026-12-15, Review 2 and Review 1 at f23a538: the organization's subscriptions run out only after the session's
    order was made - the other device reports its file used up later. The waiting order stays as it is, so neither a
    reading nor the periodic job decides again for it; the job's check per organization (`occasions.outage`) tells
    the admins all the same, once, however many passes follow."""
    _platform(keys)
    keys.bill.platform(keys.issuer)
    now = keys.hub.clock()
    release = now + timedelta(hours=1)
    _used_up(keys, release)
    _files(keys, keys.issuer, _subscription("max-01", "usable", fetched_at=format_time(now)))
    session = _session(keys, keys.device)
    order = _decide(keys, session, now, applied=True)
    assert order is not None
    assert order.wait_until is not None
    assert _notices(keys) == []  # the organization's other file is free: no outage
    seq = _current(keys, session)[0]
    full = window("five_hour", 100, format_time(release))
    _files(keys, keys.issuer, _subscription("max-01", "usable", windows=[full], fetched_at=format_time(now)))
    read = keys.hub.clock()
    left(keys, lambda connection, effects: pending.accesses(connection, effects, ["operator:max-01"], READING, read))
    for _ in range(3):
        occasions.review(keys.hub)
        keys.hub.clock.advance(60)
    assert _current(keys, session)[0] == seq  # the order stays as it is
    assert _notices(keys) == [(admin, keys.org, format_time(release)) for admin in _admins(keys)]


def test_a_decision_and_the_periodic_check_side_by_side_tell_once(keys: Keys) -> None:
    """Review 1 at 1e4377c: a decision that writes the notice and the periodic job's check run in two transactions at
    once - the check waits for the decision's lock of the organization (`rules.NOTICE_LOCK`) and then finds its row:
    one row per admin."""
    _platform(keys)
    release = keys.hub.clock() + timedelta(hours=1)
    _used_up(keys, release)
    assert _decide(keys, _session(keys, keys.device), keys.hub.clock(), applied=True) is not None
    keys.execute("DELETE FROM hub.notification WHERE kind = 'model.access_none'")  # test setup only: a new outage
    org = UUID(keys.org)
    verified = access.platform_once(keys.hub.config.platform_root_key)
    second: list[list[Notification]] = []
    with keys.hub.pool.connection() as first, first.transaction():
        assert rules.no_access_rule(first, org, release, keys.hub.clock())

        def check() -> None:
            with keys.hub.pool.connection() as other, other.transaction():
                second.append(occasions.outage(other, org, keys.hub.clock(), verified))

        racing = threading.Thread(target=check)
        racing.start()
        until_waiting(keys.hub.pool, what="the periodic check")  # not a fixed sleep (`lock_waits`)
        assert racing.is_alive()  # it waits for the lock of the organization
    racing.join(timeout=10.0)
    assert not racing.is_alive()
    assert second == [[]]
    assert _notices(keys) == [(admin, keys.org, format_time(release)) for admin in _admins(keys)]


class _Recorded:
    """A connection that records the statements it runs, in their order."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, query: str, *params: Any) -> Any:
        self.statements.append(query)
        return self.connection.execute(query, *params)


def test_the_notice_takes_the_audit_lock_before_the_lock_of_its_organization(keys: Keys) -> None:
    """Review 1 at 4e42050: a decision made again for several sessions in one transaction may reach the notice
    without the lock of the audit chain (a waiting order of the second program's own step walks no `pool`), and a
    placement holds that lock before it reaches the notice. The rule takes the audit lock first, so every
    transaction takes the two in one order and none waits for the other in a cycle; the job's check gets both too."""
    _platform(keys)
    release = keys.hub.clock() + timedelta(hours=1)
    _used_up(keys, release)
    assert _decide(keys, _session(keys, keys.device), keys.hub.clock(), applied=True) is not None
    keys.execute("DELETE FROM hub.notification WHERE kind = 'model.access_none'")  # test setup only: a new outage
    with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        recorded = _Recorded(connection)
        assert rules.no_access_rule(recorded, UUID(keys.org), release, keys.hub.clock())  # type: ignore[arg-type]
        locks = [index for index, query in enumerate(recorded.statements) if "pg_advisory_xact_lock" in query]
        assert len(locks) == 2
        assert recorded.statements[locks[0]].count("%s") == 1  # the audit chain: one key
        assert "hashtext" in recorded.statements[locks[1]]  # then the organization's notice
        held = connection.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
        ).fetchone()
        assert held is not None
        assert held[0] == 2


def test_a_failed_check_of_one_organization_stops_no_other(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 at cdac50d: the pass checks each organization in a short transaction of its own - the check of one
    organization fails (a database error), it is logged, and the next organization is still told."""
    _platform(keys)
    release = keys.hub.clock() + timedelta(hours=1)
    _used_up(keys, release)
    assert _decide(keys, _session(keys, keys.device), keys.hub.clock(), applied=True) is not None
    keys.execute("DELETE FROM hub.notification WHERE kind = 'model.access_none'")  # test setup only: a new outage
    broken = UUID("0193002d-0000-7000-8000-000000000001")
    real = access.org_outage

    def failing(connection: Any, org: UUID, now: datetime, platform: Any) -> Outage | None:
        if org == broken:
            raise RuntimeError("down")
        return real(connection, org, now, platform)

    monkeypatch.setattr(occasions, "waiting_orgs", lambda _connection: [broken, UUID(keys.org)])
    monkeypatch.setattr(access, "org_outage", failing)
    assert occasions.review(keys.hub) >= 0
    assert _notices(keys) == [(admin, keys.org, format_time(release)) for admin in _admins(keys)]


def test_an_organization_whose_admins_were_told_takes_no_lock(keys: Keys) -> None:
    """Review 2 at cdac50d: the periodic job asks every organization with a waiting session in every pass; once its
    admins were told of the outage, the rule takes neither the lock of the audit chain nor the organization's - a look
    without locks holds up no placement."""
    _platform(keys)
    release = keys.hub.clock() + timedelta(hours=1)
    _used_up(keys, release)
    assert _decide(keys, _session(keys, keys.device), keys.hub.clock(), applied=True) is not None
    assert _notices(keys)  # told
    with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        recorded = _Recorded(connection)
        assert rules.no_access_rule(recorded, UUID(keys.org), release, keys.hub.clock()) == []  # type: ignore[arg-type]
        assert not [query for query in recorded.statements if "pg_advisory_xact_lock" in query]
