"""U-HUB-models (KONZEPT E-73, ADR-818 section 4): [E-73](docs/platform/KONZEPT.md#e-73) decides at every selection of a
subscription - a main session, a child session such as a review, a retry, the end of a wait - across the owner's own
subscription, the organization's further subscriptions and those of the operator's pool. No owner, parent, current
access or source outweighs a higher rank; ties go by placements, then key; a subscription without a reading never
outranks a measured one; refused, login-required and used-up ones never compete. Authorization, the crossing rules,
the pinned combination and the catalog stay as they are, and a running session is never moved for a higher rank.

The model picker (`GET /v1/orgs/{org}/models`, ADR-641 section 4) judges the same subscriptions by the same rules and
names the same states for both agent programs: the caller's own one, those of the organization and the crossing rules
between them."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.models import access, assigned, limits
from agent_hub.models.access import SHARED, Order
from agent_hub.orgs import logs
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.scheduler.settings import AccessSettings
from agent_hub.subscriptions import verdict
from tests.platform.hub.events.support import Json
from tests.platform.hub.models import programs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    OPUS,
    _candidates,
    _child,
    _current,
    _decide,
    _further,
    _session,
    _settings,
    _task,
)
from tests.platform.hub.models.test_choice import _access, _models, _quota, _record, _summary
from tests.platform.hub.models.test_occasions import (
    _again,
    _mark,
    _now,
    _wait,
    bound,  # noqa: F401 - the decisions made again need it bound
)
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.orgs.support import new_id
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


def _figure(keys: Keys, session: str, key: str) -> float:
    found = _candidates(keys, session)[key]
    # the log shows the true quota, and beside it the rank the choice compares
    assert found["rank"] == pytest.approx(found["free"] / (1 + found["placements"]))
    return float(found["free"])


def test_the_highest_product_wins_across_own_shared_and_operator(keys: Keys) -> None:
    """80 % x 40 % = 32 % loses to 60 % x 60 % = 36 %, whatever the source; the higher figure always wins."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    reader = keys.bill.scene.reader.id
    _grant_operator_subscriptions(keys, reader)
    _settings(keys, "auto", own_to_dfx=True)
    _own(keys, writer, 20, 60)  # 80 % x 40 % = 32 %
    shared = _shared(keys, 40, 40)  # 60 % x 60 % = 36 %
    now = _now(keys)
    # 70 % x 50 % = 35 %
    pooled = _further(keys, reader, orgs=[], pool=True, windows=_windows(30, 50, now), fetched=now)
    first = _session(keys, device)
    assert _decide(keys, first, _now(keys), applied=True) == Order("subscription", SHARED, shared)
    assert _figure(keys, first, shared) == pytest.approx(36.0)
    assert _figure(keys, first, pooled) == pytest.approx(35.0)
    assert _figure(keys, first, access.OWN_CANDIDATE) == pytest.approx(32.0)
    # the shared one is used further: 35 % for the pool's one now beats it and the own 32 %
    _shared_reading(keys, shared, 50, 40)  # 50 % x 60 % = 30 %
    second = _session(keys, device)
    assert _decide(keys, second, _now(keys), applied=True) == Order("subscription", SHARED, pooled)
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


@programs.both
def test_the_own_and_the_organizations_subscription_compete_by_their_figures(
    keys: Keys, program: programs.Program
) -> None:
    """The one walk of both agent programs (ADR-818 section 2): the own subscription and the organization's compete by
    the figure once the owner's setting or the task's consent lets the session cross, and only then; without an own
    subscription the organization's serves anyway. A running session stays where it is, whatever the figures say."""
    _settings(keys, "auto", own_to_dfx=True)
    shared = program.shared(keys, 40, 40)  # 60 % x 60 % = 36 %
    alone = program.session(keys)
    assert _decide(keys, alone, _now(keys), applied=True) == Order("subscription", SHARED, shared)
    program.own(keys, 20, 60)  # 80 % x 40 % = 32 %
    # the first session has ended: nobody is on the organization's one now
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", alone)
    _wait(keys, 1)
    _shared_reading(keys, shared, 40, 40)
    crossing = program.session(keys)
    assert _decide(keys, crossing, _now(keys), applied=True) == Order("subscription", SHARED, shared)
    assert _figure(keys, crossing, shared) == pytest.approx(36.0)
    assert _figure(keys, crossing, access.OWN_CANDIDATE) == pytest.approx(32.0)
    # the organization's one is used further: the own one has the higher figure now and takes the next session, while
    # the sessions that run keep theirs
    _shared_reading(keys, shared, 50, 40)  # 50 % x 60 % = 30 %
    own = program.session(keys)
    assert _decide(keys, own, _now(keys), applied=True) == Order("subscription", "own")
    _again(keys, crossing, access.READING)
    assert _current(keys, crossing)[1:4] == ("subscription", SHARED, shared)
    _shared_reading(keys, shared, 0, 0)
    _again(keys, own, access.READING)
    assert _current(keys, own)[1:4] == ("subscription", "own", None)
    # without the setting the own one is the only one, however little it has left; the task's consent opens the other
    _settings(keys, "auto")
    barred = program.session(keys)
    assert _decide(keys, barred, _now(keys), applied=True) == Order("subscription", "own")
    assert access.OWN_CANDIDATE not in _candidates(keys, barred)
    consented = program.session(keys)
    _task(keys, consented, model_consent=True)
    assert _decide(keys, consented, _now(keys), applied=True) == Order("subscription", SHARED, shared)
    # the setting withdrawn, a session of an owner with an own subscription leaves the organization's
    _again(keys, crossing, access.SETTING)
    assert _current(keys, crossing)[1:4] == ("subscription", "own", None)


@programs.both
def test_a_used_up_own_subscription_waits_unless_the_session_may_cross(keys: Keys, program: programs.Program) -> None:
    """The own subscription used up: without the setting the session waits on it although the organization's is free,
    with it that one serves. Everything used up, it waits for the earliest release; nothing at all, it gets none."""
    _settings(keys, "subscription")
    writer = keys.bill.scene.writer.id
    session = program.session(keys)
    assert _decide(keys, session, _now(keys)) == program.nothing()
    program.own(keys, 10, 10)
    shared = program.shared(keys, 50, 50)
    _mark(keys, program.key(writer), "exhausted", session, until=_now(keys) + timedelta(hours=2))
    _wait(keys, 1)
    order = _decide(keys, session, _now(keys))
    assert order is not None
    assert (order.kind, order.source, order.key, order.wait_until is None) == ("subscription", "own", None, False)
    _settings(keys, "subscription", own_to_dfx=True)
    assert _decide(keys, session, _now(keys)) == Order("subscription", SHARED, shared)
    _mark(keys, shared, "exhausted", session, until=_now(keys) + timedelta(hours=1))
    _wait(keys, 1)
    order = _decide(keys, session, _now(keys))
    assert order is not None
    assert (order.kind, order.source, order.key, order.wait_until is None) == ("subscription", SHARED, shared, False)


@programs.both
def test_a_subscription_the_organization_owns_serves_only_with_a_record_that_verifies(
    keys: Keys, program: programs.Program
) -> None:
    """The regression of 2026-12-22 and its counterpart, the same for both agent programs: a subscription an
    organization owns (ADR-1892) whose record its admin wrote is a candidate of the organization's sessions by the
    hub's verdict. One a member that is no admin signed, and one a stranger signed in the admin's name, are
    `not_eligible`, however free their readings - also when nothing else is left."""
    scene = keys.bill.scene
    foreign = program.owned(keys, scene.reader, 5)
    forged = program.owned(keys, scene.admin, 5, forged=True)
    owned = program.owned(keys, scene.admin, 60)
    _settings(keys, "subscription")
    session = program.session(keys)
    assert _decide(keys, session, _now(keys)) == Order("subscription", SHARED, owned)
    found = _candidates(keys, session)
    assert (found[owned]["reason"], found[owned]["free"]) == (None, pytest.approx(40.0))
    for refused in (foreign, forged):
        assert (found[refused]["reason"], found[refused]["free"]) == (access.NOT_ELIGIBLE, None)
    program.withdrawn(keys, owned)
    alone = _decide(keys, session, _now(keys))
    assert alone is not None
    assert alone.key is None


@programs.both
def test_a_log_that_is_not_verified_yet_refuses_no_subscription(
    keys: Keys, program: programs.Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart of the hub no signature check is kept, and a membership log the start left out is still to be
    verified (`logs.LaterLogs`). A decision that needs it is asked again (`503 unavailable`), the same for both agent
    programs: the record is never `not_eligible` for that, the running session keeps its order, and once the log is
    verified the record serves as before."""
    config = keys.hub.config
    unkept = AccessSettings(config.platform_root_key, config.model_catalog, config.features, None)
    monkeypatch.setattr(scheduler_settings, "access", lambda: unkept)  # no prepared list: both are judged here
    record = program.owned(keys, keys.bill.scene.admin, 20)
    _settings(keys, "subscription")
    session = program.session(keys)
    serving = Order("subscription", SHARED, record)
    assert _decide(keys, session, _now(keys)) == serving
    stored = keys.rows("SELECT * FROM hub.session_access WHERE session_id = %s", session)
    verdict._SIGNED.clear()
    verdict._NAMED.clear()
    logs.ORG_LOGS.clear()
    fresh = program.session(keys)
    with monkeypatch.context() as patch:
        patch.setattr(logs.LATER, "ask", lambda _orgs: True)
        for asked, again in ((session, True), (fresh, False)):
            with pytest.raises(HubError) as refused:
                _decide(keys, asked, _now(keys), again=again)
            assert (refused.value.code, refused.value.headers) == ("unavailable", {"Retry-After": "1"})
    assert keys.rows("SELECT * FROM hub.session_access WHERE session_id = %s", session) == stored
    assert keys.rows("SELECT count(*) FROM hub.access_decision WHERE session_id = %s", fresh) == [(0,)]
    assert _decide(keys, fresh, _now(keys)) == serving
    assert _candidates(keys, fresh)[record]["reason"] is None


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


@programs.both
def test_a_child_is_not_bound_to_its_parents_lower_subscription(keys: Keys, program: programs.Program) -> None:
    """A review child of a parent that runs on a subscription is chosen for by KONZEPT E-73, not put on its
    parent's; the parent keeps running where it is - no forced interruption."""
    _settings(keys, "subscription")
    parent_on, higher = program.shared(keys, 10, 10), program.shared(keys, 50, 50)  # 81 % and 25 %
    parent = program.session(keys)
    assert _decide(keys, parent, _now(keys), applied=True) == Order("subscription", SHARED, parent_on)
    # the parent's subscription is used further: 81 % becomes 9 %, the other one is the highest now
    _shared_reading(keys, parent_on, 70, 70)
    children = [program.pinned(keys, _child(keys, parent, model_id=OPUS)) for _ in range(3)]
    for child in children:
        assert _decide(keys, child, _now(keys), trigger=access.CHILD, applied=True) == Order(
            "subscription", SHARED, higher
        )
    # the parent decided again keeps its subscription while it stays eligible
    _again(keys, parent, access.READING)
    assert _current(keys, parent)[1:4] == ("subscription", SHARED, parent_on)


@programs.both
def test_concurrent_starts_spread_by_the_figures(keys: Keys, program: programs.Program) -> None:
    """Many concurrent starts never all land on the one with the higher figure until a reading changes it."""
    _settings(keys, "subscription")
    high, low = program.shared(keys, 40, 40), program.shared(keys, 20, 60)  # 36 % and 32 %
    sessions = [program.session(keys, keys.issuer if n % 2 else None) for n in range(6)]
    orders = [
        _decide(keys, session, _now(keys) + timedelta(seconds=n + 1), applied=True)
        for n, session in enumerate(sessions)
    ]
    assert orders == [Order("subscription", SHARED, key) for key in (high, low, high, low, high, low)]
    found = _candidates(keys, sessions[-1])
    assert (found[high]["placements"], found[high]["rank"]) == (3, pytest.approx(9.0))
    assert (found[low]["placements"], found[low]["rank"]) == (2, pytest.approx(32 / 3))


@programs.both
def test_the_sessions_on_the_own_subscription_count_for_it(keys: Keys, program: programs.Program) -> None:
    """Like is compared with like: the orders on the owner's marked subscription name no key, and count for it as those
    on an organization's one count for that one."""
    _settings(keys, "auto", own_to_dfx=True)
    program.own(keys, 0, 10)  # 90 %
    shared = program.shared(keys, 0, 40)  # 60 %
    orders = []
    for _ in range(3):
        _wait(keys, 1)
        session = program.session(keys)
        orders.append(_decide(keys, session, _now(keys), applied=True))
    # 90 against 60, then 45 against 60, then 45 against 30
    own = Order("subscription", "own")
    assert orders == [own, Order("subscription", SHARED, shared), own]
    session = program.session(keys)
    assert _decide(keys, session, _now(keys), applied=True) is not None  # 30 each: the own one stays, by the walk
    assert _current(keys, session)[1:4] == ("subscription", "own", None)


@programs.both
def test_a_start_on_the_only_own_subscription_is_seen_by_the_next_choice(keys: Keys, program: programs.Program) -> None:
    """An own subscription nothing competes with is assigned under the same lock as every other one, so a choice at the
    same moment that does compare it counts that start. Red before: the placement took no lock."""
    _settings(keys, "subscription")
    program.own(keys, 0, 0)
    first = program.session(keys)
    assert _decide(keys, first, _now(keys), applied=True) == Order("subscription", "own")
    session, hub = program.session(keys), keys.hub
    with hub.pool.connection() as connection, connection.transaction():
        order = access.decide(
            connection,
            session,
            _now(keys),
            trigger=access.START,
            catalog=hub.config.model_catalog,
            root_key=hub.config.platform_root_key,
        )
        assert order == Order("subscription", "own")
        held = connection.execute(
            "SELECT objid FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()"
        ).fetchall()
        assert (access.ACCESS_LOCK,) in held
    own = program.key(keys.bill.scene.writer.id)
    with hub.pool.connection() as connection:
        found = assigned.sessions(connection, new_id(), [own], {}, _now(keys))
    assert found[own].count == 2


@programs.both
def test_the_children_of_a_session_count_each_other(keys: Keys, program: programs.Program) -> None:
    """A child is assigned with its registration, before it starts: each of several reviews counts the ones before."""
    _settings(keys, "subscription")
    one, two = sorted([program.shared(keys, 40, 40), program.shared(keys, 40, 40)])
    parent = program.session(keys)
    keys.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", parent)
    orders = []
    for _ in range(4):
        _wait(keys, 1)
        child = program.pinned(keys, _child(keys, parent, model_id=OPUS, state="requested"))
        orders.append(_decide(keys, child, _now(keys), trigger=access.CHILD, applied=True))
    assert orders == [Order("subscription", SHARED, key) for key in (one, two, one, two)]


@programs.both
def test_equal_figures_tie_by_placements_then_key(keys: Keys, program: programs.Program) -> None:
    _settings(keys, "subscription")
    one, two = sorted([program.shared(keys, 40, 40), program.shared(keys, 40, 40)])
    first = program.session(keys)
    at = _now(keys)
    assert _decide(keys, first, at + timedelta(seconds=1), applied=True) == Order("subscription", SHARED, one)  # key
    second = program.session(keys)
    # the same figure: the one without a session
    assert _decide(keys, second, at + timedelta(seconds=2), applied=True) == Order("subscription", SHARED, two)


@programs.both
def test_a_subscription_without_a_reading_never_outranks_a_measured_one(keys: Keys, program: programs.Program) -> None:
    _settings(keys, "auto", own_to_dfx=True)
    program.own(keys)  # the own subscription, never read
    unread = program.shared(keys)
    measured = program.shared(keys, 99, 99)  # 1 % x 1 % = 0.01 %
    session = program.session(keys)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", SHARED, measured)
    found = _candidates(keys, session)
    assert (found[unread]["rank"], found[access.OWN_CANDIDATE]["rank"]) == (None, None)


@programs.both
def test_a_partial_reading_is_measured_with_its_missing_window_whole(keys: Keys, program: programs.Program) -> None:
    """ADR-818 amendment of 2026-12-21: the provider reports a window only while one is open, so a readable reading
    without its 5-hour window or without its week is one nobody used there - the missing window is whole, as "My
    subscriptions" counts it. A 5-hour window 10 % used alone and a week 10 % used alone both rank 90 % and beat a
    complete 60 % x 60 %; a subscription never read stays unmeasured behind them."""
    _settings(keys, "subscription")
    later = format_time(_now(keys) + timedelta(hours=3))
    five_only = program.shared(keys, found=[window("five_hour", 10, later)])
    week_only = program.shared(keys, found=[window("seven_day", 10, later)])
    complete = program.shared(keys, 40, 40)  # 60 % x 60 % = 36 %
    unread = program.shared(keys)
    session = program.session(keys)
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
    nxt = program.session(keys)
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


@programs.both
def test_the_highest_figure_is_skipped_while_expired_refused_or_used_up(keys: Keys, program: programs.Program) -> None:
    """A subscription whose token expired, one its provider refused and one that is used up never compete, however
    much their windows say is left; the next highest wins, and they compete again once they are usable."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "auto", own_to_dfx=True)
    program.own(keys, 0, 0)  # 100 %, but refused below
    expired, used_up = program.shared(keys, 0, 0), program.shared(keys, 0, 0)  # 100, 100
    next_best = program.shared(keys, 50, 50)  # 25
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " SELECT id, owner_id, 'token_expired', NULL, %s, %s, %s FROM hub.credential WHERE id = %s",
        _now(keys),
        _now(keys) + timedelta(seconds=1),
        keys.device.id,
        expired,
    )
    probe = program.session(keys)
    _mark(keys, program.key(writer), "blocked", probe)
    _mark(keys, used_up, "exhausted", probe, until=_now(keys) + timedelta(hours=1))
    _wait(keys, 2)
    session = program.session(keys)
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
    again = program.session(keys)
    assert _decide(keys, again, _now(keys), applied=True) == Order("subscription", SHARED, expired)


@programs.both
def test_a_main_session_a_review_child_and_a_retry_choose_alike(keys: Keys, program: programs.Program) -> None:
    """The same rule at every selection: a main session's start, a review child's creation, the end of a wait and a
    move after the access was refused all take the highest rank."""
    _settings(keys, "subscription")
    high, low = program.shared(keys, 40, 40), program.shared(keys, 80, 80)  # 36 % and 4 %
    main = program.session(keys)
    assert _decide(keys, main, _now(keys), applied=True) == Order("subscription", SHARED, high)
    review = program.pinned(keys, _child(keys, main, model_id=OPUS))
    assert _decide(keys, review, _now(keys), trigger=access.CHILD, applied=True) == Order("subscription", SHARED, high)
    # a retry: the refused subscription of the review is left, and the next choice is the highest of the rest
    _mark(keys, high, "blocked", review)
    _again(keys, review, access.OBSERVATION)
    assert _current(keys, review)[1:4] == ("subscription", SHARED, low)
    # a session that waits on a used-up subscription is chosen for anew when its wait ends (KONZEPT E-73); it does not
    # stay with the one it waited on
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", _now(keys), high)
    waiting = program.session(keys)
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


FREE = (True, None, None)
NONE = (False, "no_access", None)
BARRED = (False, "dfx_setting", None)


def _shown(keys: Keys, program: programs.Program) -> tuple[Any, Any, tuple[str, str | None, bool]]:
    """The own subscription, the organization's ones and the result the list names for the program's model."""
    found = _models(keys)
    accesses = _access(found, program.model)
    return accesses["subscription"], accesses["operator"], _summary(found, program.model)


def _crosses(keys: Keys) -> None:
    keys.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at, fallback_own_to_dfx)"
        " VALUES (%s, 'auto', NULL, 'en', now(), true)",
        keys.bill.scene.writer.id,
    )


def _limited(keys: Keys, key: str, kind: str, until: timedelta | None = None) -> str | None:
    """A limit the hub keeps under `key` from a minute ago; its end as the list names it."""
    now = keys.hub.clock()
    end = None if until is None else now + until
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        uuid7(), key, kind, now - timedelta(minutes=1), end, keys.org, new_id(), keys.device.id, now,
    )  # fmt: skip
    return None if end is None else format_time(end)


@programs.both
def test_a_used_up_own_subscription_names_its_release_and_bars_the_pool(keys: Keys, program: programs.Program) -> None:
    """The own subscription is used up until its window resets; the organization's free one is `dfx_setting` until the
    caller allows the crossing, and a task on the model waits for the own one."""
    program.own(keys, 100, 0)
    program.shared(keys, 20, 20)
    until = format_time(keys.hub.clock() + timedelta(hours=3))
    used_up = (False, "quota_used_up", until)
    assert _shown(keys, program) == (used_up, BARRED, ("quota_used_up", until, True))
    _crosses(keys)
    assert _shown(keys, program) == (used_up, FREE, ("available", None, True))


@programs.both
def test_a_used_up_subscription_of_the_organization_names_its_release(keys: Keys, program: programs.Program) -> None:
    """Without an own one: the only subscription of the organization is used up until its window resets; a second one
    that is merely deferred releases earlier, and a third, never read, offers the model."""
    program.shared(keys, 100, 0)
    until = format_time(keys.hub.clock() + timedelta(hours=3))
    assert _shown(keys, program) == (NONE, (False, "quota_used_up", until), ("quota_used_up", until, True))
    earlier = _limited(keys, program.shared(keys, 20, 20), limits.DEFERRED, timedelta(minutes=2))
    assert _shown(keys, program) == (NONE, (False, "quota_used_up", earlier), ("quota_used_up", earlier, True))
    program.shared(keys)
    assert _shown(keys, program) == (NONE, FREE, ("available", None, True))


@programs.both
def test_a_refused_subscription_offers_nothing(keys: Keys, program: programs.Program) -> None:
    """An own subscription its provider refused is no access and bars nothing: the organization's free one serves
    without the setting. One of the organization that needs a login, or that is refused, offers nothing."""
    program.own(keys, 20, 20)
    _limited(keys, program.key(keys.bill.scene.writer.id), limits.BLOCKED)
    assert _shown(keys, program) == (NONE, NONE, ("no_access", None, False))
    record = program.shared(keys, 20, 20)
    assert _shown(keys, program) == (NONE, FREE, ("available", None, True))
    now = keys.hub.clock()
    keys.execute(
        "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
        " SELECT id, owner_id, 'token_refused', 'manual', %s, GREATEST(updated_at, %s), %s FROM hub.credential"
        " WHERE id = %s",
        now, now, keys.device.id, record,
    )  # fmt: skip
    _limited(keys, program.shared(keys, 20, 20), limits.BLOCKED)
    assert _shown(keys, program) == (NONE, NONE, ("no_access", None, False))


@programs.both
@pytest.mark.parametrize("why", ["signature", "author"])
def test_the_picker_offers_only_subscriptions_that_verify(keys: Keys, program: programs.Program, why: str) -> None:
    """A free subscription of the organization a stranger signed, or one whose author is no writer of its records,
    offers nothing, as the decision places no session on it - neither alone nor beside a verified one that is
    used up; a verified free one offers the model."""
    scene = keys.bill.scene
    if why == "signature":
        program.owned(keys, scene.admin, 10, forged=True)
    else:
        program.owned(keys, scene.reader, 10)
    assert _shown(keys, program) == (NONE, NONE, ("no_access", None, False))
    program.owned(keys, scene.admin, 100)
    until = format_time(keys.hub.clock() + timedelta(hours=3))
    assert _shown(keys, program) == (NONE, (False, "quota_used_up", until), ("quota_used_up", until, True))
    program.owned(keys, scene.admin, 20)
    assert _shown(keys, program) == (NONE, FREE, ("available", None, True))


def test_a_limit_under_the_organizations_key_of_the_family_counts_for_its_record(keys: Keys) -> None:
    """Only the second program keeps limits of an organization's record under a second key, the family's of its
    organization (`access._program_reads`): they count for the record every runner opens and for no further one."""
    programs.SECOND.shared(keys, 20, 20)
    until = _limited(keys, limits.own_key(keys.org, programs.SECOND.family), limits.EXHAUSTED, timedelta(hours=1))
    assert _shown(keys, programs.SECOND) == (NONE, (False, "quota_used_up", until), ("quota_used_up", until, True))
    programs.SECOND.shared(keys, 20, 20)
    assert _shown(keys, programs.SECOND) == (NONE, FREE, ("available", None, True))
