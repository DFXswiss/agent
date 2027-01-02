"""U-HUB-models (ADR-818 section 6, amendment 2026-12-17): a new login of an owner's own subscription ends its used-up
mark. The limits of an own subscription are kept per owner, not per record version: a new version ended only its
block, so an `exhausted` mark - from a provider's `retry_after` of up to 8 days, or from a streak - kept every session
of the owner waiting until the former login's release, also after the owner stored a login of another account with
free quota; a setup token's quota is never read, so no reading ended it either. Now a new version ends the marks
(`limits.renewed_marks` in the record's write, `ended_by` `version`) unless the hub can tell it is a login of the
same account, the waiting sessions are decided again at once and run on the new login, and a late `429` of the former
login marks nothing."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.credentials.records import load_identity
from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, occasions, pending
from agent_hub.models.access import Order
from agent_hub.notifications.rules import Notification
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import refusals
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.models.pending_support import left
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _decide, _limit, _session
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.usage.support import window

OWN = limits.own_key
SUBSCRIPTION = "claude_subscription"
DAYS = 3 * 24 * 3600
"""A provider's `Retry-After` of a used-up week: far longer than the streak window."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration of the decisions, bound - and unbound again, so each occasion binds it itself."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _wait(keys: Keys, seconds: float) -> datetime:
    keys.hub.clock.advance(seconds)
    return _now(keys)


def _placed(keys: Keys) -> str:
    """A session of the writer on the scene's device, placed now on the own subscription by an order its runner
    carries out."""
    session = _session(keys)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", "own")
    return session


def _observe(
    keys: Keys, session: str, status: str, *, seq: int | None = None, at: datetime | None = None, **fields: Any
) -> str:
    """Push one observation of the session's order `seq` (default: its current one), made at `at` (default: a second
    later); the effect the hub made of it."""
    found = _current(keys, session)[0] if seq is None else seq
    when = _wait(keys, 0.7) + timedelta(seconds=0.3) if at is None else at
    body = {"session_id": session, "seq": found, "status": status, "at": format_time(when), **fields}
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    rows = keys.rows(
        "SELECT effect FROM hub.access_observation WHERE session_id = %s ORDER BY received_at DESC, id DESC LIMIT 1",
        session,
    )
    return str(rows[0][0])


def _again(keys: Keys, session: str) -> None:
    effects, notices = Effects(), list[Notification]()
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(
            connection, [UUID(session)], _now(keys), trigger=access.OBSERVATION, effects=effects, notices=notices
        )


def _new_version(keys: Keys, owner: str, kind: str = SUBSCRIPTION) -> datetime:
    """The owner stores a new version of the primary record of `kind` now (as `records.put_record` writes it)."""
    now = _now(keys)
    keys.execute(
        "UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE owner_id = %s AND kind = %s"
        " AND is_primary",
        now,
        owner,
        kind,
    )
    return now


def _stored(
    keys: Keys, owner: str, kind: str = SUBSCRIPTION, *, same_account: bool = False, **options: Any
) -> list[str]:
    """What the credential routes do with a stored record: `occasions.new_version` in the transaction of the write
    (unless it is a removal), with the open row of the occasion (`pending.credential`), decided as the worker decides
    it right after the answer (`pending_support.left`); the sessions decided."""
    settings.unbind()  # the worker binds the configuration itself
    if not options.get("removed", False):
        with keys.hub.pool.connection() as connection, connection.transaction():
            # the helper `_new_version` wrote the version already: the write expected the version it replaced, and
            # the stored one stands for it here
            row = connection.execute(occasions._STORED_VERSION, (owner, kind)).fetchone()
            expected = 0 if row is None else int(row[0])
            occasions.new_version(
                connection, UUID(owner), kind, _now(keys), expected_version=expected, same_account=same_account
            )
    return left(
        keys,
        lambda connection, effects: pending.credential(connection, effects, UUID(owner), kind, _now(keys), **options),
        lists=options.get("record") is not None and kind in occasions.KINDS,
    )


def _marks(keys: Keys, key: str) -> list[tuple[Any, ...]]:
    """`(kind, reason, ended_at, ended_by)` of every limit ever kept for an access, oldest first."""
    return keys.rows(
        "SELECT kind, reason, ended_at, ended_by FROM hub.access_limit WHERE access_key = %s"
        " ORDER BY created_at, at, id",
        key,
    )


def _waits(keys: Keys, session: str) -> bool:
    return _current(keys, session)[4] is not None


def test_a_new_login_ends_a_provider_wait_and_the_waiting_session_runs_on_it_at_once(keys: Keys) -> None:
    """The reproduction: the own subscription is marked used up from a provider's `retry_after`, a session waits on
    it, and the owner stores a setup token of another account - a new version that names no account, whose quota no
    reading shows. The session gets the own access at once, without a wait."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session = _placed(keys)
    # the provider asks for a wait of three days: the access is marked used up at once
    _wait(keys, 120)
    assert _observe(keys, session, "429", retry_after=DAYS) == "counted"
    _again(keys, session)
    assert _marks(keys, OWN(writer)) == [("exhausted", limits.RETRY_AFTER, None, None)]
    assert _current(keys, session)[1:4] == ("subscription", "own", None)
    assert _waits(keys, session)
    sent = _now(keys)  # a request of the former login, sent before the new version
    # the owner stores a setup token of another account
    stored = _new_version(keys, writer)
    assert session in _stored(keys, writer)
    assert _current(keys, session)[1:5] == ("subscription", "own", None, None)
    # the mark is ended, not deleted (E-66), and says why
    assert _marks(keys, OWN(writer)) == [("exhausted", limits.RETRY_AFTER, stored, limits.ENDED_BY_VERSION)]
    # the history of the record's limits names the new version as the end
    with keys.hub.pool.connection() as connection:
        [(record,)] = connection.execute(
            "SELECT id FROM hub.credential WHERE owner_id = %s AND is_primary", (writer,)
        ).fetchall()
        identity = load_identity(connection, record, SUBSCRIPTION)
        assert identity is not None
        answer = refusals.answer(connection, identity, UUID(writer), None, _now(keys))
    assert [item["end"] for item in answer["limits"]] == [{"cause": "version", "at": format_time(stored)}]
    # a late `429` of a request the former login carried marks nothing: one made before the write that reaches the hub
    # after it, and one made within the grace around the write (both on the placement the former login served)
    assert _observe(keys, session, "429", seq=1, at=sent, retry_after=DAYS) == "none"
    assert _observe(keys, session, "429", seq=1, retry_after=DAYS) == "none"
    with keys.hub.pool.connection() as connection:
        assert limits.of(connection, OWN(writer), _now(keys)) is None
    # the new login used up as well: the provider's next `429` marks it again by the existing rules
    _wait(keys, 60)
    assert _observe(keys, session, "429", retry_after=DAYS) == "counted"
    with keys.hub.pool.connection() as connection:
        held = limits.of(connection, OWN(writer), _now(keys))
    assert held is not None
    assert held.kind == "exhausted"


def test_a_late_429_judged_while_the_new_version_is_written_waits_for_the_write(keys: Keys) -> None:
    """Two transactions: the write of a new version has ended the marks and not yet committed when the push of a late
    `429` of the former login is judged. The judgement waits for the write's lock of the record (`limits._RENEWED`),
    reads the new write time and marks nothing; without the lock it read the former time and left a mark the new
    version never ended."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session = _placed(keys)
    _wait(keys, 120)
    sent = _now(keys)
    effects: list[str] = []
    late = threading.Thread(target=lambda: effects.append(_observe(keys, session, "429", at=sent, retry_after=DAYS)))
    with keys.hub.pool.connection() as connection, connection.transaction():
        row = connection.execute(occasions._STORED_VERSION, (writer, SUBSCRIPTION)).fetchone()
        assert row is not None
        occasions.new_version(
            connection, UUID(writer), SUBSCRIPTION, sent, expected_version=int(row[0]), same_account=False
        )
        connection.execute(
            "UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE owner_id = %s AND kind = %s"
            " AND is_primary",
            (sent, writer, SUBSCRIPTION),
        )
        late.start()
        # released as soon as the judgement waits for the record's row, not after a fixed hold (`lock_waits`)
        until_waiting(keys.hub.pool, what="the judgement of the 429 (for the write of the new version)")
        assert late.is_alive(), "the judgement of the 429 did not wait for the write of the new version"
    late.join(30)
    assert effects == ["none"]
    with keys.hub.pool.connection() as connection:
        assert limits.of(connection, OWN(writer), _now(keys)) is None


def test_the_counted_429_of_the_former_login_make_no_streak_of_the_new_one(keys: Keys) -> None:
    """The `429` the former login got while it was marked used up stay counted; once a new version ends the mark,
    they count no more for a streak: the first `429` of the new login after the grace marks nothing. The
    first one makes the hub decide again, and the session waits from then on by a new order on the same subscription,
    which starts no new grace: the second one, under that order, counts as well. It changes nothing, so it writes no
    further order."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session = _placed(keys)
    placed = _current(keys, session)[0]
    _wait(keys, 120)
    _limit(keys, OWN(writer), "exhausted", session, at=_now(keys), until=_now(keys) + timedelta(days=2))
    assert not _waits(keys, session)
    assert _observe(keys, session, "429") == "counted"
    waiting = _current(keys, session)
    assert waiting[:4] == (placed + 1, "subscription", "own", None)
    assert _waits(keys, session)
    assert _observe(keys, session, "429") == "counted"
    assert _current(keys, session) == waiting
    _new_version(keys, writer)
    _stored(keys, writer)
    settings.bind(keys.hub.config)
    _wait(keys, 61)
    assert _observe(keys, session, "429") == "counted"
    with keys.hub.pool.connection() as connection:
        assert limits.of(connection, OWN(writer), _now(keys)) is None


def test_a_new_version_ends_a_streak_mark_and_keeps_what_is_not_its_own(keys: Keys) -> None:
    """Both kinds of mark end; the sessions `renewed` returns are still only those whose refusal made a block; a mark
    whose time passed already, another program's key and an organization's record are left alone."""
    writer = keys.bill.scene.writer.id
    session, blocker, other = _session(keys), _session(keys), _session(keys)
    now = _now(keys)
    soon = now + limits.PROBE
    _limit(keys, OWN(writer), "exhausted", session, at=now - timedelta(seconds=10), until=soon)
    _limit(keys, OWN(writer), "exhausted", session, at=now - timedelta(hours=2), until=now - timedelta(hours=1))
    _limit(keys, OWN(writer), "blocked", blocker, at=now - timedelta(seconds=5))
    _limit(keys, OWN(writer, "openai"), "exhausted", other, at=now - timedelta(seconds=10), until=soon)
    record = str(UUID(int=7))
    _limit(keys, record, "exhausted", other, at=now - timedelta(seconds=10), until=soon)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.renewed_marks(connection, writer, now) == 1
        assert limits.renewed(connection, writer, now) == [UUID(blocker)]
    assert _marks(keys, OWN(writer)) == [
        ("exhausted", None, None, None),  # it ended by its time: nothing to end
        ("exhausted", None, now, limits.ENDED_BY_VERSION),
        ("blocked", None, now, None),  # a block keeps its end without a cause (`refusals.end_of` names `version`)
    ]
    assert _marks(keys, OWN(writer, "openai")) == [("exhausted", None, None, None)]
    assert _marks(keys, record) == [("exhausted", None, None, None)]
    # the further program's own login ends its own key's mark only
    later = _wait(keys, 1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.renewed_marks(connection, writer, later, "openai") == 1
        assert limits.renewed(connection, writer, later, "openai") == []
    assert _marks(keys, OWN(writer, "openai")) == [("exhausted", None, later, limits.ENDED_BY_VERSION)]
    assert [row[2] for row in _marks(keys, OWN(writer))] == [None, now, now]


def test_a_mark_made_while_the_write_waited_never_ends_before_its_own_time(keys: Keys) -> None:
    """The backstop of `limits._RENEWED_MARKS`: a time before a mark's own `at` ends it at that `at`, never before, so
    the refusal history never shows an end before the begin (the credential routes read their time once they hold the
    owner's principal and never pass such a time)."""
    writer = keys.bill.scene.writer.id
    session = _session(keys)
    now = _now(keys)
    marked = now + timedelta(seconds=2)
    _limit(keys, OWN(writer), "exhausted", session, at=marked, until=marked + limits.PROBE)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert limits.renewed_marks(connection, writer, now) == 1
    assert _marks(keys, OWN(writer)) == [("exhausted", None, marked, limits.ENDED_BY_VERSION)]


def test_a_login_of_the_same_account_keeps_the_marks(keys: Keys) -> None:
    """The automatic re-store of the same login (the owner tool's sync, a device's renewal) keeps the marks: the
    waiting sessions are not placed on a used-up account at every re-store. Its block still ends."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session = _placed(keys)
    blocker = _session(keys)
    _limit(keys, OWN(writer), "exhausted", session, at=_now(keys), until=_now(keys) + timedelta(days=2))
    _again(keys, session)
    assert _waits(keys, session)
    _wait(keys, 60)
    _limit(keys, OWN(writer), "blocked", blocker, at=_now(keys))
    _wait(keys, 60)
    _new_version(keys, writer)
    _stored(keys, writer, same_account=True)
    assert [(row[0], row[2] is None) for row in _marks(keys, OWN(writer))] == [("exhausted", True), ("blocked", False)]
    assert _waits(keys, session)
    # the next login of another account ends it, and the session runs on it
    _wait(keys, 60)
    _new_version(keys, writer)
    _stored(keys, writer)
    assert not _waits(keys, session)


def test_a_new_login_of_the_further_program_ends_its_own_mark_alone(keys: Keys) -> None:
    """The second program's own login shares the rule (`occasions.new_version` with its family): its new version ends
    the marks of its family's key and never the first program's."""
    writer = keys.bill.scene.writer.id
    session = _session(keys)
    until = _now(keys) + timedelta(days=2)
    _record(keys, writer, "openai_subscription")
    _limit(keys, OWN(writer, "openai"), "exhausted", session, at=_now(keys), until=until)
    _limit(keys, OWN(writer), "exhausted", session, at=_now(keys), until=until)
    _wait(keys, 60)
    stored = _new_version(keys, writer, "openai_subscription")
    _stored(keys, writer, "openai_subscription")
    assert _marks(keys, OWN(writer, "openai")) == [("exhausted", None, stored, limits.ENDED_BY_VERSION)]
    assert _marks(keys, OWN(writer)) == [("exhausted", None, None, None)]
    # a removal ends nothing, as before
    _wait(keys, 60)
    _limit(keys, OWN(writer, "openai"), "exhausted", session, at=_now(keys), until=until)
    _stored(keys, writer, "openai_subscription", removed=True)
    assert _marks(keys, OWN(writer, "openai"))[-1] == ("exhausted", None, None, None)


def test_the_windows_of_the_former_login_stop_holding_with_the_first_reading_the_endpoint_refuses(keys: Keys) -> None:
    """The windows a reading of the former login showed used up hold the session until the first reading of the new
    version. A setup token's reading is refused (`unavailable`): the usage area drops the windows read before it, and
    the hub decides again for the sessions that wait on the own subscription, which then run on the new login."""
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    meter.subscribe(writer)
    meter.desk.online(meter.low)
    later = format_time(_now(keys) + timedelta(days=4))
    assert meter.quota(writer.id, window("seven_day", 100, later), fetched=format_time(_now(keys))) == ("ok", None)
    session = _session(keys)
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    assert order.wait_until is not None
    # the owner stores a setup token of another account: the windows of the former login still hold
    _wait(keys, 60)
    _new_version(keys, writer.id)
    _stored(keys, writer.id)
    settings.bind(keys.hub.config)
    assert _waits(keys, session)
    # the measuring device polls the new version at once; the usage endpoint refuses the setup token
    meter.desk.online(meter.low)
    unreadable = {"owner_id": writer.id, "unavailable": True, "fetched_at": format_time(_wait(keys, 1))}
    assert meter.status("quota", unreadable, meter.low) == ("ok", None)
    assert _current(keys, session)[1:5] == ("subscription", "own", None, None)
