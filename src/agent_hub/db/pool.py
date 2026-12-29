"""Connection pool of the writer role and the transaction helper (02-data-model.md section 1.4).

The hub process connects only as the writer (`AGENT_HUB_DATABASE`). Every pooled connection acts as its login role,
resolves names in `pg_catalog`, then `hub`, with `pg_temp` last, and works in UTC.
"""

from __future__ import annotations

import logging
import select
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from typing import Any, LiteralString

import psycopg
from psycopg import pq
from psycopg_pool import ConnectionPool, PoolTimeout

from agent_core.record.connection import ConnectionString
from agent_hub.db.opener import Lane, Opener, ServedConnection
from agent_hub.http.timing import CURRENT, TimedConnection, TimedCursor, attributed, device_work, pool_waited

LOG = logging.getLogger("agent_hub.db")
SESSION: LiteralString = "SET ROLE NONE; SET search_path = pg_catalog, hub, pg_temp; SET TIME ZONE 'UTC'"
"""The session settings as one simple query: one round trip instead of one per statement and the transaction around
them. The pool resets a connection after its borrower (`reset`) unless that one left it unchanged (`left_unchanged`):
beside every request of the hub they took more of the process, one at a time, than the routes of a page (owner rule
2026-12-12: the pages load within 100 ms)."""


POOL_OWNER = "pool"
"""The owner of the pool's own statements (`thread pool`, `agent_hub.http.timing`): the settings of a new connection,
and the `ROLLBACK` and `reset` of a returned one. The check of a connection before it is lent (`check`) runs in
the borrower's thread and counts under the borrower's owner, not under this one."""


GENERAL_POOL_MAX = 10
"""The connections of the served hub's general pool (`open_served_pool`): the connections the hub process
opens beyond its device pool, at most 10 per hub deployment (owner decision of 2026-12-18 on #1697; the database allows
100 connections, 3 of them reserved, and the hub used 12)."""


class HubPool(ConnectionPool[psycopg.Connection[Any]]):
    """The hub's pool: psycopg_pool's own, with the return of a connection counted under `thread pool`. The return has
    no public hook: `_return_connection` is psycopg_pool's private one, and
    `test_timing.test_the_pool_owns_the_return_of_a_connection` fails when it is no longer called. The time a borrower
    waits for a connection - the pool's check of the lent connection included - counts as its pool wait
    (`agent_hub.http.timing.pool_waited`, `pool_wait_ms` of a slow request's line), also when the wait fails.

    `getconn` checks the connection itself (`check`), not through psycopg_pool's `check`: that one pauses the borrower
    after every connection that fails, one second and then twice as long each time, so after a restart of the database
    a borrower that met ten broken connections waited until its timeout (ADR-2721). Here it gives each broken one back
    at once and waits only for the first new one.

    The served hub's pool has two lanes, like its worker threads (`agent_hub.http.timing.TimedExecutor`): this pool
    lends to the work of the device calls (`agent_hub.http.timing.device_work`), and its `general` pool, when it has
    one, to every other borrower - the browser's calls, the jobs and the threads of the process. So the device calls
    keep their connections, and no other call waits for a connection a device call holds. `putconn` gives a connection
    back to the pool that lent it (psycopg_pool's own field `_pool` of the connection;
    `test_pool.test_a_general_connection_goes_back_to_the_general_pool` fails when it moves). `close` closes both."""

    general: HubPool | None = None
    opener: Opener | None = None
    """The thread that opens the connections of the served hub's lanes, one for both (`agent_hub.db.opener`)."""
    carrier: Callable[[Sequence[str]], object] | None = None
    """Who sends the event notifications of the lent connections after their commits (`carry`)."""

    def carry(self, carrier: Callable[[Sequence[str]], object] | None) -> None:
        """From the next lending on, `carrier` sends the event notifications of this pool's transactions, in both
        lanes, once they are committed (`agent_hub.http.timing.TimedConnection.hold`); None: each storing transaction
        notifies itself. The live bus of the process sets itself while it runs (`agent_hub.stream.service`)."""
        self.carrier = carrier
        if self.general is not None:
            self.general.carry(carrier)

    def getconn(self, timeout: float | None = None) -> psycopg.Connection[Any]:
        general = self.general
        if general is not None and not device_work(CURRENT.get()):
            return general.getconn(timeout)
        begun = time.perf_counter()
        end = begun + (self.timeout if timeout is None else timeout)
        try:
            while True:
                connection = super().getconn(end - time.perf_counter())
                try:
                    check(connection)
                except Exception:
                    # the pool opens another one for a closed connection given back
                    connection.close()
                    super().putconn(connection)
                else:
                    if isinstance(connection, TimedConnection):
                        connection.carrier, connection.held = self.carrier, ()
                    return connection
        finally:
            pool_waited(time.perf_counter() - begun)

    def putconn(self, conn: psycopg.Connection[Any]) -> None:
        # by the lender alone: also a general connection given back while or after `close` runs reaches its own pool,
        # which closes it when it is closed (psycopg_pool's own behaviour)
        lender: object = getattr(conn, "_pool", None)
        if isinstance(lender, HubPool) and lender is not self:
            lender.putconn(conn)
            return
        super().putconn(conn)

    @contextmanager
    def lane(self, seconds: float) -> Iterator[list[psycopg.Connection[Any]]]:
        """Every connection of this pool's own lane at once, for work that is done on each of them before the hub serves
        (`agent_hub.device.rehearsal.prepare`): as many as it lends within `seconds`, whoever asks. All of them go back
        to the pool at the end, a broken one to be replaced."""
        ends = time.monotonic() + seconds
        lent: list[psycopg.Connection[Any]] = []
        try:
            while len(lent) < self.max_size:
                try:
                    lent.append(super().getconn(max(0.0, ends - time.monotonic())))
                except PoolTimeout:
                    break
            yield lent
        finally:
            for connection in lent:
                self.putconn(connection)

    def prepare_later(self, work: Callable[[psycopg.Connection[Any]], None]) -> None:
        """From now on `work` runs on every connection of this pool's own lane that replaces one that reached its age,
        in the opener's thread and before the connection is lent (`agent_hub.db.opener.Lane.prepare`)."""
        for lane in self.opener.lanes if self.opener is not None else []:
            if lane.pool is self:
                lane.prepare = work

    def close(self, timeout: float = 5.0) -> None:
        general, self.general = self.general, None
        if self.opener is not None:  # first: the pool's workers wait for it
            self.opener.stop(timeout)
        try:
            if general is not None:
                general.close(timeout)
        finally:
            super().close(timeout)

    def check(self) -> None:
        """psycopg_pool's own check of every idle connection, counted under `thread pool`."""
        with attributed(POOL_OWNER, "thread"):
            super().check()

    def _putconn(self, conn: psycopg.Connection[Any], from_getconn: bool) -> None:
        """psycopg_pool hands every returned connection to a worker thread for its reset; one whose borrower left the
        session as it was (`left_unchanged`) needs none and is lent again at once, from the borrower's own thread."""
        if getattr(conn, UNCHANGED, False):
            self._return_connection(conn, from_getconn=from_getconn)
        else:
            super()._putconn(conn, from_getconn=from_getconn)

    def _return_connection(self, conn: psycopg.Connection[Any], *args: Any, **kwargs: Any) -> None:
        with attributed(POOL_OWNER, "thread"):
            super()._return_connection(conn, *args, **kwargs)


def _session(connection: psycopg.Connection[Any], query: LiteralString) -> None:
    """Run the settings `query` (statements without parameters) as one simple query, outside a transaction; leaves the
    connection idle and as it was (no autocommit). Never prepared: a prepared statement holds one command only. It
    counts under `thread pool`."""
    connection.autocommit = True
    try:
        with attributed(POOL_OWNER, "thread"):
            connection.execute(query, prepare=False)
    finally:
        connection.autocommit = False


def configure(connection: psycopg.Connection[Any]) -> None:
    """Session settings of every new pooled connection; leaves the connection idle. Its cursors time every statement
    (`agent_hub.http.timing.TimedCursor`), these settings and the `reset` after every borrower included."""
    connection.cursor_factory = TimedCursor
    _session(connection, SESSION)


WARM_LOCK_TIMEOUT: LiteralString = "10ms"
"""The longest the warm-up waits for the lock of one table (`warm_part`)."""


WARM_BATCH = 4
"""The tables of the schema `hub` one statement of the warm-up plans (`warm_part`): every statement of the hub stays
within 100 ms (ADR-1191), also on the first connection after a restart of the machine, which reads the catalog from the
disk: there parts of 40 tables took up to 210 ms (F-PR3046 of the hub call inventory)."""


_WARM_TABLES: LiteralString = (
    " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND c.relkind IN ('r', 'p')"
)


WARM_COUNT: LiteralString = "SELECT count(*)" + _WARM_TABLES
"""The number of tables the warm-up plans, read once per connection before its parts (`configure_warm`)."""


_COLD_TABLE: LiteralString = "'hub.task'::regclass"

_COLD_INDEXES: LiteralString = f"SELECT indexrelid FROM pg_index WHERE indrelid = {_COLD_TABLE}"


COLD_READS: tuple[LiteralString, ...] = tuple(
    f"SET LOCAL lock_timeout = '{WARM_LOCK_TIMEOUT}'; {read}"
    for read in (
        f"SELECT {_COLD_TABLE}",
        f"SELECT count(indkey) FROM pg_index WHERE indrelid = {_COLD_TABLE}",
        f"SELECT count(atttypid) FROM pg_attribute WHERE attrelid = {_COLD_TABLE} OR attrelid IN ({_COLD_INDEXES})",
        f"SELECT (SELECT count(tgtype) FROM pg_trigger WHERE tgrelid = {_COLD_TABLE}),"
        f" (SELECT count(contype) FROM pg_constraint WHERE conrelid = {_COLD_TABLE}),"
        f" (SELECT count(adbin) FROM pg_attrdef WHERE adrelid = {_COLD_TABLE})",
        f"SELECT sum(pg_relation_size(indexrelid)) FROM ({_COLD_INDEXES} ORDER BY indexrelid LIMIT 12) i",
        f"SELECT sum(pg_relation_size(indexrelid)) FROM ({_COLD_INDEXES} ORDER BY indexrelid OFFSET 12) i",
        "EXPLAIN SELECT 1 FROM hub.task WHERE id = '00000000-0000-0000-0000-000000000000'",
        "EXPLAIN SELECT s.task_id, count(*) FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
        " WHERE s.ended_at IS NULL AND s.created_at >= now() GROUP BY s.task_id ORDER BY 1",
    )
)
"""What a connection lent without the warm-up reads first (`configure_cold`), each one simple query, so its
`lock_timeout` ends with it. The two plans, a lookup and a join with a count, need the system catalogs that nearly every
statement of the hub needs. `hub.task` has the most indexes and triggers of them, so with an empty page cache its plan
alone read as much from the disk as the statement it relieves (V16.PR4284 of the hub call inventory). The six reads
before it take that in parts: the rows of the catalogs, each counted by a column no index holds so that the row is read,
and the files of the table's indexes, which a plan opens as well. None of them waits for the lock of a table; those of
the files may wait for the lock of an index. The third scans the whole of `pg_attribute`, which grows with the schema:
the plans read most of its pages anyway."""


def warm_part(offset: int) -> LiteralString:
    """The part of `WARM` that plans the tables `offset` to `offset + WARM_BATCH - 1` in the order of their OIDs."""
    return (
        "DO $warm$ DECLARE t regclass; BEGIN"
        " PERFORM set_config('lock_timeout', '" + WARM_LOCK_TIMEOUT + "', true);"
        " FOR t IN SELECT c.oid::regclass" + _WARM_TABLES + " ORDER BY c.oid"
        " OFFSET " + str(int(offset)) + " LIMIT " + str(WARM_BATCH) + " LOOP BEGIN"
        " EXECUTE format('EXPLAIN SELECT 1 FROM %s', t);"
        " EXCEPTION WHEN lock_not_available THEN NULL; END; END LOOP; END $warm$"
    )


WARM: LiteralString = warm_part(0)
"""The first part of the warm-up (`warm_part`). Together the parts plan one read of every table of the schema `hub`
(V1 and V7 of docs/platform/hub-call-inventory.md, ADR-1191): planning opens each table and all of its indexes, so
the backend's relation and catalog caches hold the hub's schema before the connection is lent. A fresh backend
otherwise built them in its first requests: 6 to 12 ms of statement time per device-state request, and eight requests
that each met a fresh backend on one CPU went over 100 ms (V1); the first `POST /v1/tasks` after a restart took 15 to
20 ms longer on one CPU (V7). `EXPLAIN` without `ANALYZE` reads no row and takes no lock beyond the planner's
`AccessShareLock`, which ends with each part's block. The parts are statements of
`WARM_BATCH` tables each, so no statement of the warm-up approaches 100 ms.

The warm-up never waits for a lock longer than `WARM_LOCK_TIMEOUT` per table (ADR-1191 section 7): it runs in the pool's
worker threads, which also return every lent connection, so a wait behind an `ACCESS EXCLUSIVE` lock (for example
`VACUUM FULL` of `agent-hub storage-reclaim`) would stop the lane. A table whose lock is not granted in time is left
cold: its first statement on this connection builds its caches as without the warm-up. `lock_timeout` is set for the
block's own transaction only (`set_config` with `is_local`), so the connection keeps the hub's settings."""


def configure_cold(connection: psycopg.Connection[Any], wanted: Callable[[], bool]) -> None:
    """`configure`, then `COLD_READS`: a connection the served hub lends without the warm-up (`agent_hub.db.opener`).
    After a restart of the database's machine its first statement otherwise also reads from the disk what every
    statement needs of the system catalogs (up to 109.2 ms, V16.PR4260 of the hub call inventory). A lock not granted
    within `WARM_LOCK_TIMEOUT` ends its read alone, as in the warm-up.

    No read begins while `wanted` says that a borrower waits: the connections open one after the other, so each read
    delays every borrower that waits, and with six requests at once some went over 100 ms (V16.PR4284). The first
    statement of such a borrower reads the rest of the catalogs itself, on the first connection after a restart beside
    `read_beside`."""
    configure(connection)
    for read in COLD_READS:
        if wanted():
            return
        with suppress(psycopg.errors.LockNotAvailable):
            _session(connection, read)


def read_beside(connection: psycopg.Connection[Any]) -> None:
    """`COLD_READS` without the two plans, the last one first, on a connection of its own, while a borrower already has
    the first connection after a restart (`agent_hub.db.opener.Opener._read_beside`). The borrower's statement reads
    the same pages from the front, so in this order the two meet in the middle (V16.PR4284)."""
    configure(connection)
    for read in reversed(COLD_READS):
        if "EXPLAIN" in read:
            continue
        with suppress(psycopg.errors.LockNotAvailable):
            _session(connection, read)


def configure_warm(connection: psycopg.Connection[Any]) -> None:
    """`configure`, then the parts of the warm-up (`warm_part`, each one simple query outside a transaction, under
    `thread pool`) over the `WARM_COUNT` tables: the connections of both lanes of the served hub (`open_served_pool`)
    opened before the hub serves, and later those that replace one that reached its age (`agent_hub.db.opener`). Last
    the reads of a `subagent.request` are prepared on it (`agent_hub.operations.rehearsal`)."""
    configure(connection)
    connection.autocommit = True
    try:
        with attributed(POOL_OWNER, "thread"):
            found = connection.execute(WARM_COUNT, prepare=False).fetchone()
    finally:
        connection.autocommit = False
    tables = int(found[0]) if found is not None else 0
    for offset in range(0, tables, WARM_BATCH):
        _session(connection, warm_part(offset))
    from agent_hub.operations import rehearsal  # noqa: PLC0415 - the operations use this module

    with attributed(POOL_OWNER, "thread"):
        rehearsal.prepare(connection)


PREPARED_MAX = 500
"""The prepared statements a connection of the served hub's device lane keeps (`keep_prepared`). psycopg keeps 100 per
connection and drops the one unused for longest; the device state alone runs about sixty and the other device calls
share the connection, so with 100 they could drop the state's between two of its requests, and the next one would plan
them again."""


def keep_prepared(connection: psycopg.Connection[Any]) -> None:
    """The pool's `configure` of the device lane (`_open_lanes`): the connection keeps `PREPARED_MAX` prepared
    statements. The pool calls it for every connection it takes, warmed or not, also for one it opens later."""
    connection.prepared_max = PREPARED_MAX


@contextmanager
def prepared_at_first_use(connection: psycopg.Connection[Any]) -> Iterator[None]:
    """A block in which psycopg prepares every statement of `connection` at its first use instead of its sixth
    (`prepare_threshold`); afterwards the connection prepares as before, also when the block raises. It is for reads of
    many statements that repeat on every connection: a connection without them - the pool opened it in place of another,
    or a transaction or savepoint on it rolled back, after which psycopg drops all of them - then has them after one
    read. A statement that is prepared already costs nothing more."""
    threshold = connection.prepare_threshold
    connection.prepare_threshold = 0
    try:
        yield
    finally:
        connection.prepare_threshold = threshold


class Rehearsed:
    """`configure_warm`, and once - for both lanes together - `work` (ADR-2721): the first requests after a start of
    the database server waited for its disk, since it holds no page of the hub's tables yet.

    `work` runs while the hub opens its lanes, on the first connection opened, and no connection is lent before it
    ended. A connection opened later runs no `work`, also after a restart of the database under a running hub: with
    `work` there, before the first connection is lent or beside the requests, the first request took longer and no fewer
    went over 100 ms (measured, ADR-2721).

    `work` bounds its own time and gets the connection idle. An error of it never keeps a connection from opening: it is
    logged, and the requests read what it did not. Only when the connection itself broke does the pool give it up, and
    the next connection it opens starts over."""

    def __init__(self, work: Callable[[psycopg.Connection[Any]], None]) -> None:
        self.work = work
        self.done = False
        self.lock = threading.Lock()

    def __call__(self, connection: psycopg.Connection[Any]) -> None:
        configure_warm(connection)
        with self.lock, attributed(POOL_OWNER, "thread"):
            if self.done:
                return
            begun = time.perf_counter()
            try:
                self.work(connection)
            except Exception:
                if connection.closed:
                    raise
                connection.rollback()
                LOG.warning("rehearsal of the reads before the hub serves failed", exc_info=True)
            self.done = True
            LOG.info("rehearsal of the reads before the hub serves: %.0f ms", (time.perf_counter() - begun) * 1000)


UNCHANGED = "agent_hub_unchanged"
"""The attribute of a connection whose borrower left the session as it was (`left_unchanged`)."""


def left_unchanged(connection: psycopg.Connection[Any]) -> None:
    """The borrower changes no setting and no role of the session, or only for its transaction (`SET LOCAL`,
    `set_config` with `is_local`): the pool then lends the connection again without `reset`, which costs a round trip
    and a thread of the pool beside every request (ADR-1191). It holds for this lending only."""
    setattr(connection, UNCHANGED, True)


@contextmanager
def single(pool: ConnectionPool[psycopg.Connection[Any]]) -> Iterator[psycopg.Connection[Any]]:
    """A pooled connection in autocommit, for one statement that is its own transaction and changes no setting of the
    session (`left_unchanged`); handed back as it was lent."""
    with pool.connection() as connection:
        connection.autocommit = True
        try:
            yield connection
            left_unchanged(connection)
        finally:
            if not connection.closed:  # a broken connection is closed, and the pool discards it
                connection.autocommit = False


def reset(connection: psycopg.Connection[Any]) -> None:
    """Undo what a borrower changed in the session (settings, role) before the connection is lent again; nothing for
    one that said it changed none (`left_unchanged`)."""
    if getattr(connection, UNCHANGED, False):
        setattr(connection, UNCHANGED, False)
        return
    _session(connection, "RESET ALL; " + SESSION)


def check(connection: psycopg.Connection[Any]) -> None:
    """The check of a connection before it is lent (`HubPool.getconn`), without a round trip for one that shows no sign
    of a break (ADR-1191 section 4). psycopg_pool's own check (`ConnectionPool.check_connection`) sends an empty query
    to the server on every lending: one round trip more for each of the three or four connections a request borrows
    (the signature gate's key, its nonce, the route's work and the audit of a write). An idle connection receives
    nothing from the server unless something happened to it - its backend was terminated or the server shut down (an
    error message and the end of the stream), or a notice arrived - so a connection that libpq reports as fine and
    whose socket has nothing to read is lent as it is (`_quiet`), and every other one gets psycopg_pool's check, which
    fails for a broken one: the pool then discards it and lends another. A connection that breaks without a sign (a
    network that drops packets) is found by the first statement of its borrower, as it was by the check's empty
    query."""
    if connection.closed or connection.pgconn.status != pq.ConnStatus.OK or not _quiet(connection):
        ConnectionPool.check_connection(connection)


def _quiet(connection: psycopg.Connection[Any]) -> bool:
    """Whether the connection's socket has nothing to read now (`poll` with timeout 0, which takes any descriptor
    number, where `select` refuses one of 1024 or more); False when the socket cannot be polled. An end of the stream
    or an error of the socket shows as an event as well."""
    try:
        poller = select.poll()
        poller.register(connection.pgconn.socket, select.POLLIN | select.POLLPRI)
        events = poller.poll(0)
    except (OSError, ValueError, psycopg.Error):
        return False
    return not events


def open_pool(
    dsn: ConnectionString,
    *,
    min_size: int = 1,
    max_size: int = 10,
    timeout: float = 30.0,
    name: str = "agent-hub",
    general_size: int = 0,
) -> ConnectionPool[psycopg.Connection[Any]]:
    """An open pool for `dsn` (the writer's connection string); waits until `min_size` connections exist. Its
    connections time the commands they send themselves (`TimedConnection`) and their cursors every statement. With
    `general_size` it lends only to the device calls and gets a general pool of at most that many connections for every
    other borrower (`HubPool`), as the served hub's pools have (`open_served_pool`), opened cold as needed."""
    pool = _open(dsn, min_size=min_size, max_size=max_size, timeout=timeout, name=name)
    if general_size > 0:
        try:
            pool.general = _open(dsn, min_size=min_size, max_size=general_size, timeout=timeout, name=f"{name}-general")
        except BaseException:
            pool.close()
            raise
    return pool


WORKERS = 3
"""The worker threads of a pool, psycopg_pool's own number."""


DEVICE_POOL_MAX = 10
"""The connections of the served hub's device pool (`open_served_pool`, `open_pool`'s default `max_size`)."""


def open_served_pool(
    dsn: ConnectionString, *, timeout: float = 30.0, rehearse: Callable[[psycopg.Connection[Any]], None] | None = None
) -> HubPool:
    """The pools of the served hub (`agent_hub.app`): both lanes open all of their connections before the hub serves,
    each warmed (`configure_warm`). The device lane holds its `DEVICE_POOL_MAX` connections, so no device call waits for
    a connection to be opened or for a fresh backend's caches (V1, ADR-1191); the general lane - the browser's calls,
    the jobs and the threads of the process - holds its `GENERAL_POOL_MAX`, so no browser call waits for them either
    (V7): before, each lane started with one connection and its first requests opened the others. The number of
    connections stays as it was: at most `DEVICE_POOL_MAX` and `GENERAL_POOL_MAX`. `rehearse` runs once, here, before
    the first connection is lent (`Rehearsed`). One thread opens the connections of both lanes, here and as long as the
    hub serves (`agent_hub.db.opener`): after a restart of the database it finds the broken ones itself and opens new
    ones without the warm-up. The statements of the device state are prepared on the device lane afterwards, before
    the hub serves (`agent_hub.device.rehearsal.prepare`), and later on each connection that replaces one that reached
    its age, before it is lent (`HubPool.prepare_later`); on a connection without them the next read of the state
    prepares them (`agent_hub.device.routes`)."""
    opener = Opener(
        warm=configure_warm if rehearse is None else Rehearsed(rehearse), cold=configure_cold, beside=read_beside
    )
    opener.start()
    try:
        pool = _open_lanes(dsn, timeout, opener)
    except BaseException:
        opener.stop()
        raise
    opener.serve()
    return pool


def _open_lanes(dsn: ConnectionString, timeout: float, opener: Opener) -> HubPool:
    pool = _open(
        dsn,
        min_size=DEVICE_POOL_MAX,
        max_size=DEVICE_POOL_MAX,
        timeout=timeout,
        name="agent-hub",
        opener=opener,
        served=keep_prepared,
    )
    try:
        pool.general = _open(
            dsn,
            min_size=GENERAL_POOL_MAX,
            max_size=GENERAL_POOL_MAX,
            timeout=timeout,
            name="agent-hub-general",
            opener=opener,
        )
    except BaseException:
        pool.close()
        raise
    return pool


def _open(
    dsn: ConnectionString,
    *,
    min_size: int,
    max_size: int,
    timeout: float,
    name: str,
    opener: Opener | None = None,
    served: Callable[[psycopg.Connection[Any]], None] | None = None,
) -> HubPool:
    """An open pool. With `opener` that thread opens and sets up its connections; each of the pool's workers may then
    wait for one, so there are as many more of them, and the library's three stay free to take connections back.
    `served` is then the pool's own `configure`, called after the thread set the connection up."""
    lane: Lane | None = None if opener is None else opener.lane()
    pool = HubPool(
        "",
        connection_class=TimedConnection if lane is None else ServedConnection,
        kwargs=dsn.connect_kwargs() if lane is None else {**dsn.connect_kwargs(), "lane": lane},
        min_size=min_size,
        max_size=max_size,
        timeout=timeout,
        name=name,
        configure=configure if lane is None else served,
        reset=reset,
        num_workers=WORKERS if lane is None else WORKERS + max_size,
        open=False,
    )
    if lane is not None:
        lane.pool, pool.opener = pool, opener
    try:
        pool.open(wait=True, timeout=timeout)
    except BaseException:
        pool.close()
        raise
    return pool


@contextmanager
def transaction(pool: ConnectionPool[psycopg.Connection[Any]]) -> Iterator[psycopg.Connection[Any]]:
    """A pooled connection inside one transaction: committed on normal exit, rolled back on an exception."""
    with pool.connection() as connection, connection.transaction():
        yield connection
