"""U-HUB-db (ADR-1191 section 4, `agent_hub.db.flush`, V23 of docs/platform/hub-call-inventory/): a transaction marked
`later` commits without waiting for the flush of the write-ahead log, for that transaction only; `now` takes the wait
back; the request being processed is marked with it, and its write log row follows: the first row of its window commits
the same way, a refusal's row and the row of an unmarked request wait for the disk as before."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit import placement, recorder
from agent_hub.audit.chain import AuditRow
from agent_hub.auth.keys import Principal
from agent_hub.db import flush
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


@pytest.mark.parametrize(("flush_later", "expected"), [(True, "off"), (False, "on")])
def test_the_first_row_of_a_window_follows_its_request(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, flush_later: bool, expected: str
) -> None:
    """`ReadLog.admit` with `flush_later`: the transaction of the window's first row commits without the wait; a repeat
    of the window writes nothing; without it the row waits for the disk as before."""
    seen: list[str] = []
    original = placement.place

    def place(connection: psycopg.Connection[Any], row: AuditRow) -> AuditRow:
        seen.append(setting(connection))
        return original(connection, row)

    monkeypatch.setattr(readlog, "place", place)
    log = ReadLog(hub_pool, window=10.0, monotonic=lambda: 0.0, clock=lambda: FIXED_NOW)
    row = _row()
    log.admit(row, flush_later=flush_later)
    log.admit(row, flush_later=flush_later)
    assert seen == [expected]
    with hub_pool.connection() as connection:
        assert setting(connection) == "on"  # the pooled connection's next borrower waits as before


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
