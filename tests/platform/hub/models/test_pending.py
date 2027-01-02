"""U-HUB-models (ADR-818 section 6, ADR-1191 section 4 "accept and return"; migration
`20261218193348_access_pending`): a change that can change the model access of live sessions writes its fact and one
open row of `hub.access_pending` in its own transaction, and the notification worker decides the sessions right after
the answer, one session per transaction (`agent_hub.models.pending`). `GET /v1/me` counts a person's open rows until
the worker made them; the job `models.access_pending` decides the rows left over. Through the real routes, the real
notification worker and a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs import turns
from agent_hub.models import access, jobs, limits, lists, occasions, pending
from agent_hub.models import signals as model_signals
from agent_hub.models.access import SHARED
from agent_hub.notifications import signals as worker
from agent_hub.sessions import model_wake
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.models.pending_support import drained, left, open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _decide, _further, _log, _session, _settings
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_occasions import OWN, SUBSCRIPTION, _mark, _placed

NO_CHILD = {"pending": 0, "oldest_requested_at": None}
ME_NONE = {"pending": 0, "oldest_requested_at": None, "failed": 0, "children": NO_CHILD}


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _me(keys: Keys) -> Any:
    response = keys.bill.scene.writer.browser.get("/v1/me")
    assert response.status_code == 200, response.text
    return response.json()["access_decisions"]


def _waiting(keys: Keys) -> tuple[str, str]:
    """A session of the writer that waits for its used-up own subscription while the organization's subscription is
    free, and that subscription: a change of the writer's fallback moves it (`test_occasions`)."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    session, _order = _placed(keys)
    _mark(keys, OWN(writer), "exhausted", session, until=_now(keys) + timedelta(hours=2))
    left(
        keys,
        lambda connection, effects: pending.sessions(connection, effects, [UUID(session)], "observation", _now(keys)),
    )
    assert _current(keys, session)[4] is not None  # it waits
    return session, pooled


def test_the_worker_decides_after_the_answer_and_me_shows_it_open_until_then(keys: Keys) -> None:
    """The real path: the settings answer at once with the open decision kept; the worker, held back here by a piece
    of work queued before, decides it after the answer; `GET /v1/me` serves the open count until then."""
    session, pooled = _waiting(keys)
    writer = keys.bill.scene.writer
    assert _me(keys) == ME_NONE
    gate, started = threading.Event(), threading.Event()

    def held(_context: Any) -> None:
        started.set()
        gate.wait(10)

    body = {"model_access": "auto", "model_id": None, "locale": "en"}
    with real_decisions(keys.hub):
        worker.queue(held, worker.DECISIONS)
        assert started.wait(10)
        answered = writer.browser.put(
            "/v1/me/settings", json={**body, "fallback": {"own_to_dfx": True, "operator_to_platform": True}}
        )
        assert answered.status_code == 200, answered.text
        # answered, not decided yet: the order stays, and the person sees the open decision with its request's time
        assert _current(keys, session)[0] == 2
        assert _me(keys) == {**ME_NONE, "pending": 1, "oldest_requested_at": format_time(_now(keys))}
        gate.set()
        worker.wait()
    assert _me(keys) == ME_NONE
    assert _current(keys, session)[1:5] == ("subscription", SHARED, pooled, None)
    assert _log(keys, session)[-1][1] == access.SETTING
    # the last one begins the pass that computes the person's stored model lists again (ADR-5092)
    assert model_signals.SUBSCRIBERS[pending.SIGNAL] == [pending.on_pending, model_wake.on_access, lists.on_personal]


def _stored_login(keys: Keys) -> tuple[str, str, str]:
    """A login its owner stored, whose row is due for the job; the key of the row."""
    writer = UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), writer, SUBSCRIPTION, _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    [(occasion, subject, trigger)] = keys.rows("SELECT occasion, subject, trigger FROM hub.access_pending")
    return str(occasion), str(subject), str(trigger)


TRIED = "SELECT attempts, decided_at IS NULL FROM hub.access_pending"


def test_the_note_of_a_failed_look_does_not_wait_for_the_audit_lock(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: the row of a stored login that was refused several times waits long for the audit lock, and
    its look then fails. Another writer gets the lock before the failure is noted, which needs none: the attempt
    counts, and the row does not have to begin again."""
    row = _stored_login(keys)
    for _ in range(4):
        pending.LEFT._refused(row)
    free = threading.Event()

    def writes() -> None:
        with held(keys.hub.pool):
            free.wait(30)

    other = threading.Thread(target=writes, daemon=True)
    waiting = "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = 0 AND objid = %s"

    def refused(*_args: Any, **_options: Any) -> list[UUID]:
        other.start()  # the look holds the lock to its end, and the other writer is next
        ends = time.monotonic() + 20
        while not keys.rows(waiting, AUDIT_LOCK):
            assert time.monotonic() < ends, "the other writer does not queue"
            time.sleep(0.01)
        raise RuntimeError("the hub's own state")

    monkeypatch.setattr(occasions, "credential_sessions", refused)
    try:
        assert brief(lambda: pending.left_over(keys.hub)) == 1
        assert other.is_alive()
        assert keys.rows(TRIED) == [(1, True)]
        assert (pending.LEFT.left(), pending._PART) == ({}, {})
    finally:
        free.set()
        other.join(20)


def test_a_note_of_a_failed_look_that_is_refused_leaves_the_row_as_it_is(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another transaction holds the row: no attempt counts, and the row comes first in the next pass, which looks
    again: what failed before and was not noted does not count against a look that succeeds."""
    row = _stored_login(keys)
    real = occasions.credential_sessions

    def refused(*_args: Any, **_options: Any) -> list[UUID]:
        raise RuntimeError("the hub's own state")

    def holding(expected: dict[tuple[str, str, str], int]) -> None:
        with keys.hub.pool.connection() as other, other.transaction():
            other.execute("SELECT 1 FROM hub.access_pending FOR UPDATE")
            assert brief(lambda: pending.left_over(keys.hub)) == 1
        assert (keys.rows(TRIED), pending.LEFT.left()) == ([(0, True)], expected)

    monkeypatch.setattr(occasions, "credential_sessions", refused)
    holding({row: 1})
    assert pending.left_over(keys.hub) == 1
    assert (keys.rows(TRIED), pending.LEFT.left()) == ([(1, True)], {})
    keys.execute("UPDATE hub.access_pending SET attempts = 0, retry_at = NULL")
    holding({row: 1})
    monkeypatch.setattr(occasions, "credential_sessions", real)
    assert pending.left_over(keys.hub) == 1
    assert (keys.rows(TRIED), pending.LEFT.left(), pending._PART) == ([(0, False)], {}, {})


def test_only_a_stored_own_login_waits_long_while_its_sessions_are_found(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: a wait above `turns.HOLDING_MS` takes the audit lock first, so only a transaction that may
    write gets one. The sessions of every other row are found without that lock, however often the row was refused."""
    writer = UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), writer, _now(keys))
        pending.credential(connection, Effects(), writer, SUBSCRIPTION, _now(keys), record=UUID(uuid7()))
        pending.credential(connection, Effects(), writer, SUBSCRIPTION, _now(keys), removed=True)
        pending.credential(connection, Effects(), writer, SUBSCRIPTION, _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    rows = keys.rows("SELECT occasion, subject, trigger FROM hub.access_pending ORDER BY pos")
    for occasion, subject, trigger in rows:
        for _ in range(4):
            pending.LEFT._refused((occasion, subject, trigger))
    found: list[tuple[str, int]] = []
    real = pending.asked
    mine = (
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()"
        " AND classid = 0 AND objid = %s"
    )

    def asked(connection: Any, row: pending.Pending, *rest: Any) -> list[UUID]:
        [(locks,)] = connection.execute(mine, (AUDIT_LOCK,)).fetchall()
        name = f"{row.occasion} {row.subject.rpartition('/')[2]}"
        found.append((name if row.record_id is None else "record", int(locks)))
        return real(connection, row, *rest)

    monkeypatch.setattr(pending, "asked", asked)
    assert pending.left_over(keys.hub) == 4
    assert found == [(f"owner {writer}", 0), ("record", 0), ("credential removed", 0), ("credential stored", 1)]
    assert (open_count(keys), pending.LEFT.left()) == (0, {})


def test_a_stored_login_is_looked_at_for_a_session_seen_before_it(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A login ends the blocks of the one before from its commit on (`limits._RENEWING`), so a session without an
    access because of the block gets the login with the first row that looks at it, here one before the login's. The
    row of the login writes the end of the block itself, so what the same read of rows saw before it no longer holds:
    it looks at the session again, which keeps its order."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    _settings(keys, "subscription")
    session = _session(keys)
    _mark(keys, OWN(writer), "blocked", session)
    _decide(keys, session, _now(keys), applied=True)
    assert _current(keys, session)[1] is None
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
        pending.credential(connection, Effects(), UUID(writer), SUBSCRIPTION, _now(keys))
    looked: list[tuple[UUID, bool]] = []
    real = access.changes

    def changes(connection: Any, found: UUID, *args: Any, **options: Any) -> bool:
        looked.append((found, real(connection, found, *args, **options)))
        return looked[-1][1]

    monkeypatch.setattr(access, "changes", changes)
    assert pending.drain(keys.hub) == 2
    assert looked == [(UUID(session), True), (UUID(session), False)]
    assert _current(keys, session)[1:3] == ("subscription", "own")
    assert _log(keys, session)[-1][1] == access.READING
    assert keys.rows("SELECT count(*) FROM hub.access_limit WHERE kind = 'blocked' AND ended_at IS NULL") == [(0,)]
    assert open_count(keys) == 0


def test_a_stored_login_alone_leads_to_the_look_at_its_session(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """No earlier row of the queue names the session, which has no access because of the block: the row of the stored
    login finds it, looks at it once, gives it its own subscription again with the login as the recorded trigger, and
    writes the end of the block."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    _settings(keys, "subscription")
    session = _session(keys)
    _mark(keys, OWN(writer), "blocked", session)
    _decide(keys, session, _now(keys), applied=True)
    assert _current(keys, session)[1] is None
    blocks = "SELECT count(*) FROM hub.access_limit WHERE kind = 'blocked' AND ended_at IS NULL"
    assert keys.rows(blocks) == [(1,)]
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(writer), SUBSCRIPTION, _now(keys))
    looked: list[UUID] = []
    real = access.changes

    def changes(connection: Any, found: UUID, *args: Any, **options: Any) -> bool:
        looked.append(found)
        return real(connection, found, *args, **options)

    monkeypatch.setattr(access, "changes", changes)
    assert pending.drain(keys.hub) == 1
    assert looked == [UUID(session)]
    assert _current(keys, session)[1:3] == ("subscription", "own")
    assert _log(keys, session)[-1][1] == access.STORED
    assert keys.rows(blocks) == [(0,)]
    assert open_count(keys) == 0


def test_many_readings_look_at_a_waiting_session_once(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: every row of a reading looked at every waiting session again and read the releases again, so the
    work was rows times sessions. One read of rows looks at a session once and reads the releases once."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")  # there is none: the session has no access, and its order stays
    session = _session(keys)
    _decide(keys, session, _now(keys), applied=True)
    assert _current(keys, session)[1] is None
    read = [OWN(writer), limits.own_key(writer, "openai"), *(str(uuid7()) for _ in range(3))]
    looked: list[UUID] = []
    released: list[int] = []
    real_changes, real_released = access.changes, shared.released_in

    def changes(connection: Any, found: UUID, *args: Any, **options: Any) -> Any:
        looked.append(found)
        return real_changes(connection, found, *args, **options)

    def released_in(*args: Any, **options: Any) -> Any:
        released.append(1)
        return real_released(*args, **options)

    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.accesses(connection, Effects(), read, access.READING, _now(keys))
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
    monkeypatch.setattr(access, "changes", changes)
    monkeypatch.setattr(occasions, "released_in", released_in)
    assert pending.drain(keys.hub) == len(read) + 1
    assert looked == [UUID(session)]
    assert released == [1]
    assert open_count(keys) == 0
    # a later fact is looked at again
    keys.hub.clock.advance(1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
    assert pending.drain(keys.hub) == 1
    assert looked == [UUID(session)] * 2


def test_a_held_audit_lock_neither_holds_the_job_nor_counts_as_a_failure(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: the row the lock left over stays open as it is, without a failed attempt, and the next pass
    decides it once. It keeps its place in front, with the longer wait, when a device reports on it again."""
    session = _placed(keys)[0]
    monkeypatch.setattr(access, "changes", lambda *_args: True)
    decided: list[str] = []
    decide_again = access.decide_again

    def counted(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        found = decide_again(connection, sessions, *args, **options)
        decided.extend(str(session) for session in sessions)
        return found

    monkeypatch.setattr(access, "decide_again", counted)

    def reported() -> None:
        with keys.hub.pool.connection() as connection, connection.transaction():
            pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
        keys.hub.clock.advance(pending.GRACE_SECONDS)

    row = ("session", session, access.READING)
    reported()
    with held(keys.hub.pool):
        assert brief(lambda: pending.left_over(keys.hub)) == 1
        assert (_me(keys)["pending"], _me(keys)["failed"], pending.LEFT.left()) == (1, 0, {row: 1})
        reported()
        assert brief(lambda: pending.left_over(keys.hub)) == 1
        assert pending.LEFT.left() == {row: 2}
    assert decided == []
    assert pending.left_over(keys.hub) == 1
    assert (_me(keys), pending.LEFT.left(), pending._PART) == (ME_NONE, {}, {})
    assert decided == [session]


def test_the_job_decides_every_session_of_a_row_while_writers_queue_for_the_audit_lock(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; the job decides its rows all
    the same, also a stored login's, which locks its tasks before any decision, and no row counts a failed attempt."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    sessions = sorted(_placed(keys)[0] for _ in range(2))
    _mark(keys, OWN(writer), "blocked", sessions[0])
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(writer), SUBSCRIPTION, _now(keys))
        pending.owner(connection, Effects(), UUID(writer), _now(keys))
        pending.sessions(connection, Effects(), [UUID(sessions[1])], access.READING, _now(keys))
    assert open_count(keys) == 3
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    decided: set[str] = set()
    decide_again = access.decide_again

    def counted(connection: Any, asked: Any, *args: Any, **options: Any) -> Any:
        found = decide_again(connection, asked, *args, **options)
        decided.update(str(session) for session in asked)
        return found

    monkeypatch.setattr(access, "changes", lambda *_args: True)  # the look before the lock finds a change in each
    monkeypatch.setattr(access, "decide_again", counted)
    with queued(keys.hub.config.database):
        passes_until(lambda: open_count(keys) == 0, lambda: pending.left_over(keys.hub))
    assert sorted(decided) == sessions
    assert (_me(keys), pending.LEFT.left(), pending._PART) == (ME_NONE, {}, {})
    assert keys.rows("SELECT max(attempts) FROM hub.access_pending") == [(0,)]
    assert keys.rows("SELECT count(*) FROM hub.access_limit WHERE kind = 'blocked' AND ended_at IS NULL") == [(0,)]


def test_a_row_left_over_goes_on_with_the_sessions_it_did_not_decide(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row of many sessions whose pass ends at a held lock decides only the rest in the next one, so it comes to its
    end however often a lock is held."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    first, second = sorted(_placed(keys)[0] for _ in range(2))
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), UUID(writer), _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    decided: list[str] = []
    decide_again = access.decide_again

    def once_held(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        decided.extend(str(session) for session in sessions)
        if decided == [first, second]:
            raise psycopg.errors.LockNotAvailable
        return decide_again(connection, sessions, *args, **options)

    monkeypatch.setattr(access, "changes", lambda *_args: True)  # the look before the lock finds a change in each
    monkeypatch.setattr(access, "decide_again", once_held)
    assert pending.left_over(keys.hub) == 1
    assert _me(keys)["pending"] == 1
    assert pending.left_over(keys.hub) == 1
    assert decided == [first, second, second]
    assert (_me(keys), pending._PART) == (ME_NONE, {})


def test_a_row_of_many_sessions_stops_between_two_of_them_when_its_pass_is_over(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each session of a row waits for the audit lock by itself, so the pass is over after a second of them and the
    next one goes on: each session is decided once, and no attempt counts as failed."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    first, second = sorted(_placed(keys)[0] for _ in range(2))
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), UUID(writer), _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    now, refusals, decided = [0.0], [2], list[str]()
    decide_again = access.decide_again

    def slow(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        if refusals[0]:  # so its next waits are longer than the first two, and their time counts
            refusals[0] -= 1
            raise psycopg.errors.LockNotAvailable
        decided.extend(str(session) for session in sessions)
        now[0] += 1.0
        return decide_again(connection, sessions, *args, **options)

    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    monkeypatch.setattr(access, "changes", lambda *_args: True)  # the look before the lock finds a change in each
    monkeypatch.setattr(access, "decide_again", slow)
    for _ in range(2):
        assert pending.left_over(keys.hub) == 1
    assert (decided, refusals) == ([], [0])
    assert pending.left_over(keys.hub) == 1
    assert (decided, _me(keys)["pending"], list(pending.LEFT.left().values())) == ([first], 1, [2])
    assert pending.left_over(keys.hub) == 1
    assert decided == [first, second]
    assert (_me(keys), pending.LEFT.left(), pending._PART) == (ME_NONE, {}, {})


def test_a_pass_that_waited_long_for_a_stored_login_goes_on_after_it_in_the_next_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored own login that ends a block locks its tasks before the first session is decided, so its row could wait
    twice as long as a pass may: the pass ends after the first wait, and the next one does not lock the tasks again."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session, _order = _placed(keys)
    _mark(keys, OWN(writer), "blocked", session)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(writer), SUBSCRIPTION, _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    now, refusals, locked, looked = [0.0], [2], list[int](), list[UUID]()
    lock_tasks, changes = access.lock_tasks, access.changes

    def slow(*args: Any, **options: Any) -> Any:
        if refusals[0]:
            refusals[0] -= 1
            raise psycopg.errors.LockNotAvailable
        locked.append(1)
        now[0] += 1.0
        return lock_tasks(*args, **options)

    def look(connection: Any, found: UUID, *args: Any, **options: Any) -> Any:
        looked.append(found)
        return changes(connection, found, *args, **options)

    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    monkeypatch.setattr(access, "lock_tasks", slow)
    monkeypatch.setattr(access, "changes", look)
    for _ in range(3):
        assert pending.left_over(keys.hub) == 1
    assert (locked, looked, _me(keys)["pending"]) == ([1], [], 1)
    monkeypatch.setattr(access, "lock_tasks", lock_tasks)
    assert pending.left_over(keys.hub) == 1
    assert (locked, looked, _me(keys)) == ([1], [UUID(session)], ME_NONE)
    assert (pending.LEFT.left(), pending._PART) == ({}, {})


def test_a_row_opened_again_while_it_is_decided_stays_open(keys: Keys) -> None:
    """The worker closes only the version it decided (`pos`): a request that opened the row again meanwhile keeps it
    open, with its own time, for the next drain."""
    writer = UUID(keys.bill.scene.writer.id)
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, effects, writer, _now(keys))
        pending.owner(connection, effects, writer, _now(keys))  # one row, one signal per `Effects`
    assert effects.signals == [(pending.SIGNAL, {})]
    with keys.hub.pool.connection() as connection:
        with connection.transaction():
            [row] = pending.open_rows(connection, None, _now(keys))
        keys.hub.clock.advance(1)
        with connection.transaction():
            pending.owner(connection, Effects(), writer, _now(keys))
        assert pending.decide(keys.hub, connection, row) == []
    assert open_count(keys) == 1
    assert _me(keys) == {**ME_NONE, "pending": 1, "oldest_requested_at": format_time(_now(keys))}
    assert drained(keys) == []
    assert open_count(keys) == 0
    # writing nothing records nothing
    nothing = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, nothing, [], access.READING, _now(keys))
        pending.credential(connection, nothing, writer, "github", _now(keys))
    assert (nothing.signals, open_count(keys)) == ([], 0)


def test_a_failure_is_logged_served_and_tried_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither a failure to find the sessions nor one of a session's decision reaches the request, which answered
    already: each is logged, the other sessions are decided, and the row stays open with its failed attempt -
    `GET /v1/me` serves it as failed - until its next try, which doubles its wait each time and decides it."""
    session, _pooled = _waiting(keys)
    writer = UUID(keys.bill.scene.writer.id)

    def broken(_connection: Any, _owner: UUID) -> list[UUID]:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        patch.setattr(occasions, "owner_sessions", broken)
        assert left(keys, lambda connection, effects: pending.owner(connection, effects, writer, _now(keys))) == []
    failed = [record.getMessage() for record in caplog.records if "pending_failed" in record.getMessage()]
    assert failed == ["access.pending_failed occasion=owner trigger=setting error=RuntimeError"]
    requested = format_time(_now(keys))
    assert _me(keys) == {**ME_NONE, "pending": 1, "oldest_requested_at": requested, "failed": 1}
    # not before its next try, then the same row again: a failing session now, the wait doubles
    assert drained(keys) == []
    keys.hub.clock.advance(pending.RETRY_SECONDS)

    def refused(*_args: Any) -> bool:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "changes", refused)
        assert drained(keys) == []
    [(attempts, retry)] = keys.rows("SELECT attempts, retry_at FROM hub.access_pending WHERE decided_at IS NULL")
    assert (attempts, retry) == (2, _now(keys) + timedelta(seconds=2 * pending.RETRY_SECONDS))
    keys.hub.clock.advance(2 * pending.RETRY_SECONDS)
    assert drained(keys) == [session]
    assert _me(keys) == ME_NONE
    assert pending.retry_at(_now(keys), 30) == _now(keys) + timedelta(seconds=pending.RETRY_MAX_SECONDS)


def test_a_retried_store_keeps_a_block_made_after_it(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored own subscription ends the blocks the hub kept by its store; when its decision is made again later (a
    retry), a block a refusal of the new record made after the store holds."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session, _order = _placed(keys)
    _mark(keys, OWN(writer), "blocked", session)  # before the store: the store ends it
    stored = _now(keys)

    def refused(*_args: Any) -> bool:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "changes", refused)
        left(
            keys,
            lambda connection, effects: pending.credential(connection, effects, UUID(writer), SUBSCRIPTION, stored),
        )
    open_blocks = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND ended_at IS NULL"
    assert keys.rows(open_blocks, OWN(writer)) == [(0,)]
    keys.hub.clock.advance(5)
    _mark(keys, OWN(writer), "blocked", session)  # a refusal of the new record, after the store
    keys.hub.clock.advance(pending.RETRY_SECONDS)
    assert drained(keys) == [session]
    assert keys.rows(open_blocks, OWN(writer)) == [(1,)]


def test_a_device_report_and_a_reading_are_served_to_the_person_they_concern(keys: Keys) -> None:
    """The rows of a device's push name the person whose live sessions they concern: the owner of the session it
    reported on, the owner of an own subscription and of a further subscription's record; the key of a
    former token file of the platform, as a row left over from an earlier hub has it, names nobody."""
    writer = keys.bill.scene.writer.id
    session, _pooled = _waiting(keys)
    record = _further(keys, writer, 20)
    keys_read = [OWN(writer), record, "operator:max-01"]
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert pending.owners(connection, keys_read) == {
            OWN(writer): UUID(writer),
            record: UUID(writer),
            "operator:max-01": None,
        }
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
        pending.accesses(connection, Effects(), keys_read, access.READING, _now(keys))
    rows = keys.rows(
        "SELECT occasion, subject, user_id::text FROM hub.access_pending WHERE decided_at IS NULL ORDER BY pos"
    )
    assert sorted(rows) == sorted(
        [
            ("session", session, writer),
            ("access", OWN(writer), writer),
            ("access", record, writer),
            ("access", "operator:max-01", None),
        ]
    )
    assert _me(keys)["pending"] == 3
    # the row that names nobody is served to the platform's operators (`GET /v1/me` of a user with a platform role)
    with keys.hub.pool.connection() as connection:
        served = pending.open_count(connection, UUID(writer), platform=True)
    assert served["platform"] == {"pending": 1, "oldest_requested_at": format_time(_now(keys)), "failed": 0}
    assert "platform" not in _me(keys)
    drained(keys)
    assert _me(keys) == ME_NONE


def test_the_job_decides_the_rows_left_over_at_a_time_not_long_past(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row whose signal was lost (a hub that stopped after the commit) is the job's once it is older than the
    grace: it is decided then, at the hub's time less the grace - a fresh row at its request's time. Many rows are
    read in batches."""
    session, _pooled = _waiting(keys)
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    asked: list[datetime] = []
    real = access.changes

    def changes(connection: Any, found: UUID, now: datetime, verified: Any) -> bool:
        asked.append(now)
        return real(connection, found, now, verified)

    monkeypatch.setattr(access, "changes", changes)
    requested = _now(keys)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.task(connection, Effects(), task, access.MODEL, requested, user=UUID(keys.bill.scene.writer.id))
        # further tasks without a live session: more rows than one read takes
        for _ in range(pending.BATCH):
            pending.task(connection, Effects(), UUID(uuid7()), access.MODEL, requested, user=UUID(uuid7()))
    assert pending.left_over(keys.hub) == 0  # the worker's alone while younger than the grace
    keys.hub.clock.advance(pending.GRACE_SECONDS + 50)
    assert pending.left_over(keys.hub) == pending.BATCH + 1
    assert asked == [_now(keys) - timedelta(seconds=pending.GRACE_SECONDS)]
    assert open_count(keys) == 0
    # a fresh row is decided at its request's time
    asked.clear()
    requested = _now(keys)
    keys.hub.clock.advance(2)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.task(connection, Effects(), task, access.CONSENT, requested, user=UUID(keys.bill.scene.writer.id))
    assert pending.drain(keys.hub) == 1
    assert asked == [requested]
    [job] = [found for found in jobs.JOBS if found.name == "models.access_pending"]
    assert (job.interval_seconds, job.run) == (pending.JOB_SECONDS, pending.left_over)
