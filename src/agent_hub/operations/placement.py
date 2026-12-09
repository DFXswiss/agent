"""Where the child of an accepted `subagent.request` starts (ADR-631 sections 1 and 7).

Behind the hub switch `AGENT_HUB_CAPACITY_MOVE` (`HubConfig.capacity_move`; off: every child starts on its parent's
device, as before) `device_for` chooses the child's device, in the registration's transaction, which already holds the
global audit lock (`agent_hub.operations.register`), so two registrations never book the same room:

- a child of a test workgroup (ADR-112, `hub.wg_vm_policy.vm_per_task`) shares its parent's VM, made for their task
  alone, and always stays with its parent; so does a child of a task that holds a dedicated Mac (ADR-325: the Mac is
  in the stock of the parent's device and steered by its runner; the same condition as the release decision of
  ADR-631 section 5 uses);
- otherwise the candidates are the scheduler's for the task (`agent_hub.scheduler.load.inputs` with the task's pin and
  its owner, `agent_hub.scheduler.core.ranked`: online, with the keys of the workgroup's scope and the owner's
  credential key, paid, with a free place), in scheduler order;
- the parent's device is kept while it is a candidate that is not **short** and has **room** for the child;
- else the first other candidate with room; with none, the parent's device as today.

The terms are ADR-626's, read from the scheduler's candidate (ADR-631 section 1), never judged a second time here:

**Short** (`short`): the device is over its bound - its CPU load with the starts in flight (`Candidate.cpu_over`) or
the memory half of the capacity warning (`Capacity.memory_short`) - and its work starts wait (`Candidate.work_waits`:
its fresh VM start queue holds a work start that waited longer than `agent_hub.scheduler.core.WORK_WAIT_SECONDS`).
**Room** for a child (`room`): the device is at least one CPU headroom step (`CPU_STEP_PCT`) below its bound
(`Candidate.cpu_headroom_pct`; a runner that reports no CPU load counts as on its bound and has none), is not short of
memory, and its free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers
the child's size `CHILD_MIB` plus everything already **booked** on it, as `agent_hub.capacity.room.booked_mib` of
implementation step 3 (#672) counts it for a moving task: every open release mark whose target it is and every main
session a move created there without a VM yet, and every child placed there (`booked_mib`, which that function adds
as its `unstarted_mib`, so each kind counts the other exactly once): every child placed there that has not ended - one
kept with its parent as well as one whose parent runs on another device -, until that device reported the child's VM
and then a capacity report newer than that (ADR-631 section 7.1: a start in flight is booked on its device).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import room as capacity_room
from agent_hub.scheduler import load
from agent_hub.scheduler.core import CPU_STEP_PCT, SPACE_STEP_MIB, Candidate, ranked
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
CHILD_MIB = SPACE_STEP_MIB
"""The size of a child: one session VM (8 GiB, ADR-075 addendum 5)."""


def booked_mib(connection: Connection, device_id: UUID | str) -> int:
    """The RAM booked on the device by children placed there while its capacity does not show them yet (module
    docstring): a child that has not ended stays booked until the device reported its VM (`vm_ready`) and then a
    capacity report (a heartbeat, `device_presence.last_heartbeat_at`) newer than that - before, the device's free RAM
    is the one without the child's VM. Wherever its parent runs: a child kept on its parent's device is a start in
    flight there as well, so many requests in a row never all fit into the room of one."""
    row = connection.execute(
        "SELECT count(*) FROM hub.session c LEFT JOIN hub.device_presence d ON d.device_id = c.device_id"
        " WHERE c.device_id = %s AND c.parent_session_id IS NOT NULL"
        " AND c.state NOT IN ('stopping', 'stopped', 'failed') AND NOT EXISTS (SELECT 1 FROM hub.session_transition t"
        " WHERE t.session_id = c.id AND t.state = 'vm_ready' AND d.last_heartbeat_at > t.received_at)",
        (device_id,),
    ).fetchone()
    return int(cast(tuple[int], row)[0]) * CHILD_MIB


def short(item: Candidate) -> bool:
    """The candidate's device is short (module docstring, ADR-631 section 1 in ADR-626's terms)."""
    return (item.cpu_over or item.capacity.memory_short) and item.work_waits


def room(connection: Connection, item: Candidate, now: datetime) -> bool:
    """The candidate's device has room for one more child (module docstring): its free RAM covers the child's size
    plus everything booked there (`agent_hub.capacity.room.booked_mib`: the moves booked on it and, through its
    `unstarted_mib`, the children of `booked_mib` - each once)."""
    return (
        item.cpu_headroom_pct() >= CPU_STEP_PCT
        and not item.capacity.memory_short
        and item.capacity.host_free_mib >= CHILD_MIB + capacity_room.booked_mib(connection, item.device_id, now)
    )


def _bound(connection: Connection, task: TaskRow) -> bool:
    """The child stays with its parent: a test workgroup (ADR-112, its VM is the task's) or a task that holds a
    dedicated Mac (a succeeded `mac.request` without a later succeeded `mac.release`, ADR-325: the Mac is steered by
    its parent's device)."""
    row = connection.execute(
        "SELECT COALESCE((SELECT vm_per_task FROM hub.wg_vm_policy WHERE wg_id = %s), false),"
        " EXISTS (SELECT 1 FROM hub.operation r WHERE r.task_id = %s AND r.type = 'mac.request'"
        " AND r.state = 'succeeded' AND NOT EXISTS (SELECT 1 FROM hub.operation x WHERE x.task_id = r.task_id"
        " AND x.type = 'mac.release' AND x.state = 'succeeded' AND x.created_at >= r.created_at))",
        (task.wg_id, task.id),
    ).fetchone()
    return bool(row is not None and (row[0] or row[1]))


def device_for(connection: Connection, task: TaskRow, parent_device: UUID, now: datetime, online_seconds: int) -> UUID:
    """The device of the child of the locked task whose parent runs on `parent_device` (module docstring)."""
    if _bound(connection, task):
        return parent_device
    found = load.inputs(
        connection, task.wg_id, now, online_seconds, pin=load.task_pin(connection, task.id), owner=task.owner_id
    )
    ordered = [item for item, _fit in ranked(found.candidates)]
    own = str(parent_device)
    for item in ordered:
        if item.device_id == own and not short(item) and room(connection, item, now):
            return parent_device
    for item in ordered:
        if item.device_id != own and room(connection, item, now):
            return UUID(item.device_id)
    return parent_device
