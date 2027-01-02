"""The work VMs in the device's capacity (ADR-075 section 2, `<area>/capacity.py:USAGE` and `RECLAIM`).

A work VM (docs/platform/spec/13-work-vm.md) holds host memory like a workgroup VM: the live work VMs that hold their
RAM (`records.MEMORY_STATES`) count against the VM budget and are reported as `work_vms_running`, and so does a reserve
VM an earlier daemon left, until the start of this one deleted it (`WorkVms.reconcile`). What is idle gives way
(05-runner.md section 3.8): the idle task and session VMs (`WorkVms.idle`) are reported as *yielding* (they hold no room
another VM needs, ADR-364: 18 idle work VMs held the room of a busy host), and `RECLAIM` gives a workgroup VM their room
(`WorkVms.give_way`). A work VM with running work keeps its RAM - running work is never ended - so it counts as held.
The VMs started for a request settle in the device's admission (`Admission.settling_mib`, ADR-364 addendum of
2026-12-15).

The work VMs being started are the area's `disk_starting_gib`, each charged as every start (`vm.diskfit.start_gib`): the
measured free space does not show their disks yet, so the workgroup VMs' last check takes them off
(`vm.pool.Slots.disk_room_mib`, ADR-2928).
"""

from __future__ import annotations

from typing import Any

from agent_runner.vm.capacity import Usage
from agent_runner.workvm import records
from agent_runner.workvm.service import existing


async def usage(context: Any) -> Usage:
    """VM count and memory of the work VMs, and the part that yields: the idle task and session VMs (`WorkVms.idle`),
    which `RECLAIM` stops at once when another VM needs the room (ADR-364)."""
    db = context.pool
    live = await records.live(db, *records.MEMORY_STATES)
    left = await records.pool(db)
    workvms = existing(context)
    idle = [] if workvms is None else await workvms.idle(jobs=False)  # no guest call per heartbeat
    return Usage(
        vms=len(live) + len(left),
        memory_mib=await records.memory_in_use(db),
        yielding_vms=len(idle),
        yielding_mib=sum(vm.memory_mib for vm in idle),
        disk_starting_gib=await records.disk_starting(db),
        keys=records.memory_keys(live, left),
    )


async def reclaim(context: Any, need_mib: int) -> int:
    """Give `need_mib` of RAM back to a workgroup VM (stopped work VMs keep their disks); returns the MiB given back."""
    workvms = existing(context)
    return 0 if workvms is None else await workvms.give_way(need_mib)


async def figures(context: Any) -> dict[str, int]:
    """The work VMs' disk figures of the heartbeat's capacity (`WorkVms.disk_figures`, WORK-DISK.md); none before the
    work VMs of this process exist."""
    workvms = existing(context)
    return {} if workvms is None else await workvms.disk_figures()


USAGE = usage
RECLAIM = reclaim
FIGURES = figures
