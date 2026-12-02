"""The work VMs in the device's capacity (ADR-075 section 2, `<area>/capacity.py:USAGE` and `RECLAIM`).

A work VM (docs/platform/spec/13-work-vm.md) holds host memory like a workgroup VM: the live work VMs that hold their
RAM (`records.MEMORY_STATES`) and the warm pool entries count against the VM budget and are reported as
`work_vms_running`. What is speculative or idle gives way (05-runner.md section 3.8): the warm pool entries and the idle
task and session VMs (`WorkVms.idle`) are reported as *yielding* (they hold no room another VM needs, a workgroup VM
gets their room at once; before ADR-364 only the pool did, so 18 idle work VMs held the room of a busy host), and
`RECLAIM` gives a workgroup VM the room of the pool and of the idle VMs (`WorkVms.give_way`). A work VM with running
work keeps its RAM - running work is never ended - so it counts as held.
"""

from __future__ import annotations

from typing import Any

from agent_runner.vm.capacity import Usage
from agent_runner.workvm import records
from agent_runner.workvm.manager import POOL_SIZE, SIZES
from agent_runner.workvm.service import existing


async def usage(context: Any) -> Usage:
    """VM count, memory and vCPUs of the work VMs and of the warm pool, and the part that yields: the pool and the idle
    task and session VMs (`WorkVms.idle`), which `RECLAIM` stops at once when another VM needs the room (ADR-364 and its
    addendum 1)."""
    db = context.pool
    live = await records.live(db, *records.MEMORY_STATES)
    pooled = await records.pool(db)
    workvms = existing(context)
    idle = [] if workvms is None else await workvms.idle(jobs=False)  # no guest call per heartbeat
    pool_cpus = SIZES[POOL_SIZE][0]
    return Usage(
        vms=len(live) + len(pooled),
        memory_mib=await records.memory_in_use(db),
        yielding_vms=len(pooled) + len(idle),
        yielding_mib=sum(entry.memory_mib for entry in pooled) + sum(vm.memory_mib for vm in idle),
        cpus=await records.cpus_in_use(db, pool_cpus),
        yielding_cpus=len(pooled) * pool_cpus + sum(vm.cpus for vm in idle),
    )


async def reclaim(context: Any, need_mib: int, need_cpus: int = 0) -> int:
    """Give `need_mib` of RAM and `need_cpus` vCPUs back to a workgroup VM (stopped work VMs keep their disks); returns
    the MiB given back."""
    workvms = existing(context)
    return 0 if workvms is None else await workvms.give_way(need_mib, need_cpus=need_cpus)


USAGE = usage
RECLAIM = reclaim
