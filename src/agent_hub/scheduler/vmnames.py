"""The VM the hub names for every session it places (rule E-113, ADR-5880 step 3; 03-api.md section 6.1).

A device chooses no VM: the order that starts or continues a session names it (`sessions[].vm` of the device state,
`child_vm` of a registration's answer). `name` decides it with the session's device, under the lock its caller places
with (the global audit lock, or the placement lock alone for a waiting session, `agent_hub.scheduler.occupancy`, "Lock
order"), and its caller stores it (`hub.session.named_vm_id`); the state of the device only reads it. In this order:

1. the running VM the session joins (`sessionvms.join`, ADR-3028), which `hub.session.join_vm_id` keeps as well;
2. a VM the hub named for another session of the program on this device a moment ago and that is not known yet, while it
   has room for one more (`sessionroom.burst`);
3. a stopped VM of the workgroup's size that holds no session of another program and that no device refused a moment ago
   (`core.Vm.restarts`);
4. a running VM that drains for a newer image, only where the device holds no new one (`core.REUSE_LAST`);
5. a new VM, whose ID the hub makes here.

A VM that is deleted or replaced, and one its device refused a session for within `sessionvms.REFUSED_FOR`, is none of
them, whether it exists or is still to be made (`sessionvms.OnWay.usable`).

The hub makes the ID of a new VM itself, so an order can be carried out any number of times: a device that has the VM
uses it, one that has not makes it, and several sessions that wait for one new VM name the same.

In a test workgroup (ADR-112) a VM belongs to one task: the session takes the VM of its task, else a new one.

**Another device or workgroup.** A VM of another device or another workgroup than the session's is never named, and one
that turns out to be foreign is no order any more (`ordered_sql`): a device may report a VM under any ID, also under one
the hub made for a VM of another device.

**A VM that went away.** The device only reports it. `follow` names the next VM for an open session whose named VM is
deleted, replaced or foreign: the one that replaced it (ADR-093) when that is a VM of the session's own device and
workgroup with room, else one by the order above. Each session is named in a transaction of its own and counts for the
next one, so none is named to a VM without room. It never runs in a request: the report leaves the signal
`core.VM_GONE_SIGNAL` for the scheduler's thread, and the job `scheduler.reschedule` finds what a lost signal left
(`follow_all`).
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
from agent_hub.db.pool import transaction
from agent_hub.scheduler import load, occupancy, sessionroom, sessionvms
from agent_hub.scheduler.core import REUSE_LAST, RUNNING, STOPPED, Vm, best_vm
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.scheduler")
RECONCILE_HINT = "reconcile"
SIZE_SQL = (
    f"SELECT w.session_vm_cpus, {vm_size.class_sql('d')}, (d.capacity->>'vm_memory_budget_mib')::bigint"
    " FROM hub.wg w, hub.device d WHERE w.id = %s AND d.id = %s"
)
TASK_VM_SQL = (
    "SELECT v.id FROM hub.session s JOIN hub.vm v ON v.id = s.vm_id WHERE s.task_id = %s AND v.device_id = %s"
    " AND v.wg_id = %s AND v.state IN ('assigning', 'running', 'stopped') AND v.replaced_by IS NULL"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The live VM of a task of a test workgroup on a device, from its newest session."""
_GONE = f"({sessionvms.retired_sql('v')} OR {sessionvms.foreign_sql('v', 's')})"
GONE_SQL = (
    "SELECT s.id FROM hub.session s JOIN hub.vm v ON v.id = s.named_vm_id WHERE s.ended_at IS NULL"
    f" AND s.named_vm_id IS NOT NULL AND s.device_id IS NOT NULL AND {_GONE} ORDER BY s.created_at, s.id"
)
"""The open sessions whose named VM went away, oldest first, by the index `session_named_open`."""
FOLLOWING_SQL = (
    "SELECT s.task_id, s.wg_id, s.device_id, s.named_vm_id, "
    + sessionvms.program_sql("s")
    + ", n.id FROM hub.session s JOIN hub.vm v ON v.id = s.named_vm_id LEFT JOIN hub.vm n ON n.id = v.replaced_by"
    f" AND NOT {sessionvms.foreign_sql('v', 's')} AND NOT {sessionvms.foreign_sql('n', 's')}"
    f" AND NOT {sessionvms.retired_sql('n')}"
    f" WHERE s.id = %s AND s.ended_at IS NULL AND s.device_id IS NOT NULL AND {_GONE}"
    " FOR NO KEY UPDATE OF s SKIP LOCKED"
)
"""One of them with the VM that replaced its own, where that is a live one of its device and workgroup."""
FOLLOW_SQL = (
    "UPDATE hub.session SET named_vm_id = %s, join_vm_id = CASE WHEN vm_id IS NULL THEN %s ELSE join_vm_id END"
    " WHERE id = %s"
)
"""The next name; a session without a VM yet joins it or reserves a new one, as its placement would store it."""


def ordered_sql(name: str) -> str:
    """SQL over a session `s`: the VM `name` as an order may name it, NULL for a deleted VM and for one of another
    device or workgroup; a VM the hub does not know is one the device has to make."""
    return (
        f"CASE WHEN EXISTS (SELECT 1 FROM hub.vm v WHERE v.id = {name}"
        f" AND (v.state = 'deleted' OR {sessionvms.foreign_sql('v', 's')})) THEN NULL ELSE {name} END"
    )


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
    following: bool = False,
) -> Named:
    """The VM of a new session of `program` and `task_id` on `device` (module docstring); `parent_vm` as
    `sessionvms.join` takes it, `following` as `sessionvms.read` does."""
    found = sessionvms.read(connection, wg_id, now, device=device, following=following)
    vms = found.vms.get(str(device), [])
    on_way = found.on_way.get(str(device), [])
    if found.per_task:
        if parent_vm is not None and any(vm.vm_id == parent_vm for vm in vms):
            return Named(parent_vm, parent_vm)
        named = next((item.vm_id for item in on_way if item.usable and item.task_id == str(task_id)), None)
        return Named(named or _task_vm(connection, wg_id, device, task_id) or new_id(connection))
    joins = best_vm(vms, program, first=parent_vm)
    if joins is not None:
        return Named(joins.vm_id, joins.vm_id)
    size = size_of(connection, wg_id, device)
    waiting = (
        (_successor(vms, on_way, program, size, parent_vm) if following else None)
        or _shared(vms, on_way, program, size)
        or _stopped(vms, on_way, program)
    )
    if waiting is not None:
        return Named(waiting)
    drains = best_vm(vms, program, first=parent_vm, outdated=True)
    if drains is not None and _holds_no_new(connection, wg_id, device, program, now):
        return Named(drains.vm_id)
    return Named(new_id(connection))


def _task_vm(connection: Any, wg_id: UUID | str, device: UUID | str, task_id: UUID | str) -> str | None:
    row = connection.execute(TASK_VM_SQL, (task_id, device, wg_id)).fetchone()
    return None if row is None else str(row[0])


def _successor(
    vms: list[Vm], on_way: list[sessionvms.OnWay], program: str, size: dict[str, int] | None, successor: str | None
) -> str | None:
    """The VM that replaced a session's own one (ADR-093), while it does not run yet or rests and holds fewer sessions
    than a new VM takes; a running one was judged by its room already."""
    there = [item for item in on_way if item.vm_id == successor]
    for vm in vms:
        if vm.vm_id != successor or vm.state == RUNNING or not vm.of(program) or size is None:
            continue
        refused = (vm.state == STOPPED and not vm.restarts) or not all(item.usable for item in there)
        if not refused and vm.sessions + len(there) < sessionroom.burst(size["cpus"], size["memory_mib"]):
            return vm.vm_id
    return None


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
    barred = {vm.vm_id for vm in vms if vm.state == RUNNING}
    barred |= {item.vm_id for item in on_way if item.late or not item.usable}
    counts: dict[str, int] = {}
    for item in on_way:
        if item.program == program and item.vm_id not in barred:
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


ID_LOCK = 742180114
"""The first key of the transaction lock on the ID of a new VM (`new_id`); the second is the ID itself."""
DRAWN_SQL = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s, %s)"
USED_SQL = (
    "SELECT 1 WHERE EXISTS (SELECT 1 FROM hub.vm WHERE id = %s)"
    " OR EXISTS (SELECT 1 FROM hub.session WHERE named_vm_id = %s AND ended_at IS NULL)"
)


def new_id(connection: Any) -> str:
    """The ID of a VM that does not exist yet: 32 random bits in the form of every VM ID (`hub.vm.id`), drawn again when
    a VM, also a deleted one, has it or an open session is named to it.

    Two placements may run at once - a waiting session's holds the placement lock alone, a child's registration the
    audit lock alone -, and neither sees what the other has not committed. So the ID itself is locked to the end of the
    transaction, only tried: one that is held is drawn again, and nobody waits."""
    while True:
        drawn = secrets.token_hex(4)
        key = int.from_bytes(bytes.fromhex(drawn), "big", signed=True)
        if not connection.execute(DRAWN_SQL, (ID_LOCK, key)).fetchone()[0]:
            continue
        vm_id = f"vm-{drawn}"
        if connection.execute(USED_SQL, (vm_id, vm_id)).fetchone() is None:
            return vm_id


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


def follow(connection: Any, session: UUID | str, now: datetime) -> str | None:
    """Name the next VM for the open session `session` whose named VM went away (module docstring); the device to tell.
    None when nothing is to name any more, or while another transaction holds the session, which the next pass takes.
    The caller holds the global audit lock and the placement lock (`occupancy.lock`), so every session named before
    counts."""
    row = connection.execute(FOLLOWING_SQL, (session,)).fetchone()
    if row is None:
        return None
    task, wg_id, device, gone, program, successor = row
    vm = name(connection, wg_id, device, program, now, task_id=task, parent_vm=successor, following=True)
    connection.execute(FOLLOW_SQL, (vm.vm_id, vm.joins, session))
    LOG.info("scheduler.vm_named session=%s vm=%s after=%s", session, vm.vm_id, gone)
    return str(device)


def follow_all(context: Any) -> int:
    """`follow` for every open session whose named VM went away, each in a transaction of its own that holds the locks
    for that one session; the number named. A session that fails is logged and left for the next pass. Every device with
    such a session is woken once at the end."""
    with transaction(context.pool) as connection:
        sessions = [row[0] for row in connection.execute(GONE_SQL).fetchall()]
    named = 0
    devices = set()
    for session in sessions:
        try:
            with transaction(context.pool) as connection:
                occupancy.lock(connection)
                device = follow(connection, session, context.clock())
        except Exception:
            LOG.exception("scheduler.vm_follow_failed session=%s", session)
            continue
        if device is not None:
            named += 1
            devices.add(device)
    effects = Effects()
    for device in sorted(devices):
        effects.hint(device, RECONCILE_HINT, {})
    effects.flush()
    return named
