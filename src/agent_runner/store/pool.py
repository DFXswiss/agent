"""Connection pools of the daemon (psycopg 3 async pool) for the store database (HOT-40).

`open_pool(dsn, ...)` opens one pool; the daemon opens its pools with `open_store(dsn, ...)`:

- **Size.** The setting `STORE_CONNECTIONS` (05-runner.md section 1.3), empty by default: then one connection per
  daemon task plus the sessions' share for their work (journal pages, operations, reads, checkpoints), which follows
  the host: one connection per GiB of its memory, at least `SESSION_CONNECTIONS` (`session_connections`, HOT-42: no
  fixed number - the platform device of 512 GiB takes 512). The device's own cluster is started with the
  `max_connections` this needs (`server_connections`, `store.cluster.start_store`). The size never exceeds what the
  server admits: `max_connections` less the reserved connections and `OUTSIDE_RESERVE` for the commands that open the
  store beside the daemon (`doctor`, `status`, migrations); a capped size is reported (`runner.store pool_capped`).
  The pool grows on demand from `WARM_CONNECTIONS` (HOT-42: it grows one connection at a time), so a large size costs
  little while the device is quiet.
- **Waiting.** A request waits for a connection up to `WRITE_WAIT_S` (`READ_WAIT_S` on the read lane) before
  `PoolTimeout` (HOT-42); a request that waits at all is a bug to find (metric
  `agent_runner_store_connection_requests_waiting`), a `PoolTimeout` raises the alert.
- **Read lane.** A quarter of the size, at least `READ_CONNECTIONS` (`read_connections`), form a pool of their own
  (`reader(pool)`), for the reads that answer a session (`get_operation`, the other platform reads, the metrics).
  Writers never take them, so a read never waits behind a queue of writers.
- **Outbox lock.** Every outbox writer holds the outbox lock (`sync.outbox.LOCK_ID`) until its commit. A transaction
  of the session area writes its outbox items at its end (`sync.outbox.deferred`), so it holds the lock only for those
  statements and its commit; connections waiting for the lock are a warning of `runner doctor` from `LOCK_WAITS_WARN`.

`stats(pool)` names the connections in use, idle and waiting per pool (metrics `agent_runner_store_connections`,
`runner doctor` check `store_connections`); connections carry the pool's name as `application_name`.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from agent_runner.errors import RunnerError

MIN_SIZE = 1
MAX_SIZE = 8
"""The size of a pool opened without one (tests, one-off commands); the daemon's size is `store_size`."""
OPEN_TIMEOUT_S = 10.0
SESSION_CONNECTIONS = 32
"""The least share of the default size for the sessions' work, beside one per daemon task (a host below 32 GiB)."""
MIB_PER_SESSION_CONNECTION = 1024
"""The sessions' share grows with the host: one connection per GiB of its memory (HOT-42; the platform device of
512 GiB: 512). Owner, 2026-12-01: "wir haben genug speicher und rechenkapazität, es gibt keine knappheit" - a
request that waits for a connection while the host has reserves is a bug."""
READ_SHARE = 4
"""The read lane takes a quarter of the size, at least `READ_CONNECTIONS`."""
READ_CONNECTIONS = 8
WARM_CONNECTIONS = 8
"""Connections the daemon's writer pool keeps open while quiet (HOT-42): the pool grows one connection at a time,
so a peak after a quiet hour or a restart no longer waits for the first dozen connections to be opened in a row."""
WRITE_WAIT_S = 30.0
"""How long a writer waits for a connection before `PoolTimeout` (the library's default). It is no queue: the pool's
size follows the host (`session_connections`), so a request that waits at all is a bug, and one that waits this long
raises the alert `agent-runner-store-pool-timeouts` (HOT-42 had raised it to 120 s to absorb peaks of a pool of a fixed
size; owner, 2026-12-01: "kein starres konzept mit fester anzahl")."""
READ_WAIT_S = 20.0
"""The same for the read lane: within the time a session waits for the answer of a read."""
LOCK_WAITS_WARN = 4
"""Connections waiting for the outbox lock from which `runner doctor` warns."""
OUTSIDE_RESERVE = 6
SUPERUSER_RESERVE = 3
"""PostgreSQL's `superuser_reserved_connections` default."""
MIN_WRITE_CONNECTIONS = 4
NAME = "agent-runner"
READ_NAME = "agent-runner-read"
SIZE_KEY = "store_connections"
"""`runner.sync_state` key with the daemon's pool sizes (`<write> <read>`), read by `runner doctor`."""


@dataclass(frozen=True)
class PoolStats:
    name: str
    size: int
    """The largest number of connections of the pool."""
    in_use: int
    idle: int
    waiting: int
    """Requests waiting for a connection."""
    timeouts: int
    """Requests that got no connection since the start (`PoolTimeout`)."""


class StorePool(AsyncConnectionPool):
    """The daemon's pool; `reads` is the read lane (closed with it)."""

    reads: AsyncConnectionPool | None = None

    async def close(self, timeout: float = 5.0) -> None:
        if self.reads is not None:
            await self.reads.close(timeout=timeout)
        await super().close(timeout=timeout)


async def open_pool(
    dsn: str,
    *,
    min_size: int = MIN_SIZE,
    max_size: int = MAX_SIZE,
    timeout: float = OPEN_TIMEOUT_S,
    name: str = NAME,
    wait: float = WRITE_WAIT_S,
) -> StorePool:
    """Open a pool and wait until `min_size` connections work; failure is `store_unavailable`. `wait` is how long a
    request waits for a connection (`PoolTimeout` after it)."""
    pool = StorePool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        open=False,
        name=name,
        kwargs={"application_name": name},
        timeout=wait,
    )
    try:
        await pool.open(wait=True, timeout=timeout)
    except PoolTimeout:
        await pool.close()
        raise RunnerError("store_unavailable") from None
    return pool


def host_mib() -> int:
    """The host's memory in MiB (0 when the system does not say)."""
    try:
        return int(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024))
    except (OSError, ValueError):
        return 0


def session_connections(memory_mib: int) -> int:
    """The sessions' share of the default size on a host of `memory_mib`: one per GiB, at least
    `SESSION_CONNECTIONS`."""
    return max(SESSION_CONNECTIONS, memory_mib // MIB_PER_SESSION_CONNECTION)


def read_connections(total: int) -> int:
    """The read lane of a pool of `total` connections (`READ_SHARE`)."""
    return max(READ_CONNECTIONS, total // READ_SHARE)


def store_size(configured: int | None, tasks: int, memory_mib: int | None = None) -> int:
    """The wanted size of the daemon's pools: the setting, else one per daemon task plus the sessions' share, which
    follows the host's memory (`session_connections`)."""
    if configured is not None:
        return configured
    return tasks + session_connections(host_mib() if memory_mib is None else memory_mib)


def server_connections(wanted: int) -> int:
    """The `max_connections` the device's own cluster needs for a daemon of `wanted` connections: those, the commands
    beside the daemon (`OUTSIDE_RESERVE`) and PostgreSQL's own reserved connections (3 by default)."""
    return wanted + OUTSIDE_RESERVE + SUPERUSER_RESERVE


async def server_room(dsn: str) -> int:
    """Connections the daemon may hold: `max_connections` less the reserved ones and `OUTSIDE_RESERVE`."""
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
        cur = await conn.execute(
            "SELECT current_setting('max_connections')::int - current_setting('superuser_reserved_connections')::int"
            " - COALESCE(current_setting('reserved_connections', true), '0')::int"
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0]) - OUTSIDE_RESERVE


async def open_store(dsn: str, wanted: int, *, log: Any, timeout: float = OPEN_TIMEOUT_S) -> StorePool:
    """The daemon's pools: `wanted` connections at most (within the server's room), a quarter of them as the read lane
    (`read_connections`). The sizes are logged and stored for `runner doctor`."""
    try:
        room = await server_room(dsn)
    except psycopg.Error:
        raise RunnerError("store_unavailable") from None
    total = max(min(wanted, room), MIN_WRITE_CONNECTIONS + READ_CONNECTIONS)
    if total < wanted:
        log.write(f"runner.store pool_capped wanted={wanted} size={total} room={room}\n")
    read = read_connections(total)
    write = total - read
    pool = await open_pool(dsn, min_size=min(WARM_CONNECTIONS, write), max_size=write, timeout=timeout)
    try:
        pool.reads = await open_pool(dsn, max_size=read, timeout=timeout, name=READ_NAME, wait=READ_WAIT_S)
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (SIZE_KEY, f"{write} {read}"),
            )
    except BaseException:
        await pool.close()
        raise
    log.write(f"runner.store pool write={write} read={read}\n")
    return pool


class Lent:
    """A connection the caller holds, for code that takes a pool (`async with db.connection()`): it runs on that
    connection instead of taking a second one while the first is held (HOT-42: a task that holds a connection and waits
    for another can wait for ever when every connection is held that way)."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Any]:
        yield self.conn


def reader(pool: Any) -> Any:
    """The read lane of the daemon's pool; the pool itself when it has none (tests, one-off commands)."""
    reads = getattr(pool, "reads", None)
    return pool if reads is None else reads


def _one(pool: Any) -> PoolStats:
    found = pool.get_stats()
    size, available = int(found.get("pool_size", 0)), int(found.get("pool_available", 0))
    return PoolStats(
        name=str(pool.name),
        size=int(found.get("pool_max", pool.max_size)),
        in_use=size - available,
        idle=available,
        waiting=int(found.get("requests_waiting", 0)),
        timeouts=int(found.get("requests_errors", 0)),
    )


def stats(pool: Any) -> list[PoolStats]:
    """The connections of the daemon's pool and its read lane; nothing for a pool without statistics."""
    if not isinstance(pool, AsyncConnectionPool):
        return []
    reads = getattr(pool, "reads", None)
    return [_one(pool)] + ([_one(reads)] if isinstance(reads, AsyncConnectionPool) else [])
