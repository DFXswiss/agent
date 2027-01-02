"""The device state read ahead on the connections of the device lane, once, at the start of the hub (V1 of the hub call
inventory, ADR-1191).

`GET /v1/device/state` runs about sixty statements. On a new connection each of them has to be planned once: the route
prepares them at their first use (`agent_hub.db.pool.prepared_at_first_use`), so the first request of each connection
costs several times the CPU time of the later ones. Before, each of them was planned at every use until psycopg prepared
it (the sixth use), and eight devices that asked at once after a start of the hub went over 100 ms on one core. The
database is not slow there and no single statement is: it is work every connection does, and it was done inside the
requests.

`prepare` does it before the hub listens: the start of the app calls it (`agent_hub.app`), and the timing test of a
device with hundreds of sessions calls the same function (`tests/platform/hub/sessions/test_device_state_timing.py`). It
takes every connection of the device lane (`agent_hub.db.pool.HubPool.lane`), and on one after the other it reads the
state (`agent_hub.device.state`) of one device per kind once, with every statement prepared at its first use. The
answers are thrown away: nothing is kept but the connections' prepared statements and their plans, so no request is ever
answered from it.

- It reads only: one read-only, repeatable-read transaction per connection with the route's own settings
  (`agent_hub.device.routes.STATE_SNAPSHOT`), but for `READ ONLY` and the two timeouts.
- Its work is fixed: one read per kind of device and connection, whatever PostgreSQL would decide about its plans. One
  is enough because both transactions keep one plan per statement for all values (`plan_cache_mode`): the plan of this
  read is the one the requests use. Without that setting PostgreSQL decides at the sixth use, so the state was read six
  times.
- As a safety stop it has `LIMIT_SECONDS` for all connections together: after that no statement starts, and one that
  runs ends within `STATEMENT_TIMEOUT`. The connection it stopped at and those it did not reach are lent unprepared (the
  rollback drops what was prepared in the transaction): the first request on each plans for itself, as without it.
- It reads every list, also one without rows (`agent_hub.db.kept.every_list`): a request leaves those out, but the
  first one whose list has rows must find its statement prepared.
- It never stops the start of the hub: a failure on a connection is counted, and that connection is lent as well.
- A connection the pool opens later in place of one that reached its age is prepared the same way (`renew`), by the
  thread that opens the hub's connections and before it is lent, within `RENEW_SECONDS`: with eight devices asking
  without a pause, the slowest request was the first one on such a connection. One that replaces a broken connection, or
  that a borrower waits for, is lent as it is, and the first request that reads the state on it prepares the statements.
- A request that rolls its transaction or a savepoint back undoes it for its connection: psycopg then drops every
  prepared statement of the connection (`psycopg.transaction`), and the next request that reads the state on it prepares
  them again.
- A hub without an active device that ever connected has nothing to read, so its connections stay unprepared.

At its end it writes one line on the logger `agent_hub.device_connections`:

    hub.device_connections prepared=<n> unprepared=<n> failed=<n> devices=<n> ms=<n> error=<class:sqlstate|->

`failed` are those of the `unprepared` that met an error, `error` names the first one by its class and SQLSTATE alone,
because a message can hold a value. It is a WARNING on an error, when the limit was reached, or when a connection stayed
unprepared although there was a device to read, else INFO. For a connection prepared later it is written only as such a
WARNING.
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString, Self
from uuid import UUID

import psycopg
from psycopg.abc import Params

from agent_hub.config import HubConfig
from agent_hub.db import kept
from agent_hub.db.pool import POOL_OWNER, HubPool, keep_prepared, prepared_at_first_use
from agent_hub.device import state
from agent_hub.http.timing import TimedCursor, attributed

LOGGER = "agent_hub.device_connections"
"""The logger of the line `hub.device_connections`; the served hub writes it at INFO on stderr
(`agent_hub.cli.log_config`)."""
LOG = logging.getLogger(LOGGER)
LIMIT_SECONDS = 5.0
"""How long the preparation of all connections together may hold the start of the hub up: a safety stop, not the measure
of the work, which takes a fraction of it (module docstring)."""
RENEW_SECONDS = 1.0
"""The same safety stop for one connection prepared while the hub serves (`renew`)."""
LANE_SECONDS = 1.0
"""How long it waits for the connections of the lane. All of them are open and free at the start; one that is not (it
broke, and the pool opens another) is not waited for longer and counts as unprepared."""
STATEMENT_TIMEOUT: LiteralString = "500ms"
"""The longest one statement of the preparation runs: the maximum of every statement of the hub
(`agent_hub.http.maximum.DEFAULT_MS`, ADR-1191), and the one that runs when the limit is reached ends within it. A
connection on which one takes longer is lent unprepared. A shorter stop would leave connections unprepared for
statements within their maximum: most of the time of the long ones is their planning, which a busy machine draws out."""
LOCK_TIMEOUT: LiteralString = "10ms"
"""The longest a statement of the preparation waits for a lock (`agent_hub.db.pool.WARM_LOCK_TIMEOUT`)."""
BEGIN: LiteralString = (
    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY; SET LOCAL jit = off;"
    " SET LOCAL plan_cache_mode = force_generic_plan;"
    f" SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'; SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'"
)
"""The first command of the transaction on a connection (`agent_hub.device.routes.STATE_SNAPSHOT`, read-only and with
the two timeouts), one round trip; every setting ends with the transaction."""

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

monotonic = time.monotonic
"""The clock of the limit (the tests set their own)."""


class LimitReached(Exception):
    """The limit of the preparation is reached: no further statement starts."""


class Limit:
    """The time the preparation has for all connections together."""

    def __init__(self, seconds: float) -> None:
        self.ends = monotonic() + seconds
        self.reached = False

    def check(self) -> None:
        if monotonic() >= self.ends:
            self.reached = True
            raise LimitReached


def bounded(limit: Limit) -> type[TimedCursor]:
    """The cursor of the hub's connections that starts no statement once `limit` is reached."""

    class Bounded(TimedCursor):
        def execute(
            self, query: Any, params: Params | None = None, *, prepare: bool | None = None, binary: bool | None = None
        ) -> Self:
            limit.check()
            return super().execute(query, params, prepare=prepare, binary=binary)

    return Bounded


@dataclass
class Prepared:
    """What the preparation did: the line `hub.device_connections` (module docstring)."""

    connections: int
    prepared: int = 0
    failed: int = 0
    devices: int = 0
    limit_reached: bool = False
    seconds: float = 0.0
    error: str | None = None

    @property
    def unprepared(self) -> int:
        return self.connections - self.prepared

    @property
    def warns(self) -> bool:
        return self.error is not None or self.limit_reached or (self.unprepared > 0 and self.devices > 0)

    def fail(self, error: Exception) -> None:
        # the class and the SQLSTATE alone: a message can hold a value
        self.error = self.error or f"{type(error).__name__}:{getattr(error, 'sqlstate', None) or '-'}"

    def write(self) -> None:
        LOG.log(
            logging.WARNING if self.warns else logging.INFO,
            "hub.device_connections prepared=%d unprepared=%d failed=%d devices=%d ms=%d error=%s",
            self.prepared,
            self.unprepared,
            self.failed,
            self.devices,
            round(self.seconds * 1000),
            self.error or "-",
        )


def prepare(pool: HubPool, config: HubConfig, clock: Callable[[], datetime]) -> Prepared:
    """Prepare the connections of the device lane of the served hub's `pool` (module docstring) and write the line of
    what was done; blocking, and never raises an error of the database. Those the pool opens later in place of one that
    reached its age are prepared by `renew`."""
    pool.prepare_later(functools.partial(renew, config=config, clock=clock))
    begun = monotonic()
    limit = Limit(LIMIT_SECONDS)
    done = Prepared(connections=pool.max_size)
    try:
        with attributed(POOL_OWNER, "thread"), pool.lane(LANE_SECONDS) as connections:
            for connection in connections:
                _prepare(connection, config, clock, limit, done)
                if limit.reached:
                    break
    except psycopg.Error as error:  # the lane itself: the hub starts without the preparation
        done.fail(error)
    done.limit_reached = limit.reached
    done.seconds = monotonic() - begun
    done.write()
    return done


def renew(connection: psycopg.Connection[Any], config: HubConfig, clock: Callable[[], datetime]) -> None:
    """Prepare one connection the pool opens while the hub serves, before it is lent (module docstring). One that broke
    meanwhile raises, so another one is opened; every other failure is only written."""
    begun = monotonic()
    limit = Limit(RENEW_SECONDS)
    done = Prepared(connections=1)
    keep_prepared(connection)
    with attributed(POOL_OWNER, "thread"):
        _prepare(connection, config, clock, limit, done)
    done.limit_reached = limit.reached
    done.seconds = monotonic() - begun
    if done.warns:
        done.write()
    if connection.closed:
        raise psycopg.OperationalError("the connection broke while it was prepared")


def _prepare(
    connection: psycopg.Connection[Any], config: HubConfig, clock: Callable[[], datetime], limit: Limit, done: Prepared
) -> None:
    """Prepare one connection and count it; leaves it idle and with its own settings, also after a failure."""
    cursor = connection.cursor_factory
    connection.cursor_factory = bounded(limit)
    try:
        with prepared_at_first_use(connection), kept.every_list(), connection.transaction():
            connection.execute(BEGIN, prepare=False)
            devices = connection.execute(DEVICES, prepare=False).fetchall()
            done.devices = len(devices)
            for device, kind in devices:
                state.active_state(connection, UUID(str(device)), config, clock(), device_kind=str(kind))
    except LimitReached:
        return
    except Exception as error:  # the hub serves without it (module docstring); a broken one the pool replaces
        done.failed += 1
        done.fail(error)
        return
    finally:
        connection.cursor_factory = cursor
    if devices and not limit.reached:
        done.prepared += 1
