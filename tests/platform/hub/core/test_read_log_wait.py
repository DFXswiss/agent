"""Nothing of the read log waits for a writer of the audit chain (ADR-063 section 3 amendments of 2026-12-18 and
2026-12-19, ADR-1191): while another transaction holds the global audit lock, the first row of a read key is stored in
`hub.audit_read_wait` and committed before `ReadLog.admit` returns, the sweeper stores the repeat rows it cannot append
there too, and a later pass appends them all once the lock is free (`agent_hub.audit.readwait`). In production a
`GET /v1/orgs/{org}/pulls/open-counts` waited 3558 ms for that lock.

Each test holds the lock in a real transaction of its own. The worker thread's executor is the outer block and the
lock the inner one, so a regression that blocks fails on the bound of `future.result`, the lock is released when the
inner block ends and the executor's exit then finds the thread done: the test fails, it never hangs."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from typing import Any
from uuid import UUID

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
from agent_hub.http import readlog, timing
from agent_hub.http.readlog import ReadLog, _Window, read_key
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.core.test_read_log import make_row, stored
from tests.platform.hub.lock_waits import until_waiting, waiting
from tests.platform.hub.measured import measured as figure

Pool = ConnectionPool[psycopg.Connection[Any]]
WAITING = "SELECT id, action, chained_seq FROM hub.audit_read_wait ORDER BY id"
DETAILS = "SELECT detail FROM hub.audit_read_wait WHERE action = 'audit.repeat' ORDER BY id"


@contextmanager
def audit_lock_held(pool: Pool) -> Iterator[None]:
    """Another transaction holds the global audit lock until the block ends (a chain writer before its commit)."""
    with pool.connection() as writer, writer.transaction():
        writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        yield


def waiting_rows(pool: Pool) -> list[tuple[Any, ...]]:
    with pool.connection() as connection:
        return [tuple(row) for row in connection.execute(WAITING).fetchall()]


def waiting_repeats(pool: Pool) -> list[dict[str, Any]]:
    """The detail of every waiting or chained repeat row of `hub.audit_read_wait`, in `id` order."""
    with pool.connection() as connection:
        return [dict(row[0]) for row in connection.execute(DETAILS).fetchall()]


def status(pool: Pool) -> dict[str, Any]:
    with pool.connection() as connection:
        return readwait.status(connection)


def repeats_of(pool: Pool) -> list[tuple[str, int, int]]:
    """`(action, repeats, first_seq)` of every `audit.repeat` row of the chain, in its order."""
    return [
        (str(item.row.detail["action"]), int(str(item.row.detail["repeats"])), int(str(item.row.detail["first_seq"])))
        for item in stored(pool)
        if item.row.action == "audit.repeat"
    ]


def all_placed(pool: Pool) -> None:
    """Every repeat row of the chain names the `seq` of a first row of the chain with its action, and the chain
    verifies."""
    chain = stored(pool)
    firsts = {item.seq: item.row.action for item in chain if item.row.action != "audit.repeat"}
    for action, _repeats, first_seq in repeats_of(pool):
        assert firsts.get(first_seq) == action, (action, first_seq)
    with pool.connection() as connection:
        assert verify_chain(connection).ok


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
    all_placed(hub_pool)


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
    assert actions == ["read.me", "audit.repeat"]
    all_placed(hub_pool)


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


def test_a_sweep_while_the_lock_is_held_stores_every_repeat_to_wait_and_ends_at_once(hub_pool: Pool) -> None:
    """While another transaction holds the lock a sweep neither waits nor keeps anything in memory: it stores every
    repeat row to wait for its place - with `first_seq` where the first row is in the chain, with `first_wait` where
    the first row waits too - and ends at once with no statement waiting. Once the lock is free a pass appends them
    after their first rows, each with its first row's `seq`, every count exact."""
    log = ReadLog(hub_pool)
    placed, unplaced = make_row(), make_row(resource="me.devices")
    log.admit(placed)
    log.admit(placed)  # the lock is free: this first row has its place at once
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            worker.submit(log.admit, unplaced).result(timeout=10)
            for _ in range(2):
                worker.submit(log.admit, unplaced).result(timeout=10)  # its first row waits
            assert worker.submit(log.flush).result(timeout=10) == 2  # a regression waits here
            assert waiting(hub_pool) == 0
            assert log.pending() == 0  # nothing left in memory
        [first_wait] = [row[0] for row in waiting_rows(hub_pool) if row[1] == "read.me.devices"]
        assert waiting_repeats(hub_pool) == [
            {"action": "read.me", "repeats": 1, "first_seq": stored(hub_pool)[0].seq, "window_s": 300},
            {"action": "read.me.devices", "repeats": 2, readwait.FIRST_WAIT: first_wait, "window_s": 300},
        ]
    assert [item.row.action for item in stored(hub_pool)] == ["read.me"]
    assert len(readwait.chain_all(hub_pool)) == 3
    assert sorted((action, repeats) for action, repeats, _seq in repeats_of(hub_pool)) == [
        ("read.me", 1),
        ("read.me.devices", 2),
    ]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)


def test_the_windows_in_memory_stay_bounded_by_max_keys_while_the_lock_is_held(hub_pool: Pool) -> None:
    """Windows ended early beyond `max_keys`, with first rows that wait: a regular sweep while the lock is held writes
    their repeats to wait (no lock), so only the open windows stay in memory (Review 1 of #1807)."""
    log = ReadLog(hub_pool, max_keys=1)
    rows = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for row in rows:
            worker.submit(log.admit, row).result(timeout=10)
            worker.submit(log.admit, row).result(timeout=10)  # each new key ends the oldest window early
        assert log.pending() == 3
        assert worker.submit(log.flush, all_windows=False).result(timeout=10) == 2
        assert log.pending() == 1  # the open window of the third key
    assert len(readwait.chain_all(hub_pool)) == 5  # three first rows and two repeat rows
    assert [(action, repeats) for action, repeats, _seq in repeats_of(hub_pool)] == [
        ("read.me", 1),
        ("read.me.devices", 1),
    ]
    all_placed(hub_pool)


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
    all_placed(hub_pool)


def test_once_the_lock_is_found_held_the_rest_waits_in_its_order(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another writer takes the lock between two batches of a sweep: that batch and the rest are stored to wait, in
    their order, without another try; a pass appends them later, none twice and none lost."""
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
    assert log.flush() == 6
    assert calls == [2, 2]  # no try after the miss
    assert log.pending() == 0
    assert [int(detail["repeats"]) for detail in waiting_repeats(hub_pool)] == [3, 4, 5, 1]
    assert len(readwait.chain_all(hub_pool)) == 4
    assert [repeats for _action, repeats, _seq in repeats_of(hub_pool)] == [1, 2, 3, 4, 5, 1]
    all_placed(hub_pool)


def test_after_a_stored_batch_every_later_batch_is_stored_too(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock is free, but the second of three windows has a first row that waits (its pass has not run): its batch
    is stored to wait, and so is the third, though its first row has its place, so the repeat rows reach the chain in
    the order the windows ended (Review 1 of #1807, pass 3)."""
    monkeypatch.setattr(readwait, "BATCH", 1)
    log = ReadLog(hub_pool)
    placed, waits, later = (make_row(resource=resource) for resource in ("me", "me.devices", "me.agents"))
    log.admit(placed)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, waits).result(timeout=10)
    log.admit(later)
    for row in (placed, waits, later):
        log.admit(row)
    every_pass = readwait.chain_all
    monkeypatch.setattr(readwait, "chain_all", lambda *_args, **_kwargs: {})  # this sweep's pass finds the lock held
    assert log.flush() == 3
    assert [str(detail["action"]) for detail in waiting_repeats(hub_pool)] == ["read.me.devices", "read.me.agents"]
    monkeypatch.setattr(readwait, "chain_all", every_pass)
    readwait.chain_all(hub_pool)
    assert [action for action, _repeats, _seq in repeats_of(hub_pool)] == [
        "read.me",
        "read.me.devices",
        "read.me.agents",
    ]
    all_placed(hub_pool)


def test_while_a_stored_repeat_waits_a_later_sweep_stores_behind_it(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweep stores a repeat row to wait (the lock is held). In the next sweep the passes find the lock held, but the
    repeat append would find it free: the new repeat row is stored behind the waiting one, not appended before it, so
    this process's repeat rows reach the chain in the order its windows ended. Once the waiting one is in the chain,
    a sweep appends at once again (Review 1 of #1807, pass 4)."""
    log = ReadLog(hub_pool)
    first, second, third = (make_row(resource=resource) for resource in ("me", "me.devices", "me.agents"))
    log.admit(first)
    log.admit(first)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        assert worker.submit(log.flush).result(timeout=10) == 1  # stored to wait
    log.admit(second)
    log.admit(second)
    every_pass = readwait.chain_all
    monkeypatch.setattr(readwait, "chain_all", lambda *_args, **_kwargs: {})  # this sweep's passes find it held
    assert log.flush() == 1
    assert [str(detail["action"]) for detail in waiting_repeats(hub_pool)] == ["read.me", "read.me.devices"]
    monkeypatch.setattr(readwait, "chain_all", every_pass)
    log.admit(third)
    log.admit(third)
    assert log.flush() == 1  # its passes append both waiting rows first, so this repeat is appended at once
    assert [str(detail["action"]) for detail in waiting_repeats(hub_pool)] == ["read.me", "read.me.devices"]
    assert [action for action, _repeats, _seq in repeats_of(hub_pool)] == [
        "read.me",
        "read.me.devices",
        "read.me.agents",
    ]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)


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


def test_a_failed_store_keeps_the_rows_in_memory(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store of the repeat rows to wait fails (the lock is held): the rows stay in memory for the next sweep, and
    the next sweep writes each once."""
    log = ReadLog(hub_pool)
    _windows_with_repeats(log, 2)
    original = readwait.store_repeats

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(readwait, "store_repeats", broken)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        with pytest.raises(RuntimeError, match="database gone"):
            worker.submit(log.flush).result(timeout=10)
        assert log.pending() == 2
        monkeypatch.setattr(readwait, "store_repeats", original)
        assert worker.submit(log.flush).result(timeout=10) == 2
    assert len(readwait.chain_all(hub_pool)) == 2
    assert [repeats for _action, repeats, _seq in repeats_of(hub_pool)] == [1, 2]


def test_a_writer_of_the_chain_is_never_queued_behind_the_read_log(hub_pool: Pool) -> None:
    """A writer of the chain (a request that appends its audit row) waits for the held lock; the final flush of a stop
    meanwhile ends at once without taking a place in the lock's queue (it stores its repeat to wait), so the writer
    gets the lock first and the repeat is appended after it."""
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
            written = workers.submit(writer)
            until_waiting(hub_pool, what="the writer of the chain")
            assert workers.submit(log.flush, final=True).result(timeout=10) == 1
            assert waiting(hub_pool) == 1  # only the writer waits
        request_seq = written.result(timeout=10).seq
    readwait.chain_all(hub_pool)
    repeat_seq = next(item.seq for item in stored(hub_pool) if item.row.action == "audit.repeat")
    assert request_seq < repeat_seq
    all_placed(hub_pool)


def test_a_stop_while_the_lock_is_held_ends_at_once_and_loses_nothing(
    hub_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """A stop while another transaction holds the lock: the sweeper is cancelled, the final flush stores every repeat
    to wait - also of a window whose first row waits - and the stop ends at once; nothing is named lost, and a later
    process's pass appends every row with its exact count."""

    async def scenario(log: ReadLog) -> float:
        await log.start()
        await asyncio.sleep(0.05)
        started = time.monotonic()
        await log.stop()
        return time.monotonic() - started

    log = ReadLog(hub_pool, sweep=0.01)
    placed, unplaced = make_row(), make_row(resource="me.devices")
    log.admit(placed)
    log.admit(placed)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, unplaced).result(timeout=10)
        worker.submit(log.admit, unplaced).result(timeout=10)
        with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
            took = worker.submit(asyncio.run, scenario(log)).result(timeout=10)
        assert log.pending() == 0
        assert log.unplaced() == 0
    assert "are lost" not in caplog.text
    print(f"stop while the audit lock is held: {took * 1000:.1f} ms")
    ReadLog(hub_pool).flush()  # the next process's sweep
    assert sorted((action, repeats) for action, repeats, _seq in repeats_of(hub_pool)) == [
        ("read.me", 1),
        ("read.me.devices", 1),
    ]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)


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
    log.flush(final=True)
    readwait.chain_all(hub_pool)  # the repeat rows the final flush stored to wait
    assert log.pending() == 0
    assert log.unplaced() == 0
    firsts = [item for item in stored(hub_pool) if item.row.action != "audit.repeat"]
    counted = sum(repeats for _action, repeats, _seq in repeats_of(hub_pool))
    assert len(firsts) + counted == 4 * reads_per_thread
    assert status(hub_pool)["waiting"] == 0
    all_placed(hub_pool)


@contextmanager
def writers_back_to_back(
    pool: Pool, database: HubDatabase, count: int = 4, hold: float = 0.008
) -> Iterator[list[float]]:
    """`count` writers of the chain, each on a connection of its own (outside the hub's pool of 4), that take the
    audit lock again and again, waiting for it in its queue and holding it `hold` seconds, so the lock's queue is never
    empty while the block runs: a try of the lock never finds it free (PostgreSQL hands it straight to the next writer
    in the queue), and each writer waits about `(count - 1) * hold` for it. The writers' waits for the lock, each the
    whole wait of one acquisition."""
    running = threading.Event()
    running.set()
    waits: list[float] = []

    def writer() -> None:
        with psycopg.connect(database.writer_url, autocommit=True) as connection:
            while running.is_set():
                with connection.transaction():
                    started = time.perf_counter()
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                    waits.append(time.perf_counter() - started)
                    time.sleep(hold)

    threads = [threading.Thread(target=writer, name=f"chain-writer-{index}") for index in range(count)]
    for thread in threads:
        thread.start()
    try:
        until_waiting(pool, what="the writers of the chain")  # the queue is not empty
        yield waits
    finally:
        running.clear()
        for thread in threads:
            thread.join(10)


def test_sustained_queued_writers_never_wait_for_the_read_log(
    hub_pool: Pool, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four writers keep the lock's queue full for the whole test, each holding it 8 ms, so each waits about 24 ms in
    the queue (Review of #1807: waits above 20 ms in all). Beside them reads come, windows end, regular sweeps run and
    the final flush of a stop runs beside them, and the writers' waits stay those of their own queue. The time of each
    piece of work (measured whole, every retry included - there is none) and of its slowest statement is printed and
    judged by no test (ADR-3753). Nothing is lost: once the writers stop, one pass appends every waiting row, every
    count exact."""
    measured = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", measured)
    log = ReadLog(hub_pool, window=1.0, monotonic=lambda: time.monotonic() * 20)
    keys = [make_row(resource=resource) for resource in ("me", "me.devices", "me.agents")]
    reads = 0
    work: dict[str, list[float]] = {"admit": [], "sweep": [], "final flush": []}

    def timed(name: str, call: Any, *args: Any, **kwargs: Any) -> None:
        started = time.perf_counter()
        call(*args, **kwargs)
        work[name].append(time.perf_counter() - started)

    with writers_back_to_back(hub_pool, migrated_db) as writer_waits, timing.attributed("read_log", "task"):
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            for key in keys:
                timed("admit", log.admit, key)
                reads += 1
            timed("sweep", log.flush, all_windows=False)
        timed("final flush", log.flush, final=True)
        queued = list(writer_waits)
    assert log.pending() == 0
    assert log.unplaced() == 0
    statements = [item for item in measured.snapshot().statements if item.owner == "task read_log"]
    slowest = max(item.largest for item in statements)
    queue_wait = sorted(queued)[len(queued) // 2]
    print(
        f"sustained queue: {len(queued)} writer holds, their wait median {queue_wait * 1000:.1f} ms, slowest"
        f" {max(queued) * 1000:.1f} ms; read log: {reads} reads, slowest admit {max(work['admit']) * 1000:.1f} ms,"
        f" {len(work['sweep'])} sweeps, slowest {max(work['sweep']) * 1000:.1f} ms, final flush"
        f" {work['final flush'][0] * 1000:.1f} ms, slowest statement {slowest * 1000:.1f} ms"
    )
    # each piece of work and the slowest statement: the row `WORK read_log.admit_sweep_flush` of the response times
    for name, seconds in (*((name, max(found)) for name, found in work.items()), ("slowest statement", slowest)):
        figure("read_log.admit_sweep_flush", seconds, name)
    assert queue_wait > 0.020, "the writers' queue was not long enough to prove anything"
    # the writers have stopped: one pass appends everything the read log stored to wait
    readwait.chain_all(hub_pool)
    firsts = [item for item in stored(hub_pool) if item.row.action != "audit.repeat"]
    counted = sum(repeats for _action, repeats, _seq in repeats_of(hub_pool))
    assert len(firsts) + counted == reads
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)


def test_a_repeat_row_follows_its_first_row_in_the_next_pass(hub_pool: Pool) -> None:
    """A pass that appends a first row ends before the repeat row that names it as `first_wait`; the next pass places
    the repeat row with that first row's `seq`."""
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.flush).result(timeout=10)  # the repeat is stored with `first_wait`
    first = readwait.chain(hub_pool)
    assert len(first) == 1  # the first row only
    second = readwait.chain(hub_pool)
    assert len(second) == 1  # the repeat row
    [(action, repeats, first_seq)] = repeats_of(hub_pool)
    assert (action, repeats, first_seq) == ("read.me", 1, next(iter(first.values())))
    all_placed(hub_pool)


def test_a_repeat_row_whose_first_row_is_not_appended_waits_and_holds_up_no_other(
    hub_pool: Pool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A waiting repeat row names a first row this process does not append (here: of an action of a newer release):
    it is logged, stays waiting and is left out of later passes; the rows after it are appended."""
    monkeypatch.setattr(readwait, "_skipped", set())
    with hub_pool.connection() as connection:
        before = readwait.store(connection, AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok"))
        connection.execute(
            "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
            " VALUES (%s, 'hub', 'read.added_by_a_newer_release', 'ok', '{}'::jsonb) RETURNING id",
            (FIXED_NOW,),
        )
        unknown = connection.execute("SELECT max(id) FROM hub.audit_read_wait").fetchone()
        assert unknown is not None
        repeat = AuditRow(
            at=FIXED_NOW,
            actor_kind="hub",
            action="audit.repeat",
            result="ok",
            detail={"action": "read.me", "repeats": 1, "first_seq": None, "window_s": 300},
        )
        orphan = readwait.store_repeat(connection, repeat, first_wait=int(unknown[0]))
        later = readwait.store(connection, AuditRow(at=FIXED_NOW, actor_kind="hub", action="read.me", result="ok"))
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        found = readwait.chain_all(hub_pool)
    assert set(found) == {before, later}
    assert f"names a first row {int(unknown[0])} this process does not append" in caplog.text
    assert readwait._skipped == {orphan}
    assert status(hub_pool)["waiting"] == 2  # the row of the newer release and the repeat that names it


def test_store_repeat_stores_only_repeat_rows(hub_pool: Pool) -> None:
    with hub_pool.connection() as connection:
        with pytest.raises(ValueError, match=r"audit\.repeat"):
            readwait.store_repeat(connection, make_row())
        with pytest.raises(ValueError, match=r"audit\.repeat"):
            readwait.store_repeats(connection, [(make_row(), None)])
        readwait.store_repeats(connection, [])  # nothing to store: no statement
    assert waiting_rows(hub_pool) == []


def test_the_passes_go_on_until_no_row_waits(hub_pool: Pool) -> None:
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for resource in ("me", "me.devices", "me.agents"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    found = readwait.chain_all(hub_pool, batch=1)
    assert len(found) == 3
    assert [row[2] for row in waiting_rows(hub_pool)] == sorted(found.values())


def test_a_regular_sweep_passes_on_while_the_lock_is_free(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A regular sweep runs pass after pass while the lock is free, so the waiting rows do not pile up faster than one
    pass of `readwait.BATCH` a sweep (Review 1 of #1653)."""
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        for resource in ("me", "me.devices", "me.agents"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    calls: list[int] = []
    every_pass = readwait.chain_all

    def recorded(pool: Pool, *, batch: int = readwait.BATCH) -> dict[int, int]:
        calls.append(batch)
        return every_pass(pool, batch=1)  # one row a pass: three passes in this one sweep

    monkeypatch.setattr(readwait, "chain_all", recorded)
    log.flush(all_windows=False)
    assert calls == [readwait.BATCH]
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}


def test_the_places_of_the_waiting_rows_are_read_in_batches(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """`readwait.chained` asks for at most `FOUND_BATCH` ids per statement, however many windows wait."""
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        log = ReadLog(hub_pool)
        for resource in ("me", "me.devices", "me.agents", "me.mailboxes", "me.audit"):
            worker.submit(log.admit, make_row(resource=resource)).result(timeout=10)
    appended = readwait.chain_all(hub_pool)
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
    """A read that is stored to wait while the passes run is left for a later sweep: the passes end, they do not chase
    new rows."""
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
    assert len(readwait.chain_all(hub_pool, batch=1)) == 2
    assert [row[1] for row in waiting_rows(hub_pool) if row[2] is None] == ["read.me.agents"] * 3
    monkeypatch.undo()
    assert readwait.chain_all(hub_pool, batch=1).keys() == {row[0] for row in waiting_rows(hub_pool)[2:]}
    assert readwait.chain_all(hub_pool) == {}  # nothing waits: no pass at all


def test_a_window_whose_row_waits_from_before_the_final_passes_read_it_gets_its_place(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read whose row begins to wait after the final flush began but before its passes read the newest waiting row:
    the passes append it, and its window takes its place from them (the windows are taken after the passes, Review 1
    of #1653), so its repeat is appended at once with that place."""
    log = ReadLog(hub_pool)
    first, late = make_row(), make_row(resource="me.devices")
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, first).result(timeout=10)
        worker.submit(log.admit, first).result(timeout=10)
    every_pass = readwait.chain_all

    def a_read_waits_first(pool: Pool, *, batch: int = readwait.BATCH) -> dict[int, int]:
        with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
            worker.submit(log.admit, late).result(timeout=10)
            worker.submit(log.admit, late).result(timeout=10)
        return every_pass(pool, batch=batch)

    monkeypatch.setattr(readwait, "chain_all", a_read_waits_first)
    assert log.flush(final=True) == 2
    assert log.unplaced() == 0
    assert waiting_repeats(hub_pool) == []  # both appended at once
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


def test_a_failed_chain_pass_still_writes_the_repeats(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A pass that fails is logged; the window whose first row waits still ends, and its repeat is stored to wait
    with that row's `id`, so a later pass places both."""
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)

    def broken(*_args: Any, **_kwargs: Any) -> dict[int, int]:
        raise RuntimeError("database gone")

    monkeypatch.setattr(readwait, "chain", broken)
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        assert log.flush() == 1
    assert "appending the waiting first rows failed; 1 windows wait for the next sweep" in caplog.text
    assert log.pending() == 0
    monkeypatch.undo()
    assert len(readwait.chain_all(hub_pool)) == 2
    all_placed(hub_pool)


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
    found = readwait.chain_all(hub_pool, batch=1)
    assert len(found) == 1
    assert [item.row.action for item in stored(hub_pool)] == ["read.me.devices"]


def test_a_stop_names_the_repeats_of_a_first_row_still_being_written(
    hub_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """A window whose first row is still being written when the stop's final flush runs has no row to name: the stop
    says that its repeats are lost."""
    log = ReadLog(hub_pool)
    row = make_row()
    log._open[read_key(row)] = _Window(opened=0.0, first=row, repeats=1)  # its first write has not ended
    assert log.unplaced() == 1
    with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
        asyncio.run(log.stop())
    assert "at the stop the repeats of 1 windows whose first row was not stored are lost" in caplog.text


def test_a_stop_whose_final_write_fails_names_the_repeats_lost(
    hub_pool: Pool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log = ReadLog(hub_pool)
    row = make_row()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)
        worker.submit(log.admit, row).result(timeout=10)

        def broken(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("database gone")

        monkeypatch.setattr(readwait, "store_repeats", broken)
        with caplog.at_level(logging.ERROR, logger="agent_hub.readlog"):
            worker.submit(asyncio.run, log.stop()).result(timeout=10)
    assert "final write failed; the repeats of 1 windows are lost" in caplog.text


ORG_A = UUID("01a297c4-0000-7000-8000-0000000000a1")
ORG_B = UUID("01a297c4-0000-7000-8000-0000000000b2")


def overview_row(org: UUID, before: int, count: int) -> AuditRow:
    """The audit row of a save of the pull overview (`agent_hub.pulls.overview.put`)."""
    return AuditRow(
        at=FIXED_NOW,
        actor_kind="hub",
        action="org.pull_overview",
        result="ok",
        org_id=org,
        target_kind="org",
        target_id=str(org),
        detail={"before_count": before, "count": count},
    )


def recorded(pool: Pool, row: AuditRow) -> int | None:
    """`readwait.record` in a transaction of its own, as the save's transaction runs it."""
    with transaction(pool) as connection:
        return readwait.record(connection, row)


def test_the_overview_row_is_appended_at_once_while_the_lock_is_free(hub_pool: Pool) -> None:
    assert recorded(hub_pool, overview_row(ORG_A, 0, 8)) is None
    assert [item.row.action for item in stored(hub_pool)] == ["org.pull_overview"]
    assert waiting_rows(hub_pool) == []


def test_the_overview_rows_of_one_organization_reach_the_chain_in_the_order_of_their_saves(hub_pool: Pool) -> None:
    """ADR-1191 V51: while the lock is held a save stores its row to wait, without waiting; a later save of the same
    organization stores its row behind it even when the lock is free by then, so no row overtakes an earlier one, while
    another organization's save appends at once. A pass appends the waiting rows in their order; the chain verifies."""
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        first = worker.submit(recorded, hub_pool, overview_row(ORG_A, 0, 8)).result(timeout=10)
    assert first is not None
    second = recorded(hub_pool, overview_row(ORG_A, 8, 9))  # the lock is free, but the first row waits
    assert second is not None
    assert second > first
    assert recorded(hub_pool, overview_row(ORG_B, 0, 1)) is None  # another organization is not held up
    assert [item.row.org_id for item in stored(hub_pool)] == [ORG_B]
    assert status(hub_pool)["waiting"] == 2
    readwait.chain_all(hub_pool)
    saves = [
        (item.row.org_id, item.row.detail["before_count"], item.row.detail["count"])
        for item in stored(hub_pool)
        if item.row.action == "org.pull_overview"
    ]
    assert saves == [(ORG_B, 0, 1), (ORG_A, 0, 8), (ORG_A, 8, 9)]
    assert recorded(hub_pool, overview_row(ORG_A, 9, 8)) is None  # nothing waits any more: at once again
    with hub_pool.connection() as connection:
        assert verify_chain(connection).ok


def test_a_waiting_overview_row_of_a_stopped_process_is_appended_by_any_pass(hub_pool: Pool) -> None:
    """Recovery: the row is committed with the save; the process that stored it may stop before any pass. Another
    process's pass appends it once, with its acting agent and time as stored, and never twice."""
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        ident = worker.submit(recorded, hub_pool, overview_row(ORG_A, 0, 8)).result(timeout=10)
    assert ident is not None
    other_process = ReadLog(hub_pool)
    assert other_process.flush() == 0  # its sweep appends the waiting row first
    [(waited, action, seq)] = waiting_rows(hub_pool)
    assert (waited, action) == (ident, "org.pull_overview")
    assert [item.seq for item in stored(hub_pool)] == [seq]
    assert readwait.chain_all(hub_pool) == {}
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}


def test_record_takes_the_rows_of_the_ordered_route_only(hub_pool: Pool) -> None:
    """Only the route of `ORDERED` writes its row this way; every other write route appends as before."""
    with hub_pool.connection() as connection, pytest.raises(ValueError, match=r"org\.pull_overview"):
        readwait.record(connection, make_row())
    assert waiting_rows(hub_pool) == []
    assert readlog.DEFERRABLE == "read."  # the write log's rows are appended as before


def write_row(
    method: str = "PUT", route: str = readwait.ROUTE[1], action: str = "request.write", status: int = 200
) -> AuditRow:
    """A write log row (`agent_hub.http.writelog.guard_row`) of `method` and `route`."""
    refused = action == "request.refused"
    return AuditRow(
        at=FIXED_NOW,
        actor_kind="hub",
        action=action,
        result="rejected" if refused else "ok",
        detail={
            "method": method,
            "route": route,
            "status": 400 if refused else status,
            "code": "params_invalid" if refused else "ok",
        },
    )


@pytest.mark.parametrize(
    "route",
    [
        readwait.ROUTE[1],
        readwait.MERGE_RULE_ROUTE[1],
        readwait.MERGE_OWNER_ROUTE[1],
        readwait.RELEASE_BRANCHES_ROUTE[1],
    ],
)
@pytest.mark.parametrize("action", ["request.write", "request.refused"])
def test_the_write_log_rows_of_the_overview_save_wait_durably_and_are_counted_and_chained(
    hub_pool: Pool, action: str, route: str
) -> None:
    """ADR-1191 V51, for `PUT /v1/orgs/{org}/pull-overview` and the saves of a merge rule (ADR-1153, amendment of
    2026-12-26), of a merge owner (ADR-695, addendum of 2026-12-28) and of the release branches (ADR-3800, amendment of
    2026-12-29), whose migrations each replace the check of the table: while the lock is held the write log's first row
    of a key of that route is stored to wait and committed before `admit` returns (the answer waits for `admit`); a
    repeat in its window only counts. A sweep of another process (recovery after a stop) appends the row and then the
    repeat row with its place; every count exact, the chain verifies."""
    log = ReadLog(hub_pool)
    row = write_row(route=route, action=action)
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        worker.submit(log.admit, row).result(timeout=10)  # a regression waits for the lock here
        worker.submit(log.admit, row).result(timeout=10)
        [(_ident, stored_action, chained_seq)] = waiting_rows(hub_pool)  # committed, outside the chain
        assert (stored_action, chained_seq) == (action, None)
        assert waiting(hub_pool) == 0
        assert worker.submit(log.flush, final=True).result(timeout=10) == 1  # the stop: the repeat waits too
    assert stored(hub_pool) == []
    assert ReadLog(hub_pool).flush() == 0  # the next process's sweep appends both
    first, repeat = stored(hub_pool)
    assert (first.row.action, dict(first.row.detail)) == (action, dict(row.detail))
    assert dict(repeat.row.detail) == {"action": action, "repeats": 1, "first_seq": first.seq, "window_s": 300}
    assert status(hub_pool) == {"waiting": 0, "more": False, "oldest_at": None}
    all_placed(hub_pool)


@pytest.mark.parametrize(
    ("method", "route"),
    [
        ("POST", readwait.ROUTE[1]),  # the same template, another method
        ("PUT", "/v1/orgs/{org}/pull-overview/other"),
        ("PUT", "/v1/orgs/{org}/handling"),
        ("PUT", "/v1/orgs/" + str(ORG_A) + "/pull-overview"),  # a path, never the route template
    ],
)
def test_every_other_routes_write_log_row_is_appended_as_before(hub_pool: Pool, method: str, route: str) -> None:
    """Every other route keeps the behaviour of ADR-063 section 3: its write log row waits for the audit lock in the
    request's thread and is appended under it, never stored to wait."""
    log = ReadLog(hub_pool)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with audit_lock_held(hub_pool):
            admitted = worker.submit(log.admit, write_row(method=method, route=route))
            until_waiting(hub_pool, what="the write log's append")
            assert not admitted.done()
        admitted.result(timeout=10)
    assert waiting_rows(hub_pool) == []
    assert [item.row.action for item in stored(hub_pool)] == ["request.write"]


def test_the_table_admits_the_write_log_rows_of_the_overview_save_only(hub_pool: Pool) -> None:
    """The check of `hub.audit_read_wait` (migration `20261221090500_audit_wait_writes`): a write log row waits only
    with exactly the method `PUT` and the route template of the overview save."""
    with hub_pool.connection() as connection:
        readwait.store(connection, write_row())
        readwait.store(connection, write_row(action="request.refused"))
        # the route of an organization's unique name takes the same way (migration `20261226234000_org_unique_name`)
        readwait.store(connection, write_row(route=readwait.UNIQUE_NAME_ROUTE[1]))
        for row in (write_row(method="POST"), write_row(route="/v1/orgs/{org}/handling")):
            with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
                readwait.store(connection, row)
    assert [row[1] for row in waiting_rows(hub_pool)] == ["request.write", "request.refused", "request.write"]


@pytest.mark.parametrize("action", ["request.write", "request.refused"])
@pytest.mark.parametrize(
    "detail",
    [
        {"route": readwait.ROUTE[1]},  # no method
        {"method": "PUT"},  # no route
        {"method": None, "route": readwait.ROUTE[1]},  # JSON null
        {"method": "PUT", "route": None},
    ],
    ids=["no method", "no route", "null method", "null route"],
)
def test_the_table_refuses_a_write_log_row_without_its_method_or_route(
    hub_pool: Pool, action: str, detail: dict[str, Any]
) -> None:
    """The check of `hub.audit_read_wait` (migration `20261230061049_audit_wait_list_search`) ends in `IS TRUE`: a
    write log row whose detail lacks `method` or `route`, or holds JSON null for one, makes its condition null, which
    the check counts as false, so such a row is refused, never admitted."""
    full = write_row(action=action)
    kept = {name: value for name, value in full.detail.items() if name not in ("method", "route")}
    row = replace(full, detail={**kept, **detail})
    with (
        hub_pool.connection() as connection,
        pytest.raises(psycopg.errors.CheckViolation),
        connection.transaction(),
    ):
        readwait.store(connection, row)
    assert waiting_rows(hub_pool) == []


def test_a_pass_leaves_out_a_write_log_row_of_another_route(hub_pool: Pool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass appends a waiting write log row only while it names the route of `readwait.ROUTE` (the second guard
    beside the table's check): any other is logged and left out of this process's passes."""
    monkeypatch.setattr(readwait, "_skipped", set())
    other = write_row(route="/v1/orgs/{org}/handling")
    assert readwait._accepted(7, other) is None
    assert readwait._skipped == {7}
    assert readwait._accepted(8, write_row()) == write_row()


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
