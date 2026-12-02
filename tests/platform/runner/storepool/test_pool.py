"""U-RUN-store-pool (HOT-40): the size of the daemon's pools, the read lane, the pool statistics with their metrics and
the `store_connections` check of `runner doctor`."""

from __future__ import annotations

import asyncio
import io
import os
import threading
import time
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_runner.doctor import checks
from agent_runner.errors import RunnerError
from agent_runner.metrics import textfile
from agent_runner.sessions.gate import QueueState
from agent_runner.store import pool as store_pool
from agent_runner.store.pool import (
    LOCK_WAITS_WARN,
    NAME,
    READ_CONNECTIONS,
    READ_NAME,
    READ_WAIT_S,
    SESSION_CONNECTIONS,
    SIZE_KEY,
    WARM_CONNECTIONS,
    WRITE_WAIT_S,
    PoolStats,
    open_pool,
    open_store,
    reader,
    server_room,
    stats,
    store_size,
)
from agent_runner.sync.outbox import LOCK_ID as OUTBOX_LOCK_ID

from ..metrics.test_sinks import snapshot


def test_the_size_follows_the_setting_or_the_daemon_tasks_and_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-42, owner 2026-12-01: no fixed share for the sessions - one connection per GiB of the host's memory (the
    platform device of 512 GiB: 512, a Mac mini of 32 GB keeps the 32 of before)."""
    assert store_size(None, 21, 512 * 1024) == 21 + 512
    assert store_size(None, 21, 32 * 1024) == 21 + SESSION_CONNECTIONS
    assert store_size(None, 21, 8 * 1024) == 21 + SESSION_CONNECTIONS  # never below the share of before
    assert store_size(12, 21, 512 * 1024) == 12
    monkeypatch.setattr(store_pool, "host_mib", lambda: 64 * 1024)
    assert store_size(None, 21) == 21 + 64
    # the read lane takes a quarter, at least READ_CONNECTIONS
    assert store_pool.read_connections(533) == 133
    assert store_pool.read_connections(20) == READ_CONNECTIONS
    # the cluster is started with room for the pools, the commands beside the daemon and PostgreSQL's reserve
    assert store_pool.server_connections(533) == 533 + store_pool.OUTSIDE_RESERVE + store_pool.SUPERUSER_RESERVE


def test_the_hosts_memory_is_read_from_the_system(monkeypatch: pytest.MonkeyPatch) -> None:
    pages = {"SC_PHYS_PAGES": 128 * 1024 * 1024, "SC_PAGE_SIZE": 4096}
    monkeypatch.setattr(os, "sysconf", lambda name: pages[name])
    assert store_pool.host_mib() == 512 * 1024

    def broken(name: str) -> int:
        raise ValueError(name)

    monkeypatch.setattr(os, "sysconf", broken)
    assert store_pool.host_mib() == 0


def test_the_daemon_pools_have_a_read_lane_and_tell_doctor_their_size(store_dsn: str) -> None:
    async def scenario() -> None:
        log = io.StringIO()
        pool = await open_store(store_dsn, 20, log=log)
        reads = reader(pool)
        assert (pool.max_size, reads.max_size, reads.name) == (20 - READ_CONNECTIONS, READ_CONNECTIONS, READ_NAME)
        # HOT-42: warm connections, and a peak waits in the pool's queue instead of failing after the default 30 s
        assert (pool.min_size, pool.timeout, reads.timeout) == (WARM_CONNECTIONS, WRITE_WAIT_S, READ_WAIT_S)
        assert log.getvalue() == f"runner.store pool write={20 - READ_CONNECTIONS} read={READ_CONNECTIONS}\n"
        async with pool.connection() as conn:
            row = await (
                await conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (SIZE_KEY,))
            ).fetchone()
            assert row == (f"{20 - READ_CONNECTIONS} {READ_CONNECTIONS}",)
            cur = await conn.execute(
                "SELECT DISTINCT application_name FROM pg_stat_activity WHERE pid = pg_backend_pid()"
            )
            assert await cur.fetchone() == (NAME,)
            [main, lane] = stats(pool)
            assert (main.name, main.in_use, main.size, lane.name, lane.in_use) == (
                NAME,
                1,
                20 - READ_CONNECTIONS,
                READ_NAME,
                0,
            )
        await pool.close()
        assert pool.closed
        assert reads.closed

    asyncio.run(scenario())


def test_the_server_room_keeps_connections_for_the_commands(store_dsn: str) -> None:
    with psycopg.connect(store_dsn) as conn:
        row = conn.execute(
            "SELECT current_setting('max_connections')::int - current_setting('superuser_reserved_connections')::int"
            " - COALESCE(current_setting('reserved_connections', true), '0')::int"
        ).fetchone()
    assert row is not None
    assert asyncio.run(server_room(store_dsn)) == int(row[0]) - store_pool.OUTSIDE_RESERVE


def test_a_size_beyond_the_server_room_is_capped(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def room(_dsn: str) -> int:
        return found

    monkeypatch.setattr(store_pool, "server_room", room)

    async def scenario(wanted: int) -> tuple[int, str]:
        log = io.StringIO()
        pool = await open_store(store_dsn, wanted, log=log)
        size = pool.max_size
        await pool.close()
        return size, log.getvalue()

    found = 12
    size, lines = asyncio.run(scenario(50))
    assert size == 12 - READ_CONNECTIONS
    assert lines.startswith("runner.store pool_capped wanted=50 size=12 room=12\n")
    found = 2  # never below a working minimum
    size, lines = asyncio.run(scenario(50))
    assert size == store_pool.MIN_WRITE_CONNECTIONS


def test_an_unreachable_server_is_store_unavailable() -> None:
    async def scenario() -> None:
        await open_store("host=127.0.0.1 port=1 user=nobody dbname=none connect_timeout=1", 20, log=io.StringIO())

    with pytest.raises(RunnerError) as caught:
        asyncio.run(scenario())
    assert caught.value.code == "store_unavailable"


def test_a_read_lane_that_does_not_open_closes_the_pool(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Any] = []
    original = store_pool.open_pool

    async def failing(dsn: str, **kwargs: Any) -> Any:
        if kwargs.get("name") == READ_NAME:
            raise RunnerError("store_unavailable")
        opened.append(await original(dsn, **kwargs))
        return opened[-1]

    monkeypatch.setattr(store_pool, "open_pool", failing)
    with pytest.raises(RunnerError):
        asyncio.run(open_store(store_dsn, 20, log=io.StringIO()))
    assert opened[0].closed


def test_a_pool_without_a_read_lane_reads_itself() -> None:
    plain = SimpleNamespace()
    assert reader(plain) is plain
    assert stats(plain) == []


def test_the_pool_counts_waiting_requests_and_timeouts(store_dsn: str) -> None:
    async def scenario() -> PoolStats:
        pool = await open_pool(store_dsn, max_size=1)
        try:
            async with pool.connection():
                with pytest.raises(PoolTimeout):
                    async with pool.connection(timeout=0.05):
                        pass
                [found] = stats(pool)
        finally:
            await pool.close()
        return found

    found = asyncio.run(scenario())
    assert (found.in_use, found.idle, found.timeouts, found.size) == (1, 0, 1, 1)


def test_the_textfile_names_the_store_connections() -> None:
    found = (PoolStats(NAME, 49, 7, 2, 3, 1), PoolStats(READ_NAME, 4, 1, 3, 0, 0))
    text = textfile.render(textfile.metrics_of(snapshot(store=found)))
    assert 'agent_runner_store_connections{pool="agent-runner",state="in_use"} 7' in text
    assert 'agent_runner_store_connections{pool="agent-runner-read",state="idle"} 3' in text
    assert 'agent_runner_store_connections_max{pool="agent-runner"} 49' in text
    assert 'agent_runner_store_connection_requests_waiting{pool="agent-runner"} 3' in text
    assert 'agent_runner_store_connection_timeouts_total{pool="agent-runner"} 1' in text
    assert "agent_runner_store_connections" not in textfile.render(textfile.metrics_of(snapshot()))


def test_the_textfile_shows_the_queue_of_session_starts() -> None:
    queue = QueueState(running=4, waiting=7, longest_wait_s=12.5)
    text = textfile.render(textfile.metrics_of(snapshot(starts=queue)))
    assert 'agent_runner_device_session_starts{state="running"} 4' in text
    assert 'agent_runner_device_session_starts{state="waiting"} 7' in text
    assert "agent_runner_device_session_start_wait_seconds_max 12.5" in text
    assert "agent_runner_device_session_starts" not in textfile.render(textfile.metrics_of(snapshot()))


def facts(**overrides: Any) -> checks.StoreFacts:
    found: dict[str, Any] = {"reachable": True, "state": {SIZE_KEY: "8 4"}, "connections": {}}
    found.update(overrides)
    return checks.StoreFacts(**found)


def test_doctor_shows_the_bottleneck_of_the_store_connections() -> None:
    check = checks.check_store_connections
    assert check(checks.StoreFacts()) == checks.Check("store_connections", checks.WARN, "unknown")
    assert check(facts()) == checks.Check("store_connections", checks.OK, "free", "busy=0/8,lock_waits=0")
    assert check(facts(connections={NAME: (8, 1)})) == checks.Check(
        "store_connections", checks.WARN, "saturated", "busy=8/8,lock_waits=1"
    )
    assert check(facts(connections={NAME: (6, LOCK_WAITS_WARN)})) == checks.Check(
        "store_connections", checks.WARN, "outbox_lock_waits", f"busy=6/8,lock_waits={LOCK_WAITS_WARN}"
    )
    assert check(facts(state={}, connections={NAME: (9, 0)})) == checks.Check(
        "store_connections", checks.OK, "free", "busy=9/-,lock_waits=0"
    )


def test_doctor_reads_the_daemon_connections_from_the_server(store_dsn: str) -> None:
    with psycopg.connect(store_dsn, application_name=NAME) as busy:
        busy.execute("SELECT 1")  # an open transaction: not idle
        found = checks.read_store(store_dsn)
    assert found.connections[NAME] == (1, 0)


def test_doctor_counts_only_the_waiters_of_the_outbox_lock(store_dsn: str) -> None:
    """One daemon connection waits for the outbox lock, one for another advisory lock (the operation hold lock of
    `operations.records`): only the first counts."""
    other = "SELECT pg_advisory_xact_lock(hashtext('runner.operation.hold'), hashtext('s'))"
    outbox_lock = f"SELECT pg_advisory_xact_lock({OUTBOX_LOCK_ID})"

    def wait(sql: str, started: threading.Event) -> None:
        with psycopg.connect(store_dsn, application_name=NAME) as conn:
            started.set()
            conn.execute(sql)  # blocks until the holder below ends
            conn.rollback()

    with psycopg.connect(store_dsn) as holder:
        holder.execute(outbox_lock)
        holder.execute(other)
        waiters = []
        for sql in (outbox_lock, other):
            started = threading.Event()
            thread = threading.Thread(target=wait, args=(sql, started))
            thread.start()
            started.wait()
            waiters.append(thread)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            found = checks.read_store(store_dsn)
            if found.connections.get(NAME, (0, 0))[0] == 2:
                break
            time.sleep(0.05)
        holder.rollback()
    for thread in waiters:
        thread.join(5)
    assert found.connections[NAME] == (2, 1)
