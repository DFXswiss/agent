"""Connection pools of the daemon (psycopg 3 async pool) for the store database (HOT-40).

`open_pool(dsn, ...)` opens one pool; the daemon opens its pools with `open_store(dsn, ...)`:

- **Size.** The setting `STORE_CONNECTIONS` (05-runner.md section 1.3), empty by default: then one connection per
  daemon task plus `SESSION_CONNECTIONS` for the work of the sessions (journal pages, operations, reads, checkpoints).
  The size never exceeds what the server admits: `max_connections` less the reserved connections and
  `OUTSIDE_RESERVE` for the commands that open the store beside the daemon (`doctor`, `status`, migrations); a capped
  size is reported (`runner.store pool_capped`). The pool grows on demand from `MIN_SIZE`, so a large size costs
  nothing while the device is quiet.
- **Read lane.** `READ_CONNECTIONS` of the size form a pool of their own (`reader(pool)`), for the reads that answer
  a session (`get_operation`, the other platform reads, the metrics). Writers never take them, so a read never waits
  behind a queue of writers.
- **Outbox writers.** Every outbox writer holds the outbox lock (`sync.outbox.LOCK_ID`) until its commit, so writers
  run one after the other. A writer that waited for that lock inside its transaction held a connection while it
  waited: under load almost every connection of the pool waited there and the rest of the daemon got none
  (`PoolTimeout`). `writer(pool)` lets at most `OUTBOX_WRITERS` writers hold a connection; the others wait in the daemon
  without one. It is re-entrant within a task (a nested writer block passes).

`stats(pool)` names the connections in use, idle and waiting per pool (metrics `agent_runner_store_connections`,
`runner doctor` check `store_connections`); connections carry the pool's name as `application_name`.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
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
"""Connections of the default size for the sessions' work, beside one per daemon task."""
READ_CONNECTIONS = 4
OUTBOX_WRITERS = 4
OUTSIDE_RESERVE = 6
MIN_WRITE_CONNECTIONS = 4
NAME = "agent-runner"
READ_NAME = "agent-runner-read"
SIZE_KEY = "store_connections"
"""`runner.sync_state` key with the daemon's pool sizes (`<write> <read>`), read by `runner doctor`."""

_WRITING: ContextVar[bool] = ContextVar("store_writer", default=False)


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
) -> StorePool:
    """Open a pool and wait until `min_size` connections work; failure is `store_unavailable`."""
    pool = StorePool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        open=False,
        name=name,
        kwargs={"application_name": name},
    )
    try:
        await pool.open(wait=True, timeout=timeout)
    except PoolTimeout:
        await pool.close()
        raise RunnerError("store_unavailable") from None
    return pool


def store_size(configured: int | None, tasks: int) -> int:
    """The wanted size of the daemon's pools: the setting, else one per daemon task plus the sessions' share."""
    return configured if configured is not None else tasks + SESSION_CONNECTIONS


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
    """The daemon's pools: `wanted` connections at most (within the server's room), `READ_CONNECTIONS` of them as the
    read lane. The sizes are logged and stored for `runner doctor`."""
    try:
        room = await server_room(dsn)
    except psycopg.Error:
        raise RunnerError("store_unavailable") from None
    total = max(min(wanted, room), MIN_WRITE_CONNECTIONS + READ_CONNECTIONS)
    if total < wanted:
        log.write(f"runner.store pool_capped wanted={wanted} size={total} room={room}\n")
    write = total - READ_CONNECTIONS
    pool = await open_pool(dsn, max_size=write, timeout=timeout)
    try:
        pool.reads = await open_pool(dsn, max_size=READ_CONNECTIONS, timeout=timeout, name=READ_NAME)
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (SIZE_KEY, f"{write} {READ_CONNECTIONS}"),
            )
    except BaseException:
        await pool.close()
        raise
    log.write(f"runner.store pool write={write} read={READ_CONNECTIONS}\n")
    return pool


def reader(pool: Any) -> Any:
    """The read lane of the daemon's pool; the pool itself when it has none (tests, one-off commands)."""
    reads = getattr(pool, "reads", None)
    return pool if reads is None else reads


@asynccontextmanager
async def writer(pool: Any) -> AsyncIterator[None]:
    """A turn among the outbox writers of `pool` (module docstring); taken before the connection."""
    if _WRITING.get():
        yield
        return
    gate = getattr(pool, "writers", None)
    if gate is None:
        gate = asyncio.Semaphore(OUTBOX_WRITERS)
        pool.writers = gate
    async with gate:
        token = _WRITING.set(True)
        try:
            yield
        finally:
            _WRITING.reset(token)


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
