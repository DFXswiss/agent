"""U-HUB-models (ADR-4686, KONZEPT E-106): a continuation of the hub that is due but held - behind the answer of another
session on the same subscription, or behind a limit of it - goes on naming a time, so its task never shows a wait for a
person while the platform continues it; past the bound, on a silent device and for a session a person stopped nothing
prolongs it. Against a real PostgreSQL."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.db.pool import transaction
from agent_hub.models import limits
from agent_hub.notices import model_wake as notices
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.scheduler import settings
from agent_hub.sessions import failover, model_wake
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.held_lock import brief, held
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.models.test_refused_login import LIMITED, _listed, _on_own

RATE = "model_rate_limit"
WAITS = ("blocked", "model_retry")


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    model_wake._Cursor.last = model_wake._FIRST
    yield
    settings.unbind()
    model_wake.KEPT.clear()


def _look(keys: Keys) -> dict[str, int]:
    found = model_wake.run(keys.hub.app.state.hub)
    attention_jobs.recheck(keys.hub.app.state.hub)
    return found


def _record(keys: Keys, session: str) -> tuple[tuple[str, str], datetime | None]:
    [(category, reason, until)] = keys.rows(
        "SELECT a.category, a.reason, a.wait_until FROM hub.task_attention a JOIN hub.session s"
        " ON s.task_id = a.task_id WHERE s.id = %s",
        session,
    )
    return (category, reason), until


def _planned(keys: Keys, count: int) -> list[tuple[str, datetime]]:
    """`count` refused sessions on one subscription with the hub's continuation of each, the oldest first; the clock
    stands at the last one's time."""
    sessions = _on_own(keys, keys.kind, count)
    for session in sessions:
        keys.bill.meter.desk.transition(session, "idle", RATE)
    keys.hub.clock.advance(30)
    assert _look(keys) == {"planned": count}
    found = keys.rows("SELECT session_id::text, due_at FROM hub.model_wake ORDER BY due_at, id")
    keys.hub.clock.advance((found[-1][1] - keys.hub.clock()).total_seconds())
    return [(row[0], row[1]) for row in found]


def test_a_continuation_that_follows_another_answer_names_its_next_time(keys: Keys, fleet: Fleet) -> None:
    [(first, _due), (later, due)] = _planned(keys, 2)
    assert [notice["session_id"] for notice in _listed(keys, fleet)] == [first]
    for look in range(15):
        assert _look(keys) == {}
        assert _record(keys, later) == (WAITS, min(due + timedelta(seconds=60 * (look + 1)), due + model_wake.HELD))
        keys.hub.clock.advance(60)
    _look(keys)
    keys.hub.clock.advance(60)  # the other one gave no answer within the bound
    _look(keys)
    assert _record(keys, later)[0] == ("needs_decision", "model_refused")
    assert keys.rows("SELECT count(*) FROM hub.model_wake") == [(2,)]


def test_a_continuation_behind_a_limit_names_its_end_and_is_hinted_then(
    keys: Keys, fleet: Fleet, published: MemoryPublisher
) -> None:
    [(session, _due)] = _planned(keys, 1)
    with transaction(keys.hub.pool) as connection:
        key = model_wake.accesses(connection, [UUID(session)])[UUID(session)]
    now = keys.hub.clock()
    ends = now + model_wake.HINTED + timedelta(hours=1)
    keys.execute(LIMITED, key, now, ends, now, session)
    assert _look(keys) == {}
    assert _record(keys, session) == (WAITS, ends)
    assert _listed(keys, fleet) == []
    keys.hub.clock.advance((ends - now).total_seconds())
    published.clear()
    assert _look(keys) == {}
    assert keys.device.id in [str(entry.audience.id) for entry in published.items() if entry.frame == NOTICE_HINT]
    assert [notice["session_id"] for notice in _listed(keys, fleet)] == [session]
    assert _record(keys, session)[0] == WAITS


def _handed(keys: Keys, room: int) -> list[str]:
    """The sessions whose continuation the device gets into an answer with that much room."""
    with transaction(keys.hub.pool) as connection:
        found = notices.listed(connection, UUID(keys.device.id), room, keys.hub.clock())
    return [item["session_id"] for item in found]


@pytest.mark.parametrize("page", [1, 2, 500])
def test_held_continuations_take_no_room_from_those_behind_them(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    """The oldest page is held completely, by the answer another session waits for or by a limit: the session on another
    access is handed all the same, and no page starts a second one on an access."""
    monkeypatch.setattr(notices, "DUE_PAGE_LIMIT", page)
    (first, _), (_second, _), (_third, _), (free, _) = _planned(keys, 4)
    other = _further(keys, keys.bill.scene.reader.id, 20)
    keys.execute("UPDATE hub.session_access SET source = 'shared', key = %s WHERE session_id = %s", other, free)
    assert _handed(keys, 4) == [first, free]
    assert _handed(keys, 1) == [first]
    with transaction(keys.hub.pool) as connection:
        key = model_wake.accesses(connection, [UUID(first)])[UUID(first)]
    now = keys.hub.clock()
    keys.execute(LIMITED, key, now, now + timedelta(hours=1), now, first)
    for room in (1, 3):
        assert _handed(keys, room) == [free]
    assert _handed(keys, 0) == []


@pytest.mark.parametrize("end", ["silent device", "stopped by a person"])
def test_what_nothing_prolongs(keys: Keys, monkeypatch: pytest.MonkeyPatch, end: str) -> None:
    [_first, (later, due)] = _planned(keys, 2)
    if end == "silent device":
        keys.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", keys.hub.clock(), keys.device.id)
    else:
        monkeypatch.setattr(failover, "held", lambda *_args: (True, False))
    _look(keys)
    assert keys.rows("SELECT retry_wait_until FROM hub.session WHERE id = %s", later) == [(due,)]
    keys.hub.clock.advance(60)
    _look(keys)
    assert _record(keys, later)[0] == ("needs_decision", "model_refused")


def test_a_failing_hold_stops_no_other(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _planned(keys, 2)

    def failing(*_args: Any) -> None:
        raise RuntimeError("planned to fail")

    monkeypatch.setattr(model_wake, "refresh_task", failing)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_wake"):
        assert model_wake.run(keys.hub.app.state.hub) == {}
    assert "model_wake hold task_id=" in caplog.text


def test_a_held_audit_lock_leaves_the_named_time_for_the_next_pass(keys: Keys) -> None:
    """ADR-4716 section 7: the pass ends within a moment and the next one names the time."""
    [_first, (later, due)] = _planned(keys, 2)
    with held(keys.hub.pool):
        assert brief(lambda: model_wake.run(keys.hub.app.state.hub)) == {}
    assert keys.rows("SELECT retry_wait_until FROM hub.session WHERE id = %s", later) == [(due,)]
    assert list(model_wake.KEPT.left().values()) == [1]
    assert _look(keys) == {}
    assert _record(keys, later) == (WAITS, due + timedelta(seconds=60))
    assert model_wake.KEPT.left() == {}


def test_the_time_a_held_continuation_names() -> None:
    now = datetime(2026, 12, 31, 12, tzinfo=UTC)
    limit = limits.Limit("own:x", limits.EXHAUSTED, now, now + timedelta(hours=3), None, UUID(int=1))
    assert model_wake._held_until(limit, now, now) == now + timedelta(hours=3)
    assert model_wake._held_until(replace(limit, until=None), now, now) == now + timedelta(seconds=60)
    assert model_wake._held_until(None, now - model_wake.HELD + timedelta(seconds=5), now) == now + timedelta(seconds=5)
    assert model_wake._held_until(None, now - model_wake.HELD, now) is None
    assert model_wake._held_until(replace(limit, kind=limits.BLOCKED), now, now) is None
