"""The backlog of a device: operations the hub accepted that no report of the device began (03-api.md section 4.5).

A device registers an operation with a request of its own and is answered at once; it reports the start and the end
through its outbox. When that outbox falls behind, the operation stays `accepted` at the hub and whoever waits for it
waits, however fast the device ran it: on 2026-12-30 and 2026-12-31 for up to ten minutes, and nothing showed it.

An operation counts from `WAITING_LIMIT` after its decision until its start is reported, at the device that runs it: the
central executor it was routed to, else the session's.

The job `operations.waiting` (`agent_hub.operations.jobs`) counts them in the background and stores the count and the
age of the oldest per device (`store`, `hub.device_presence.operations_waiting`, migration
`20261231183000_device_operations_waiting`), in the form the device lists show (KONZEPT E-101): `operations_waiting` of
every row of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` is the stored value (`shown`), as old as the last
pass at most, and no request counts anything. The hub's textfile reports both figures per device (`lines`), on which the
alert rule `agent-hub-device-operations-waiting` (`deploy/monitoring/alerting/agent-platform.yaml`) fires while it
lasts. `agent_hub.operations.jobs` ends an operation that waits for 30 minutes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

Connection = psycopg.Connection[Any]
WAITING_LIMIT = timedelta(minutes=2)
"""How long an operation may wait for its start before it counts: a device begins one within seconds."""
RUNS_ON = "COALESCE(o.executor_id, o.device_id)"
WAITING_SQL = (
    f"SELECT {RUNS_ON}::text, count(*), min(o.decided_at) FROM hub.operation o"
    " WHERE o.state = 'accepted' AND o.created_at <= %(since)s AND o.decided_at <= %(since)s"
    f" AND {RUNS_ON} IS NOT NULL GROUP BY 1 ORDER BY 1"
)
"""The waiting operations per device. The state is a literal and an operation is created before it is decided, so the
partial index `operation_unstarted` serves the read: it holds only the operations that wait now."""
STORE_SQL = (
    "UPDATE hub.device_presence p SET operations_waiting = n.waiting FROM ("
    "SELECT q.device_id, f.waiting::jsonb AS waiting FROM hub.device_presence q"
    " LEFT JOIN unnest(%(devices)s::uuid[], %(waiting)s::text[]) AS f(device_id, waiting) ON f.device_id = q.device_id"
    " WHERE q.operations_waiting IS DISTINCT FROM f.waiting::jsonb"
    " ORDER BY q.device_id FOR NO KEY UPDATE OF q SKIP LOCKED) AS n WHERE p.device_id = n.device_id"
)
"""Store the figure of every device whose stored one differs, also the end of a backlog (NULL). The row a heartbeat or a
connect writes now is left to the next pass, so the job never waits for one and never holds a device up."""


@dataclass(frozen=True)
class Waiting:
    """The operations of one device over `WAITING_LIMIT` and how long the oldest of them waits."""

    count: int
    oldest_seconds: int


def by_device(connection: Connection, now: datetime) -> dict[str, Waiting]:
    """The devices with at least one waiting operation, by device ID."""
    rows = connection.execute(WAITING_SQL, {"since": now - WAITING_LIMIT}).fetchall()
    return {str(row[0]): Waiting(int(row[1]), int((now - row[2]).total_seconds())) for row in rows}


def store(context: Any) -> int:
    """One pass of the job `operations.waiting`: count and store (module docstring); how many devices changed."""
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        found = by_device(connection, now)
        figures = [json.dumps(state_json(one)) for one in found.values()]
        return int(connection.execute(STORE_SQL, {"devices": list(found), "waiting": figures}).rowcount)


def state_json(found: Waiting | None) -> dict[str, Any]:
    """`operations_waiting` of a device row (`contracts/common.json#/$defs/device_operations_waiting`), with the limit
    from which an operation counts, so no client judges it a second time."""
    return {
        "count": 0 if found is None else found.count,
        "oldest_seconds": None if found is None else found.oldest_seconds,
        "limit_seconds": int(WAITING_LIMIT.total_seconds()),
    }


def shown(stored: dict[str, Any] | None) -> dict[str, Any]:
    """`operations_waiting` of a device row from its stored column: NULL says that no operation waits."""
    return state_json(None) if stored is None else stored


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
