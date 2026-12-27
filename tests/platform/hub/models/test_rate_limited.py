"""U-HUB-models (P1 of 2026-12-22): a session that a subscription of the organization refuses with a `429` leaves it.

Production, 2026-12-22: about 28 sessions ran on one subscription (the highest selection figure, ADR-818 amendment
2026-12-16); the provider refused part of their requests with "This request would exceed your account's rate limit"
while its five-hour window was at 68 to 79 %. A `429` of a subscription of the organization only defers it for new
placements and keeps every session on it (`access.KEPT`), and the answered requests of the other sessions on it end
every streak (`limits._OPEN`), so nothing moved a refused session: the runner continued its turn on the same
subscription, was refused again, and the task stood until a person wrote. Now the refused session itself leaves the
subscription for `limits.DEFER` (`limits.rate_limited`, `access.RATE_LIMITED`): at the hub's next periodic review
(`occasions.review`, every `occasions.REVIEW_SECONDS`) it takes the next eligible candidate by the selection figure,
and with none it waits until that mark ends, staggered by its own offset (`access.spread`), and is placed again
without a person. The ranking itself is unchanged, and no other session moves."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, occasions
from agent_hub.models.access import SHARED, Order
from agent_hub.scheduler import settings
from tests.platform.hub.models import programs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _candidates, _current, _decide, _further, _settings, _task
from tests.platform.hub.models.test_deferral import _now, _placed


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _refused(keys: Keys, session: str, *, review: bool = True) -> datetime:
    """The session's gateway observed a `429` on its current order now; the push is answered (the push itself takes
    the hub's clock on, `Outbox.push`) and, with `review`, the hub's periodic review runs (`occasions.review`, every
    `occasions.REVIEW_SECONDS`), which moves the refused session. The time it was observed."""
    seq, at = _current(keys, session)[0], _now(keys)
    body = {"session_id": session, "seq": seq, "status": "429", "at": format_time(at)}
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    if review:
        assert occasions.review(keys.hub) >= 1
    return at


def _started(keys: Keys, program: programs.Program) -> tuple[str, Order]:
    """`test_deferral._placed` for a session of `program`: an urgent task whose order a runner carries out."""
    session = program.session(keys)
    _task(keys, session, urgency="urgent")
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    return session, order


def _on(keys: Keys, session: str) -> tuple[str, str, str | None, object]:
    """`(kind, source, key, wait)` of the session's current order."""
    found = _current(keys, session)
    return found[1], found[2], found[3], found[4]


@programs.both
def test_a_refused_session_leaves_its_subscription_for_the_next_by_the_figure(
    keys: Keys, program: programs.Program
) -> None:
    """Fails before the fix: every session lands on the subscription with the highest figure, and the refused one
    stays there."""
    _settings(keys, "subscription")
    best, next_, third = program.shared(keys, 10, 0), program.shared(keys, 20, 0), program.shared(keys, 30, 0)
    sessions = [_started(keys, program)[0] for _ in range(4)]
    # the owner's ranking (ADR-818 amendment 2026-12-16): all of them on the highest figure, placements break ties only
    assert {_on(keys, session) for session in sessions} == {("subscription", SHARED, best, None)}
    keys.hub.clock.advance(limits.GRACE.total_seconds() + 1)  # past the grace of the placement
    refused, other = sessions[0], sessions[1:]
    # the push itself decides nobody again (it stays as fast as before, ADR-1191) ...
    at = _refused(keys, refused, review=False)
    assert _on(keys, refused) == ("subscription", SHARED, best, None)
    # ... the next periodic review moves the refused session to the next one by the figure - not to the third, not
    # waiting
    assert occasions.review(keys.hub) >= 1
    assert _on(keys, refused) == ("subscription", SHARED, next_, None)
    found = _candidates(keys, refused)
    assert (found[best]["reason"], found[best]["eligible"]) == (access.RATE_LIMITED, False)
    assert found[best]["until"] == format_time(at + limits.DEFER)
    assert (found[next_]["reason"], found[third]["reason"]) == (None, None)
    # nobody else moves: the deferral of a `429` still holds for new placements only
    assert {_on(keys, session) for session in other} == {("subscription", SHARED, best, None)}
    # a refusal on the next subscription moves it on again, although it acted on the first within `limits.ONE_ACT`
    keys.hub.clock.advance(limits.GRACE.total_seconds() + 1)
    _refused(keys, refused)
    assert _on(keys, refused) == ("subscription", SHARED, third, None)
    # once the mark has passed, its next choice is the highest figure again (the ranking is unchanged)
    keys.hub.clock.advance(limits.DEFER.total_seconds() + 1)
    assert _started(keys, program)[1] == Order("subscription", SHARED, best)
    looked = occasions.review(keys.hub)
    assert looked >= 1
    assert _on(keys, refused)[2] == third  # a running session keeps what it runs on while it stays eligible


@programs.both
def test_sessions_refused_at_the_same_moment_wait_staggered_and_resume_without_a_person(
    keys: Keys, program: programs.Program
) -> None:
    """With no other subscription the refused sessions wait until their mark ends, each by its own offset
    (`access.spread`): they do not come back at one moment. At their time the periodic job places them again on
    the subscription, with no prompt of a person."""
    _settings(keys, "subscription")
    only = program.shared(keys, 10, 0)
    # two, below `limits.STREAK`: three counted `429` without an answer in between would mark the whole subscription
    # used up until `limits.PROBE` (in production the answers of the other sessions on it end every streak)
    sessions = [_started(keys, program)[0] for _ in range(limits.STREAK - 1)]
    keys.hub.clock.advance(limits.GRACE.total_seconds() + 1)
    at = {session: _refused(keys, session, review=False) for session in sessions}
    assert occasions.review(keys.hub) >= 1
    assert max(at.values()) - min(at.values()) < timedelta(seconds=5)  # refused at about the same moment
    waits = {}
    for session in sessions:
        kind, source, key, wait = _on(keys, session)
        assert (kind, source, key) == ("subscription", SHARED, only)
        assert isinstance(wait, dict)
        waits[session] = wait["until"]
        until = at[session] + limits.DEFER + access.offset(session)
        assert wait["until"] == format_time(until)
    assert len(set(waits.values())) == len(sessions)  # staggered, not one moment
    # before the first of them nothing resumes ...
    keys.hub.clock.advance(limits.DEFER.total_seconds() - 1)
    occasions.review(keys.hub)
    assert all(isinstance(_on(keys, session)[3], dict) for session in sessions)
    # ... after the last one every session runs on the subscription again by itself
    keys.hub.clock.advance(1 + access.SPREAD.total_seconds() + 1)
    assert occasions.review(keys.hub) >= 1
    assert {_on(keys, session) for session in sessions} == {("subscription", SHARED, only, None)}


def test_a_429_within_the_grace_of_a_new_order_moves_nobody(keys: Keys) -> None:
    """A `429` within `limits.GRACE` after the order may still be a request on the access before it: no mark."""
    reader = keys.bill.scene.reader.id
    _settings(keys, "subscription")
    best, _next = _further(keys, reader, 10), _further(keys, reader, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, best)
    _refused(keys, session)
    assert _on(keys, session) == ("subscription", SHARED, best, None)
    assert _candidates(keys, session)[best]["reason"] is None
