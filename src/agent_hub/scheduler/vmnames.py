"""The VM the hub names for every session it places (rule E-110, ADR-5880 step 3; 03-api.md section 6.1).

A device chooses no VM: the order that starts or continues a session names it (`sessions[].vm` of the device state,
`child_vm` of a registration's answer). `name` decides it with the session's device, under the global audit lock as
`sessionvms.join` does, and its caller stores it (`hub.session.named_vm_id`); the state of the device only reads it. In
this order:

1. the running VM the session joins (`sessionvms.join`, ADR-3028), which `hub.session.join_vm_id` keeps as well;
2. a VM the hub named for another session of the program on this device a moment ago and that is not known yet, while it
   has room for one more (`sessionroom.burst`);
3. a stopped VM of the workgroup's size that holds no session of another program and that no device refused a moment ago
   (`core.Vm.restarts`);
4. a running VM that drains for a newer image, only where the device holds no new one (`core.REUSE_LAST`);
5. a new VM, whose ID the hub makes here.

The hub makes the ID of a new VM itself, so an order can be carried out any number of times: a device that has the VM
uses it, one that has not makes it, and several sessions that wait for one new VM name the same.

In a test workgroup (ADR-112) a VM belongs to one task: the session takes the VM of its task, else a new one.

**A VM that went away.** The device only reports it. `follow` names the next VM for the open sessions of a deleted VM:
the one that replaced it (ADR-093), else one by the order above, the same for all of them of one program.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import vm_size
from agent_hub.config import DEFAULT_DEVICE_ONLINE_SECONDS
from agent_hub.scheduler import load, sessionroom, sessionvms
from agent_hub.scheduler.core import REUSE_LAST, RUNNING, Vm, best_vm

LOG = logging.getLogger("agent_hub.scheduler")
SIZE_SQL = (
    f"SELECT w.session_vm_cpus, {vm_size.class_sql('d')}, (d.capacity->>'vm_memory_budget_mib')::bigint"
    " FROM hub.wg w, hub.device d WHERE w.id = %s AND d.id = %s"
)
TASK_VM_SQL = (
    "SELECT v.id FROM hub.session s JOIN hub.vm v ON v.id = s.vm_id WHERE s.task_id = %s AND v.device_id = %s"
    " AND v.wg_id = %s AND v.state IN ('assigning', 'running', 'stopped') ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The live VM of a task of a test workgroup on a device, from its newest session."""
FOLLOWING_SQL = (
    "SELECT s.id, s.task_id, " + sessionvms.program_sql("s") + " FROM hub.session s WHERE s.ended_at IS NULL"
    " AND s.named_vm_id = %s AND s.device_id = %s ORDER BY s.created_at, s.id FOR NO KEY UPDATE OF s"
)
"""The open sessions whose named VM is the one that went away, by the index `session_named_open`."""


@dataclass(frozen=True)
class Named:
    """The VM of a session: `joins` only when it is a running one with room, which charges the device nothing."""

    vm_id: str
    joins: str | None = None


def name(
    connection: Any,
    wg_id: UUID | str,
    device: UUID | str,
    program: str,
    now: datetime,
    *,
    task_id: UUID | str,
    parent_vm: str | None = None,
) -> Named:
    """The VM of a new session of `program` and `task_id` on `device` (module docstring); `parent_vm` as
    `sessionvms.join` takes it."""
    found = sessionvms.read(connection, wg_id, now, device=device)
    vms = found.vms.get(str(device), [])
    on_way = found.on_way.get(str(device), [])
    if found.per_task:
        if parent_vm is not None and any(vm.vm_id == parent_vm for vm in vms):
            return Named(parent_vm, parent_vm)
        named = next((item.vm_id for item in on_way if item.task_id == str(task_id)), None)
        return Named(named or _task_vm(connection, wg_id, device, task_id) or new_id(connection))
    joins = best_vm(vms, program, first=parent_vm)
    if joins is not None:
        return Named(joins.vm_id, joins.vm_id)
    waiting = _shared(vms, on_way, program, size_of(connection, wg_id, device)) or _stopped(vms, on_way, program)
    if waiting is not None:
        return Named(waiting)
    drains = best_vm(vms, program, first=parent_vm, outdated=True)
    if drains is not None and _holds_no_new(connection, wg_id, device, program, now):
        return Named(drains.vm_id)
    return Named(new_id(connection))


def _task_vm(connection: Any, wg_id: UUID | str, device: UUID | str, task_id: UUID | str) -> str | None:
    row = connection.execute(TASK_VM_SQL, (task_id, device, wg_id)).fetchone()
    return None if row is None else str(row[0])


def _stopped(vms: list[Vm], on_way: list[sessionvms.OnWay], program: str) -> str | None:
    """The stopped VM a session of the program starts again, the first by ID; none that is on its way already."""
    taken = {item.vm_id for item in on_way}
    return min(
        (vm.vm_id for vm in vms if vm.restarts and not vm.outdated and vm.of(program) and vm.vm_id not in taken),
        default=None,
    )


def _shared(vms: list[Vm], on_way: list[sessionvms.OnWay], program: str, size: dict[str, int] | None) -> str | None:
    """The VM of `size` on its way that takes one more session of the program: the one most sessions wait for, so a VM
    fills before the next is made; None when none does. A running one was judged by its room already."""
    running = {vm.vm_id for vm in vms if vm.state == RUNNING}
    counts: dict[str, int] = {}
    for item in on_way:
        if item.program == program and not item.late and item.vm_id not in running:
            counts[item.vm_id] = counts.get(item.vm_id, 0) + 1
    if size is None:
        return None
    most = sessionroom.burst(size["cpus"], size["memory_mib"])
    open_ones = [(-count, vm_id) for vm_id, count in counts.items() if count < most]
    return min(open_ones)[1] if open_ones else None


def _holds_no_new(connection: Any, wg_id: UUID | str, device: UUID | str, program: str, now: datetime) -> bool:
    """The device has no room for a new VM, so a session of the program goes into one that drains
    (`core.Candidate.fit`). Read only while such a VM has room and nothing else does."""
    for item in load.candidates(connection, wg_id, now, DEFAULT_DEVICE_ONLINE_SECONDS):
        if item.device_id == str(device):
            return replace(item, program=program).fit().reuse == REUSE_LAST
    return False


def new_id(connection: Any) -> str:
    """The ID of a VM that does not exist yet: 32 random bits in the form of every VM ID (`hub.vm.id`), drawn again when
    a VM, also a deleted one, has it."""
    while True:
        drawn = f"vm-{secrets.token_hex(4)}"
        if connection.execute("SELECT 1 FROM hub.vm WHERE id = %s", (drawn,)).fetchone() is None:
            return drawn


def sized(cpus: Any, vm_class: Any, budget_mib: Any) -> dict[str, int] | None:
    """The size of a new session VM of `cpus` cores on a device of `vm_class` (`agent_hub.vm_size`); None for a device
    without a class, which takes no placement (`load.class_allows`)."""
    if not cpus or vm_class not in vm_size.CLASSES:
        return None
    return {
        "cpus": int(cpus),
        "memory_mib": vm_size.memory_mib(int(cpus), str(vm_class), None if not budget_mib else int(budget_mib)),
        "disk_gib": vm_size.disk_gib(int(cpus), str(vm_class)),
    }


def size_of(connection: Any, wg_id: UUID | str, device: UUID | str) -> dict[str, int] | None:
    """`sized` of the workgroup's session VM on the device."""
    row = connection.execute(SIZE_SQL, (wg_id, device)).fetchone()
    return None if row is None else sized(*row)


def order(vm_id: str | None, exists: bool, size: dict[str, int] | None) -> dict[str, Any] | None:
    """`sessions[].vm`, the order that names the VM: `create` holds the size and the image of a VM the hub does not know
    yet, null for one that exists. None without a name or, for a new one, without a size: no decision, which the device
    refuses (`decision_missing`)."""
    if vm_id is None or (size is None and not exists):
        return None
    return {"id": vm_id, "create": None if exists or size is None else {**size, "image": IMAGE}}


IMAGE = "session"
"""The image of a new session VM: the newest session golden the device holds. The hub orders the kind; which version a
device holds follows the golden release it was told to install (ADR-093)."""


def follow(connection: Any, vm_id: str, device: UUID | str, now: datetime) -> bool:
    """Name the next VM for the open sessions of the deleted VM `vm_id` (module docstring); whether there was one. The
    caller holds the global audit lock."""
    rows = connection.execute(FOLLOWING_SQL, (vm_id, device)).fetchall()
    if not rows:
        return False
    wg_id, replaced_by = connection.execute(
        "SELECT v.wg_id, CASE WHEN NOT EXISTS (SELECT 1 FROM hub.vm n WHERE n.id = v.replaced_by"
        " AND n.state = 'deleted') THEN v.replaced_by END FROM hub.vm v WHERE v.id = %s",
        (vm_id,),
    ).fetchone()
    nexts: dict[str, str] = {}
    for session, task, program in rows:
        if program not in nexts:
            nexts[program] = replaced_by or name(connection, wg_id, device, program, now, task_id=task).vm_id
        connection.execute("UPDATE hub.session SET named_vm_id = %s WHERE id = %s", (nexts[program], session))
        LOG.info("scheduler.vm_named session=%s vm=%s after=%s", session, nexts[program], vm_id)
    return True
