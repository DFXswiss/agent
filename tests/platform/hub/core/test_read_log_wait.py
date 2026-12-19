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
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit import readwait
from agent_hub.audit.chain import (
    AUDIT_LOCK,
    AuditRow,
    StoredAudit,
    append_audit,
    held,
    hold,
    read_audit,
    try_append_audits,
    verify_chain,
)
from agent_hub.db.pool import transaction
from agent_hub.http import readlog
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.core.test_read_log import make_row, stored
from tests.platform.hub.lock_waits import LIMIT, until_waiting, waiting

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


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses the read log takes before it tries the audit lock again (`readwait.pause`), recorded."""
    taken: list[float] = []
    original = readwait.pause

    def counted(seconds: float) -> None:
        taken.append(seconds)
        original(seconds)

    monkeypatch.setattr(readwait, "pause", counted)
    return taken


def still_trying(pool: Pool, future: Future[Any], pauses: list[float], count: int = 3) -> bool:
    """The work of `future` goes on while the test holds the lock, but never waits for it in a statement: it tried
    the lock again at least `count` times (`readwait.pause`), no connection of the test's database waits for a lock
    (`lock_waits.waiting`) and the work has not ended."""
    deadline = time.monotonic() + LIMIT
    while len(pauses) < count:
        assert time.monotonic() < deadline, "the read log never tried the lock again"
        assert not future.done(), "the read log's work ended while the lock was held"
        time.sleep(0.002)
    return waiting(pool) == 0 and not future.done()


def repeats_of(pool: Pool) -> list[tuple[str, int, int]]:
    """`(action, repeats, first_seq)` of every `audit.repeat` row of the chain, in its order."""
    return [
        (str(item.row.detail["action"]), int(str(item.row.detail["repeats"])), int(str(item.row.detail["first_seq"])))
        for item in stored(pool)
        if item.row.action == "audit.repeat"
    ]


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


def test_more_waiting_windows_than_max_keys_go_on_until_the_lock_is_free(hub_pool: Pool, pauses: list[float]) -> None:
    """A window ended beyond `max_keys` while its first row waits stays until its first row has its place. Once more
    windows wait than `max_keys`, the sweep goes on until it got the lock (background work) - it does not end while
    the lock is held, and it never waits for the lock in a statement (ADR-1191) - and then chains every waiting row,
    so the windows that wait stay bounded."""
    log = ReadLog(hub_pool, max_keys=1)
    first, second = make_row(), make_row(resource="me.devices")
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            worker.submit(log.admit, first).result(timeout=10)
            worker.submit(log.admit, first).result(timeout=10)
            worker.submit(log.admit, second).result(timeout=10)  # ends the first window early: it waits in `_ended`
            assert log.pending() == 1
            sweep = worker.submit(log.flush, all_windows=False)
            assert still_trying(hub_pool, sweep, pauses)  # two waiting windows, `max_keys` 1: the sweep goes on
        assert sweep.result(timeout=10) == 1
    assert [item.row.action for item in stored(hub_pool)] == ["read.me", "read.me.devices", "audit.repeat"]
    assert all(readwait.RETRY_FIRST_SECONDS <= pause <= readwait.RETRY_MAX_SECONDS for pause in pauses)


def test_the_final_flush_goes_on_until_the_lock_is_free_and_chains_every_waiting_row(
    hub_pool: Pool, pauses: list[float]
) -> None:
    """A stop drops no repeat count: its final flush goes on until it got the lock (it does not end while the lock is
    held, and it never waits for it in a statement) and then chains every waiting row, and every window's repeat names
    its first row's place."""
    log = ReadLog(hub_pool)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            for row in rows:
                worker.submit(log.admit, row).result(timeout=10)
                worker.submit(log.admit, row).result(timeout=10)
            final = worker.submit(log.flush, final=True)
            assert still_trying(hub_pool, final, pauses)
        assert final.result(timeout=10) == 3
    assert log.pending() == 0
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    firsts = {item.row.action: item.seq for item in stored(hub_pool) if item.row.action != "audit.repeat"}
    assert sorted(repeats_of(hub_pool)) == sorted((action, 1, seq) for action, seq in firsts.items())


def test_more_ended_windows_than_max_keys_go_on_until_the_lock_is_free(hub_pool: Pool, pauses: list[float]) -> None:
    """Windows ended early beyond `max_keys` whose first rows have their place: once more of them wait for their
    repeat row than `max_keys`, a regular sweep goes on until it got the lock - it does not end while the lock is held
    and no statement waits - and then writes every count, so the ended windows stay bounded (Review 1 of #1807)."""
    log = ReadLog(hub_pool, max_keys=1)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    for row in rows:
        log.admit(row)
        log.admit(row)  # the lock is free: every first row has its place; each new key ends the oldest window early
    assert log.pending() == 3
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            sweep = worker.submit(log.flush, all_windows=False)
            assert still_trying(hub_pool, sweep, pauses)  # two ended windows, `max_keys` 1: the sweep goes on
        assert sweep.result(timeout=10) == 2
    assert [(action, repeats) for action, repeats, _seq in repeats_of(hub_pool)] == [
        ("read.me", 1),
        ("read.me.devices", 1),
    ]
    assert log.pending() == 1  # the open window of the third key


@contextmanager
def writers_back_to_back(pool: Pool, database: HubDatabase, count: int = 3, hold: float = 0.003) -> Iterator[list[int]]:
    """`count` writers of the chain, each on a connection of its own (outside the hub's pool of 4), that take the
    audit lock again and again, waiting for it in its queue and holding it `hold` seconds, so the lock's queue is never
    empty while the block runs: a try of the lock alone never finds it free (PostgreSQL hands it straight to the next
    writer in the queue). The holds the writers got."""
    running = threading.Event()
    running.set()
    holds = [0]

    def writer() -> None:
        with psycopg.connect(database.writer_url, autocommit=True) as connection:
            while running.is_set():
                with connection.transaction():
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    holds[0] += 1
                    time.sleep(hold)

    threads = [threading.Thread(target=writer, name=f"chain-writer-{index}") for index in range(count)]
    for thread in threads:
        thread.start()
    try:
        until_waiting(pool, what="the writers of the chain")  # the queue is not empty
        yield holds
    finally:
        running.clear()
        for thread in threads:
            thread.join(10)


def test_the_final_flush_gets_its_turn_while_writers_queue_back_to_back(
    hub_pool: Pool, migrated_db: HubDatabase, pauses: list[float]
) -> None:
    """Writers keep the lock's queue full: tries alone never get the lock (Review 1 of #1807 measured 0 of 102 in
    5 s). After `QUEUE_AFTER_MISSES` misses the final flush waits in the queue, at most `QUEUE_LOCK_TIMEOUT_MS` an
    attempt, gets its turn in the queue's order and appends every waiting first row and every repeat row while the
    writers go on."""
    log = ReadLog(hub_pool)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for row in rows:
            worker.submit(log.admit, row).result(timeout=10)
            worker.submit(log.admit, row).result(timeout=10)
    with writers_back_to_back(hub_pool, migrated_db) as holds, ThreadPoolExecutor(max_workers=1) as worker:
        assert worker.submit(log.flush, final=True).result(timeout=30) == 3
        assert holds[0] > 0
    assert len(pauses) >= readwait.QUEUE_AFTER_MISSES  # the tries alone missed it
    assert log.pending() == 0
    assert log.unplaced() == 0
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_backlog_sweep_gets_its_turn_while_writers_queue_back_to_back(
    hub_pool: Pool, migrated_db: HubDatabase, pauses: list[float]
) -> None:
    """The same for a regular sweep over more ended windows than `max_keys`: it does not loop for ever while the
    writers keep the queue full, so `_flushing` is let go and the ended windows stay bounded."""
    log = ReadLog(hub_pool, max_keys=1)
    for row in [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]:
        log.admit(row)
        log.admit(row)
    with writers_back_to_back(hub_pool, migrated_db), ThreadPoolExecutor(max_workers=1) as worker:
        assert worker.submit(log.flush, all_windows=False).result(timeout=30) == 2
    assert len(pauses) >= readwait.QUEUE_AFTER_MISSES
    assert [repeats for _action, repeats, _seq in repeats_of(hub_pool)] == [1, 1]


def test_a_wait_in_the_queue_that_ends_is_tried_again(
    hub_pool: Pool, pauses: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Attempts that wait in the lock's queue from the first miss on (`QUEUE_AFTER_MISSES` 0) while the lock stays held
    longer than `QUEUE_LOCK_TIMEOUT_MS`: each ends with `LockNotAvailable`, rolls back and is tried again, for the
    waiting first rows (`readwait.chain`) and for the repeat rows (`ReadLog._write_repeats`), and once the lock is free
    every row is appended once."""
    monkeypatch.setattr(readwait, "QUEUE_AFTER_MISSES", 0)
    log = ReadLog(hub_pool)
    waiting_row, chained_row = make_row(), make_row(resource="me.devices")
    log.admit(chained_row)
    log.admit(chained_row)  # its first row has its place: its repeat row goes through `_write_repeats`
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            worker.submit(log.admit, waiting_row).result(timeout=10)
            worker.submit(log.admit, waiting_row).result(timeout=10)  # its first row waits: `readwait.chain`
            final = worker.submit(log.flush, final=True)
            deadline = time.monotonic() + LIMIT
            while len(pauses) < 3:  # three attempts in the queue ended without the lock
                assert time.monotonic() < deadline, "the final flush never waited in the queue"
                assert not final.done()
                time.sleep(0.002)
        assert final.result(timeout=10) == 2
    assert sorted((action, repeats) for action, repeats, _seq in repeats_of(hub_pool)) == [
        ("read.me", 1),
        ("read.me.devices", 1),
    ]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}


def test_a_repeat_batch_whose_wait_in_the_queue_ends_is_tried_again(
    hub_pool: Pool, pauses: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repeat rows alone, every first row in its place: the final flush's batch waits in the queue, its wait ends
    (`LockNotAvailable`), and the next attempt writes it once the lock is free."""
    monkeypatch.setattr(readwait, "QUEUE_AFTER_MISSES", 0)
    log = ReadLog(hub_pool)
    row = make_row()
    log.admit(row)
    log.admit(row)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            final = worker.submit(log.flush, final=True)
            deadline = time.monotonic() + LIMIT
            while len(pauses) < 2:
                assert time.monotonic() < deadline, "the repeat batch never waited in the queue"
                assert not final.done()
                time.sleep(0.002)
        assert final.result(timeout=10) == 1
    assert [(action, repeats) for action, repeats, _seq in repeats_of(hub_pool)] == [("read.me", 1)]


def test_a_sweep_appends_no_repeat_while_the_lock_is_held_and_keeps_every_count(hub_pool: Pool) -> None:
    """The repeat rows of a regular sweep are appended only while the lock is free: while another transaction holds
    it, the sweep ends at once with nothing appended and no statement waiting, and the next sweep appends every row
    with its exact count (before this fix the sweep waited for the lock in `append_audit`, ADR-1191)."""
    log = ReadLog(hub_pool)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    for count, row in enumerate(rows, start=1):
        for _ in range(count + 1):
            log.admit(row)  # the lock is free: every first row has its place at once
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        # a regression waits for the lock here: `result` fails after 10 s
        assert worker.submit(log.flush).result(timeout=10) == 0
        assert waiting(hub_pool) == 0
        assert log.pending() == 3
    assert [item.row.action for item in stored(hub_pool)] == ["read.me", "read.me.devices", "read.me.agents"]
    assert log.flush() == 3
    first = {item.row.action: item.seq for item in stored(hub_pool)}
    assert repeats_of(hub_pool) == [
        ("read.me", 1, first["read.me"]),
        ("read.me.devices", 2, first["read.me.devices"]),
        ("read.me.agents", 3, first["read.me.agents"]),
    ]
    assert log.pending() == 0
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


def _windows_with_repeats(log: ReadLog, count: int) -> list[str]:
    """`count` keys of one read (by their query) with `index + 1` repeats each; their queries in order."""
    queries = [f"q{index:04d}" for index in range(count)]
    row = make_row()
    for index, query in enumerate(queries):
        for _ in range(index + 2):
            log.admit(row, query)
    return queries


def test_the_repeat_rows_are_appended_in_batches_in_their_order(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At most `readwait.BATCH` repeat rows per transaction, each batch one insert under one short hold of the lock,
    in the order the windows ended; every count exact and the chain verifies."""
    monkeypatch.setattr(readwait, "BATCH", 2)
    sizes: list[int] = []

    def counted(connection: psycopg.Connection[Any], rows: list[AuditRow]) -> list[StoredAudit] | None:
        if rows and rows[0].action == readlog.REPEAT_ACTION:
            sizes.append(len(rows))
        return try_append_audits(connection, rows)

    log = ReadLog(hub_pool)
    _windows_with_repeats(log, 5)
    monkeypatch.setattr(readlog, "try_append_audits", counted)
    assert log.flush() == 5
    assert sizes == [2, 2, 1]
    assert [repeats for _action, repeats, _seq in repeats_of(hub_pool)] == [1, 2, 3, 4, 5]
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


def test_repeat_rows_not_appended_wait_in_their_order(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another writer takes the lock between two batches of a sweep: the rows not appended go back to the front in
    their order, and the next sweep appends them, none twice and none lost."""
    monkeypatch.setattr(readwait, "BATCH", 2)
    calls: list[int] = []

    def held_at_the_second(connection: psycopg.Connection[Any], rows: list[AuditRow]) -> list[StoredAudit] | None:
        if rows and rows[0].action == readlog.REPEAT_ACTION:
            calls.append(len(rows))
            if len(calls) == 2:
                return None  # as `try_append_audits` answers while another transaction holds the lock
        return try_append_audits(connection, rows)

    log = ReadLog(hub_pool)
    _windows_with_repeats(log, 5)
    later = make_row(resource="me.devices")
    log.admit(later)
    log.admit(later)  # a window that ends in the same sweep, after the five
    monkeypatch.setattr(readlog, "try_append_audits", held_at_the_second)
    assert log.flush() == 2
    assert log.pending() == 4
    assert log.flush() == 4
    assert [repeats for _action, repeats, _seq in repeats_of(hub_pool)] == [1, 2, 3, 4, 5, 1]
    assert log.pending() == 0


def test_a_failed_batch_keeps_its_rows_and_the_committed_ones_are_not_written_again(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(readwait, "BATCH", 2)
    calls: list[int] = []

    def broken_at_the_second(connection: psycopg.Connection[Any], rows: list[AuditRow]) -> list[StoredAudit] | None:
        if rows and rows[0].action == readlog.REPEAT_ACTION:
            calls.append(len(rows))
            if len(calls) == 2:
                raise RuntimeError("database gone")
        return try_append_audits(connection, rows)

    log = ReadLog(hub_pool)
    _windows_with_repeats(log, 5)
    monkeypatch.setattr(readlog, "try_append_audits", broken_at_the_second)
    with pytest.raises(RuntimeError, match="database gone"):
        log.flush()
    assert log.pending() == 3
    assert log.flush() == 3
    assert [repeats for _action, repeats, _seq in repeats_of(hub_pool)] == [1, 2, 3, 4, 5]


def test_a_writer_of_the_chain_goes_before_the_final_flush_that_tries_the_lock(
    hub_pool: Pool, pauses: list[float]
) -> None:
    """A writer of the chain (a request that appends its audit row) that asks for the lock while the final flush keeps
    trying for it is not queued behind the flush: PostgreSQL gives the lock to the writer that waits for it, and the
    flush appends after it."""
    log = ReadLog(hub_pool)
    row = make_row()
    log.admit(row)
    log.admit(row)
    request_row = AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok")

    def writer() -> StoredAudit:
        with transaction(hub_pool) as connection:
            return append_audit(connection, request_row)

    with ThreadPoolExecutor(max_workers=2) as workers:
        with audit_lock_held(hub_pool):
            final = workers.submit(log.flush, final=True)
            assert still_trying(hub_pool, final, pauses)
            written = workers.submit(writer)
            until_waiting(hub_pool, what="the writer of the chain")  # only the writer waits in a statement
        request_seq = written.result(timeout=10).seq
        assert final.result(timeout=10) == 1
    [(action, repeats, _first)] = repeats_of(hub_pool)
    repeat_seq = next(item.seq for item in stored(hub_pool) if item.row.action == "audit.repeat")
    assert (action, repeats) == ("read.me", 1)
    assert request_seq < repeat_seq


def test_a_stop_while_the_lock_is_held_cancels_the_sweeper_and_writes_every_repeat(
    hub_pool: Pool, pauses: list[float]
) -> None:
    """A stop while another transaction holds the lock: the sweeper is cancelled, the final flush goes on until the
    lock is free and then writes every repeat; nothing is named lost."""

    async def scenario(log: ReadLog, holding: threading.Event, stopping: threading.Event) -> None:
        await log.start()
        await asyncio.to_thread(holding.wait, 10)
        stopping.set()
        await log.stop()

    log = ReadLog(hub_pool, sweep=0.01)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices")]
    for row in rows:
        log.admit(row)
        log.admit(row)
    holding, stopping = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            stopped = worker.submit(asyncio.run, scenario(log, holding, stopping))
            holding.set()
            assert stopping.wait(10)
            assert still_trying(hub_pool, stopped, pauses)
        stopped.result(timeout=10)
    assert log.pending() == 0
    assert log.unplaced() == 0
    assert [(action, repeats) for action, repeats, _seq in repeats_of(hub_pool)] == [
        ("read.me", 1),
        ("read.me.devices", 1),
    ]


def test_concurrent_reads_and_sweeps_under_contention_keep_every_count(hub_pool: Pool) -> None:
    """Reads of a few keys from several threads, sweeps in between and another writer that takes the lock again and
    again: at the end every read is in the chain once, as a first row or in the count of a repeat row, with no
    duplicate and no loss."""
    keys = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    # a window of one second on a clock 20 times as fast: windows end during the run, between the sweeps
    log = ReadLog(hub_pool, window=1.0, monotonic=lambda: time.monotonic() * 20)
    done = threading.Event()
    reads_per_thread = 40

    def reader(index: int) -> None:
        for step in range(reads_per_thread):
            log.admit(keys[(index + step) % len(keys)])

    def sweeper() -> None:
        while not done.is_set():
            log.flush(all_windows=False)
            time.sleep(0.005)

    def contender() -> None:
        while not done.is_set():
            with audit_lock_held(hub_pool):
                time.sleep(0.02)
            time.sleep(0.01)

    with ThreadPoolExecutor(max_workers=6) as workers:
        background = [workers.submit(sweeper), workers.submit(contender)]
        readers = [workers.submit(reader, index) for index in range(4)]
        for future in readers:
            future.result(timeout=60)
        done.set()
        for future in background:
            future.result(timeout=60)
    assert log.flush(final=True) >= 0
    assert log.pending() == 0
    assert log.unplaced() == 0
    chain = stored(hub_pool)
    firsts = [item for item in chain if item.row.action != "audit.repeat"]
    counted = sum(repeats for _action, repeats, _seq in repeats_of(hub_pool))
    assert len(firsts) + counted == 4 * reads_per_thread
    first_seqs = {item.seq for item in firsts}
    assert all(seq in first_seqs for _action, _repeats, seq in repeats_of(hub_pool))
    assert status(hub_pool)["waiting"] == 0
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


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
