"""The watch of the served hub (`agent_hub.cli.HubServer`): a thread of its own that sees what no request line can show.

A request writes its lines when it ends (`agent_hub.http.timing`). When the event loop is blocked, no request ends and
nothing is written; when the pool or the worker threads are exhausted, every request waits and each line shows only
its own wait. So the watch, from its own thread, every `TICK_SECONDS`:

- **asks the event loop for an answer** (`call_soon_threadsafe`). A loop that has not answered for longer than the slow
  bound (`AGENT_HUB_SLOW_REQUEST_MS`) writes `hub.stall` (WARNING) with how long it has waited, the requests in flight
  and where the loop's thread is (`stack`: module, function and line of its innermost frames - code locations, never
  a value), again every `SNAPSHOT_SECONDS` while the stall lasts; the answer after a stall writes `hub.stall_end`
  (WARNING) with the whole wait.
- **takes a snapshot of the load** every `SNAPSHOT_SECONDS`: the requests in flight and the one that waits longest for
  its answer (no long poll), the worker threads of the loop's default executor (busy, queued, their number, all lanes;
  of them the device lane's and the report lane's busy and queued, `agent_hub.http.timing.TimedExecutor`), the pool
  (connections open, available, borrowers waiting, its maximum), the open HTTP connections and the loop's lag. The
  load is high (`reasons`) when a borrower waits for the pool, work waits for a worker thread, a request has waited
  longer than the slow bound, or the loop's lag is over the default maximum of a request. A high load writes `hub.load`
  (WARNING) with its reasons and the activity of the hub's database (`ACTIVITY`: counts of its sessions that are
  active, idle in a transaction or waiting for a lock, and the age of its oldest open transaction - counts and times,
  never a query text); otherwise one `hub.load reason=heartbeat` (INFO) every `HEARTBEAT_SECONDS`, the first at the
  start, so a gap in the log tells that the process wrote nothing at all.

The lines go to the logger `agent_hub.timing` (standard error of the served hub, `agent_hub.cli.log_config`). Nothing
of a request's content, path ID, token or client address reaches them; a route is named by its template. A failure of
the watch is counted like one of the measurement (`agent_hub.http.timing.Timings.failures`) and never stops the hub.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import FrameType
from typing import Any, LiteralString

import psycopg
from psycopg_pool import ConnectionPool, PoolTimeout

from agent_hub.http import maximum, timing

LOG = logging.getLogger(timing.LOGGER)
TICK_SECONDS = 0.5
"""How often the watch asks the loop for an answer and looks for a stall."""
SNAPSHOT_SECONDS = 10.0
"""How often the watch takes a snapshot of the load, and repeats the line of a stall that lasts."""
HEARTBEAT_SECONDS = 300.0
"""How often a load that is not high writes its line (`reason=heartbeat`)."""
STACK_FRAMES = 12
"""The innermost frames of the loop's thread named in `hub.stall`."""
DB_TIMEOUT_SECONDS = 0.5
"""How long the snapshot of a high load waits for a connection to read the database's activity."""
OWNER = "load_watch"
"""The owner of the watch's statement (`thread load_watch`, `agent_hub.http.timing`)."""
ACTIVITY: LiteralString = (
    "SELECT count(*) FILTER (WHERE state = 'active'),"
    " count(*) FILTER (WHERE state IN ('idle in transaction', 'idle in transaction (aborted)')),"
    " count(*) FILTER (WHERE wait_event_type = 'Lock'),"
    " coalesce(max(extract(epoch FROM clock_timestamp() - xact_start)) FILTER (WHERE state <> 'idle'), 0)"
    " FROM pg_stat_activity"
    " WHERE datname = current_database() AND backend_type = 'client backend' AND pid <> pg_backend_pid()"
)
"""The activity of the hub's database: its sessions active, idle in a transaction and waiting for a lock, and the age
in seconds of the oldest transaction that is not idle; never a query text or a client address."""

Pool = ConnectionPool[psycopg.Connection[Any]]


@dataclass(frozen=True)
class Load:
    """One snapshot of the load (module docstring); `pool` None when the hub has no pool (yet), `connections` None when
    the server does not tell them."""

    in_flight: timing.InFlight
    threads_busy: int
    threads_queued: int
    threads: int
    pool: dict[str, int] | None
    connections: int | None
    lag_seconds: float
    device_busy: int = 0
    """Of `threads_busy`, the threads of the device lane (`agent_hub.http.timing.TimedExecutor`)."""
    device_queued: int = 0
    """Of `threads_queued`, the work that waits for the device lane."""
    report_busy: int = 0
    """Of `threads_busy`, the threads of the report lane (the outbox pushes of the devices)."""
    report_queued: int = 0
    """Of `threads_queued`, the work that waits for the report lane."""
    start_busy: int = 0
    """Of `threads_busy`, the threads of the start lane (the work starts the devices ask for)."""
    start_queued: int = 0
    """Of `threads_queued`, the work that waits for the start lane."""
    general_pool: dict[str, int] | None = None
    """The general pool of the served hub (`agent_hub.db.pool.HubPool.general`); `pool` is then the device calls' pool.
    None when the pool has no general pool."""


def reasons(load: Load, slow_seconds: float) -> list[str]:
    """Why the load is high; empty when it is not."""
    found = []
    if any(pool is not None and pool.get("requests_waiting", 0) > 0 for pool in (load.pool, load.general_pool)):
        found.append("pool_waiting")
    if load.threads_queued > 0:
        found.append("threads_queued")
    if load.in_flight.oldest_seconds > slow_seconds:
        found.append("slow_request")
    if load.lag_seconds > maximum.DEFAULT_SECONDS:
        found.append("loop_lag")
    return found


def line(load: Load) -> str:
    """The fields of a snapshot in a line `hub.load`."""
    parts = [
        f"in_flight={load.in_flight.count}",
        f"oldest_ms={load.in_flight.oldest_seconds * 1000:.1f}",
        f"oldest={json.dumps(load.in_flight.oldest)}",
        f"threads_busy={load.threads_busy}",
        f"threads_queued={load.threads_queued}",
        f"threads={load.threads}",
        f"device_threads_busy={load.device_busy}",
        f"device_threads_queued={load.device_queued}",
        f"report_threads_busy={load.report_busy}",
        f"report_threads_queued={load.report_queued}",
        f"start_threads_busy={load.start_busy}",
        f"start_threads_queued={load.start_queued}",
    ]
    if load.pool is None:
        parts.append("pool=none")
    else:
        parts += [
            f"pool_size={load.pool.get('pool_size', 0)}",
            f"pool_available={load.pool.get('pool_available', 0)}",
            f"pool_waiting={load.pool.get('requests_waiting', 0)}",
            f"pool_max={load.pool.get('pool_max', 0)}",
        ]
    if load.general_pool is not None:
        parts += [
            f"general_pool_size={load.general_pool.get('pool_size', 0)}",
            f"general_pool_available={load.general_pool.get('pool_available', 0)}",
            f"general_pool_waiting={load.general_pool.get('requests_waiting', 0)}",
            f"general_pool_max={load.general_pool.get('pool_max', 0)}",
        ]
    parts.append("http_connections=" + ("none" if load.connections is None else str(load.connections)))
    parts.append(f"loop_lag_ms={load.lag_seconds * 1000:.1f}")
    return " ".join(parts)


def activity(pool: Pool | None) -> str:
    """The fields of the database's activity in a line `hub.load` (`ACTIVITY`): `db=none` without a pool, `db=closed`
    for a closed one, `db=pool_exhausted` when no connection is free within `DB_TIMEOUT_SECONDS`, `db=unreadable` (the
    failure counted) when the read fails otherwise."""
    if pool is None:
        return "db=none"
    if pool.closed:
        return "db=closed"
    try:
        with timing.attributed(OWNER, "thread"), pool.connection(timeout=DB_TIMEOUT_SECONDS) as connection:
            row = connection.execute(ACTIVITY).fetchone()
    except PoolTimeout:
        return "db=pool_exhausted"
    except Exception:
        timing.TIMINGS.failed()
        return "db=unreadable"
    active, idle, locked, oldest = row if row is not None else (0, 0, 0, 0)
    return (
        f"db_active={int(active)} db_idle_in_transaction={int(idle)} db_lock_waits={int(locked)}"
        f" db_oldest_transaction_ms={float(oldest) * 1000:.1f}"
    )


def stack(thread: int, frames: int = STACK_FRAMES) -> str:
    """Where `thread` is now: `module.function:line` of its innermost `frames` frames, innermost first, joined by
    ` < `; `unknown` when the thread is not running."""
    frame: FrameType | None = sys._current_frames().get(thread)  # the documented way to see another thread
    found: list[str] = []
    while frame is not None and len(found) < frames:
        found.append(f"{frame.f_globals.get('__name__', '?')}.{frame.f_code.co_name}:{frame.f_lineno}")
        frame = frame.f_back
    return " < ".join(found) or "unknown"


class LoadWatch:
    """The watch of one served hub (module docstring). `pool` and `connections` are read at each snapshot: the pool
    exists only once the lifespan opened it."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        loop_thread: int,
        slow_seconds: float,
        executor: timing.TimedExecutor | None = None,
        pool: Callable[[], Pool | None] = lambda: None,
        connections: Callable[[], int | None] = lambda: None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._loop = loop
        self._loop_thread = loop_thread
        self._slow = slow_seconds
        self._executor = executor
        self._pool = pool
        self._connections = connections
        self._clock = clock
        self._lock = threading.Lock()
        self._asked: float | None = None
        """When the loop was asked for the answer it has not given yet."""
        self._lag = 0.0
        self._stalled = False
        self._next_stall = 0.0
        self._next_snapshot: float | None = None
        self._next_heartbeat: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Run the watch in a thread of its own until `stop`."""
        self._thread = threading.Thread(target=self._run, name="agent-hub-load-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the watch's thread."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while True:
            self.tick()
            if self._stop.wait(TICK_SECONDS):
                return

    def tick(self) -> None:
        """One step of the watch (module docstring); never raises."""
        try:
            now = self._clock()
            self._ask(now)
            self._watch_stall(now)
            if self._next_snapshot is None or now >= self._next_snapshot:
                self._next_snapshot = now + SNAPSHOT_SECONDS
                self.snapshot(now)
        except Exception:
            timing.TIMINGS.failed()

    def _ask(self, now: float) -> None:
        """Ask the loop for an answer unless a question is open."""
        with self._lock:
            if self._asked is not None:
                return
            self._asked = now
        try:
            self._loop.call_soon_threadsafe(self._answer, now)
        except RuntimeError:  # the loop is closed: the hub stops
            with self._lock:
                self._asked = None

    def _answer(self, asked: float) -> None:
        """The loop answers (run on the loop)."""
        waited = max(0.0, self._clock() - asked)
        with self._lock:
            self._asked = None
            self._lag = waited
            stalled, self._stalled = self._stalled, False
            self._next_stall = 0.0  # the next stall is reported as soon as it passes the bound
        if stalled:
            LOG.warning("hub.stall_end ms=%.1f", waited * 1000)

    def _watch_stall(self, now: float) -> None:
        with self._lock:
            asked = self._asked
            if asked is None or now - asked <= self._slow or now < self._next_stall:
                return
            self._stalled = True
            self._next_stall = now + SNAPSHOT_SECONDS
        flying = timing.in_flight(now)
        LOG.warning(
            "hub.stall waited_ms=%.1f in_flight=%d oldest_ms=%.1f oldest=%s stack=%s",
            (now - asked) * 1000,
            flying.count,
            flying.oldest_seconds * 1000,
            json.dumps(flying.oldest),
            json.dumps(stack(self._loop_thread)),
        )

    def load(self, now: float) -> Load:
        """The load at `now` (module docstring)."""
        executor = self._executor
        pool = self._pool()
        general = getattr(pool, "general", None)
        with self._lock:
            lag = self._lag if self._asked is None else max(self._lag, now - self._asked)
        return Load(
            in_flight=timing.in_flight(now),
            threads_busy=executor.busy if executor is not None else 0,
            threads_queued=executor.queued if executor is not None else 0,
            threads=executor.threads if executor is not None else 0,
            pool=None if pool is None else dict(pool.get_stats()),
            device_busy=executor.device_busy if executor is not None else 0,
            device_queued=executor.device_queued if executor is not None else 0,
            report_busy=executor.report_busy if executor is not None else 0,
            report_queued=executor.report_queued if executor is not None else 0,
            start_busy=executor.start_busy if executor is not None else 0,
            start_queued=executor.start_queued if executor is not None else 0,
            general_pool=None if general is None else dict(general.get_stats()),
            connections=self._connections(),
            lag_seconds=lag,
        )

    def snapshot(self, now: float) -> None:
        """Write the load's line when it is high, else the heartbeat when it is due (module docstring)."""
        found = self.load(now)
        why = reasons(found, self._slow)
        if why:
            LOG.warning("hub.load reason=%s %s %s", ",".join(why), line(found), activity(self._pool()))
            return
        if self._next_heartbeat is None or now >= self._next_heartbeat:
            self._next_heartbeat = now + HEARTBEAT_SECONDS
            LOG.info("hub.load reason=heartbeat %s", line(found))
