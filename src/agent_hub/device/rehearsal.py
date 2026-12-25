"""The device state read ahead on every new connection of the device lane (V1 of the hub call inventory, ADR-1191).

`GET /v1/device/state` runs about sixty statements. On a new connection each of them is planned again at every use until
psycopg prepares it (`prepare_threshold`, the sixth use) and PostgreSQL has made its five custom plans, so the first
requests of each connection cost about twice the CPU time of the later ones, and eight devices that asked at once after
a start of the hub went over 100 ms on one core. The database is not slow there and no single statement is: it is work
every connection does once, and it was done inside the requests.

`Rehearsal` does it before the connection is lent. `agent_hub.db.pool.open_served_pool` calls it for every connection
the device lane opens - all of them before the hub serves, and later each one the pool opens in place of an expired or
broken one - after the warm-up of the catalogs (`configure_warm`). It reads the state (`agent_hub.device.state`) of one
device per kind `RUNS` times with every statement prepared at its first use. The answers are thrown away: nothing is
kept but the connection's prepared statements and their plans, so no request is ever answered from it.

- It reads only: one read-only, repeatable-read transaction, as the route's own but for `READ ONLY`.
- It waits at most `LOCK_TIMEOUT` for a lock, as the warm-up does, because it runs in the pool's worker threads.
- It never stops the start of the hub or the lane: a failure is counted and logged, and the connection is lent as it
  would be without the rehearsal. Only a connection that broke is handed back to the pool as broken.
- A hub without an active device that ever connected has nothing to rehearse (`skipped`).

What it did is kept in memory (`STATE`) and served as `device_connections` of `GET /v1/platform/fleet`, without a
statement (contracts/changes/FLEET-DEVICE-CONNECTIONS.md).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.config import HubConfig
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import POOL_OWNER
from agent_hub.device import state
from agent_hub.http.timing import attributed

LOG = logging.getLogger("agent_hub.rehearsal")
RUNS = 6
"""The reads per device: PostgreSQL plans the first five executions of a prepared statement for their values and decides
at the sixth whether it keeps one plan for all. With one and two reads single requests still went over 100 ms."""
LOCK_TIMEOUT: LiteralString = "10ms"
"""The longest a statement of the rehearsal waits for a lock (`agent_hub.db.pool.WARM_LOCK_TIMEOUT`)."""

DEVICES: LiteralString = (
    "SELECT DISTINCT ON (d.kind) d.id, d.kind FROM"
    " (SELECT device_id FROM hub.device_presence ORDER BY last_heartbeat_at DESC LIMIT 50) p"
    " JOIN hub.device d ON d.id = p.device_id AND d.state = 'active'"
    " CROSS JOIN LATERAL (SELECT count(*) AS n FROM (SELECT 1 FROM hub.session s WHERE s.device_id = d.id"
    " AND s.state NOT IN ('stopped', 'failed') LIMIT 21) few) live"
    " ORDER BY d.kind, live.n > 20, live.n DESC, d.id"
)
"""One device per kind (`platform`, `org`), of the 50 that were connected last: the kinds run different statements. The
one with the most open sessions up to 20, so the statements that run only for a device with sessions are among them
while the reads stay small; the sessions are counted to 21 at most, on `session_device_open`."""


@dataclass
class State:
    """What the rehearsals of this process did since its start: the connections prepared, those lent without it because
    it failed or because there was no device, and the time and duration of the newest one that prepared a connection."""

    prepared: int = 0
    failed: int = 0
    skipped: int = 0
    last_at: datetime | None = None
    last_ms: int | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def done(self, now: datetime, seconds: float) -> None:
        with self.lock:
            self.prepared += 1
            self.last_at, self.last_ms = now, round(seconds * 1000)

    def skip(self) -> None:
        with self.lock:
            self.skipped += 1

    def fail(self) -> None:
        with self.lock:
            self.failed += 1

    def served(self) -> dict[str, Any] | None:
        """`device_connections` of `GET /v1/platform/fleet`; None before the first connection was opened."""
        with self.lock:
            if self.prepared + self.failed + self.skipped == 0:
                return None
            return {
                "prepared": self.prepared,
                "failed": self.failed,
                "skipped": self.skipped,
                "last_at": None if self.last_at is None else format_time(self.last_at),
                "last_ms": self.last_ms,
            }

    def reset(self) -> None:
        with self.lock:
            self.prepared, self.failed, self.skipped, self.last_at, self.last_ms = 0, 0, 0, None, None


STATE = State()


class Rehearsal:
    """The hook of the device lane (module docstring): called with a new, configured connection, leaves it idle."""

    def __init__(self, config: HubConfig, clock: Callable[[], datetime], *, kept: State = STATE) -> None:
        self.config = config
        self.clock = clock
        self.kept = kept

    def __call__(self, connection: psycopg.Connection[Any]) -> None:
        begun = time.perf_counter()
        threshold = connection.prepare_threshold
        connection.prepare_threshold = 0
        try:
            with attributed(POOL_OWNER, "thread"), connection.transaction():
                read = self._read(connection)
        except Exception as error:  # the lane opens without it (module docstring)
            self.kept.fail()
            # the class and the SQLSTATE alone: a message can hold a value
            LOG.warning("rehearsal failed error=%s sqlstate=%s", type(error).__name__, getattr(error, "sqlstate", None))
            if connection.broken or connection.closed:
                raise
            return
        finally:
            connection.prepare_threshold = threshold
        if read:
            self.kept.done(self.clock(), time.perf_counter() - begun)
        else:
            self.kept.skip()

    def _read(self, connection: psycopg.Connection[Any]) -> bool:
        """Read the state of each device of `DEVICES` `RUNS` times; whether there was one."""
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", prepare=False)
        connection.execute("SELECT set_config('lock_timeout', %s, true)", (LOCK_TIMEOUT,), prepare=False)
        devices = connection.execute(DEVICES, prepare=False).fetchall()
        for device, kind in devices:
            for _ in range(RUNS):
                state.active_state(connection, UUID(str(device)), self.config, self.clock(), device_kind=str(kind))
        return bool(devices)
