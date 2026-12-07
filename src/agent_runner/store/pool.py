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
- **Large messages.** libpq grows a connection's input buffer to the largest message it ever read and its output
  buffer to the largest it ever sent, and gives neither back while the connection lives (measured with the pinned
  psycopg-binary: 64 connections that each read one row of 8 MiB hold 1 GiB more until they are closed; a garbage
  collection frees nothing). The pool hands out its idle connections in turn, so over hours every connection carries
  the largest messages of the device: on 2026-12-04 a runner of a device of 512 GiB (a pool of about 550 connections)
  held 5.8 GiB after 2 h 38 min, and every `fork` and the event loop stalled with it. Every connection of the pool
  therefore knows the largest message it carried (`SizedConnection`): one way the parameters of a statement, which go
  out as one message (their text and byte values and the JSON written), the other way each row it fetched, which
  comes in as one message (its text and byte values, and for each JSON column at most the largest JSON value the
  fetch read; `SizedCursor`, `SizedServerCursor`, the JSON adapters of `configure`). Text counts in UTF-8 bytes, a
  received byte value in its hex form (rows come as text). Limits, none of them reached by the daemon's statements
  today: a row counts when it is fetched, so a row the caller never fetches does not count; JSON inside an array
  column (`jsonb[]`, which no daemon code reads) does not count; the statement text itself does not count (the
  daemon's statements are fixed SQL of a few KiB); a value that is neither text nor bytes (a number, an array of
  numbers - the only `bigint[]` parameter, `sync.outbox`, goes with a `bytea[]` that counts) does not count; and the
  JSON of a page a named cursor loads at once counts for the page's first row only (no daemon code iterates a cursor,
  the one named cursor uses `fetchmany`). A connection that carried a message of more than `LARGE_MESSAGE_BYTES` is
  retired when it comes back (`StorePool.putconn`): the pool closes it like an expired one and opens a fresh one in
  its place, so what the pool holds for the messages it counts stays bounded by its size times that bound. The count
  of retired connections is `PoolStats.retired` (metric `agent_runner_store_connections_retired_total`).

`stats(pool)` names the connections in use, idle and waiting per pool (metrics `agent_runner_store_connections`,
`runner doctor` check `store_connections`); connections carry the pool's name as `application_name`.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import AsyncCursor, AsyncServerCursor
from psycopg.types import json as json_types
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
LARGE_MESSAGE_BYTES = 512 * 1024
"""The largest message a connection may carry and stay in the pool (module docstring): libpq doubles its two buffers
from 16 KiB up to a message, so a connection that stays holds at most about 1 MiB in each, and even a pool of 550
connections that all carried such a message stays near 1.1 GiB. A larger message is rare (an event is at most
256 KiB), and a fresh connection to the device's own cluster takes milliseconds."""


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
    retired: int = 0
    """Connections retired since the start because they carried a message above `LARGE_MESSAGE_BYTES`."""


def carried(values: Any, received: bool = False) -> int:
    """The bytes of the text and byte values of a statement's parameters or of a fetched row, and of those of an array
    among them (text in UTF-8); JSON counts where its adapter writes or reads it (`configure`), other values are small.
    Parameters go out in binary; a received byte value came as text, in hex: twice its length and its `\\x`."""
    found = values.values() if isinstance(values, dict) else values
    if not isinstance(found, Iterable) or isinstance(found, str | bytes | bytearray | memoryview):
        return 0
    total = 0
    for value in found:
        if isinstance(value, str):
            total += len(value) if value.isascii() else len(value.encode("utf-8", "surrogatepass"))
        elif isinstance(value, bytes | bytearray | memoryview):
            size = value.nbytes if isinstance(value, memoryview) else len(value)
            total += 2 * size + 2 if received else size
        elif isinstance(value, list | tuple):
            total += carried(value, received)
    return total


class SizedConnection(psycopg.AsyncConnection[Any]):
    """A connection of the pool that knows the largest message it carried (module docstring)."""

    largest: int = 0
    """The largest message the connection carried either way since it was opened."""
    current: int = 0
    """The statement being sent so far (`note`; it counts once it is sent, `settle`)."""
    json_read: int = 0
    """The largest JSON value read by the fetch under way (`read_json`; taken into its rows by `_received`)."""

    def note(self, size: int) -> None:
        """Part of the statement being sent (its parameters go out as one message)."""
        self.current += size

    def settle(self) -> None:
        """The statement is sent: its message counts towards `largest`."""
        self.largest = max(self.largest, self.current)
        self.current = 0

    def saw(self, size: int) -> None:
        """One message that came in: a row."""
        self.largest = max(self.largest, size)

    def read_json(self, size: int) -> None:
        """One JSON value of a row being fetched."""
        self.json_read = max(self.json_read, size)


JSON_TYPES = frozenset({114, 3802})
"""The type OIDs of `json` and `jsonb`."""


def _sending(cursor: Any, size: int, sent: bool) -> None:
    connection = cursor.connection
    if isinstance(connection, SizedConnection):
        connection.note(size)
        if sent:
            connection.settle()


def _receiving(cursor: Any) -> None:
    """A fetch begins: the JSON it reads counts for its own rows only."""
    connection = cursor.connection
    if isinstance(connection, SizedConnection):
        connection.json_read = 0


def _plain(row: Any, json_at: set[int], json_names: set[str]) -> int:
    """The text and byte values of a row outside its JSON columns (those count as read, `_received`)."""
    if not json_at:
        return carried(row, received=True)
    if isinstance(row, dict):
        return carried({key: value for key, value in row.items() if key not in json_names}, received=True)
    return carried([value for at, value in enumerate(row) if at not in json_at], received=True)


def _received(cursor: Any, rows: Sequence[Any]) -> None:
    """The fetched rows, each one message: its text and byte values outside its JSON columns, and for each JSON
    column at most the largest JSON value of the fetch (the parsed JSON is not measured again; an upper bound for a
    row with several JSON values)."""
    connection = cursor.connection
    if isinstance(connection, SizedConnection) and rows:
        columns = cursor.description or ()
        json_at = {at for at, column in enumerate(columns) if column.type_code in JSON_TYPES}
        json_names = {columns[at].name for at in json_at}
        json_part = len(json_at) * connection.json_read
        connection.saw(max(_plain(row, json_at, json_names) for row in rows) + json_part)
        connection.json_read = 0


class _Sized:
    """What a cursor of the pool counts: the parameters it sends (with the JSON among them) as one message, and each
    row it fetches as one. A row read by `async for` counts through `__anext__`, which psycopg calls from 3.3 on, and
    the retirement uses psycopg_pool's expiry on return: the runner's package requires both at 3.3 or later
    (`scripts/macos-package/requirements.in`; the extras of `pyproject.toml` keep their values,
    `tests/platform/test_legacy_untouched.py`). No code of the daemon iterates a cursor; a named cursor iterated would
    load a page at once and credit the page's JSON to its first row only (a limit of the module docstring)."""

    async def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        _sending(self, 0, sent=True)  # what an earlier statement left uncounted
        _sending(self, carried(params or ()), sent=False)
        try:
            return await super().execute(query, params, **options)  # type: ignore[misc]
        finally:
            _sending(self, 0, sent=True)

    async def executemany(self, query: Any, params_seq: Iterable[Any], **options: Any) -> None:
        rows = list(params_seq)  # sent at once in a pipeline: the output buffer holds them all
        _sending(self, sum(carried(row) for row in rows), sent=False)
        try:
            await super().executemany(query, rows, **options)  # type: ignore[misc]
        finally:
            _sending(self, 0, sent=True)

    async def fetchone(self) -> Any:
        _receiving(self)
        row = await super().fetchone()  # type: ignore[misc]
        _received(self, () if row is None else (row,))
        return row

    async def fetchmany(self, size: int = 0) -> list[Any]:
        _receiving(self)
        rows = await super().fetchmany(size)  # type: ignore[misc]
        _received(self, rows)
        return rows  # type: ignore[no-any-return]

    async def fetchall(self) -> list[Any]:
        _receiving(self)
        rows = await super().fetchall()  # type: ignore[misc]
        _received(self, rows)
        return rows  # type: ignore[no-any-return]

    async def __anext__(self) -> Any:
        _receiving(self)
        row = await super().__anext__()  # type: ignore[misc]
        _received(self, (row,))
        return row


class SizedCursor(_Sized, AsyncCursor[Any]):
    """The client-side cursor of the pool's connections."""


class SizedServerCursor(_Sized, AsyncServerCursor[Any]):
    """The named (server-side) cursor of the pool's connections."""


def _counted(connection: Any, data: Any, sent: bool) -> None:
    """The bytes of one JSON value written into the statement being sent, or read from a row being fetched."""
    if isinstance(connection, SizedConnection) and data is not None:
        if sent:
            connection.note(len(data))
        else:
            connection.read_json(len(data))


class _SizedDump:
    """A JSON dumper that counts the text it writes on its connection."""

    def dump(self, obj: Any) -> Any:
        data = super().dump(obj)  # type: ignore[misc]
        _counted(self.connection, data, sent=True)  # type: ignore[attr-defined]
        return data


class _SizedLoad:
    """A JSON loader that counts the text it reads on its connection."""

    def load(self, data: Any) -> Any:
        _counted(self.connection, data, sent=False)  # type: ignore[attr-defined]
        return super().load(data)  # type: ignore[misc]


class SizedJsonDumper(_SizedDump, json_types.JsonDumper):
    pass


class SizedJsonBinaryDumper(_SizedDump, json_types.JsonBinaryDumper):
    pass


class SizedJsonbDumper(_SizedDump, json_types.JsonbDumper):
    pass


class SizedJsonbBinaryDumper(_SizedDump, json_types.JsonbBinaryDumper):
    pass


class SizedJsonLoader(_SizedLoad, json_types.JsonLoader):
    pass


class SizedJsonBinaryLoader(_SizedLoad, json_types.JsonBinaryLoader):
    pass


class SizedJsonbLoader(_SizedLoad, json_types.JsonbLoader):
    pass


class SizedJsonbBinaryLoader(_SizedLoad, json_types.JsonbBinaryLoader):
    pass


DUMPERS = (
    (json_types.Json, SizedJsonDumper),
    (json_types.Json, SizedJsonBinaryDumper),
    (json_types.Jsonb, SizedJsonbDumper),
    (json_types.Jsonb, SizedJsonbBinaryDumper),
)
LOADERS = (
    ("json", SizedJsonLoader),
    ("json", SizedJsonBinaryLoader),
    ("jsonb", SizedJsonbLoader),
    ("jsonb", SizedJsonbBinaryLoader),
)


async def configure(conn: psycopg.AsyncConnection[Any]) -> None:
    """Every new connection of the pool counts what it carries (module docstring): its named cursors and its JSON
    adapters count as well (classes, not functions per connection: psycopg keeps an adapter class made for a function
    for ever)."""
    if isinstance(conn, SizedConnection):
        conn.server_cursor_factory = SizedServerCursor
        for wrapper, dumper in DUMPERS:
            conn.adapters.register_dumper(wrapper, dumper)
        for name, loader in LOADERS:
            conn.adapters.register_loader(name, loader)


class StorePool(AsyncConnectionPool):
    """The daemon's pool; `reads` is the read lane (closed with it)."""

    reads: AsyncConnectionPool | None = None
    retired = 0
    """Connections retired because they carried a message above `LARGE_MESSAGE_BYTES` (`putconn`)."""

    async def putconn(self, conn: Any) -> None:
        """Take a connection back; one that carried a large message (module docstring) is taken back as expired, so the
        pool closes it and opens a fresh one in its place (psycopg_pool checks `_expire_at` on every return)."""
        if isinstance(conn, SizedConnection) and max(conn.largest, conn.current) > LARGE_MESSAGE_BYTES:
            self.retired += 1
            conn._expire_at = float("-inf")
        await super().putconn(conn)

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
        connection_class=SizedConnection,
        configure=configure,
        min_size=min_size,
        max_size=max_size,
        open=False,
        name=name,
        kwargs={"application_name": name, "cursor_factory": SizedCursor},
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
        retired=int(getattr(pool, "retired", 0)),
    )


def stats(pool: Any) -> list[PoolStats]:
    """The connections of the daemon's pool and its read lane; nothing for a pool without statistics."""
    if not isinstance(pool, AsyncConnectionPool):
        return []
    reads = getattr(pool, "reads", None)
    return [_one(pool)] + ([_one(reads)] if isinstance(reads, AsyncConnectionPool) else [])
