"""The backlog of a device: operations the hub accepted that no report of the device began (03-api.md section 4.5).

A device registers an operation with a request of its own and is answered at once; it reports the start and the end
through its outbox. When that outbox falls behind, the operation stays `accepted` at the hub and whoever waits for it
waits, however fast the device ran it: on 2026-12-30 and 2026-12-31 for up to ten minutes, and nothing showed it.

An operation counts from `WAITING_LIMIT` after its decision until its start is reported, at the device that runs it: the
central executor it was routed to, else the session's. The device lists show the count and the age of the oldest
(`state_json`: `operations_waiting` of every row of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet`), and the
hub's textfile reports both per device (`lines`), on which the alert rule `agent-hub-device-operations-waiting`
(`deploy/monitoring/alerting/agent-platform.yaml`) fires while it lasts. `agent_hub.operations.jobs` ends an operation
that waits for 30 minutes.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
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
    " WHERE o.state = 'accepted' AND o.created_at <= %(since)s AND o.decided_at <= %(since)s AND {devices}"
    " GROUP BY 1 ORDER BY 1"
)
"""The waiting operations per device. The state is a literal and an operation is created before it is decided, so the
partial index `operation_unstarted` serves the read: it holds only the operations that wait now."""


@dataclass(frozen=True)
class Waiting:
    """The operations of one device over `WAITING_LIMIT` and how long the oldest of them waits."""

    count: int
    oldest_seconds: int


def by_device(connection: Connection, now: datetime, devices: Collection[str] | None = None) -> dict[str, Waiting]:
    """The devices with at least one waiting operation, by device ID: of `devices`, or of all (the textfile)."""
    if devices is not None and not devices:
        return {}
    params: dict[str, Any] = {"since": now - WAITING_LIMIT}
    chosen = f"{RUNS_ON} IS NOT NULL"
    if devices is not None:
        chosen, params["devices"] = f"{RUNS_ON} = ANY(%(devices)s::uuid[])", sorted(devices)
    rows = connection.execute(WAITING_SQL.format(devices=chosen), params).fetchall()
    return {str(row[0]): Waiting(int(row[1]), int((now - row[2]).total_seconds())) for row in rows}


def state_json(found: Waiting | None) -> dict[str, Any]:
    """`operations_waiting` of a device row (`contracts/common.json#/$defs/device_operations_waiting`), with the limit
    from which an operation counts, so no client judges it a second time."""
    return {
        "count": 0 if found is None else found.count,
        "oldest_seconds": None if found is None else found.oldest_seconds,
        "limit_seconds": int(WAITING_LIMIT.total_seconds()),
    }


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
