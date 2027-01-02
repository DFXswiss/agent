"""The scheduler's hold of a canary task (ADR-1821 section 13, `agent_hub.release.canary`).

A canary task proves on one named runner device, closed for a production release, that an ordinary task still works
there. For its whole life the scheduler sees for it only that device, and only while everything the canary stands for
holds now: the rollout was not stopped, the agent that created it is not revoked, the request is ordered, the device is closed by exactly this request,
connected, and its runner names exactly the commit of the release, whatever the device reported about its update. Every
other device counts as offline for the task, so it waits `device_offline` and is placed nowhere else. The device is
closed for every other work all the while
(`hub.device.placement_paused_at`, ADR-075 addendum 11): this is the one task it takes.

The canary never moves (owner decision of 2026-12-25, the one exception of rule E-78 point 6): when the device fails,
the task waits for that device alone until the canary failed. The end of the canary ends the hold and closes its task in
one step (`agent_hub.release.canary`): no task stays tied to a device, and one a person opens again is placed like every
other.

The hold is one statement by primary keys for each placement of a stored task.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.scheduler.core import Candidate

Connection = psycopg.Connection[Any]
NOT_OF_REVOKED = "NOT EXISTS (SELECT 1 FROM hub.agent ea WHERE ea.id = c.agent_id AND ea.state = 'revoked' OFFSET 0)"
"""The canary `c` counts: a person created it themselves, or the agent with full access that created it is not revoked
(ADR-5312 section 7). The text of `agent_hub.release.canary.NOT_OF_REVOKED`, which a test compares; written out here
because this module imports nothing of the release or of the agents."""
HOLD = (
    f"SELECT c.device_id::text, c.stopped_at IS NULL AND r.state = 'ordered' AND {NOT_OF_REVOKED}"
    " AND coalesce(d.placement_paused_release = r.request_id AND d.runner_commit = c.commit_sha"
    " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s, false)"
    " FROM hub.release_canary c JOIN hub.release_request r ON r.id = c.release_id"
    " LEFT JOIN hub.device d ON d.id = c.device_id LEFT JOIN hub.device_presence p ON p.device_id = c.device_id"
    " WHERE c.task_id = %(task)s AND c.state = 'waiting'"
)
"""The hold of a task: its device (NULL before the command named one) and whether it may take the task now; no row for
an ordinary task and for a canary that ended."""


def with_canary(
    connection: Connection,
    found: list[Candidate],
    task: UUID | str | None,
    *,
    now: datetime,
    online_seconds: int,
) -> list[Candidate]:
    """The candidates for a session of `task` (module docstring); unchanged for every task that is not held."""
    if task is None or not found:
        return found
    row = connection.execute(HOLD, {"task": task, "after": now - timedelta(seconds=online_seconds)}).fetchone()
    if row is None:
        return found
    device = row[0] if row[1] else None
    return [replace(item, online=item.device_id == device) for item in found]
