"""The work VMs in the device's capacity (ADR-075 section 2, `<area>/capacity.py:USAGE` and `RECLAIM`).

A work VM (docs/platform/spec/13-work-vm.md) holds host memory like a workgroup VM: the live work VMs that hold their
RAM (`records.MEMORY_STATES`) and the warm pool entries count against the VM budget and are reported as
`work_vms_running`. What is speculative or idle gives way (05-runner.md section 3.8): the warm pool entries and the idle
task and session VMs (`WorkVms.idle`) are reported as *yielding* (they hold no room another VM needs, a workgroup VM
gets their room at once; before ADR-364 only the pool did, so 18 idle work VMs held the room of a busy host), and
`RECLAIM` gives a workgroup VM the room of the pool and of the idle VMs (`WorkVms.give_way`). A work VM with running
work keeps its RAM - running work is never ended - so it counts as held. The pool entries that still boot are reported
as *settling* (`records.settling_mib`): the room of a measured host is cut by them, because their guests have not
touched their memory yet; the VMs started for a request settle in the device's admission (`Admission.settling_mib`,
ADR-364 addendum of 2026-12-15).

The work VMs and pool entries being started are the area's `disk_starting_gib`, each charged as every start
(`vm.diskfit.start_gib`): the measured free space does not show their disks yet, so the workgroup VMs' last check takes
them off (`vm.pool.Pool.disk_room_mib`, ADR-2928).
"""

from __future__ import annotations

from typing import Any

from agent_runner import vm_size
from agent_runner.vm.capacity import Usage
from agent_runner.workvm import records
from agent_runner.workvm.manager import POOL_CPUS, WorkVms
from agent_runner.workvm.service import existing


def _vm_class(context: Any) -> str:
    """The class of the device (`Config.vm_class`): the disk of a pool entry; `M6` for a context without a config."""
    config = getattr(context, "config", None)
    return str(getattr(config, "vm_class", vm_size.DEFAULT_CLASS))


async def usage(context: Any) -> Usage:
    """VM count and memory of the work VMs and of the warm pool, and the part that yields: the pool and the idle task
    and session VMs (`WorkVms.idle`), which `RECLAIM` stops at once when another VM needs the room (ADR-364)."""
    db = context.pool
    live = await records.live(db, *records.MEMORY_STATES)
    pooled = await records.pool(db)
    workvms = existing(context)
    idle = [] if workvms is None else await workvms.idle(jobs=False)  # no guest call per heartbeat
    return Usage(
        vms=len(live) + len(pooled),
        memory_mib=await records.memory_in_use(db),
        yielding_vms=len(pooled) + len(idle),
        yielding_mib=sum(entry.memory_mib for entry in pooled) + sum(vm.memory_mib for vm in idle),
        disk_starting_gib=await records.disk_starting(db, _pool_gib(context, workvms)),
        settling_mib=records.settling_mib(pooled),
        keys=records.memory_keys(live, pooled),
    )


def _pool_gib(context: Any, workvms: WorkVms | None) -> int:
    """The disk of a pool entry: a pool clone of the current image's base (`WorkVms.pool_gib`), else (no work VMs in
    this process yet) the disk of the pool's cores."""
    return vm_size.disk_gib(POOL_CPUS, _vm_class(context)) if workvms is None else workvms.pool_gib


async def reclaim(context: Any, need_mib: int) -> int:
    """Give `need_mib` of RAM back to a workgroup VM (an idle work VM is deleted); returns the MiB given back."""
    workvms = existing(context)
    return 0 if workvms is None else await workvms.give_way(need_mib)


async def figures(context: Any) -> dict[str, int]:
    """The work VMs' disk figures of the heartbeat's capacity (`WorkVms.disk_figures`, WORK-DISK.md) and the stopped
    work VMs with the bytes they hold (`WorkVms.stopped_figures`, WORKVM-DELETED.md), the latter also while the free
    space is not known; none before the work VMs of this process exist."""
    workvms = existing(context)
    return {} if workvms is None else {**await workvms.disk_figures(), **await workvms.stopped_figures()}


USAGE = usage
RECLAIM = reclaim
FIGURES = figures
