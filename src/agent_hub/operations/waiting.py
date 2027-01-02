"""The backlog of a device: operations the hub accepted that no report of the device began (03-api.md section 4.5).

A device registers an operation with a request of its own and is answered at once; it reports the start and the end
through its outbox. When that outbox falls behind, the operation stays `accepted` at the hub and whoever waits for it
waits, however fast the device ran it: on 2026-12-30 and 2026-12-31 for up to ten minutes, and nothing showed it.

An operation counts once more than `WAITING_LIMIT` passed since the hub's decision, until its start is reported, at the
device that runs it: the central executor it was routed to, else the session's. Only the hub's own time decides
(`decided_at`), never the time a device named (`created_at`).

The job `operations.waiting` (`agent_hub.operations.jobs`) counts them in the background and stores the count and the
age of the oldest in whole minutes per device (`store`, `hub.device_presence.operations_waiting`, migration
`20261231235917_device_operations_waiting`), in the form the device lists show (KONZEPT E-101): `operations_waiting` of
every row of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` is the stored value (`shown`), and no request
counts anything.

**A change reaches the open pages at once** (KONZEPT E-105). After its commit a pass sends each changed value as the
frame `device_waiting` to the organizations that list the device and to the people who read the platform overview
(`announce`). What changes the value begins the pass:

- the report that began or ended an operation that counted (`reported`, `agent_hub.outbox.handlers_operation`), the
  expiry of one (`agent_hub.operations.jobs`) and its end with its session on a failed device (`LEFT_SIGNAL`,
  `agent_hub.failover.sweep.end_operations`), within `GATHER_SECONDS`, so many reports in a row are one pass;
- the moment an operation passes the limit or the oldest one gets a minute older: each pass sets the time of the next
  such moment (`_next_change`).

Two passes never begin within `GATHER_SECONDS` of each other (`run`), so a backlog whose operations pass the limit one
after the other costs two passes a second and no more, and a page learns each change well within a second.

The interval of the job only sets that time for operations accepted since the last pass: it is far below the limit, so
a pass knows every operation before it counts. The value carries the hub time it was stored at (`at`), so a page that
read a list and got a frame shows the newer of the two.

The hub's textfile reports both figures per device (`lines`), on which the alert rule
`agent-hub-device-operations-waiting` (`deploy/monitoring/alerting/agent-platform.yaml`) fires while it lasts.
`agent_hub.operations.jobs` ends an operation that waits for 30 minutes.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import wake
from agent_hub.stream.publish import Audience, publish

Connection = psycopg.Connection[Any]
JOB = "operations.waiting"
LEFT_SIGNAL = "operations.left"
"""The internal signal of a step that ended accepted operations (`agent_hub.operations.signals`)."""
FRAME = "device_waiting"
"""The frame of `GET /v1/stream` that carries the stored value of one device."""
WAITING_LIMIT = timedelta(minutes=2)
"""How long an operation may wait for its start before it counts: a device begins one within seconds."""
GATHER_SECONDS = 0.5
"""A reported start is counted this soon: the reports that arrive meanwhile are counted by the same pass."""
MARGIN = timedelta(milliseconds=10)
"""A pass set for a moment begins this much behind it, so it finds the moment passed."""
RUNS_ON = "COALESCE(o.executor_id, o.device_id)"
WAITING_SQL = (
    f"SELECT {RUNS_ON}::text, count(*), min(o.decided_at) FROM hub.operation o"
    f" WHERE o.state = 'accepted' AND o.decided_at < %(since)s AND {RUNS_ON} IS NOT NULL GROUP BY 1 ORDER BY 1"
)
"""The waiting operations per device. The state is a literal, so the partial index `operation_unstarted` serves the
read: it holds only the operations that wait now."""
COMING_SQL = "SELECT min(o.decided_at) FROM hub.operation o WHERE o.state = 'accepted' AND o.decided_at >= %(since)s"
"""The decision of the next operation to pass the limit, by the same index."""
STORED_SQL = (
    "SELECT device_id::text, operations_waiting FROM hub.device_presence"
    " WHERE operations_waiting IS NOT NULL OR device_id = ANY(%(devices)s::uuid[])"
)
STORE_SQL = (
    "UPDATE hub.device_presence p SET operations_waiting = n.waiting FROM ("
    "SELECT q.device_id, f.waiting::jsonb AS waiting FROM hub.device_presence q"
    " JOIN unnest(%(devices)s::uuid[], %(waiting)s::text[]) AS f(device_id, waiting) ON f.device_id = q.device_id"
    " ORDER BY q.device_id FOR NO KEY UPDATE OF q SKIP LOCKED) AS n WHERE p.device_id = n.device_id"
    " RETURNING p.device_id::text"
)
"""Store the changed values. The row a heartbeat or a connect writes now is left to a pass `GATHER_SECONDS` later, so
the job never waits for one and never holds a device up."""
ORGS_SQL = (
    "SELECT principal_id::text, org_id FROM hub.org_member"
    " WHERE principal_id = ANY(%s::uuid[]) AND kind = 'device' AND removed_seq IS NULL ORDER BY 1, 2"
)
"""The organizations whose device list shows the devices (`agent_hub.workgroups.read.org_devices`)."""
READERS_SQL = "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL"
"""The people who read the platform overview (`agent_hub.platform.fleet.ADMIN_WHERE`)."""

_monotonic = time.monotonic
_lock = threading.Lock()
_set_for: list[float] = []
"""The monotonic time of the pass set last, while it is still to come (`_begin_in`)."""
_began: list[float] = []
"""The monotonic time the last pass began at (`run`)."""


@dataclass(frozen=True)
class Waiting:
    """The operations of one device over `WAITING_LIMIT` and how long the oldest of them waits."""

    count: int
    oldest_seconds: int


def _rows(connection: Connection, now: datetime) -> list[tuple[str, int, datetime]]:
    """The devices with at least one waiting operation: ID, count and the decision of the oldest."""
    return connection.execute(WAITING_SQL, {"since": now - WAITING_LIMIT}).fetchall()


def _judged(rows: list[tuple[str, int, datetime]], now: datetime) -> dict[str, Waiting]:
    return {device: Waiting(int(count), int((now - decided).total_seconds())) for device, count, decided in rows}


def by_device(connection: Connection, now: datetime) -> dict[str, Waiting]:
    """The devices with at least one waiting operation, by device ID."""
    return _judged(_rows(connection, now), now)


def _begin_in(seconds: float) -> None:
    """Begin a pass in so many seconds, unless one is set for that moment or an earlier one: so the passes set never
    add up, however many reports arrive."""
    now = _monotonic()
    with _lock:
        if _set_for and now < _set_for[0] <= now + seconds:
            return
        if wake(JOB, after=seconds):
            _set_for[:] = [now + seconds]


def left() -> None:
    """An operation that counted waits no longer (after the commit): count again soon."""
    _begin_in(GATHER_SECONDS)


def counts(decided_at: datetime | None, now: datetime) -> bool:
    """Whether an accepted operation of this decision counts."""
    return decided_at is not None and decided_at < now - WAITING_LIMIT


def reported(decided_at: datetime | None, clock: Callable[[], datetime]) -> None:
    """A device reported the start or the end of an accepted operation (after the commit): count again soon when it
    counted. Judged by the hub's clock behind the commit, never by the receive time of the push: a pass may have counted
    the operation while the push waited for its turn and its locks."""
    if counts(decided_at, clock()):
        left()


def _next_change(connection: Connection, oldest: list[datetime], now: datetime) -> float | None:
    """The seconds until the next value changes by the time alone: an operation passes the limit, or the `oldest` of a
    device is a minute older. None while nothing waits."""
    since = now - WAITING_LIMIT
    minute = timedelta(minutes=1)
    moments = [minute - (now - decided) % minute for decided in oldest]
    row = connection.execute(COMING_SQL, {"since": since}).fetchone()
    if row is not None and row[0] is not None:
        moments.append(row[0] - since)
    return None if not moments else (min(moments) + MARGIN).total_seconds()


def _figures(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """A stored value without its time."""
    return {key: item for key, item in shown(value).items() if key != "at"}


def run(context: Any) -> int:
    """The job `operations.waiting`: one pass (`store`), at most one every `GATHER_SECONDS`, whatever woke it: a moment
    that an earlier one replaced still wakes the job, and every operation has a moment of its own. What comes sooner
    begins when that time is over."""
    now = _monotonic()
    wait = _began[0] + GATHER_SECONDS - now if _began else 0.0
    if wait > 0:
        _begin_in(wait)
        return 0
    _began[:] = [now]
    return store(context)


def store(context: Any) -> int:
    """One pass of the job: count, store what changed, tell the open pages and set the next pass
    (module docstring); how many devices changed."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        rows = _rows(connection, now)
        found = _judged(rows, now)
        before = dict(connection.execute(STORED_SQL, {"devices": list(found)}).fetchall())
        changed = {
            device: {**state_json(found.get(device)), "at": format_time(now)}
            for device, value in sorted(before.items())
            if _figures(value) != state_json(found.get(device))
        }
        stored: set[str] = set()
        if changed:
            values = {"devices": list(changed), "waiting": [json.dumps(value) for value in changed.values()]}
            stored = {str(row[0]) for row in connection.execute(STORE_SQL, values).fetchall()}
        viewers = device_viewers(connection, stored)
        next_change = _next_change(connection, [decided for _, _, decided in rows], now)
    announce({device: changed[device] for device in sorted(stored)}, viewers)
    if len(stored) < len(changed):
        _begin_in(GATHER_SECONDS)
    elif next_change is not None:
        _begin_in(next_change)
    return len(stored)


@dataclass(frozen=True)
class Viewers:
    """Whose open pages show some devices: the organizations that list each of them, by its ID, and the people who read
    the platform overview."""

    orgs: Mapping[str, list[UUID]]
    readers: list[UUID]


NOBODY = Viewers({}, [])


def device_viewers(connection: Connection, devices: Collection[str]) -> Viewers:
    """Whose open pages show the devices: the audience of a frame about a device (`announce`, and
    `agent_hub.platform.retire.announce`)."""
    from agent_hub.platform.fleet import ADMIN_ROLES  # noqa: PLC0415 - the overview shows this module's figures

    if not devices:
        return NOBODY
    orgs: dict[str, list[UUID]] = {}
    for device, org in connection.execute(ORGS_SQL, (sorted(devices),)).fetchall():
        orgs.setdefault(str(device), []).append(org)
    return Viewers(orgs, [row[0] for row in connection.execute(READERS_SQL, (list(ADMIN_ROLES),)).fetchall()])


def announce(values: Mapping[str, Mapping[str, Any]], viewers: Viewers) -> None:
    """Send the stored values to the open pages that show them (after the commit)."""
    for device, value in values.items():
        frame = {"device_id": device, "operations_waiting": dict(value)}
        for org in viewers.orgs.get(device, []):
            publish(Audience("org", org), FRAME, frame)
        for user in viewers.readers:
            publish(Audience("user", user), FRAME, frame)


def state_json(found: Waiting | None) -> dict[str, Any]:
    """`operations_waiting` of a device row (`contracts/common.json#/$defs/device_operations_waiting`) without its
    time: the age in whole minutes, as the pages show it, and the limit from which an operation counts, so no client
    judges it a second time."""
    return {
        "count": 0 if found is None else found.count,
        "oldest_seconds": None if found is None else found.oldest_seconds // 60 * 60,
        "limit_seconds": int(WAITING_LIMIT.total_seconds()),
    }


def shown(stored: Mapping[str, Any] | None) -> dict[str, Any]:
    """`operations_waiting` of a device row from its stored column: NULL says that no operation ever waited."""
    return state_json(None) if stored is None else dict(stored)


def lines(found: Mapping[str, Waiting]) -> list[str]:
    """The lines of the textfile; a device without a waiting operation has none, so its series ends."""
    return [
        "# HELP agent_hub_device_operations_waiting Accepted operations of a device whose start is not reported for"
        " more than 2 minutes.",
        "# TYPE agent_hub_device_operations_waiting gauge",
        *(f'agent_hub_device_operations_waiting{{device="{name}"}} {one.count}' for name, one in sorted(found.items())),
        "# HELP agent_hub_device_operation_wait_seconds How long the oldest of them waits.",
        "# TYPE agent_hub_device_operation_wait_seconds gauge",
        *(
            f'agent_hub_device_operation_wait_seconds{{device="{name}"}} {one.oldest_seconds}'
            for name, one in sorted(found.items())
        ),
    ]
