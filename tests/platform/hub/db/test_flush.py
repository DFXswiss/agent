"""U-HUB-db (ADR-1191 section 4, `agent_hub.db.flush`, V23 of docs/platform/hub-call-inventory/): a transaction marked
`later` commits without waiting for the flush of the write-ahead log, for that transaction only; `now` takes the wait
back; the request being processed is marked with it, and its write log row follows: the first row of its window commits
the same way, a refusal's row and the row of an unmarked request wait for the disk as before. Before a repeat row names
such a first row, the read log confirms it with one read by the chain's primary key and appends a lost one again
(`ReadLog._confirmed`)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit import recorder
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, StoredAudit, read_audit
from agent_hub.auth.keys import Principal
from agent_hub.db import flush
from agent_hub.db import pool as pool_module
from agent_hub.http import readlog, writelog
from agent_hub.http.readlog import ReadLog, read_row
from tests.platform.hub.conftest import FIXED_NOW, uuid7

Pool = ConnectionPool[psycopg.Connection[Any]]


def setting(connection: psycopg.Connection[Any]) -> str:
    row = connection.execute("SELECT pg_catalog.current_setting('synchronous_commit')").fetchone()
    assert row is not None
    return str(row[0])


def test_later_and_now_hold_for_the_transaction_only(writer: psycopg.Connection[Any]) -> None:
    """`later` turns the wait off for the current transaction, `now` on again; the connection's next transaction (the
    next borrower of a pooled connection) waits as before. Outside a request neither marks anything."""
    assert setting(writer) == "on"
    with writer.transaction():
        flush.later(writer)
        assert setting(writer) == "off"
        flush.now(writer)
        assert setting(writer) == "on"
        flush.later(writer)
    assert setting(writer) == "on"
    with writer.transaction():
        assert setting(writer) == "on"


def test_the_request_being_processed_is_marked(writer: psycopg.Connection[Any]) -> None:
    """The recording of the request carries the last word of the transaction: `later` marks it, `now` takes it back."""
    marks: list[bool] = []
    with recorder.recording() as found, writer.transaction():
        marks.append(found.flush_later)
        flush.later(writer)
        marks.append(found.flush_later)
        flush.now(writer)
        marks.append(found.flush_later)
        flush.later(writer)
    marks.append(found.flush_later)
    assert marks == [False, True, False, True]
    recorder.flush_later(True)  # outside a request: nothing to mark, no failure
    assert recorder.RECORDER.get() is None


def test_a_later_synchronous_commit_puts_it_on_the_disk(hub_pool: Pool, writer: psycopg.Connection[Any]) -> None:
    """The log is flushed in its order: the next synchronous commit of any transaction flushes the one that committed
    without the wait."""
    insert = "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES (%s, %s, %s)"
    key = "device." + "0" * 32
    with hub_pool.connection() as connection, connection.transaction():
        flush.later(connection)
        connection.execute(insert, (key, "later", FIXED_NOW))
    [(written,)] = writer.execute("SELECT pg_catalog.pg_current_wal_insert_lsn()").fetchall()
    with writer.transaction():  # a synchronous commit of another transaction
        writer.execute(insert, (key, "now", FIXED_NOW))
    [(flushed,)] = writer.execute(
        "SELECT pg_catalog.pg_current_wal_flush_lsn() >= %s::pg_lsn", (str(written),)
    ).fetchall()
    assert flushed is True


def _row() -> AuditRow:
    actor = Principal(kind="session", key_id="session." + "0" * 32, principal_id=uuid7(), actor_kind="user")
    return read_row(actor, resource="me", status=200, path_params={}, query={}, at=FIXED_NOW)


def _write_row(route: str = "/v1/device/work-start") -> AuditRow:
    actor = Principal(kind="device", key_id="device." + "0" * 32, principal_id=uuid7(), actor_kind="device")
    return writelog.guard_row(
        actor, method="POST", route=route, status=200, code="ok", path_params={}, query={}, at=FIXED_NOW
    )


def _committing(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The setting `synchronous_commit` of every transaction of the read log, read right before its commit."""
    seen: list[str] = []
    original = pool_module.transaction

    @contextmanager
    def transaction(pool: Pool) -> Iterator[psycopg.Connection[Any]]:
        with original(pool) as connection:
            yield connection
            seen.append(setting(connection))

    monkeypatch.setattr(readlog, "transaction", transaction)
    return seen


@pytest.mark.parametrize("kind", ["read", "write"])
@pytest.mark.parametrize(("flush_later", "expected"), [(True, "off"), (False, "on")])
def test_the_first_row_of_a_window_follows_its_request(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, kind: str, flush_later: bool, expected: str
) -> None:
    """`ReadLog.admit` with `flush_later`: the transaction of the window's first row commits without the wait, whether
    the row is appended with a wait for the lock (a write log row) or only while it is free (a read); a repeat of the
    window writes nothing; without it the row waits for the disk as before. The window keeps the row's hash only while
    it is unsure."""
    seen = _committing(monkeypatch)
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: 0.0, clock=lambda: FIXED_NOW)
    row = _row() if kind == "read" else _write_row()
    log.admit(row, flush_later=flush_later)
    log.admit(row, flush_later=flush_later)
    assert seen == [expected]
    [window] = log._open.values()
    assert window.unsure is flush_later
    assert (window.first_hash is not None) is flush_later
    with hub_pool.connection() as connection:
        assert setting(connection) == "on"  # the pooled connection's next borrower waits as before


def test_a_first_row_that_waits_for_its_place_waits_for_the_disk(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A first row stored to wait for its place in the chain (the audit lock is held) commits with the wait, whatever
    the request: no later check names it, so it is never left to a flush that a crash could lose."""
    seen = _committing(monkeypatch)
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: 0.0, clock=lambda: FIXED_NOW)
    with hub_pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        log.admit(_row(), flush_later=True)
    assert seen == ["on"]
    [window] = log._open.values()
    assert (window.waiting is not None, window.unsure) == (True, False)


def _lose(window: Any) -> None:
    """The crash of the database lost the window's first row and another row took its `seq`: the chain's row at that
    `seq` carries another hash than the window kept."""
    window.first_hash = "0" * 64


def _stored(pool: Pool) -> list[StoredAudit]:
    with pool.connection() as connection:
        return list(read_audit(connection))


def _repeats(pool: Pool) -> list[StoredAudit]:
    return [item for item in _stored(pool) if item.row.action == "audit.repeat"]


def test_a_repeat_row_names_a_first_row_that_is_still_there(hub_pool: Pool) -> None:
    """The first row that committed without the wait is read once by its `seq` before its repeat row names it; found
    with its hash, it is named as it is and nothing is appended again."""
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0], clock=lambda: FIXED_NOW)
    row = _write_row()
    log.admit(row, flush_later=True)
    log.admit(row, flush_later=True)
    [first] = [item for item in _stored(hub_pool) if item.row.action == "request.write"]
    now[0] = 10.0
    assert log.flush(all_windows=False) == 1
    assert [item for item in _stored(hub_pool) if item.row.action == "request.write"] == [first]
    [repeat] = _repeats(hub_pool)
    assert repeat.row.detail["first_seq"] == first.seq


@pytest.mark.parametrize("final", [False, True])
def test_a_lost_first_row_of_a_window_without_repeats_is_appended_again(hub_pool: Pool, final: bool) -> None:
    """A window whose only row is the first one (no repeat) ends after a crash lost that row: the sweep - an expired
    window's, or the final one of `stop` - confirms it all the same and appends it again, and writes no repeat row.
    Without the crash the confirmed row stays as it is and nothing is appended."""
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0], clock=lambda: FIXED_NOW)
    lost_row, kept_row = _write_row(), _write_row("/v1/device/run-placements/cancel")
    log.admit(lost_row, flush_later=True)
    log.admit(kept_row, flush_later=True)
    windows = {window.first.detail["route"]: window for window in log._open.values()}
    lost = windows["/v1/device/work-start"].first_seq
    _lose(windows["/v1/device/work-start"])
    now[0] = 10.0
    written = log.flush(final=True) if final else log.flush(all_windows=False)
    assert written == 0  # no repeat row
    assert log.pending() == 0
    firsts = [item for item in _stored(hub_pool) if item.row.action == "request.write"]
    routes = [item.row.detail["route"] for item in firsts]
    assert routes.count("/v1/device/work-start") == 2  # the first row appended again
    assert routes.count("/v1/device/run-placements/cancel") == 1  # confirmed, not appended again
    assert windows["/v1/device/work-start"].first_seq != lost
    assert _repeats(hub_pool) == []
    assert all(not window.unsure for window in windows.values())


def test_a_lost_first_row_is_appended_again_before_its_repeat_row_names_it(hub_pool: Pool) -> None:
    """A crash of the database lost the first row, and another row took its `seq` (simulated: the chain's row at that
    `seq` carries another hash than the window kept). The sweep finds it by the one read, appends the first row again
    and its repeat row names the new `seq`, never the other row."""
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0], clock=lambda: FIXED_NOW)
    row = _write_row()
    log.admit(row, flush_later=True)
    log.admit(row, flush_later=True)
    [window] = log._open.values()
    _lose(window)
    lost = window.first_seq
    now[0] = 10.0
    assert log.flush(all_windows=False) == 1
    firsts = [item for item in _stored(hub_pool) if item.row.action == "request.write"]
    assert len(firsts) == 2
    assert firsts[1].seq != lost
    assert dict(firsts[1].row.detail) == dict(firsts[0].row.detail)
    [repeat] = _repeats(hub_pool)
    assert repeat.row.detail["first_seq"] == firsts[1].seq
    assert (window.unsure, window.first_hash) == (False, None)


def test_a_lost_first_row_waits_for_the_next_sweep_while_the_audit_lock_is_held(hub_pool: Pool) -> None:
    """The sweep never waits for the audit lock: while another transaction holds it, the window whose first row was
    lost stays ended with its repeats for the next sweep, and a window whose first row is confirmed is written."""
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0], clock=lambda: FIXED_NOW)
    lost_row, kept_row = _write_row(), _write_row("/v1/device/run-placements/cancel")
    for row in (lost_row, lost_row, kept_row, kept_row):
        log.admit(row, flush_later=True)
    windows = {window.first.detail["route"]: window for window in log._open.values()}
    _lose(windows["/v1/device/work-start"])
    now[0] = 10.0
    with hub_pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert log.flush(all_windows=False) == 1  # the confirmed window's row, stored to wait for its place
    assert log.pending() == 1
    assert windows["/v1/device/work-start"].unsure is True
    assert log.flush(all_windows=False) == 1
    assert log.pending() == 0
    firsts = [item for item in _stored(hub_pool) if item.row.detail.get("route") == "/v1/device/work-start"]
    assert len([item for item in firsts if item.row.action == "request.write"]) == 2


def test_the_read_of_the_first_rows_fails_and_every_window_waits(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed read puts the whole batch back for the next sweep, in its order, and raises."""
    now = [0.0]
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: now[0], clock=lambda: FIXED_NOW)
    row = _write_row()
    log.admit(row, flush_later=True)
    log.admit(row, flush_later=True)
    now[0] = 10.0

    def broken(connection: Any, noted: Any) -> Any:
        raise psycopg.OperationalError("gone")

    monkeypatch.setattr(readlog, "committed", broken)
    with pytest.raises(psycopg.OperationalError):
        log.flush(all_windows=False)
    assert log.pending() == 1
    monkeypatch.undo()
    assert log.flush(all_windows=False) == 1


class _Log:
    """A read log that records how `settle` hands it a row."""

    def __init__(self) -> None:
        self.admitted: list[bool] = []

    def admit(self, row: AuditRow, query: str = "", *, flush_later: bool = False) -> None:
        self.admitted.append(flush_later)


@pytest.mark.parametrize(
    ("marked", "status", "expected"),
    [(True, 200, True), (False, 200, False), (True, 404, False), (True, 500, False)],
)
def test_settle_hands_the_mark_of_a_success_on(hub_pool: Pool, marked: bool, status: int, expected: bool) -> None:
    """The write log row of a success whose request was marked commits without the wait; a refusal's row (its route's
    transaction was rolled back) and an unmarked request's row wait for the disk."""
    log = _Log()
    recorded = recorder.Recording(flush_later=marked)
    row = writelog.guard_row(
        Principal(kind="device", key_id="device." + "0" * 32, principal_id=uuid7(), actor_kind="device"),
        method="POST",
        route="/v1/device/work-start",
        status=status,
        code="ok" if status < 400 else "unknown",
        path_params={},
        query={},
        at=FIXED_NOW,
    )
    assert writelog.settle(hub_pool, log, recorded, row, status=status, query="")  # type: ignore[arg-type]
    assert log.admitted == [expected]
