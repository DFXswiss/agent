"""Room for one more task on a running workgroup VM, measured on the VM (05-runner.md section 3.3.1).

No fixed number of sessions per VM (decision of the client, 2026-11-26; the former `SESSIONS_PER_VM` is gone,
ADR-075 addendum 2). Before a **new task** is placed on a running VM, the runner measures that VM (HOT-32), read from
its guest (`GET /v1/metrics`, the same answer the monitoring samples, 08-monitoring.md section 2; 2 s). The new task
fits while one more task as large as the largest task on the VM now - its main session **and its subagents**
together, measured - still fits; that keeps the room the tasks already there need for their subagents (a new subagent
starts on its parent's VM while it has room, else on another VM of the workgroup, ADR-075 addendum 9; no subagent is
ever refused for room, `subagents.limits`):

- RAM: `MemAvailable` of the VM (`mem_total_bytes - mem_used_bytes`) less what the largest task uses now (the sum of
  `memory.current` of its sessions that have not ended; sessions grouped by their task, `tasks`) still leaves
  the reserve of the VM's RAM for the guest itself (`metrics.memory.reserve_mib`, 10 %). A VM without a measured
  session needs only that share.
- CPU: the VM's 1-minute load plus the share of the largest task (the load per open session times its sessions - the
  guest reports no CPU rate per session, so the load is shared evenly), per vCPU of the VM's **own** vCPUs
  (`runner.vm.cpus`), at most `VM_LOAD_MAX_PERCENT` (default 85 %). The finding of 2026-11-27 - 11 sessions, load 4.3
  on 4 vCPUs (108 % already before) - is full.
- Sessions placed but not started yet: the placement names the VM of a session (`records.assign_session`) before the
  workgroup lock is released, long before its guest starts and reports it. Every session of `tasks` the guest does
  not report yet holds one more largest task - at least `PENDING_MIB` and a load of `PENDING_LOAD` - off the RAM and
  the load above, so a burst of new tasks of one workgroup does not land in one VM before any of them is measured
  (`pending=` in the log).
- Disk (ADR-539): the free space of the guest's root file system (`disk_total_bytes - disk_used_bytes`, which every
  guest reports; the free blocks including the 5 % ext4 keeps for root) is at least `VM_DISK_FREE_MIN_MIB`. On
  2026-12-03 a VM whose disk was full kept getting new sessions, and each failed `sandbox_failed` at once (102 in a few
  hours). A VM below it has no room whatever its RAM and load (`Room.disk_low`; the placement passes it over as
  `disk`, and a working session of the task ties no new session to it, `lifecycle._stays`); it takes sessions again
  once its guest freed space (`agent_guest.sessions` removes ended sessions whose final state the host holds, by disk
  pressure first), because the room is measured anew before every placement.

So the number of tasks a VM takes follows its fixed small size and what its tasks really use. A VM does not grow
(ADR-075 addendum 3); when no running VM has room, the order of `lifecycle` goes on - a stopped VM of the workgroup,
then a further VM on a free slot of the device (05-runner.md section 3.8), else `capacity_exhausted` and the hub
places the next attempt (ADR-013, ADR-049).

A VM whose guest does not answer within `GUEST_TIMEOUT_S` is **not measured** (`Room.measured` False): for a new task
that is no room (HOT-32: "first look whether there is room") - a guest that cannot answer its own metrics in 2 s is
the overloaded VM of the finding. The judgement is logged:
`runner.vm.session_room vm_id= fits=yes|no|unknown available_mib= need_mib= load_pct= after_pct= disk_free_mib=
[disk=low] [pending=]`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.config import VM_DISK_FREE_MIN_MIB_DEFAULT
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.metrics import parsers, vmdisk
from agent_runner.metrics.memory import reserve_mib
from agent_runner.metrics.parsers import GuestMetrics, ProbeError
from agent_runner.vm.records import VmRow

MIB = 1024 * 1024

PENDING_MIB = 512
"""RAM reserved at least for a session placed on the VM that its guest does not report yet (a session of the DFX
workgroup VM used 350-510 MB, 2026-11-26)."""
PENDING_LOAD = 0.5
"""Load reserved at least for such a session (a starting agent; 11 sessions made a load of 4.3, 2026-11-27)."""
GUEST_TIMEOUT_S = 2.0
ENDED = frozenset({"stopped", "failed"})

TasksOf = Callable[[VmRow], Awaitable[Mapping[str, str]]]
"""The task of each session on a VM that has not ended (`records.session_tasks`)."""


@dataclass(frozen=True)
class Room:
    """The measured room of one running VM; `available_mib` None: not measured (its guest did not answer).
    `need_mib` is what the largest task uses, `load` the load per vCPU now, `after` with one more such task;
    `disk_free_mib` the free space of the guest's root file system and `disk_low` whether it is below the minimum
    (ADR-539), which alone makes the VM have no room."""

    fits: bool
    available_mib: int | None = None
    need_mib: int | None = None
    load: float | None = None
    after: float | None = None
    pending: int = 0
    disk_free_mib: int | None = None
    disk_low: bool = False

    @property
    def measured(self) -> bool:
        return self.available_mib is not None

    @property
    def result(self) -> str:
        """The room check's result for a VM without room (`agent_runner_vm_room_checks_total`, `passed_over=`):
        `unmeasured`, `disk` (below the free disk minimum, ADR-539) or `full` (RAM or load)."""
        if not self.measured:
            return "unmeasured"
        return "disk" if self.disk_low else "full"

    def fields(self) -> dict[str, str | int]:
        """Log fields of the judgement (`fits=unknown` without a measurement)."""
        if self.available_mib is None or self.need_mib is None or self.load is None:
            return {"fits": "unknown"}
        found: dict[str, str | int] = {
            "fits": "yes" if self.fits else "no",
            "available_mib": self.available_mib,
            "need_mib": self.need_mib,
            "load_pct": round(self.load * 100),
        }
        if self.after is not None:
            found["after_pct"] = round(self.after * 100)
        if self.disk_free_mib is not None:
            found["disk_free_mib"] = self.disk_free_mib
        if self.disk_low:
            found["disk"] = "low"
        if self.pending:
            found["pending"] = self.pending
        return found


UNMEASURED = Room(False)


def judge(
    metrics: GuestMetrics,
    cpus: int,
    load_max: float,
    tasks: Mapping[str, str] | None = None,
    *,
    disk_min_mib: int = VM_DISK_FREE_MIN_MIB_DEFAULT,
) -> Room:
    """Whether one more task as large as the largest task on the VM fits (module docstring); a session without a known
    task counts as a task of its own. A session placed on the VM that its guest does not report yet (`tasks` names
    it, the guest does not: still starting) uses nothing measurable yet; it is reserved as one more largest task, at
    least `PENDING_MIB` and `PENDING_LOAD` (`pending`). A root file system with less than `disk_min_mib` free is no
    room (`disk_low`, ADR-539)."""
    total, used = metrics.vm["mem_total_bytes"], metrics.vm["mem_used_bytes"]
    known = tasks or {}
    memory: dict[str, int] = {}
    count: dict[str, int] = {}
    for session in metrics.sessions:
        if session.state in ENDED:
            continue
        task = known.get(session.session_id, session.session_id)
        memory[task] = memory.get(task, 0) + (session.values.get("mem_current_bytes") or 0)
        count[task] = count.get(task, 0) + 1
    reported = {session.session_id for session in metrics.sessions}
    pending = sum(1 for session_id in known if session_id not in reported)
    largest = max(memory, key=lambda task: (memory[task], count[task]), default=None)
    need = 0 if largest is None else memory[largest]
    share = 0.0 if largest is None else metrics.load1 / sum(count.values()) * count[largest]
    held = pending * max(need, PENDING_MIB * MIB)
    held_load = pending * max(share, PENDING_LOAD)
    available = max(total - used - held, 0)
    vcpus = max(cpus, 1)
    load, after = (metrics.load1 + held_load) / vcpus, (metrics.load1 + held_load + share) / vcpus
    disk = vmdisk.judge(metrics.vm, disk_min_mib)
    fits = available - need >= reserve_mib(total // MIB) * MIB and after <= load_max and not disk.low
    return Room(fits, available // MIB, need // MIB, load, after, pending, disk.free_bytes // MIB, disk.low)


async def measure(client_for: Callable[[VmRow], Awaitable[Any]], row: VmRow) -> GuestMetrics | None:
    """The guest's checked `GET /v1/metrics` (2 s); None on any failure."""
    try:
        client = await client_for(row)
    except (RunnerError, OSError):
        return None
    try:
        return parsers.parse_guest_metrics(await asyncio.wait_for(client.metrics(), GUEST_TIMEOUT_S))
    except (GuestError, TimeoutError, ProbeError):
        return None
    finally:
        await client.aclose()


def checker(
    env: Any, *, load_max: float, tasks_of: TasksOf, disk_min_mib: int
) -> Callable[[VmRow], Coroutine[Any, Any, Room]]:
    """`VmEnv.session_room` of the daemon: measure the VM, judge it with its own vCPUs, the tasks of its sessions and
    the free disk minimum `VM_DISK_FREE_MIN_MIB` (required: the daemon always passes its setting), log the
    judgement."""

    async def session_room(row: VmRow) -> Room:
        metrics = await measure(env.client, row)
        room = (
            UNMEASURED
            if metrics is None
            else judge(metrics, row.cpus, load_max, await tasks_of(row), disk_min_mib=disk_min_mib)
        )
        env.log("vm.session_room", {"vm_id": row.id, **room.fields()})
        return room

    return session_room
