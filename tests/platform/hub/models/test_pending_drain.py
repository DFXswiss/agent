"""U-HUB-models (#4724): the queue of `hub.access_pending` keeps up while devices keep reporting and other transactions
hold the locks a decision needs (`agent_hub.models.pending`, "The queue keeps up"). Through a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.models import access, pending
from agent_hub.sessions.effects import Effects
from tests.platform.hub.models.pending_support import open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_occasions import _placed

SESSIONS = 5


@pytest.fixture
def sessions(keys: Keys) -> list[UUID]:
    return sorted(UUID(_placed(keys)[0]) for _ in range(SESSIONS))


def _reported(keys: Keys, found: list[UUID], trigger: str = access.OBSERVATION) -> None:
    """The report of a device on `found`: their rows are open with a new `pos`."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), found, trigger, keys.hub.clock())


def _looked(
    monkeypatch: pytest.MonkeyPatch, before: Any = lambda _session: None, *, changes: bool = False
) -> list[UUID]:
    """The sessions the drains look at, in order; `before` runs before each look, which answers `changes`."""
    looked: list[UUID] = []

    def look(_connection: Any, session: UUID, _now: datetime, _verified: Any) -> bool:
        before(session)
        looked.append(session)
        return changes

    monkeypatch.setattr(access, "changes", look)
    return looked


def _line(caplog: pytest.LogCaptureFixture) -> str:
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("access.pending_drained")]
    return line


def test_rows_reported_again_while_a_drain_is_under_way_are_closed_by_it(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every session is reported on again while the drain is at its first row, so its list is out of date for all the
    others. It closes each of them at the version it has by then, and leaves only the row reported on during its own
    decision."""
    _reported(keys, sessions)
    looked: list[UUID] = []
    looked = _looked(monkeypatch, lambda _session: None if looked else _reported(keys, sessions))
    assert pending.drain(keys.hub) == SESSIONS
    assert looked == sessions
    assert keys.rows("SELECT subject FROM hub.access_pending WHERE decided_at IS NULL") == [(str(sessions[0]),)]


def test_two_drains_at_once_decide_no_row_twice(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second drain has the same list while the first one is at its first row: it leaves that row alone and decides
    the others, which the first one then finds closed."""
    _reported(keys, sessions)
    reached, go_on = threading.Event(), threading.Event()

    def before(session: UUID) -> None:
        if session == sessions[0]:
            reached.set()
            assert go_on.wait(30)

    looked = _looked(monkeypatch, before)
    first = threading.Thread(target=pending.drain, args=(keys.hub,))
    first.start()
    try:
        assert reached.wait(30)
        assert pending.drain(keys.hub) == SESSIONS
        assert looked == sessions[1:]
    finally:
        go_on.set()
        first.join(30)
    assert looked == [*sessions[1:], sessions[0]]
    assert open_count(keys) == 0


def test_equal_decisions_of_a_session_are_made_once(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One push opens a row per trigger; both are closed by one look at the session. A report of a later time is looked
    at by itself."""
    _reported(keys, sessions)
    _reported(keys, sessions, access.READING)
    looked = _looked(monkeypatch)
    with caplog.at_level(logging.INFO, logger=pending.LOG.name):
        assert pending.drain(keys.hub) == 2 * SESSIONS
    assert looked == sessions
    assert f"rows={2 * SESSIONS} decided=0 unchanged={SESSIONS} combined={SESSIONS} held=0 failed=0" in _line(caplog)
    assert open_count(keys) == 0
    looked.clear()
    _reported(keys, sessions[:1])
    keys.hub.clock.advance(1)
    _reported(keys, sessions[:1], access.READING)
    pending.drain(keys.hub)
    assert looked == [sessions[0]] * 2


def test_a_held_lock_stops_no_row_after_it(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another transaction holds the task row of one session: the others are decided, its row stays open without a
    failed attempt, and the next drain decides it once the row is free."""
    _reported(keys, sessions)
    _looked(monkeypatch, changes=True)
    decided: list[UUID] = []
    real = access.decide_again

    def decide_again(connection: Any, asked: list[UUID], now: datetime, **options: Any) -> list[UUID]:
        found = real(connection, asked, now, **options)
        decided.extend(asked)
        return found

    monkeypatch.setattr(access, "decide_again", decide_again)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute(
            "SELECT 1 FROM hub.task WHERE id = (SELECT task_id FROM hub.session WHERE id = %s) FOR UPDATE",
            (sessions[0],),
        )
        with caplog.at_level(logging.INFO, logger=pending.LOG.name):
            pending.drain(keys.hub)
    assert decided == sessions[1:]
    assert " held=1 failed=0 " in _line(caplog)
    assert keys.rows("SELECT subject, attempts, retry_at FROM hub.access_pending WHERE decided_at IS NULL") == [
        (str(sessions[0]), 0, None)
    ]
    pending.drain(keys.hub)
    assert decided == [*sessions[1:], sessions[0]]
    assert open_count(keys) == 0


def test_a_row_without_effect_needs_no_lock_of_the_audit_chain(keys: Keys, sessions: list[UUID]) -> None:
    """The real decision: nothing changed for the sessions, so their rows are closed while another transaction holds
    the lock every writer needs."""
    _reported(keys, sessions)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        pending.drain(keys.hub)
        assert open_count(keys) == 0


def test_a_drain_does_not_wait_for_a_push_that_opens_a_row_again(
    keys: Keys, sessions: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push holds the row until its commit: the drain leaves that version open and goes on."""
    _reported(keys, sessions)
    _looked(monkeypatch)
    with keys.hub.pool.connection() as push, push.transaction():
        pending.sessions(push, Effects(), sessions[:1], access.OBSERVATION, keys.hub.clock())
        pending.drain(keys.hub)
        assert keys.rows("SELECT subject FROM hub.access_pending WHERE decided_at IS NULL") == [(str(sessions[0]),)]
    assert open_count(keys) == 1
    pending.drain(keys.hub)
    assert open_count(keys) == 0
