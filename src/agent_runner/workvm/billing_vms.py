"""Work VMs and run VMs in the VM runtime meter (`<area>/billing_vms.py:VMS` of `agent_runner.billing.meter`, KOR-31;
KOR-43, ADR-080 section 4; concept idea 46).

Every `running` work VM of this device is billed to the second as `vm_kind` `work` with its capacity (cores, RAM and
disk of its row; the cores are its packages, `agent_runner.vm_size`); only a row from before the sizes in cores still
names its former size (`standard`, `large`, `xlarge`). Who bears the interval:

- a **task VM** is shared by the task's sessions on this device in a holding state (`meter.HOLDING`: never
  `suspended`), split evenly like a workgroup VM; when none holds it, the session that requested it bears it;
- a **session VM**, a **run VM** (one test run) and a **browser VM** (a platform browser session, KOR-44) belong to
  their session;
- a **CI VM** (one check of a pull request head, spec 16 section 18.1) is billed as `vm_kind` `ci` to the session its
  row names: the session that created the pull request - so the hub books it to that task and its workgroup (check ->
  pull request -> task -> workgroup, decision D-13).

Each VM names its capacity (cpus, memory, disk of its row) for the USD equivalent (ADR-477 section 7).

A VM the hub placed on another device (ML-18, `workvm.placed_source`) is metered there, where it runs, never here.
A stopped VM (paused session) is not running and costs nothing. The work VM of a login (ADR-100 section 3) is the device's
own work for a subscription's login: no session bears it, so it is borne by the device (`bearer_kind` `device`) and recorded
only towards a hub that takes such items (`billing.state.bearers`; owner rule of 2026-12-14: every consumed capacity
is recorded). So is every `ready` entry of the warm pool (`runner.workvm_pool`: a started VM of `POOL_CPUS` cores that
no workgroup holds), with the RAM of its entry and the disk of its cores on the device's class. The meter runs on
platform devices, and on every device towards a hub that records the reserved capacity (`agent_runner.billing.meter`).
"""

from __future__ import annotations

import re
from typing import Any

from psycopg import AsyncConnection

from agent_runner import vm_size
from agent_runner.billing.meter import DEVICE_BEARER, HOLDING, MeteredVm
from agent_runner.workvm.manager import POOL_CPUS

VM_KIND = "work"
CI_KIND = "ci"
CI_SCOPE = "ci"
LOGIN_SCOPE = "login"
VM_ID = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
"""The form of a `vm_id` of a `runtime` item (`contracts/outbox/objects.json` `body_runtime`)."""


async def pool_entries(context: Any, conn: AsyncConnection[Any]) -> list[MeteredVm]:
    """The `ready` warm pool entries: started VMs no workgroup holds, borne by the device (module docstring)."""
    vm_class = str(getattr(getattr(context, "config", None), "vm_class", vm_size.DEFAULT_CLASS))
    cursor = await conn.execute("SELECT lima_name, memory_mib FROM runner.workvm_pool WHERE state = 'ready'")
    disk = vm_size.disk_gib(POOL_CPUS, vm_class)
    return [
        MeteredVm(str(name), VM_KIND, None, (), capacity=(POOL_CPUS, int(memory), disk), bearer_kind=DEVICE_BEARER)
        for name, memory in await cursor.fetchall()
        if VM_ID.match(str(name))
    ]


async def work_vms(context: Any, conn: AsyncConnection[Any]) -> list[MeteredVm]:
    """The running work, run and browser VMs with the sessions that bear them (module docstring)."""
    cursor = await conn.execute(
        "SELECT w.id, w.size, w.scope, COALESCE(w.session_id, w.requested_by)::text,"
        " array_remove(array_agg(s.id::text ORDER BY s.id), NULL), w.cpus, w.memory_mib, w.disk_gib"
        " FROM runner.workvm w"
        " LEFT JOIN runner.session s ON w.scope = 'task' AND s.task_id = w.task_id AND s.state = ANY(%s)"
        " WHERE w.state = 'running' AND w.remote_placement IS NULL GROUP BY w.id ORDER BY w.id",
        (sorted(HOLDING),),
    )
    found: list[MeteredVm] = []
    for vm_id, size, scope, own, holders, cpus, memory, disk in await cursor.fetchall():
        kind = CI_KIND if scope == CI_SCOPE else VM_KIND
        capacity = (int(cpus), int(memory), int(disk))
        name = None if size is None else str(size)
        if scope == LOGIN_SCOPE:  # the device's own work: no session bears it
            found.append(MeteredVm(str(vm_id), kind, name, (), capacity=capacity, bearer_kind=DEVICE_BEARER))
            continue
        sessions = tuple(holders) if scope == "task" and holders else (str(own),)
        found.append(MeteredVm(str(vm_id), kind, name, sessions, capacity=capacity))
    return found + await pool_entries(context, conn)


VMS = work_vms
