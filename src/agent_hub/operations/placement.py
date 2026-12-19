"""Where the child of an accepted `subagent.request` starts (ADR-631 sections 1 and 7).

`device_for` chooses the child's device - always: the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone (ADR-1284,
the owner's rule of 2026-12-15 that a bug fix never sits behind a switch) - in the registration's transaction, which
already holds the global audit lock (`agent_hub.operations.register`), so two registrations never book the same room:

- a child of a test workgroup (ADR-112, `hub.wg_vm_policy.vm_per_task`) shares its parent's VM, made for their task
  alone, and always stays with its parent; so does a child of a task that holds a dedicated Mac (ADR-325: the Mac is
  in the stock of the parent's device and steered by its runner; the same condition as the release decision of
  ADR-631 section 5 uses);
- otherwise the candidates are the scheduler's for the task (`agent_hub.scheduler.load.inputs` with its owner; a
  device chosen for the task by hand binds no child to it, rule E-78 point 6) that are eligible as the scheduler
  judges them (`agent_hub.capacity.room.eligible`: online, at or above the minimum runner version, with the keys of
  the workgroup's scope and the owner's credential key, paid, with a fresh load score and a free place), in one order
  for every candidate (`order`): the least strained first (`agent_hub.scheduler.core.room_key`, ADR-1284: VMs wait in
  its queue, or it has no free VM slot and no ready pool VM), then the scheduler's order among equals (the smallest
  occupancy once it takes the child, then the lowest load score, then the turn of the decision's round, ADR-1452);
- the child goes to the first candidate in that order that may take it (`usable`: the parent's device, or another
  device when both runners announced `capacity.move`, below) and has **room** for it - which says that it is not
  **short** either: a short device's capacity warning is on (`agent_hub.capacity.room.is_short`), and a device whose
  warning is on has no room;
- with none that has room, to the first usable candidate in the same order (its admission refuses the child for
  capacity, and `agent_hub.sessions.child_retry` takes it from there); with no usable candidate at all, to the
  parent's device, unless that is below the minimum runner version.

**The parent's location is no condition** (rule E-92, ADR-1774 section 1 point 3, gap V5): the parent's device is one
candidate among the others, judged and ordered like each of them. It has no tie-break of its own, no check the others
skip or pass, and no fallback while another usable device is eligible: a child on one device with its parent and a
child on another device follow the same order. Only what the order cannot decide keeps the parent's device: a child that
shares its parent's VM or Mac (`_bound`, two processes of one task VM, never an independent VM), a parent whose runner
cannot take part in a remote child (protocol compatibility, below), and a registration with no eligible device at all
(the answer of the registration has no form for a child that waits without a device; the parent's device then admits or
refuses it).

**Protocol compatibility** (ADR-1284 decision 6, no switch): a child goes elsewhere only when the parent's device and
the child's both announced `capacity.move` (`agent_hub.device.features.CAPACITY_MOVE`): an older runner's parser refuses
the answer `child_elsewhere`, and an older runner does not take a remote child. A parent on a device without it keeps
its child, as before; a candidate without it is passed over.

**The task's model** (ADR-641 section 2 as amended 2026-12-12): when the task's model is chosen and the parent's
device has not announced `task.model` (`outdated_parent`; its runner would run the access default instead of the
model), a subagent of such a parent is refused until the device is updated or the model cleared: `device_for` answers
None, and `agent_hub.operations.children.child_device` does so before it, so the registration denies the
`subagent.request` (`model_not_allowed`). The child is never placed on another device for it: such a runner predates
the remote-child machinery of ADR-631 section 7. For a parent whose device runs the model, the
candidates are judged for the model (`load.for_model`), so a child placed elsewhere goes only to a device that runs
it.

**The subagent setting** (ADR-1032 section 6), by the same rule: a child that would take the model of its owner's
setting for subagents needs a runner that starts it on the model the hub names (`model.access_order`). While the
parent's device has not announced it (`outdated_for_setting`), that `subagent.request` is refused the same way
(`model_not_allowed`, no child), and for a parent whose device announced it the candidates are
judged for the feature (`_for_setting`), so such a child placed elsewhere goes only to a device that announced it.

**The minimum runner version** (KONZEPT E-89, ADR-1299): a device whose running runner is below the minimum runner
version is no candidate (`agent_hub.scheduler.load.candidates`), and a parent device below it (`below_minimum`) is
never the child's device, also not as the fallback, for a child bound to its parent or for a parent without
`capacity.move`: such a child goes only to another candidate that announced `capacity.move` (when the parent's device
announced it too), else `device_for` answers None and the registration denies the request
(`agent_hub.operations.register.CHILD_VERSION_REFUSAL`).

The terms are those of ADR-631 section 1 as ADR-819 amended it (`agent_hub.capacity.room`), never judged a second
time here:

**Room** for a child (`room`, `agent_hub.capacity.room.has_room`): the device is eligible, its capacity warning is
off, and its free RAM (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers
the child's size `CHILD_MIB` plus everything already **booked** on it (`agent_hub.capacity.room.booked_mib`, ADR-631
section 1): every child placed there that has not ended (`booked_mib`) - one kept with its parent as well as one whose
parent runs on another device -, until that device reported the child's VM and then a capacity report newer than that
(ADR-631 section 7.1: a start in flight is booked on its device) and the moves booked there (open release marks and
moved sessions without a VM).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import room as capacity_room
from agent_hub.device import runner_version
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, TASK_MODEL, announced, outdated_devices
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate, room_key
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
CHILD_MIB = 8192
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


def room(connection: Connection, item: Candidate, now: datetime) -> bool:
    """The eligible candidate's device has room for one more child beyond everything booked on it (module
    docstring)."""
    return capacity_room.has_room(item, CHILD_MIB, capacity_room.booked_mib(connection, item.device_id, now))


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


def outdated_parent(connection: Connection, task: TaskRow, parent_device: UUID) -> bool:
    """The task's model is chosen and the parent's device has not announced `task.model` (module docstring): a subagent
    of such a parent is refused - an older runner would run the access default instead of the model, and it cannot
    take part in a child placed on another device."""
    return load.task_model(connection, task.id) and not announced(connection, parent_device, TASK_MODEL)


def outdated_for_setting(connection: Connection, device: UUID) -> bool:
    """The device has not announced `model.access_order` (module docstring, "The subagent setting"): its runner would
    not start a child on the model of the owner's setting for subagents, which the hub names in the registration
    answer."""
    return not announced(connection, device, MODEL_ACCESS_ORDER)


def below_minimum(connection: Connection, device: UUID) -> bool:
    """The device's running runner is below the minimum runner version or named none (KONZEPT E-89,
    `agent_hub.device.runner_version`): no child starts there; `device_for` places it on another device or answers
    None."""
    return runner_version.device_below(connection, device)


def _for_setting(connection: Connection, found: list[Candidate]) -> list[Candidate]:
    """The candidates for a child that takes the subagent setting: a device that has not announced
    `model.access_order` counts with `runs_model` False, like one without `task.model` for a task's model
    (`load.with_model`)."""
    outdated = set(outdated_devices(connection, [item.device_id for item in found], MODEL_ACCESS_ORDER))
    return [replace(item, runs_model=False) if item.device_id in outdated else item for item in found]


def device_for(
    connection: Connection,
    task: TaskRow,
    parent_device: UUID,
    now: datetime,
    online_seconds: int,
    *,
    setting: bool = False,
) -> UUID | None:
    """The device of the child of the locked task whose parent runs on `parent_device` (module docstring); None
    whenever the parent's device does not run the task's chosen model (`outdated_parent`) or, for a child that takes
    the subagent setting (`setting`), has not announced `model.access_order` (`outdated_for_setting`): the request is
    refused."""
    if outdated_parent(connection, task, parent_device):
        return None
    if setting and outdated_for_setting(connection, parent_device):
        return None
    # KONZEPT E-89: a parent device below the minimum runner version takes no child, also not as a fallback
    old = below_minimum(connection, parent_device)
    if _bound(connection, task) or not announced(connection, parent_device, CAPACITY_MOVE):
        # an older parent's runner refuses `child_elsewhere` (ADR-1284 decision 6): the child stays with its parent,
        # or, on a parent below the minimum runner version, is refused
        return None if old else parent_device
    # only devices that run the task's program (ADR-1027, `load.with_runtime`): the parent's device runs it already
    found = load.for_model(
        connection,
        load.inputs(connection, task.wg_id, now, online_seconds, owner=task.owner_id, task=task.id),
        load.task_model(connection, task.id),
    )
    candidates = _for_setting(connection, found.candidates) if setting else found.candidates
    # ADR-1452: the occupancy of now and the decision's round (the registration holds the audit lock already, so the
    # lock costs nothing)
    candidates = load.refreshed(connection, candidates)
    ordered = usable(connection, order(candidates, now), parent_device)
    # the first usable candidate with room, in the one order (rule E-92: the parent's device is judged like any other)
    chosen = next((item for item in ordered if room(connection, item, now)), None)
    if chosen is None and ordered:
        chosen = ordered[0]  # none has room: the least loaded usable one admits or refuses it (`child_retry`)
    if chosen is not None:
        return UUID(chosen.device_id)
    # no eligible device at all: the registration names a device, so the parent's admits or refuses the child
    return None if old else parent_device


def order(candidates: list[Candidate], now: datetime) -> list[Candidate]:
    """The eligible candidates of a child in the one order of every candidate (module docstring): the least strained
    first (`room_key`, ADR-1284), the scheduler's order among equals (`agent_hub.capacity.room.eligible`: the smallest
    occupancy once it takes the child, the lowest load score, the turn of the round, ADR-1452); the sort is stable.
    Nothing in it names the parent's device (rule E-92)."""
    return [item for item, _fit in sorted(capacity_room.eligible(candidates, now), key=lambda pair: room_key(*pair))]


def usable(connection: Connection, ordered: list[Candidate], parent_device: UUID) -> list[Candidate]:
    """The ordered candidates that may take the child, in their order: the parent's device, and another device only
    when its runner takes a remote child (`capacity.move`, ADR-1284 decision 6; the caller checked the parent's).
    Protocol compatibility only: it orders nothing and prefers nothing."""
    own = str(parent_device)
    others = [item.device_id for item in ordered if item.device_id != own]
    older = set(outdated_devices(connection, others, CAPACITY_MOVE))
    return [item for item in ordered if item.device_id == own or item.device_id not in older]
