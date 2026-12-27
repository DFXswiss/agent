"""U-HUB-models (ADR-1882, owner decision of 2026-12-27: no subscription is a primary one): several subscriptions of one
owner serve the owner's own sessions. An order on one of them names its record. A session takes the free one with the
most left and stays on it while it is free; a device whose runner does not open the record an order names
(`model.own_records`) is ordered only the one a form without an ID means."""

from __future__ import annotations

from datetime import timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import MODEL_ACCESS_ORDER, OWN_RECORDS
from agent_hub.models import access, limits
from agent_hub.models.access import Order
from agent_hub.subscriptions import ownuse
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    T0,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _read,
    _session,
    _settings,
)
from tests.platform.hub.usage.support import window


def _own(keys: Keys, *used: float) -> list[str]:
    """A subscription of the writer for each of `used`, the share of its 5 hours that is used, all of them for the
    writer's own sessions alone, in the order they got that use."""
    records = [_further(keys, keys.bill.scene.writer.id, share, orgs=[]) for share in used]
    with keys.hub.pool.connection() as connection:
        for place, record in enumerate(records):
            ownuse.give(connection, record, T0 - timedelta(days=1) + timedelta(minutes=place))
    return records


def _placed(keys: Keys, *features: str) -> str:
    """A session of the writer, whose access is the own subscription, on a device whose runner announced `features`."""
    _settings(keys, "subscription")
    session = _session(keys)
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, *features], keys.device.id)
    return session


def _again(keys: Keys, session: str, seconds: int) -> Order | None:
    return _decide(keys, session, T0 + timedelta(seconds=seconds), trigger=access.REFUSAL, again=True)


def test_a_session_takes_the_own_subscription_with_the_most_left_and_stays_on_it(keys: Keys) -> None:
    first, second = _own(keys, 80, 10)
    session = _placed(keys, OWN_RECORDS)
    assert _decide(keys, session, T0) == Order("subscription", "own", second)
    assert _current(keys, session)[1:4] == ("subscription", "own", second)
    # the other one has more left now: no session is moved between two free ones
    free = [window(name, 0, format_time(LATER)) for name in ("five_hour", "seven_day")]
    _read(keys, first, keys.bill.scene.writer.id, free, T0)
    _again(keys, session, 1)
    assert _current(keys, session)[1:4] == ("subscription", "own", second)
    assert len(_log(keys, session)) == 1
    # used up: the other one serves, whose limits are its own
    _limit(keys, second, limits.EXHAUSTED, session, until=T0 + timedelta(hours=2))
    assert _again(keys, session, 2) == Order("subscription", "own", first)
    assert _current(keys, session)[1:5] == ("subscription", "own", first, None)


def test_a_session_waits_for_the_own_subscription_that_is_free_first(keys: Keys) -> None:
    first, second = _own(keys, 10, 10)
    session = _placed(keys, OWN_RECORDS)
    _limit(keys, first, limits.EXHAUSTED, session, until=T0 + timedelta(hours=2))
    _limit(keys, second, limits.EXHAUSTED, session, until=T0 + timedelta(hours=1))
    order = _decide(keys, session, T0)
    assert order is not None
    assert (order.kind, order.source, order.key, order.wait_until) == (
        "subscription",
        "own",
        second,
        T0 + timedelta(hours=1),
    )


def test_a_runner_that_opens_no_named_record_is_ordered_the_one_a_form_without_an_id_means(keys: Keys) -> None:
    """The first one is ordered though the other has more left, and waited for while it is used up; once the runner
    announces that it opens the named record, the other one serves."""
    first, second = _own(keys, 80, 10)
    session = _placed(keys)
    assert _decide(keys, session, T0) == Order("subscription", "own", first)
    _limit(keys, first, limits.EXHAUSTED, session, until=T0 + timedelta(hours=2))
    waiting = _again(keys, session, 1)
    assert waiting is not None
    assert (waiting.key, waiting.wait_until) == (first, T0 + timedelta(hours=2))
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, OWN_RECORDS], keys.device.id)
    assert _again(keys, session, 2) == Order("subscription", "own", second)


@pytest.mark.parametrize("held", ["first", "second"])
def test_an_order_made_before_orders_named_their_record_stays_as_it_is(keys: Keys, held: str) -> None:
    """The order of a session from before the migration names no record: it means the one a form without an ID means, so
    deciding again writes no new order, whichever of the owner's subscriptions has more left."""
    first, second = _own(keys, 10, 80) if held == "first" else _own(keys, 80, 10)
    session = _placed(keys, OWN_RECORDS)
    _decide(keys, session, T0)
    keys.execute("UPDATE hub.session_access SET key = NULL WHERE session_id = %s", session)
    _again(keys, session, 1)
    assert len(_log(keys, session)) == 1
    assert _current(keys, session)[1:4] == ("subscription", "own", None)
    # used up, it is left for the other one like any named record
    _limit(keys, first, limits.EXHAUSTED, session, until=T0 + timedelta(hours=2))
    assert _again(keys, session, 2) == Order("subscription", "own", second)
