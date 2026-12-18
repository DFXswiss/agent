"""A read never waits for a writer of the audit chain (ADR-063 section 3 amendment of 2026-12-18, ADR-1191): while
another transaction holds the global audit lock, the first row of a read key is stored in `hub.audit_read_wait` and
committed before `ReadLog.admit` returns, and the read log's sweeper appends it to the chain once the lock is free
(`agent_hub.audit.readwait`). In production a `GET /v1/orgs/{org}/pulls/open-counts` waited 3558 ms for that lock.

Each test holds the lock in a real transaction of its own. The worker thread's executor is the outer block and the
lock the inner one, so a regression that blocks `admit` fails on the bound of `future.result`, the lock is released
when the inner block ends and the executor's exit then finds the thread done: the test fails, it never hangs."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, held, hold, read_audit, try_append_audits, verify_chain
from agent_hub.http import readlog
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.core.test_read_log import make_row, stored

Pool = ConnectionPool[psycopg.Connection[Any]]
WAITING = "SELECT id, action, chained_seq, refused_at FROM hub.audit_read_wait ORDER BY id"


@contextmanager
def audit_lock_held(pool: Pool) -> Iterator[None]:
    """Another transaction holds the global audit lock until the block ends (a chain writer before its commit)."""
    with pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def waiting_rows(pool: Pool) -> list[tuple[Any, ...]]:
    with pool.connection() as connection:
        return [tuple(row) for row in connection.execute(WAITING).fetchall()]


def status(pool: Pool) -> dict[str, Any]:
    with pool.connection() as connection:
        return readwait.status(connection)


def test_a_read_does_not_wait_for_the_audit_lock_and_is_chained_later(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        # a regression waits for the lock here: `result` fails after 10 s
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)  # a repeat in the window only counts
        # committed before the answer: the read's record, outside the chain while the lock is held
        [(waiting_id, action, chained_seq, refused_at)] = waiting_rows(hub_pool)
        assert (action, chained_seq, refused_at) == ("read.me", None, None)
        assert status(hub_pool) == {"waiting": 1, "oldest_at": "2026-11-21T12:00:00.123Z", "refused": 0}
        # the sweeper does not wait for the lock either: nothing is appended, the window stays open
        assert worker.submit(log.flush, all_windows=False).result(timeout=10) == 0
        assert log.pending() == 1
    assert stored(hub_pool) == []
    # the lock is free: the sweeper appends the waiting row, then the repeat that names its place
    assert log.flush() == 1
    first, repeat = stored(hub_pool)
    assert first.row.action == "read.me"
    assert (first.row.actor_id, first.row.at) == (row.actor_id, row.at)
    assert repeat.row.action == "audit.repeat"
    assert dict(repeat.row.detail) == {"action": "read.me", "repeats": 1, "first_seq": first.seq, "window_s": 300}
    assert waiting_rows(hub_pool) == [(waiting_id, "read.me", first.seq, None)]
    assert status(hub_pool) == {"waiting": 0, "oldest_at": None, "refused": 0}
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_free_lock_appends_the_read_at_once(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    log.admit(make_row())
    assert [item.row.action for item in stored(hub_pool)] == ["read.me"]
    assert waiting_rows(hub_pool) == []


def test_a_row_waiting_from_another_process_is_appended_once(hub_pool: Pool) -> None:
    """Two hub processes: the first stores a waiting row, the second's sweeper appends it; the first learns its place
    and writes its repeat with it, and no pass appends the row twice."""
    first_log, other_log = ReadLog(hub_pool), ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(first_log.admit, row).result(timeout=10)
        worker.submit(first_log.admit, row).result(timeout=10)
    assert other_log.flush() == 0  # the other process has no window, but appends the waiting row
    assert readwait.chain(hub_pool, FIXED_NOW) == {}  # nothing waits any more
    assert readwait.chained(hub_pool, []) == {}
    assert first_log.flush() == 1
    with hub_pool.connection() as connection:
        actions = [item.row.action for item in read_audit(connection)]
        assert verify_chain(connection).ok
    assert actions == ["read.me", "audit.repeat"]


def test_an_outbox_read_counts_in_a_window_whose_first_row_waits(hub_pool: Pool) -> None:
    """A read a runner reports through its outbox finds the window whose first row waits (`repeat_window`) and only
    counts: it appends no second first row."""
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        window = log.repeat_window(row)
        assert window is not None
        log.count(row, window=window)
    assert log.flush() == 1
    first, repeat = stored(hub_pool)
    assert dict(repeat.row.detail)["repeats"] == 1
    assert dict(repeat.row.detail)["first_seq"] == first.seq


def test_more_waiting_windows_than_max_keys_wait_for_the_lock(hub_pool: Pool) -> None:
    """A window ended beyond `max_keys` while its first row waits stays until its first row has its place; once more
    windows wait than `max_keys`, the sweep waits for the lock (background work), so they stay bounded."""
    log = ReadLog(hub_pool, max_keys=1)
    first, second = make_row(), make_row(resource="me.devices")
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, first).result(timeout=10)
        worker.submit(log.admit, first).result(timeout=10)
        worker.submit(log.admit, second).result(timeout=10)  # ends the first window early: it waits in `_ended`
        assert log.pending() == 1
    assert log.flush(all_windows=False) == 1  # two waiting windows, `max_keys` 1: the sweep chained them
    actions = [item.row.action for item in stored(hub_pool)]
    assert actions == ["read.me", "read.me.devices", "audit.repeat"]


def test_the_final_flush_chains_the_waiting_rows(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)
    assert log.flush(final=True) == 1
    assert log.pending() == 0


def test_a_refused_waiting_row_holds_up_no_other(hub_pool: Pool, caplog: pytest.LogCaptureFixture) -> None:
    """A waiting row whose form the chain no longer accepts (an action a later release removed) gets `refused_at`,
    is logged and stays; the rows after it are appended."""
    with hub_pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
            " VALUES (%s, 'user', 'read.removed_by_a_later_release', 'ok', %s)",
            (FIXED_NOW, Jsonb({})),
        )
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, make_row()).result(timeout=10)
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        found = readwait.chain(hub_pool, FIXED_NOW)
    refused, appended = waiting_rows(hub_pool)
    assert found[refused[0]] is readwait.REFUSED
    assert (refused[2], refused[3]) == (None, FIXED_NOW)
    assert appended[2] == found[appended[0]] is not None
    assert "is refused by the chain" in caplog.text
    assert status(hub_pool) == {"waiting": 0, "oldest_at": None, "refused": 1}
    assert readwait.chained(hub_pool, [refused[0]]) == {refused[0]: None}


def test_a_window_of_a_refused_first_row_writes_no_repeat(hub_pool: Pool, caplog: pytest.LogCaptureFixture) -> None:
    """The whole path: the waiting first row's form no longer passes the chain's check (as after a release that removed
    its action), the sweep refuses it in the database, and its window ends without a repeat row, logged."""
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)
    [(waiting_id, *_rest)] = waiting_rows(hub_pool)
    with hub_pool.connection() as connection:
        connection.execute(
            "UPDATE hub.audit_read_wait SET action = 'read.removed_by_a_later_release' WHERE id = %s", (waiting_id,)
        )
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        assert log.flush() == 0
    assert "is refused by the chain" in caplog.text
    assert "1 repeats of a refused first row are not written" in caplog.text
    assert log.pending() == 0
    [(found_id, action, chained_seq, refused_at)] = waiting_rows(hub_pool)
    assert (found_id, action, chained_seq) == (waiting_id, "read.removed_by_a_later_release", None)
    assert refused_at is not None
    assert stored(hub_pool) == []


def test_a_failed_chain_pass_keeps_the_windows(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)

    def broken(*_args: Any, **_kwargs: Any) -> dict[int, int | None]:
        raise RuntimeError("database gone")

    monkeypatch.setattr(readlog.readwait, "chain", broken)
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        assert log.flush() == 0
    assert "appending the waiting first rows failed; 1 windows wait for the next sweep" in caplog.text
    assert log.pending() == 1
    monkeypatch.undo()
    assert log.flush() == 1


def test_a_try_append_inside_a_held_block_with_kept_rows_is_refused(hub_pool: Pool) -> None:
    with hub_pool.connection() as connection, connection.transaction(), held(connection):
        hold(connection, make_row())
        with pytest.raises(RuntimeError, match="held block"):
            try_append_audits(connection, [make_row()])
