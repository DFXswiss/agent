"""A read never waits for a writer of the audit chain (ADR-063 section 3 amendment of 2026-12-18, ADR-1191): while
another transaction holds the global audit lock, the first row of a read key is stored in `hub.audit_read_wait` and
committed before `ReadLog.admit` returns, and the read log's sweeper appends it to the chain once the lock is free
(`agent_hub.audit.readwait`). In production a `GET /v1/orgs/{org}/pulls/open-counts` waited 3558 ms for that lock.

Each test holds the lock in a real transaction of its own. The worker thread's executor is the outer block and the
lock the inner one, so a regression that blocks fails on the bound of `future.result`, the lock is released when the
inner block ends and the executor's exit then finds the thread done: the test fails, it never hangs."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, held, hold, read_audit, try_append_audits, verify_chain
from agent_hub.db.pool import transaction
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.core.test_read_log import make_row, stored
from tests.platform.hub.lock_waits import until_waiting

Pool = ConnectionPool[psycopg.Connection[Any]]
WAITING = "SELECT id, action, chained_seq FROM hub.audit_read_wait ORDER BY id"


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


def still_waiting(pool: Pool, future: Future[Any]) -> bool:
    """The work of `future` waits for the lock the test holds: PostgreSQL shows a connection of the test's database
    waiting for a lock (`lock_waits.until_waiting`, no fixed sleep, so the waiting statement stays within the budget
    of `statement_budget.py`), and the work has not ended."""
    until_waiting(pool, what="the read log's waiting pass")
    return not future.done()


def test_a_read_does_not_wait_for_the_audit_lock_and_is_chained_later(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        # a regression waits for the lock here: `result` fails after 10 s
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)  # a repeat in the window only counts
        # committed before the answer: the read's record, outside the chain while the lock is held
        [(waiting_id, action, chained_seq)] = waiting_rows(hub_pool)
        assert (action, chained_seq) == ("read.me", None)
        assert status(hub_pool) == {"waiting": 1, "more": False, "oldest_at": "2026-11-21T12:00:00.123Z"}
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
    assert waiting_rows(hub_pool) == [(waiting_id, "read.me", first.seq)]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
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
    assert readwait.chain(hub_pool) == {}  # nothing waits any more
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
    """A window ended beyond `max_keys` while its first row waits stays until its first row has its place. Once more
    windows wait than `max_keys`, the sweep waits for the lock (background work) - it does not end while the lock is
    held - and then chains every waiting row, so the windows that wait stay bounded."""
    log = ReadLog(hub_pool, max_keys=1)
    first, second = make_row(), make_row(resource="me.devices")
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            worker.submit(log.admit, first).result(timeout=10)
            worker.submit(log.admit, first).result(timeout=10)
            worker.submit(log.admit, second).result(timeout=10)  # ends the first window early: it waits in `_ended`
            assert log.pending() == 1
            sweep = worker.submit(log.flush, all_windows=False)
            assert still_waiting(hub_pool, sweep)  # two waiting windows, `max_keys` 1: the sweep waits for the lock
        assert sweep.result(timeout=10) == 1
    assert [item.row.action for item in stored(hub_pool)] == ["read.me", "read.me.devices", "audit.repeat"]


def test_the_final_flush_waits_for_the_lock_and_chains_every_waiting_row(hub_pool: Pool) -> None:
    """A stop drops no repeat count: its final flush waits for the lock (it does not end while the lock is held) and
    then chains every waiting row, and every window's repeat names its first row's place."""
    log = ReadLog(hub_pool)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            for row in rows:
                worker.submit(log.admit, row).result(timeout=10)
                worker.submit(log.admit, row).result(timeout=10)
            final = worker.submit(log.flush, final=True)
            assert still_waiting(hub_pool, final)
        assert final.result(timeout=10) == 3
    assert log.pending() == 0
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}


def test_the_passes_go_on_until_no_row_waits(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for resource in ("me", "me.devices", "me.agents"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    found = readwait.chain_all(hub_pool, wait=False, batch=1)
    assert len(found) == 3
    assert [row[2] for row in waiting_rows(hub_pool)] == sorted(found.values())


def test_a_regular_sweep_passes_on_while_the_lock_is_free_and_never_waits(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A regular sweep runs passes that never wait for the lock, pass after pass while it is free, so the waiting rows
    do not pile up faster than one pass of `readwait.BATCH` a sweep (Review 1 of #1653)."""
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for resource in ("me", "me.devices", "me.agents"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    calls: list[bool] = []
    every_pass = readwait.chain_all

    def recorded(pool: Pool, *, wait: bool, batch: int = readwait.BATCH) -> dict[int, int]:
        calls.append(wait)
        return every_pass(pool, wait=wait, batch=1)  # one row a pass: three passes in this one sweep

    monkeypatch.setattr(readwait, "chain_all", recorded)
    log.flush(all_windows=False)
    assert calls == [False]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}


def test_the_places_of_the_waiting_rows_are_read_in_batches(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """`readwait.chained` asks for at most `FOUND_BATCH` ids per statement, however many windows wait."""
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        log = ReadLog(hub_pool)
        for resource in ("me", "me.devices", "me.agents", "me.mailboxes", "me.audit"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    appended = readwait.chain_all(hub_pool, wait=False)
    assert len(appended) == 5
    monkeypatch.setattr(readwait, "FOUND_BATCH", 2)
    asked: list[int] = []

    @contextmanager
    def counted(pool: Pool) -> Iterator[psycopg.Connection[Any]]:
        asked.append(1)
        with transaction(pool) as connection:
            yield connection

    monkeypatch.setattr(readwait, "transaction", counted)
    assert readwait.chained(hub_pool, sorted(appended)) == appended
    assert len(asked) == 3  # 2 + 2 + 1 ids
    assert readwait.chained(hub_pool, []) == {}


def test_the_passes_end_at_the_rows_that_waited_when_they_began(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that is stored to wait while the passes run (the lock contention that started them goes on) is left for a
    later sweep: the passes end, they do not chase new rows."""
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for resource in ("me", "me.devices"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    one_pass = readwait.chain

    def a_new_read_waits_each_pass(*args: Any, **kwargs: Any) -> dict[int, int]:
        with hub_pool.connection() as connection:  # a read stored to wait meanwhile
            readwait.store(connection, make_row(resource="me.agents"))
        return one_pass(*args, **kwargs)

    monkeypatch.setattr(readwait, "chain", a_new_read_waits_each_pass)
    assert len(readwait.chain_all(hub_pool, wait=True, batch=1)) == 2
    assert [row[1] for row in waiting_rows(hub_pool) if row[2] is None] == ["read.me.agents"] * 3
    monkeypatch.undo()
    assert readwait.chain_all(hub_pool, wait=False, batch=1).keys() == {row[0] for row in waiting_rows(hub_pool)[2:]}
    assert readwait.chain_all(hub_pool, wait=False) == {}  # nothing waits: no pass at all


def test_a_window_whose_row_waits_from_before_the_final_passes_read_it_gets_its_place(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read whose row begins to wait after the final flush began but before its passes read the newest waiting row:
    the passes append it, and its window takes its place from them, so the stop names no repeat of it as lost (the
    windows are taken after the passes, Review 1 of #1653)."""
    log = ReadLog(hub_pool)
    first, late = make_row(), make_row(resource="me.devices")
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, first).result(timeout=10)
        worker.submit(log.admit, first).result(timeout=10)
    every_pass = readwait.chain_all

    def a_read_waits_first(pool: Pool, *, wait: bool, batch: int = readwait.BATCH) -> dict[int, int]:
        with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
            worker.submit(log.admit, late).result(timeout=10)
            worker.submit(log.admit, late).result(timeout=10)
        return every_pass(pool, wait=wait, batch=batch)

    monkeypatch.setattr(readwait, "chain_all", a_read_waits_first)
    assert log.flush(final=True) == 2
    assert log.unplaced() == 0
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}


def test_a_pass_of_rows_this_release_does_not_accept_appends_nothing(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readwait, "_skipped", set())
    with hub_pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
            " VALUES (%s, 'user', 'read.me', 'ok', %s)",
            (FIXED_NOW, Jsonb({"unexpected": 1})),
        )
    assert readwait.chain(hub_pool) == {}
    assert len(readwait._skipped) == 1
    assert stored(hub_pool) == []


def test_a_row_this_release_cannot_append_waits_and_holds_up_no_other(
    hub_pool: Pool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A waiting row of an action this release does not know (stored by a newer release before a rollback) is not read;
    one of a known action whose form this release does not accept is logged and left out of this process's later passes.
    Both stay waiting - nothing is marked for good - and the rows after them are appended."""
    monkeypatch.setattr(readwait, "_skipped", set())  # this process's state, never another test's
    with hub_pool.connection() as connection:
        for action, detail in (("read.added_by_a_newer_release", {}), ("read.me", {"unexpected": 1})):
            connection.execute(
                "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
                " VALUES (%s, 'user', %s, 'ok', %s)",
                (FIXED_NOW, action, Jsonb(detail)),
            )
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, make_row()).result(timeout=10)
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        found = readwait.chain(hub_pool)
    newer, unaccepted, appended = waiting_rows(hub_pool)
    assert (newer[2], unaccepted[2]) == (None, None)
    assert found == {appended[0]: appended[2]}
    assert "does not pass this release's check" in caplog.text
    assert readwait.chain(hub_pool) == {}  # neither is read again by this process
    assert status(hub_pool) == {"waiting": 2, "more": False, "oldest_at": "2026-11-21T12:00:00.123Z"}
    assert readwait._skipped == {unaccepted[0]}


def test_a_failed_chain_pass_keeps_the_windows(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)

    def broken(*_args: Any, **_kwargs: Any) -> dict[int, int]:
        raise RuntimeError("database gone")

    monkeypatch.setattr(readwait, "chain", broken)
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


def test_the_passes_go_past_a_batch_this_release_cannot_append(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass whose whole batch is rows this release does not accept appends nothing but leaves them out; the passes go
    on and append the rows after them."""
    monkeypatch.setattr(readwait, "_skipped", set())
    with hub_pool.connection() as connection:
        connection.execute(
            "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
            " VALUES (%s, 'user', 'read.me', 'ok', %s)",
            (FIXED_NOW, Jsonb({"unexpected": 1})),
        )
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, make_row(resource="me.devices")).result(timeout=10)
    found = readwait.chain_all(hub_pool, wait=False, batch=1)
    assert len(found) == 1
    assert [item.row.action for item in stored(hub_pool)] == ["read.me.devices"]


def test_a_stop_names_the_repeats_it_cannot_write(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """When the final pass cannot append a window's waiting first row, the stop says that its repeats are lost."""
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)

    def broken(*_args: Any, **_kwargs: Any) -> dict[int, int]:
        raise RuntimeError("database gone")

    monkeypatch.setattr(readwait, "chain_all", broken)
    assert log.unplaced() == 1
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        asyncio.run(log.stop())
    assert "at the stop the repeats of 1 windows whose first row still waits are lost" in caplog.text


def test_a_stop_after_every_row_found_its_place_names_nothing(hub_pool: Pool, caplog: pytest.LogCaptureFixture) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        asyncio.run(log.stop())
    assert "are lost" not in caplog.text
    assert log.unplaced() == 0
