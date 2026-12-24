"""The scheduler's hold of a canary task (ADR-1821 section 13, `agent_hub.release.canary`).

A canary task proves on one named runner device, closed for a production release, that an ordinary task still works
there. Until one of its sessions had a device, the scheduler sees for it only that device, and only while everything the
canary stands for holds now: the feature switch is on, the rollout was not stopped, the release request is ordered, the
device is closed by exactly this request, connected, and its runner names exactly the release commit. Every other device
counts as offline for the task, so it waits `device_offline` and is placed nowhere else. The device is closed for every
other work all the while (`hub.device.placement_paused_at`, ADR-075 addendum 11): this is the one task it takes.

Once a session of the task had a device the hold is over and the task is one like every other: when the device fails,
the hub moves it (rule E-78), and the canary counts as failed. A canary that ends without having run ends the hold in
the same step, which also closes its task (`agent_hub.release.canary`): no task stays tied to a device, and one a person
opens again is placed like every other.

The hold is read whatever the switch says - switched off it holds the task everywhere until the job ends it -, one
statement by primary keys for each placement of a stored task.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.scheduler.core import Candidate

Connection = psycopg.Connection[Any]
HOLD = (
    "SELECT c.device_id::text, c.stopped_at IS NULL AND r.state = 'ordered'"
    " AND coalesce(d.placement_paused_release = r.request_id AND d.runner_commit = c.commit_sha"
    " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s, false)"
    " FROM hub.release_canary c JOIN hub.release_request r ON r.id = c.release_id"
    " LEFT JOIN hub.device d ON d.id = c.device_id LEFT JOIN hub.device_presence p ON p.device_id = c.device_id"
    " WHERE c.task_id = %(task)s AND c.state = 'waiting'"
    " AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = c.task_id AND s.device_id IS NOT NULL)"
)
"""The hold of a task: its device (NULL before the command named one) and whether it may take the task now; no row for
an ordinary task and for a canary that had a device or ended."""


def with_canary(
    connection: Connection,
    found: list[Candidate],
    task: UUID | str | None,
    *,
    now: datetime,
    online_seconds: int,
    on: bool,
) -> list[Candidate]:
    """The candidates for a session of `task` (module docstring); unchanged for every task that is not held. `on`: the
    switch `release_canary` of this hub process."""
    if task is None or not found:
        return found
    row = connection.execute(HOLD, {"task": task, "after": now - timedelta(seconds=online_seconds)}).fetchone()
    if row is None:
        return found
    device = row[0] if on and row[1] else None
    return [replace(item, online=item.device_id == device) for item in found]
