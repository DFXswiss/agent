"""The windows of the read log for reads whose first row the caller appends in a transaction of its own (ADR-063
section 3, `agent_hub.http.readlog.ReadLog.repeat_window`, `count`, `opened`; used by the outbox,
`agent_hub.outbox.handlers_audit`)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import AuditRow, AuditRowInvalid, StoredAudit, append_audit, read_audit
from agent_hub.auth.keys import Principal
from agent_hub.http.readlog import ReadLog, _Window, read_key, read_row
from tests.platform.hub.conftest import FIXED_NOW, uuid7

Pool = ConnectionPool[psycopg.Connection[Any]]


def _row(resource: str = "me") -> AuditRow:
    actor = Principal(kind="session", key_id="session." + "0" * 32, principal_id=uuid7(), actor_kind="user")
    return read_row(actor, resource=resource, status=200, path_params={}, query={}, at=FIXED_NOW)


def _append(pool: Pool, row: AuditRow) -> StoredAudit:
    with pool.connection() as connection:
        return append_audit(connection, row)


def _actions(pool: Pool) -> list[str]:
    with pool.connection() as connection:
        return [item.row.action for item in read_audit(connection)]


def test_repeat_window_validates_and_finds_only_a_stored_fresh_window(hub_pool: Pool) -> None:
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0])
    with pytest.raises(AuditRowInvalid):
        log.repeat_window(AuditRow(at=FIXED_NOW, actor_kind="user", action="read.nothing", result="ok"))
    row = _row()
    assert log.repeat_window(row) is None  # no window
    pending = log._open[read_key(row)] = _Window(opened=0.0, first=row, length=10.0)
    assert log.repeat_window(row) is None  # its first row is still being written
    pending.first_seq = 1
    assert log.repeat_window(row) is None  # its place is known but its write has not ended (`_recorded`, #1653)
    pending.stored.set()
    assert log.repeat_window(row) is pending
    now[0] = 10.0
    assert log.repeat_window(row) is None  # expired


def test_opened_then_counted_reads_give_one_repeat_row(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    row = _row()
    stored = _append(hub_pool, row)
    log.opened(stored)
    window = log.repeat_window(row)
    assert window is not None
    assert window.first_seq == stored.seq
    assert window.stored.is_set()
    log.count(row, window=window)
    log.count(row)  # a repeat of the same push: found by its key
    assert log.flush() == 1
    with hub_pool.connection() as connection:
        repeat = list(read_audit(connection))[-1]
    assert dict(repeat.row.detail) == {"action": "read.me", "repeats": 2, "first_seq": stored.seq, "window_s": 300}


def test_opened_keeps_a_fresh_window_and_replaces_an_expired_one(hub_pool: Pool) -> None:
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0])
    row = _row()
    first = _append(hub_pool, row)
    log.opened(first)
    log.count(row)
    second = _append(hub_pool, row)  # another writer appended the same key meanwhile
    log.opened(second)
    key = read_key(first.row)
    assert log._open[key].first_seq == first.seq
    now[0] = 10.0
    third = _append(hub_pool, row)
    log.opened(third)  # the expired window ends (its repeat waits for its row), the new one opens
    assert log._open[key].first_seq == third.seq
    assert log.pending() == 1
    assert log.flush() == 1
    assert _actions(hub_pool)[-1] == "audit.repeat"


def test_opened_keeps_at_most_max_keys(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool, max_keys=1)
    for resource in ("me", "me.devices"):
        log.opened(_append(hub_pool, _row(resource)))
    assert len(log._open) == 1


def test_count_goes_into_an_ended_window_or_admits_the_read(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    row = _row()
    log.opened(_append(hub_pool, row))
    window = log.repeat_window(row)
    assert window is not None
    window.repeats = 1
    with log._lock:  # the window ended (a sweep, more keys than max_keys) before the push committed
        log._end(read_key(row), window)
    log.count(row, window=window)
    assert window.repeats == 2
    assert log.flush() == 1
    # its repeat row is written: the next count has no window left and is admitted as a read of its own
    log.count(row, window=window)
    assert _actions(hub_pool) == ["read.me", "audit.repeat", "read.me"]
    # nor does a window that ended without repeats take it
    other = _row("me.devices")
    log.opened(_append(hub_pool, other))
    ended = log._open[read_key(other)]
    with log._lock:
        log._end(read_key(other), ended)
    log.count(other, window=ended)
    assert _actions(hub_pool)[-1] == "read.me.devices"
    assert ended.repeats == 0
