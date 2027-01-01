"""The watch of what the hub's own work waits for (`agent_hub.db.lockwatch`, #4724) on a real PostgreSQL: the holder of
a lock, the queue that closes nothing, the ring and the loss of its connection."""

from __future__ import annotations

import contextlib
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.ids import uuid7
from agent_hub.db import lockwatch
from agent_hub.db.pool import open_pool
from agent_hub.http import timing
from agent_hub.models import access, pending
from agent_hub.models.pending_figures import Progress
from agent_hub.sessions.effects import Effects
from tests.platform.hub.conftest import HubDatabase

AT = datetime.fromisoformat("2026-12-31T10:00:05+00:00")
Pool = ConnectionPool[psycopg.Connection[Any]]
_WORKING = "def working(stuck, gate):\n    stuck.set()\n    gate.wait(60)\n"
"""Code of the hub that is busy with something else than the database."""


class Clock:
    def __init__(self) -> None:
        self.now = AT

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Pool]:
    with open_pool(parse_connection_string(migrated_db.writer_url)) as opened:
        yield opened


@pytest.fixture
def watch(migrated_db: HubDatabase, clock: Clock) -> Iterator[lockwatch.LockWatch]:
    watched = lockwatch.LockWatch(
        lambda: migrated_db.connect(migrated_db.writer_role, autocommit=True), progress=Progress(), clock=clock
    )
    yield watched
    watched.stop()


def _rows(pool: Pool) -> list[dict[str, Any]]:
    with pool.connection() as connection:
        cursor = connection.execute("SELECT * FROM hub.hub_wait ORDER BY slot")
        names = [column.name for column in cursor.description or ()]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


@contextmanager
def _convoy(pool: Pool, waiting: int) -> Iterator[None]:
    """A job that holds the lock of the audit chain while its code is busy elsewhere, and `waiting` others behind it."""
    stuck, gate = threading.Event(), threading.Event()
    code: dict[str, Any] = {"__name__": "agent_hub.sample.work"}
    exec(_WORKING, code)

    def take(work: Any = None) -> None:
        with timing.attributed("sample.work"), pool.connection() as connection, connection.transaction():
            connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            if work is not None:
                work(stuck, gate)

    threads = [threading.Thread(target=take, args=(code["working"],))]
    threads[0].start()
    try:
        assert stuck.wait(10)
        threads += [threading.Thread(target=take) for _ in range(waiting)]
        for thread in threads[1:]:
            thread.start()
        yield
    finally:
        gate.set()
        for thread in threads:
            thread.join()


def test_the_work_that_holds_a_lock_others_wait_for_is_kept(
    pool: Pool, watch: lockwatch.LockWatch, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row names the lock, the job that holds it, its state and where it is; a later look of the same minute raises
    it, and the next minute has a row of its own."""
    monkeypatch.setattr(lockwatch, "WAIT_SECONDS", 0.2)
    with _convoy(pool, 2):
        watch.tick()
        assert _rows(pool) == []  # nobody has waited for long yet
        time.sleep(0.5)
        watch.tick()
        watch.tick()
        [row] = _rows(pool)
        assert (row["kind"], row["subject"], row["holder"]) == ("lock", f"advisory:{AUDIT_LOCK}", "job sample.work")
        assert (row["holder_state"], row["samples"], row["waiting"]) == ("idle in transaction", 2, 2)
        assert row["place"].startswith("agent_hub.sample.work.working:")
        assert row["held_seconds"] >= row["waited_seconds"] >= 0.4
        clock.now += timedelta(minutes=1)
        watch.tick()
        assert [found["samples"] for found in _rows(pool)] == [2, 1]
    with pool.connection() as connection:
        found = lockwatch.lines(connection, clock.now)
    assert float(found[-1].rsplit(" ", 1)[1]) >= 0.4


def test_a_holder_that_stops_only_brief_waits_is_kept(
    pool: Pool, watch: lockwatch.LockWatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever waits gives up long before the bound, so the age of the holder's transaction tells."""
    monkeypatch.setattr(lockwatch, "WAIT_SECONDS", 1.0)
    ended = threading.Event()

    def brief() -> None:
        while not ended.is_set():
            with (
                contextlib.suppress(psycopg.errors.LockNotAvailable),
                pool.connection() as connection,
                connection.transaction(),
            ):
                connection.execute("SET LOCAL lock_timeout = '300ms'")
                connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))

    with _convoy(pool, 0):
        waiter = threading.Thread(target=brief)
        waiter.start()
        try:
            until = time.monotonic() + 20
            while not (rows := _rows(pool)) and time.monotonic() < until:
                watch.tick()
        finally:
            ended.set()
            waiter.join()
    [row] = rows
    assert (row["holder"], row["holder_state"]) == ("job sample.work", "idle in transaction")
    assert row["held_seconds"] >= 1.0 > row["waited_seconds"]


def test_a_row_holds_nothing_but_names_counts_and_times(pool: Pool, watch: lockwatch.LockWatch) -> None:
    """No statement, no parameter and no ID of a session, a task or a person can come into the ring: every text of a
    find is one of the fixed names, the name of a piece of the hub's own work or places of its code."""
    secret = "8f14e45f-ceea-7e7a-9c3b-1d2f3a4b5c6d"
    with pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s), %s::text", (AUDIT_LOCK, secret))
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(lockwatch, "WAIT_SECONDS", 0.0)

            def wait() -> None:
                with (
                    contextlib.suppress(psycopg.errors.LockNotAvailable),
                    pool.connection() as connection,
                    connection.transaction(),
                ):
                    connection.execute("SET LOCAL lock_timeout = '10s'")
                    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s), %s::text", (AUDIT_LOCK, secret))

            waiter = threading.Thread(target=wait)
            waiter.start()
            until = time.monotonic() + 8
            while not (rows := _rows(pool)) and time.monotonic() < until:
                watch.tick()
    waiter.join()
    [row] = rows
    assert set(row) == {
        *("slot", "minute", "kind", "subject", "holder", "holder_state", "place", "samples", "waiting"),
        *("waited_seconds", "held_seconds", "seen_at"),
    }
    assert (row["kind"], row["subject"]) == ("lock", f"advisory:{AUDIT_LOCK}")
    assert secret not in repr(row)
    for part in filter(None, row["place"].split(" < ")):
        assert re.fullmatch(r"agent_hub(\.\w+)+\.[\w<>]+:\d+", part), part


def test_a_queue_that_closes_nothing_is_kept_with_what_its_worker_does(
    pool: Pool, watch: lockwatch.LockWatch, clock: Clock
) -> None:
    with pool.connection() as connection, connection.transaction():
        pending.task(connection, Effects(), UUID(uuid7()), access.MODEL, clock.now, user=UUID(uuid7()))
    watch.tick()
    clock.now += timedelta(seconds=lockwatch.STILL_SECONDS - 1)
    watch.tick()
    assert _rows(pool) == []
    clock.now += timedelta(seconds=20)
    watch.tick()
    [row] = _rows(pool)
    assert (row["kind"], row["subject"], row["waiting"]) == ("queue", "access_pending", 1)
    assert row["waited_seconds"] == lockwatch.STILL_SECONDS + 19


def test_the_watch_follows_the_rows_the_drains_close() -> None:
    """Its own time of the last look, the count of the drains."""
    drains = Progress()
    watched = Progress(drains)
    assert (drains.still(1, AT), watched.still(1, AT)) == (0, 0)
    assert watched.still(1, AT + timedelta(seconds=40)) == 40
    drains.closed()
    assert watched.still(1, AT + timedelta(seconds=50)) == 0
    assert drains.still(1, AT + timedelta(seconds=60)) == 0


def test_a_full_ring_overwrites_its_oldest_row_and_a_new_watch_goes_on_after_the_newest(
    pool: Pool, watch: lockwatch.LockWatch, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lockwatch, "SLOTS", 3)
    seen = [lockwatch.Seen("lock", f"advisory:{n}", "job sample", "active", "", 1, 5.0, 6.0) for n in range(5)]
    monkeypatch.setattr(lockwatch, "still", lambda *_args: [])
    for index, one in enumerate(seen):
        monkeypatch.setattr(lockwatch, "held", lambda _connection, one=one: [one])
        clock.now += timedelta(seconds=2)
        if index == 3:
            watch.stop()  # its connection is opened anew at the next look, as after a restart of the hub
        watch.tick()
    assert [row["subject"] for row in _rows(pool)] == ["advisory:3", "advisory:4", "advisory:2"]


def test_a_failed_look_is_counted_and_the_next_one_opens_a_new_connection(
    pool: Pool, watch: lockwatch.LockWatch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    watch.tick()
    with migrated_db.admin() as connection:
        connection.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = 'agent-hub-watch'"
            " AND datname = current_database()"
        )
    watch.tick()
    assert figures.failures == 1
    watch.tick()
    assert figures.failures == 1
