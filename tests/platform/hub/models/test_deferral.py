"""U-HUB-models (KONZEPT E-73, ADR-818 sections 3 and 6): a deferral - the `429` of a subscription of the
organization, for 300 s - holds for new placements only and moves nobody. A session keeps the subscription it runs on
while that is only deferred, whatever decides again for it (the periodic job looks at every session on a subscription
of the organization, each minute), with and without another subscription it could run on; a new start takes another
subscription; and a start whose candidates are all deferred waits until the first deferral ends instead of getting no
access. For a further subscription and for a token file."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, occasions
from agent_hub.models.access import FILE, SHARED, Order
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    OPUS,
    _candidates,
    _child,
    _current,
    _decide,
    _file,
    _files,
    _further,
    _limit,
    _session,
    _settings,
)
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.orgs.support import Actor


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _placed(keys: Keys, device: Actor | None = None) -> tuple[str, Order]:
    """A session that runs `OPUS` on `device` whose order a runner carries out, decided now. Its task is `urgent`, so
    the hold by urgency (ADR-1148) stays out of these cases: a deferred subscription counts 0 % in the organization's
    figure, which would hold a task of a lower urgency."""
    session = _session(keys, device, model_id=OPUS)
    keys.execute(
        "UPDATE hub.task SET urgency = 'urgent' WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)", session
    )
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    return session, order


def _again(keys: Keys, session: str) -> list[str]:
    """Decide again for one session (`access.decide_again`); the devices told to reconcile."""
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, [session], _now(keys), trigger=access.READING, effects=effects)  # type: ignore[list-item]
    return [str(audience.id) for audience, frame, _data, _wg in effects.frames if frame == access.RECONCILE_HINT]


def _defer(keys: Keys, key: str, session: str, seconds: int = 300) -> datetime:
    """The deferral a `429` of `session` makes on the access `key` now; its end."""
    until = _now(keys) + timedelta(seconds=seconds)
    _limit(keys, key, "deferred", session, at=_now(keys), until=until)
    return until


def _kept(keys: Keys, session: str, order: Order) -> None:
    """Nothing that decides again moves the session: neither `decide_again` nor a pass of the periodic job."""
    assert _again(keys, session) == []
    looked = occasions.review(keys.hub)
    assert looked >= 1  # the job looks at every session on a subscription of the organization
    assert _current(keys, session)[:5] == (1, order.kind, order.source, order.key, None)


def test_a_deferred_further_subscription_keeps_its_session(keys: Keys) -> None:
    reader = keys.bill.scene.reader.id
    _settings(keys, "subscription")
    first = _further(keys, reader, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    # its only candidate is deferred: before, the job took the subscription away within a minute
    until = _defer(keys, first, session)
    _kept(keys, session, order)
    assert _candidates(keys, session)[first]["reason"] is None  # the log of the start: nothing new was recorded
    # with a second candidate that is free it keeps its subscription as well: a deferral moves nobody
    second = _further(keys, reader, 30)
    _kept(keys, session, order)
    # a new placement leaves the deferred one out and names when its deferral ends
    other, placed = _placed(keys, keys.issuer)
    assert placed == Order("subscription", SHARED, second)
    found = _candidates(keys, other)[first]
    assert (found["reason"], found["eligible"], found["until"]) == ("deferred", False, format_time(until))
    # what excludes the subscription for the session alone counts before the deferral: its runner refused it
    _limit(keys, first, "runner_refused", session, at=_now(keys), until=until)
    assert _again(keys, session) == [keys.device.id]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert (_candidates(keys, session)[first]["reason"], _candidates(keys, session)[first]["until"]) == (
        "runner_refused",
        None,
    )


def test_a_start_whose_candidates_are_all_deferred_waits_until_the_first_deferral_ends(keys: Keys) -> None:
    reader = keys.bill.scene.reader.id
    _settings(keys, "subscription")
    first, second = _further(keys, reader, 20), _further(keys, reader, 30)
    holder, _order = _placed(keys)
    late, soon = _defer(keys, first, holder), _defer(keys, second, holder, 200)
    assert soon < late
    # a main session starts on the one whose deferral ends first, with the hub's wait - not without an access
    session, order = _placed(keys, keys.issuer)
    assert order == Order("subscription", SHARED, second, soon, False)
    assert _current(keys, session)[4] == {"until": format_time(soon), "dfx_choice": False}
    assert {key: item["reason"] for key, item in _candidates(keys, session).items()} == {
        first: "deferred",
        second: "deferred",
    }
    # a child session does not wait on an access: it names the time
    child = _child(keys, session, keys.issuer, model_id=OPUS)
    assert _decide(keys, child, _now(keys), trigger=access.CHILD) == Order(
        wait_until=soon, dfx_choice=False, reason=access.QUOTA
    )
    # before the end of the deferral nothing changes; at its end the periodic job ends the wait
    assert occasions.review(keys.hub) >= 1
    assert _current(keys, session)[0] == 1
    keys.hub.clock.advance(200)
    assert occasions.review(keys.hub) >= 1
    assert _current(keys, session)[:5] == (2, "subscription", SHARED, second, None)
    # DFX access after the organization's subscriptions follows the owner's setting, as after used-up ones
    _settings(keys, "auto", operator_to_platform=False)
    keys.bill.platform(keys.device)
    _defer(keys, second, holder, 100)
    barred, order = _placed(keys)
    assert (order.kind, order.source, order.wait_until) == ("subscription", SHARED, _now(keys) + timedelta(seconds=100))
    assert barred != session
    _settings(keys, "auto")
    free, order = _placed(keys)
    assert order == Order("platform")
    assert free != barred


def test_a_deferred_token_file_keeps_its_session_and_a_start_waits_for_it(keys: Keys) -> None:
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    _settings(keys, "subscription")
    taken = format_time(_now(keys))
    _files(keys, device, _file("max-01", 30, fetched_at=taken))
    session, order = _placed(keys, device)
    assert order == Order("subscription", FILE, "operator:max-01")
    # the hub's own deferral of the label: its only candidate
    until = _defer(keys, limits.operator_key("max-01"), session)
    _kept(keys, session, order)
    # a start on the same device waits until the deferral ends
    waiting, placed = _placed(keys, device)
    assert placed == Order("subscription", FILE, "operator:max-01", until, False)
    assert _candidates(keys, waiting)["operator:max-01"]["until"] == format_time(until)
    # with a second file that is free the session stays, and a start takes the free one
    _files(keys, device, _file("max-01", 30, fetched_at=taken), _file("max-02", 50, fetched_at=taken))
    _kept(keys, session, order)
    other, placed = _placed(keys, device)
    assert placed == Order("subscription", FILE, "operator:max-02")
    assert other != waiting
    # a runner from before ADR-818 reports the deferral itself, with its end: the session on the file stays as well
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", _now(keys), "operator:max-01")
    reported = format_time(_now(keys) + timedelta(seconds=120))
    _files(keys, device, _file("max-01", 30, "deferred", fetched_at=taken, until=reported))
    _kept(keys, session, order)
    assert _decide(keys, _session(keys, device, model_id=OPUS), _now(keys), applied=True) == Order(
        "subscription", FILE, "operator:max-01", _now(keys) + timedelta(seconds=120), False
    )
