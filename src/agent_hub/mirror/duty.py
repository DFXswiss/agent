"""Which process runs each lane job now (ADR-4716 section 3).

Every process that can run the lane jobs - the hub and each mirror process - keeps one `Duty`: one connection of its own
and one thread that looks at it every `TICK_SECONDS`.
The locks are advisory locks of that connection's session, so they end with the process, however it ends:

- `key_of(name)`: the duty of one job, held by the process that runs it.
- `PRESENT`: held shared by every mirror process that can run the jobs (`ready`).

A mirror process takes `PRESENT` once it is ready and then every duty that is free.
When it is ready no longer it gives `PRESENT` back at once and each duty after that job's running pass, so the hub or
another mirror process goes on; ready again, it takes over again.
The hub takes a free duty only while no mirror process holds `PRESENT`; when one does, the hub begins no further pass
and gives each duty back as soon as that job's running pass ended, so the mirror process takes over job by job.
A second mirror process holds `PRESENT` beside the first one and takes the duties the moment that one ends, so the hub
does not step in during a release.

A process whose connection breaks has lost its duties: it halts its lanes, connects again and takes what is free then.
A pass that runs at that moment ends by itself, possibly beside the first pass of the next holder; every lane job
allows that (its own locks and leases, ADR-4716 section 3).
`idle_session_timeout` ends the session of a process that no longer looks at it (a stopped or frozen one), which frees
its duties after `IDLE_SECONDS`.
Every look therefore executes a statement, also when there is nothing to take: it asks which locks the session holds.

The same connection listens to `CHANNEL`; `on_message` gets each message, `on_connected` runs after each connect and
`on_tick` after each look. These two get the connection, so what they send waits for no connection of a pool the lanes
use: that wait may be longer than `IDLE_SECONDS`, and the duties would go with the session.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import psycopg

from agent_hub.http import timing
from agent_hub.mirror import LANE_JOBS
from agent_hub.mirror.lane import Lane

LOG = logging.getLogger("agent_hub.mirror")
LOCK_CLASS = 742180116
"""The class of the locks of this module (next to the hub's locks from 742180100 on)."""
PRESENT = 0
"""The key of a mirror process that can run the jobs."""
CHANNEL = "hub_mirror"
TICK_SECONDS = 0.5
IDLE_SECONDS = 15
RECONNECT_MIN_SECONDS = 0.2
RECONNECT_MAX_SECONDS = 5.0
HUB = "hub"
MIRROR = "mirror"
TRY = "SELECT pg_catalog.pg_try_advisory_lock(%s, %s)"
TRY_SHARED = "SELECT pg_catalog.pg_try_advisory_lock_shared(%s, %s)"
UNLOCK = "SELECT pg_catalog.pg_advisory_unlock(%s, %s)"
UNLOCK_SHARED = "SELECT pg_catalog.pg_advisory_unlock_shared(%s, %s)"
HELD = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory' AND l.classid = %s"
    " AND l.objid = %s AND l.objsubid = 2 AND l.granted AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d"
    " WHERE d.datname = pg_catalog.current_database()))"
)
"""Whether a session of this database holds the lock of a class and a key."""
OWN = (
    "SELECT l.objid FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory' AND l.classid = %s AND l.objsubid = 2"
    " AND l.granted AND l.pid = pg_catalog.pg_backend_pid()"
)
"""The keys of a class this session holds (`Duty._prove`)."""


def key_of(name: str) -> int:
    """The key of the duty of a lane job."""
    return LANE_JOBS.index(name) + 1


def mirror_present(connection: Any) -> bool:
    """Whether a mirror process that can run the jobs holds its session now."""
    return bool(connection.execute(HELD, (LOCK_CLASS, PRESENT)).fetchone()[0])


class Duty:
    """The duties of this process (module docstring); `role` is `HUB` or `MIRROR`."""

    def __init__(
        self,
        role: str,
        lanes: Sequence[Lane],
        connect_kwargs: Mapping[str, Any],
        *,
        ready: Callable[[], bool] = lambda: True,
        on_message: Callable[[str], object] = lambda _text: None,
        on_connected: Callable[[Any], object] = lambda _connection: None,
        on_tick: Callable[[Any], object] = lambda _connection: None,
        connect: Callable[..., psycopg.Connection[Any]] = psycopg.connect,
    ) -> None:
        self.role = role
        self.lanes = list(lanes)
        self._kwargs = dict(connect_kwargs)
        self._ready = ready
        self._on_message = on_message
        self._on_connected = on_connected
        self._on_tick = on_tick
        self._connect = connect
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.held: frozenset[str] = frozenset()
        """The jobs whose duty this process holds, replaced whole by its own thread."""
        self.present = False
        """Whether this mirror process holds `PRESENT`."""
        self.pid: int | None = None
        """The backend of the connection, None while there is none."""
        self.looked_at = time.monotonic()
        """When the duties were last looked at with a working connection."""

    def start(self) -> None:
        self._thread = threading.Thread(
            target=timing.owned("thread", "mirror.duty", self._run), name="agent-hub-mirror-duty", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float) -> bool:
        """Halt every lane, wait up to `timeout` seconds for the running passes and give the duties back; whether every
        pass ended. The duties of a pass that did not end go with the connection as well: the process is ending."""
        until = time.monotonic() + timeout
        for lane in self.lanes:
            lane.halt()
        ended = [lane.stop(until - time.monotonic()) for lane in self.lanes]
        self._stop.set()
        if self._thread is not None:
            self._thread.join(max(1.0, until - time.monotonic()))
        return all(ended)

    def _run(self) -> None:
        delay = RECONNECT_MIN_SECONDS
        while not self._stop.is_set():
            try:
                with self._connect(
                    **{**self._kwargs, "autocommit": True, "cursor_factory": timing.TimedCursor}
                ) as connection:
                    connection.execute(f"SET idle_session_timeout = '{IDLE_SECONDS}s'")
                    connection.execute(f"LISTEN {CHANNEL}")
                    self.pid = connection.info.backend_pid
                    self._told(self._on_connected, connection)
                    while not self._stop.is_set():
                        self._look(connection)
                        delay = RECONNECT_MIN_SECONDS
                        for found in connection.notifies(timeout=TICK_SECONDS):
                            self._told(self._on_message, found.payload)
            except Exception:
                LOG.error("mirror duty: the connection failed; the duties are given up", exc_info=True)
            self._lost()
            self._stop.wait(delay)
            delay = min(delay * 2, RECONNECT_MAX_SECONDS)

    def _told(self, call: Callable[..., object], *args: Any) -> None:
        """Run what the other modules do at a connect, a message or a tick; its failure never costs a duty."""
        try:
            call(*args)
        except Exception:
            LOG.error("mirror duty: a message between the processes was not handled", exc_info=True)

    def _lost(self) -> None:
        """The session is gone, and its locks with it."""
        for lane in self.lanes:
            lane.halt()
        if self.held:
            LOG.info("mirror duty: role=%s gave up %s", self.role, ",".join(sorted(self.held)))
        self.held, self.present, self.pid = frozenset(), False, None

    def _look(self, connection: Any) -> None:
        """One look at the duties: prove those it holds, take the free ones this process may take, give back those it
        may not keep."""
        self._prove(connection)
        takes = self._takes(connection)
        for lane in self.lanes:
            if takes:
                self._take(connection, lane)
            else:
                self._leave(connection, lane)
        self.looked_at = time.monotonic()
        self._told(self._on_tick, connection)

    def _prove(self, connection: Any) -> None:
        """Ask the database on every look which locks this session holds. The statement keeps a session that holds
        everything, and so has nothing else to ask, from being idle for `IDLE_SECONDS`; a lock it should hold and does
        not is a lost duty, which the caller answers with a new connection."""
        own = {int(row[0]) for row in connection.execute(OWN, (LOCK_CLASS,)).fetchall()}
        expected = {key_of(name) for name in self.held} | ({PRESENT} if self.present else set())
        if not expected <= own:
            raise RuntimeError(f"the session no longer holds the locks {sorted(expected - own)}")

    def _takes(self, connection: Any) -> bool:
        """Whether this process may run lane jobs now; a mirror process says so to the others with `PRESENT`."""
        if self.role == HUB:
            return not mirror_present(connection)
        ready = self._ready()
        if ready and not self.present:
            self.present = bool(connection.execute(TRY_SHARED, (LOCK_CLASS, PRESENT)).fetchone()[0])
        elif self.present and not ready:
            connection.execute(UNLOCK_SHARED, (LOCK_CLASS, PRESENT))
            self.present = False
            LOG.warning("mirror duty: role=%s is ready no longer and gives the jobs back", self.role)
        return self.present

    def _take(self, connection: Any, lane: Lane) -> None:
        name = lane.job.name
        if name not in self.held:
            if not connection.execute(TRY, (LOCK_CLASS, key_of(name))).fetchone()[0]:
                return
            self.held |= {name}
            LOG.info("mirror duty: role=%s took %s", self.role, name)
        if not lane.on:
            lane.begin()

    def _leave(self, connection: Any, lane: Lane) -> None:
        name = lane.job.name
        lane.halt()
        if name in self.held and not lane.busy:
            connection.execute(UNLOCK, (LOCK_CLASS, key_of(name)))
            self.held -= {name}
            LOG.info("mirror duty: role=%s left %s", self.role, name)
