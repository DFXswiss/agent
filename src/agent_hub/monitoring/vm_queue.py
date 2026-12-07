"""The VM start queue of devices (VM-QUEUE, 08-monitoring.md section 4.2): the newest queue each device reported with
its sample (`hub.device_vm_queue`, `agent_hub.outbox.handlers_metrics.store_queue`).

`queues(connection, device_ids, now)` gives, per device that reported one, `ts` (the time of its sample), `stale` (older
than `STALE_SECONDS`, as every sample of the monitoring), `stale_at` (the moment it turns stale,
`agent_hub.monitoring.read.stale_at`) and the queue as the runner reported it: `counts` per kind and
the oldest `entries` (kind, task, requested size, `since`, `reason`). A device without a row is absent: its runner does
not report the queue, which the reader shows as "not available", never as an empty queue. The caller checks the
reader's right; the read is bounded by the device IDs it passes.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring.read import is_stale, stale_at

Connection = psycopg.Connection[Any]


def queues(connection: Connection, device_ids: Iterable[UUID], now: datetime) -> dict[UUID, dict[str, Any]]:
    """The newest VM start queue of every device of `device_ids` that reported one (module docstring)."""
    wanted = sorted(set(device_ids))
    if not wanted:
        return {}
    rows = connection.execute(
        "SELECT device_id, ts, counts, entries FROM hub.device_vm_queue WHERE device_id = ANY(%s)", (wanted,)
    ).fetchall()
    found: dict[UUID, dict[str, Any]] = {}
    for device_id, ts, counts, entries in rows:
        stamp = format_time(ts)
        found[device_id] = {
            "ts": stamp,
            "stale": is_stale({"ts": stamp}, now),
            "stale_at": stale_at(ts),
            "counts": counts,
            "entries": entries,
        }
    return found
