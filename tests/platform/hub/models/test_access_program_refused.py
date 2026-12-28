"""ADR-1882: the organization's subscriptions refused by the runner of the session's device, by their provider or both,
in the access decision and its log (`agent_hub.models.access`), for both agent programs, through the real hub."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from agent_hub.agents import combinations
from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, moves
from agent_hub.scheduler import health, settings
from tests.platform.hub.models.candidate_support import PROGRAM, pin
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _candidates,
    _child,
    _current,
    _decide,
    _limit,
    _log,
    _obeys,
    _session,
    _settings,
)
from tests.platform.hub.models.test_access_none import PROGRAMS, _held
from tests.platform.hub.models.test_admin_private_access import _obeying, _program_scene, _second_admin_org
from tests.platform.hub.models.test_org_program_records import _announce, _further, _needs_login, _reading, _sessions
from tests.platform.hub.models.test_pinned import _desk, _order
from tests.platform.hub.models.test_review_child_org import _again, _refuse


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The decision reads the hub configuration it is bound to (`agent_hub.scheduler.settings`)."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def test_each_of_several_refused_subscriptions_is_logged_once_with_the_values_of_its_ranking(keys: Keys) -> None:
    """The runner of the session's device refused every subscription of the organization, one order after the other, and
    none is free. The one walk (`access.candidates`) logs each once with its figure, the time of its reading and its
    placements. The raw list of the log is read, because a second entry of a record would disappear in one keyed by
    the record."""
    session, first, second = _sessions(keys)
    third = _further(keys)
    _reading(keys, first, 60)
    _reading(keys, second, 10)
    # another session runs on the subscription with the most left: a placement only the ranking counts
    _task, other = _desk(keys).started()
    assert _order(keys, other)[:3] == ("subscription", "shared", second)
    refused = []
    for _ in range(3):
        refused.append(_current(keys, session)[3])
        _refuse(keys, session, keys.device.id, "unreadable")
        _again(keys, session)
    assert refused == [first, second, third]
    assert _current(keys, session)[1] is None

    read = dict(keys.rows("SELECT credential_id::text, fetched_at FROM hub.subscription_quota"))
    ranking = {first: (40.0, 0), second: (90.0, 1), third: (None, 0)}
    assert _log(keys, session)[-1][8] == [
        {
            "key": record,
            "source": access.SHARED,
            "eligible": False,
            "reason": access.RUNNER_REFUSED,
            "free": ranking[record][0],
            "measured_at": format_time(read[record]) if record in read else None,
            "placements": ranking[record][1],
            "rank": ranking[record][0],
            "until": None,  # a refusal of the runner names no release
        }
        for record in sorted(refused)
    ]
    with keys.hub.pool.connection() as connection:
        assert health.device_access(connection, session)


def _refused_by_the_runner(keys: Keys, record: str, session: str) -> None:
    """The runner of the scene's device refused the record a minute before `T0`: it could not open it."""
    at = T0 - timedelta(minutes=1)
    _limit(keys, record, limits.RUNNER_REFUSED, session, at=at, until=at + limits.RUNNER_REFUSED_TIME)
    keys.execute(
        "UPDATE hub.access_limit SET reason = 'unreadable' WHERE access_key = %s AND kind = %s",
        record,
        limits.RUNNER_REFUSED,
    )


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize(
    ("refused", "besides", "reason"),
    [
        (True, None, access.RUNNER_REFUSED),
        (True, "reading", access.USED_UP),
        (True, limits.EXHAUSTED, access.USED_UP),
        (True, limits.BLOCKED, access.BLOCKED),
        (False, limits.BLOCKED, access.BLOCKED),
    ],
)
def test_a_subscription_that_is_not_usable_is_judged_alike_for_both_programs(  # noqa: PLR0917 - fixture and case
    keys: Keys, program: str, count: int, refused: bool, besides: str | None, reason: str
) -> None:
    """A subscription that is blocked or used up is that, also while the runner of the session's device refused it: a
    main session waits on the used-up one until its release; for a blocked one, or one only the runner refused, it gets
    the time to look again and no access. A subagent waits with `model_quota_exhausted` for all of them. Only the
    refusal by the runner alone is a reason of the device. The same with one subscription and with several."""
    _settings(keys, "subscription")
    _announce(keys, keys.device)
    records = [_held(keys, program, 100 if besides == "reading" else 5) for _ in range(count)]
    parent = _session(keys)
    for record in records:
        if refused:
            _refused_by_the_runner(keys, record, parent)
        if besides in (limits.EXHAUSTED, limits.BLOCKED):
            _limit(keys, record, besides, parent, until=LATER if besides == limits.EXHAUSTED else None)
    release = LATER if reason == access.USED_UP else None
    until = release or T0 + limits.PROBE
    for session, trigger in ((parent, access.START), (_child(keys, parent), access.CHILD)):
        if program == PROGRAM:
            pin(keys, session)
        order = _decide(keys, session, T0, trigger=trigger)
        if trigger == access.CHILD:
            assert order == access.Order(wait_until=until, reason=access.QUOTA)
        elif release is not None:
            assert order == access.Order("subscription", access.SHARED, min(records), until)
        else:
            assert order == access.Order(wait_until=until, reason=access.UNAVAILABLE)
        named = None if release is None else format_time(release)
        logged = {
            key: (item["eligible"], item["reason"], item["until"]) for key, item in _candidates(keys, session).items()
        }
        assert logged == dict.fromkeys(records, (False, reason, named))
        with keys.hub.pool.connection() as connection:
            assert health.device_access(connection, session) is (reason == access.RUNNER_REFUSED)


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("program", PROGRAMS)
def test_a_needed_login_comes_before_the_refusal_by_the_runner_for_both_programs(
    keys: Keys, program: str, count: int
) -> None:
    """A subscription that needs a login is that, also while the runner of the session's device refused it: the same
    order and the same entry of the log as without that refusal, and no reason of the device. The same with one
    subscription and with several."""
    _settings(keys, "subscription")
    _announce(keys, keys.device)
    records = [_held(keys, program, 5) for _ in range(count)]
    for record in records:
        _needs_login(keys, record)
    orders = []
    for refused in (False, True):
        session = _session(keys)
        if program == PROGRAM:
            pin(keys, session)
        for record in records if refused else ():
            _refused_by_the_runner(keys, record, session)
        orders.append(_decide(keys, session, T0))
        logged = {key: (item["eligible"], item["reason"]) for key, item in _candidates(keys, session).items()}
        assert logged == dict.fromkeys(records, (False, access.TOKEN))
        with keys.hub.pool.connection() as connection:
            assert not health.device_access(connection, session)
    assert orders[0] == orders[1]


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("program", PROGRAMS)
def test_a_needed_login_comes_before_a_block_for_both_programs(keys: Keys, program: str, count: int) -> None:
    """A subscription its provider refused and whose current version needs a login needs the login, without any refusal
    by a runner: the log names it for one subscription as for several. Only the login helps, so the order names no time
    to look again, which a block alone has (`access.HELD`)."""
    _settings(keys, "subscription")
    _announce(keys, keys.device)
    records = [_held(keys, program, 5) for _ in range(count)]
    session = _session(keys)
    if program == PROGRAM:
        pin(keys, session)
    for record in records:
        _limit(keys, record, limits.BLOCKED, session)
        _needs_login(keys, record)
    order = _decide(keys, session, T0)
    if program == PROGRAM:  # pinned to its combination, whose credential is what is missing
        assert order == access.Order(reason=combinations.UNAVAILABLE, detail=combinations.CREDENTIAL)
    else:
        assert order == access.Order(reason=access.UNAVAILABLE)
    logged = {key: (item["eligible"], item["reason"]) for key, item in _candidates(keys, session).items()}
    assert logged == dict.fromkeys(records, (False, access.TOKEN))


@pytest.mark.parametrize("needs_login", [False, True])
@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("program", PROGRAMS)
def test_a_running_session_leaves_a_refused_subscription_its_runner_refused(
    keys: Keys, program: str, count: int, needs_login: bool
) -> None:
    """A running session leaves a subscription of the organization that its provider refuses, or that needs a login, and
    that the runner of its device refused as well: only an own record of the owner holds a session (`access._holds`).
    With nothing else free it gets no access, and looks again after `limits.PROBE` unless only a login helps."""
    _settings(keys, "subscription")
    records = [_held(keys, program, 5) for _ in range(count)]
    session = _session(keys)
    _obeys(keys, session)
    _announce(keys, keys.device)
    if program == PROGRAM:
        pin(keys, session)
    order = _decide(keys, session, T0)
    assert order is not None
    assert order.key in records
    for record in records:
        if needs_login:
            _needs_login(keys, record)
        else:
            _limit(keys, record, limits.BLOCKED, session)
        _refused_by_the_runner(keys, record, session)
    _decide(keys, session, T0, trigger=access.REFUSAL, again=True)
    wait = None if needs_login else {"until": format_time(T0 + limits.PROBE), "dfx_choice": False}
    assert _current(keys, session)[1:5] == (None, None, None, wait)


@pytest.mark.parametrize("used_up", [True, False])
def test_leaving_a_refused_record_the_decision_did_not_read_names_its_state(keys: Keys, used_up: bool) -> None:
    """A session of an admin's private organization leaves the record of one organization for the free one of another
    one. Used up and refused by the runner of the device it is `exhausted` with its release, refused by the runner
    alone `unusable` without one."""
    _private, record, session = _program_scene(keys)
    _early, earlier = _second_admin_org(keys, first=True)
    _limit(keys, earlier, limits.EXHAUSTED, session, until=LATER)
    _obeying(keys)
    assert _decide(keys, session, T0) == access.Order("subscription", access.SHARED, record)
    keys.execute("UPDATE hub.access_limit SET ended_at = %s, ended_by = 'reading' WHERE access_key = %s", T0, earlier)
    _refused_by_the_runner(keys, record, session)
    until = (LATER + timedelta(hours=1)).replace(microsecond=0)
    if used_up:
        _limit(keys, record, limits.EXHAUSTED, session, until=until)
    order = _decide(keys, session, T0 + timedelta(seconds=1), trigger=access.REFUSAL, again=True)
    assert order == access.Order("subscription", access.SHARED, earlier)
    [(cause,)] = keys.rows("SELECT cause FROM hub.session_access WHERE session_id = %s", session)
    assert cause["former"] == {
        "access": access.OPERATOR,
        "why": moves.EXHAUSTED if used_up else moves.UNUSABLE,
        "until": format_time(until) if used_up else None,
    }
