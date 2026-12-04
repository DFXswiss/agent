"""Where the child of an accepted `subagent.request` starts (ADR-631 sections 1 and 7).

Behind the hub switch `AGENT_HUB_CAPACITY_MOVE` (`HubConfig.capacity_move`; off: every child starts on its parent's
device, as before) `device_for` chooses the child's device, in the registration's transaction, which already holds the
global audit lock (`agent_hub.operations.register`), so two registrations never book the same room:

- a child of a test workgroup (ADR-112, `hub.wg_vm_policy.vm_per_task`) shares its parent's VM, made for their task
  alone, and always stays with its parent;
- otherwise the candidates are the scheduler's for the task (`agent_hub.scheduler.load.inputs` with the task's pin and
  its owner, `agent_hub.scheduler.core.ranked`: online, with the keys of the workgroup's scope and the owner's
  credential key, paid, with a free place), in scheduler order;
- the parent's device is kept while it is a candidate that is not **short** and has **room** for the child;
- else the first other candidate with room; with none, the parent's device as today.

**Short**: the device is over its bound (`Capacity.low`) and its VM start queue (VM-QUEUE, `hub.device_vm_queue`, not
stale) holds a work start that waits longer than `SLOW_QUEUE_SECONDS`. **Room** for a child: the device is not over its
bound and its free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers the
child's size `CHILD_MIB` plus every child already **booked** on it (`booked_mib`): a child placed there while its parent
runs on another device, whose start that device has not reported yet (the child is still `requested`).

These are the terms of today's capacity warning; ADR-631 names those of ADR-626. `agent_hub.capacity.room` of
implementation step 3 holds the same terms for a moving task; once both are merged, its `is_short` and `has_room`
replace `_short` and `_room` here, and its bookings add `booked_mib` (the booking hook of a child placement).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import parse_time
from agent_hub.monitoring.vm_queue import queues
from agent_hub.scheduler import load
from agent_hub.scheduler.core import SPACE_STEP_MIB, Capacity, ranked
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
CHILD_MIB = SPACE_STEP_MIB
"""The size of a child: one session VM (8 GiB, ADR-075 addendum 5)."""
SLOW_QUEUE_SECONDS = 60
"""A work start that waits this long makes its device short (the runner's alarm `workvm_start_wait`)."""
WORK = "work"


def booked_mib(connection: Connection, device_id: UUID | str) -> int:
    """The RAM booked on the device by children placed there whose start it has not reported yet (module docstring)."""
    row = connection.execute(
        "SELECT count(*) FROM hub.session c JOIN hub.session p ON p.id = c.parent_session_id"
        " WHERE c.device_id = %s AND c.state = 'requested' AND c.device_id IS DISTINCT FROM p.device_id",
        (device_id,),
    ).fetchone()
    return int(row[0]) * CHILD_MIB if row is not None else 0


def _short(capacity: Capacity, queue: dict[str, Any] | None, now: datetime) -> bool:
    if not capacity.low or queue is None or queue["stale"]:
        return False
    limit = now - timedelta(seconds=SLOW_QUEUE_SECONDS)
    return any(entry["kind"] == WORK and parse_time(entry["since"]) < limit for entry in queue["entries"])


def _room(connection: Connection, device_id: str, capacity: Capacity) -> bool:
    return not capacity.low and capacity.host_free_mib >= CHILD_MIB + booked_mib(connection, device_id)


def _dedicated(connection: Connection, wg_id: UUID) -> bool:
    row = connection.execute("SELECT vm_per_task FROM hub.wg_vm_policy WHERE wg_id = %s", (wg_id,)).fetchone()
    return row is not None and bool(row[0])


def device_for(connection: Connection, task: TaskRow, parent_device: UUID, now: datetime, online_seconds: int) -> UUID:
    """The device of the child of the locked task whose parent runs on `parent_device` (module docstring)."""
    if _dedicated(connection, task.wg_id):
        return parent_device
    found = load.inputs(
        connection, task.wg_id, now, online_seconds, pin=load.task_pin(connection, task.id), owner=task.owner_id
    )
    ordered = [item for item, _fit in ranked(found.candidates)]
    own = str(parent_device)
    for item in ordered:
        if item.device_id == own:
            queue = queues(connection, [parent_device], now).get(parent_device)
            if not _short(item.capacity, queue, now) and _room(connection, own, item.capacity):
                return parent_device
    for item in ordered:
        if item.device_id != own and _room(connection, item.device_id, item.capacity):
            return UUID(item.device_id)
    return parent_device
