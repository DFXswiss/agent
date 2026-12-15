"""Where the child of an accepted `subagent.request` starts (ADR-631 sections 1 and 7).

Behind the hub switch `AGENT_HUB_CAPACITY_MOVE` (`HubConfig.capacity_move`; off: every child starts on its parent's
device, as before) `device_for` chooses the child's device, in the registration's transaction, which already holds the
global audit lock (`agent_hub.operations.register`), so two registrations never book the same room:

- a child of a test workgroup (ADR-112, `hub.wg_vm_policy.vm_per_task`) shares its parent's VM, made for their task
  alone, and always stays with its parent; so does a child of a task that holds a dedicated Mac (ADR-325: the Mac is
  in the stock of the parent's device and steered by its runner; the same condition as the release decision of
  ADR-631 section 5 uses);
- otherwise the candidates are the scheduler's for the task (`agent_hub.scheduler.load.inputs` with its owner; a
  device chosen for the task by hand binds no child to it, rule E-78 point 6) that are eligible as the scheduler
  judges them (`agent_hub.capacity.room.eligible`: online, with the keys of the workgroup's scope and the owner's
  credential key, paid, with a fresh load score and a free place), in scheduler order (the lowest load score first);
- the parent's device is kept while it is a candidate that has **room** for the child - which says that it is not
  **short** either: a short device's capacity warning is on (`agent_hub.capacity.room.is_short`), and a device whose
  warning is on has no room;
- else the first other candidate with room; with none, the parent's device as today.

**The task's model** (ADR-641 section 2 as amended 2026-12-12), independent of the switch: when the task's model is
chosen and the parent's device has not announced `task.model` (`outdated_parent`; its runner would run the access
default instead of the model), a subagent of such a parent is refused until the device is updated or the model
cleared: `device_for` answers None, and `agent_hub.operations.children.child_device` does so before it, also with the
switch off, so the registration denies the `subagent.request` (`model_not_allowed`). The child is never placed on
another device for it: such a runner predates the remote-child machinery of ADR-631 section 7, and the other device
starts a child whose parent is elsewhere only while the switch is on. For a parent whose device runs the model, the
candidates are judged for the model (`load.for_model`), so a child placed elsewhere goes only to a device that runs
it.

**The subagent setting** (ADR-1032 section 6), by the same rule: a child that would take the model of its owner's
setting for subagents needs a runner that starts it on the model the hub names (`model.access_order`). While the
parent's device has not announced it (`outdated_for_setting`), that `subagent.request` is refused the same way
(`model_not_allowed`, no child, whatever the switch), and for a parent whose device announced it the candidates are
judged for the feature (`_for_setting`), so such a child placed elsewhere goes only to a device that announced it.

**The minimum runner version** (KONZEPT E-88, ADR-1299): a device whose running runner is below the minimum runner
version is no candidate (`agent_hub.scheduler.load.candidates`), and a parent device below it (`below_minimum`) is
never the child's device, also not as the fallback or for a child bound to its parent: `device_for` answers None
then, and the registration denies the request (`agent_hub.operations.register.CHILD_VERSION_REFUSAL`).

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
from agent_hub.device.features import MODEL_ACCESS_ORDER, TASK_MODEL, announced, outdated_devices
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate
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
    """The device's running runner is below the minimum runner version or named none (KONZEPT E-88,
    `agent_hub.device.runner_version`): no child starts there; `device_for` places it on another device or answers
    None."""
    row = connection.execute(
        f"SELECT {runner_version.meets_sql('d')} FROM hub.device d WHERE d.id = %s", (device,)
    ).fetchone()
    return row is None or not row[0]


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
    # KONZEPT E-88: a parent device below the minimum runner version takes no child, also not as a fallback
    old = below_minimum(connection, parent_device)
    if _bound(connection, task):
        return None if old else parent_device
    # only devices that run the task's program (ADR-1027, `load.with_runtime`): the parent's device runs it already
    found = load.for_model(
        connection,
        load.inputs(connection, task.wg_id, now, online_seconds, owner=task.owner_id, task=task.id),
        load.task_model(connection, task.id),
    )
    candidates = _for_setting(connection, found.candidates) if setting else found.candidates
    ordered = [item for item, _fit in capacity_room.eligible(candidates, now)]
    own = str(parent_device)
    for item in ordered:
        if item.device_id == own and room(connection, item, now):
            return parent_device
    for item in ordered:
        if item.device_id != own and room(connection, item, now):
            return UUID(item.device_id)
    return None if old else parent_device
