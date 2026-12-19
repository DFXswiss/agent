"""Room for one more task on a running workgroup VM, measured on the VM (05-runner.md section 3.3.1).

No fixed number of sessions per VM (decision of the client, 2026-11-26; the former `SESSIONS_PER_VM` is gone,
ADR-075 addendum 2). Before a **new task** is placed on a running VM, the runner measures that VM (HOT-32), read from
its guest (`GET /v1/metrics`, the same answer the monitoring samples, 08-monitoring.md section 2; 2 s). The new task
fits while one more task as large as the largest task on the VM now - its main session **and its subagents**
together, measured - still fits; that keeps the room the tasks already there need for their subagents (a new subagent
starts on its parent's VM while it has room, else on another VM of the workgroup, ADR-075 addendum 9; no subagent is
ever refused for room, `subagents.limits`, and none starts on a VM without its reserve, ADR-364 addendum 1):

- RAM: `MemAvailable` of the VM (`mem_total_bytes - mem_used_bytes`) less what the largest task uses now (the sum of
  `memory.current` of its sessions that have not ended; sessions grouped by their task, `tasks`) still leaves the
  **reserve** (ADR-364 addendum 1): the larger of `RESERVE_FRACTION` (25 %) of the VM's RAM and `RESERVE_MIB`
  (2 GiB). A VM without a measured session needs only the reserve. The owner (2026-12-01): "vm dürfen nicht am
  anschlag laufen sondern müssen immer reserve frei haben".
- Pressure: a VM whose kernel reports memory pressure (`/proc/pressure/memory`, `some avg60` above
  `PRESSURE_SOME_THRESHOLD` or any `full avg60`) has no room, whatever its numbers say: its tasks already wait for
  memory. A new task also finds no room on a VM that uses more than `SWAP_USED_MIB` of its swap (zram, ADR-364
  addendum 1 point 4): reclaim in the background moves cold pages there without stalls, so `MemAvailable` rises while
  part of the work sits in swap - swap is a net, not room. Those pages stay until their process ends, so swap bars new
  tasks only, not a resume and not the light of the monitoring. A guest that sends no pressure or swap values (an
  older one), or only part of the four PSI values, is judged by the memory alone.
- CPU: the VM's 1-minute load plus the share of the largest task (the load per open session times its sessions - the
  guest reports no CPU rate per session, so the load is shared evenly), per vCPU of the VM's **own** vCPUs
  (`runner.vm.cpus`), at most `VM_LOAD_MAX_PERCENT` (default 85 %). The finding of 2026-11-27 - 11 sessions, load 4.3
  on 4 vCPUs (108 % already before) - is full.
- Sessions placed but not started yet: the placement names the VM of a session (`records.assign_session`) before the
  workgroup lock is released, long before its guest starts and reports it. Every session of `tasks` the guest does
  not report yet holds one more largest task - at least `PENDING_MIB` and a load of `PENDING_LOAD` - off the RAM and
  the load above, so a burst of new tasks of one workgroup does not land in one VM before any of them is measured
  (`pending=` in the log). So does a session the guest reports while it still starts (`STARTING`) below `PENDING_MIB`
  (its agent has not loaded yet), and every resume placed on the VM that its guest does not run yet (`held`,
  `VmEnv.held`: a resume keeps its row's VM until its guest took it; at most `HOLD_S`) - ADR-364 addendum 1: no burst
  of starts or resumes takes a VM below its reserve before any of them is measured.
- Disk (ADR-539): the free space of the guest's root file system (`disk_total_bytes - disk_used_bytes`, which every
  guest reports; the free blocks including the 5 % ext4 keeps for root) is at least `VM_DISK_FREE_MIN_MIB`. On
  2026-12-03 a VM whose disk was full kept getting new sessions, and each failed `sandbox_failed` at once (102 in a few
  hours). A VM below it has no room whatever its RAM and load (`Room.disk_low`; the placement passes it over as
  `disk`, and a working session of the task ties no new session to it, `lifecycle._stays`); it takes sessions again
  once its guest freed space (`agent_guest.sessions` removes ended sessions whose final state the host holds, by disk
  pressure first), because the room is measured anew before every placement.

So the number of tasks a VM takes follows its size and what its tasks really use. A running VM does not grow (its
memory is fixed when it boots, the balloon is not exposed: ADR-075 addendum 3); when no running VM has room, the order
of `lifecycle` goes on - a stopped VM of the workgroup, then a new VM within the device's admission (05-runner.md
section 3.8, ADR-364), else `capacity_exhausted` and the hub places the next attempt (ADR-013, ADR-049). The same rule
holds for a new subagent: it gets its parent's VM only while that VM keeps its reserve, else another VM of the
workgroup (`lifecycle`). A resume tied to its VM (its task is there) needs room for itself only - `PENDING_MIB`
above the reserve and no pressure (`Room.takes_resume`) -, else it waits for room (`vm_full`).

The values come from the memory inside the VM that the guest reports (`GuestMetrics.memory`,
`agent_runner.metrics.memory.VmMemory`: `MemAvailable`, PSI, swap). The light of the monitoring (`metrics.memory`,
its reserve `reserve_mib`, 10 % of the RAM) is a separate, lower line: it shows when a VM ran short after its tasks
grew, while the placement keeps the larger reserve above so that no new task takes a VM there (open question to the
owner whether both use one reserve).

A VM whose guest does not answer within `GUEST_TIMEOUT_S` is **not measured** (`Room.measured` False): for a new task
that is no room (HOT-32: "first look whether there is room") - a guest that cannot answer its own metrics in 2 s is
the overloaded VM of the finding. The judgement is logged:
`runner.vm.session_room vm_id= fits=yes|no|unknown available_mib= need_mib= reserve_mib= load_pct= after_pct=
disk_free_mib= [disk=low] [pressure_pct=] [pending=]`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.config import VM_DISK_FREE_MIN_MIB_DEFAULT
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.metrics import parsers, vmdisk
from agent_runner.metrics.parsers import GuestMetrics, ProbeError
from agent_runner.vm.records import VmRow

MIB = 1024 * 1024
RESERVE_FRACTION = 0.25
"""Share of the VM's RAM that stays available after a placement (ADR-364 addendum 1)."""
RESERVE_MIB = 2048
"""Available memory that stays at least after a placement. Measured 2026-12-01: the VM that ran into pressure took
its last sessions at 1839-2983 MiB available with a largest task of about 1 GiB, leaving 0.9-2.0 GiB; it showed
pressure (`some avg60` 0.13 %) at 1.0 GiB available (12 % of 7.7 GiB), while two VMs at 63-65 % showed none. 2 GiB
holds two more tasks of that size growing (subagents, a build) before the VM gets there."""
PRESSURE_SOME_THRESHOLD = 0.1
"""`some avg60` of `/proc/pressure/memory` (percent) above which a VM takes no new session: a VM with room shows 0.00;
the VM at the limit of 2026-12-01 showed 0.13."""
SWAP_USED_MIB = 256
"""Swap in use (zram) above which a VM takes no new session (`pressured`): a little stays from an earlier peak, more
means part of the work of the VM sits in swap."""
PENDING_MIB = 512
"""RAM reserved at least for a session placed on the VM that its guest does not report yet (a session of the DFX
workgroup VM used 350-510 MB, 2026-11-26)."""
PENDING_LOAD = 0.5
"""Load reserved at least for such a session (a starting agent; 11 sessions made a load of 4.3, 2026-11-27)."""
HOLD_S = 300.0
"""The longest a placed resume holds room on its VM before its guest reports it (`held`): a resume takes seconds to
a minute; by then it runs (its memory is measured) or it failed."""
GUEST_TIMEOUT_S = 2.0
HEAVY_SESSION_MIB = 400
"""A session that uses this much or more counts as heavy (`Room.heavy`, `vm.density`): working sessions used 274 MiB
in the median and 400-450 MiB when heavy, idle ones 219 MiB (4-core VMs, 2026-11-29 to 2026-12-19)."""
ENDED = frozenset({"stopped", "failed"})
SUSPENDED = "suspended"
"""A session that is suspended holds no open place (`Room.open`); its room is held while it resumes (`held`)."""
STARTING = frozenset(
    {"requested", "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", "resuming"}
)
"""States in which a session's agent may not have loaded yet (`judge`: below `PENDING_MIB` it holds its room)."""

TasksOf = Callable[[VmRow], Awaitable[Mapping[str, str]]]
"""The task of each session on a VM that has not ended (`records.session_tasks`)."""


@dataclass(frozen=True)
class Room:
    """The measured room of one running VM; `available_mib` None: not measured (its guest did not answer).
    `need_mib` is what the largest task uses, `load` the load per vCPU now, `after` with one more such task,
    `reserve_mib` what stays available after it, `pressure` the VM's `some avg60` (None: not reported);
    `disk_free_mib` the free space of the guest's root file system and `disk_low` whether it is below the minimum
    (ADR-539), which alone makes the VM have no room."""

    fits: bool
    available_mib: int | None = None
    need_mib: int | None = None
    load: float | None = None
    after: float | None = None
    pending: int = 0
    reserve_mib: int | None = None
    pressure: float | None = None
    stalled: bool = False
    """The VM's kernel reports memory pressure (`stalls`): no session starts or resumes there."""
    disk_free_mib: int | None = None
    disk_low: bool = False
    open: int = field(default=0, compare=False)
    """The open sessions of the VM (`judge`): every session its guest reports that has neither ended nor been
    suspended - main sessions and subagents each on its own, a starting one included -, every session placed there
    that its guest does not report yet and every resume held there (`held`), each counted once. It orders and holds
    back by the hub's soft target only (`vm.density`), it is no gate."""
    heavy: int = field(default=0, compare=False)
    """The open sessions the guest reports that use `HEAVY_SESSION_MIB` or more each (`vm.density`)."""

    @property
    def measured(self) -> bool:
        return self.available_mib is not None

    def takes_resume(self) -> bool:
        """Whether a resume tied to this VM may start there (ADR-364 addendum 1 point 7): its task is on the VM already
        and counted in what is used, so it needs only room for itself (`PENDING_MIB`) above the reserve and no memory
        pressure - not room for a second task as large as the largest one there, which would count its own task twice
        (review of the addendum). Swap in use and the CPU do not hold it back: they bar new tasks. A disk below its
        minimum holds it back as well (ADR-539): its sandbox could not start there."""
        if self.available_mib is None or self.reserve_mib is None or self.stalled or self.disk_low:
            return False
        return self.available_mib - PENDING_MIB >= self.reserve_mib

    @property
    def result(self) -> str:
        """The room check's result for a VM without room (`agent_runner_vm_room_checks_total`, `passed_over=`):
        `unmeasured`, `disk` (below the free disk minimum, ADR-539) or `full` (RAM, load, memory pressure or swap)."""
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
        if self.reserve_mib is not None:
            found["reserve_mib"] = self.reserve_mib
        if self.after is not None:
            found["after_pct"] = round(self.after * 100)
        if self.pressure is not None:
            found["pressure_pct"] = f"{self.pressure:.2f}"
        if self.disk_free_mib is not None:
            found["disk_free_mib"] = self.disk_free_mib
        if self.disk_low:
            found["disk"] = "low"
        if self.pending:
            found["pending"] = self.pending
        return found


UNMEASURED = Room(False)


def reserve_bytes(total: int) -> int:
    """The memory that stays available in a VM of `total` bytes of RAM after a placement (module docstring)."""
    return max(int(total * RESERVE_FRACTION), RESERVE_MIB * MIB)


def psi(metrics: GuestMetrics) -> tuple[float, float] | None:
    """`(some avg60, full avg60)` of the VM's memory pressure when the guest sent all four PSI values; None otherwise -
    a partial set is no reading, as from a guest or kernel without PSI (module docstring)."""
    memory = metrics.memory
    if memory is None:
        return None
    values = (memory.psi_some_avg10, memory.psi_some_avg60, memory.psi_full_avg10, memory.psi_full_avg60)
    if any(value is None for value in values):
        return None
    return memory.psi_some_avg60 or 0.0, memory.psi_full_avg60 or 0.0


def stalls(metrics: GuestMetrics) -> bool:
    """Whether the VM's kernel reports memory pressure (`PRESSURE_SOME_THRESHOLD`, any `full`); False without values."""
    found = psi(metrics)
    if found is None:
        return False
    some, full = found
    return some > PRESSURE_SOME_THRESHOLD or full > 0


def swapping(metrics: GuestMetrics) -> bool:
    """Whether the VM uses more than `SWAP_USED_MIB` of its swap; False without the value. Cold pages stay in zram
    until their process ends, so this can last hours after a peak: it bars new tasks only, not resumes and not the
    light of the monitoring (review of ADR-364 addendum 1)."""
    used = None if metrics.memory is None else metrics.memory.swap_used_bytes
    return (used or 0) > SWAP_USED_MIB * MIB


def pressured(metrics: GuestMetrics) -> bool:
    """Whether a new task is barred whatever the numbers say: memory pressure (`stalls`) or swap in use (`swapping`)."""
    return stalls(metrics) or swapping(metrics)


def judge(
    metrics: GuestMetrics,
    cpus: int,
    load_max: float,
    tasks: Mapping[str, str] | None = None,
    held: int = 0,
    *,
    disk_min_mib: int = VM_DISK_FREE_MIN_MIB_DEFAULT,
) -> Room:
    """Whether one more task as large as the largest task on the VM fits (module docstring); a session without a known
    task counts as a task of its own. A session placed on the VM that its guest does not report yet (`tasks` names
    it, the guest does not: still starting) uses nothing measurable yet; it is reserved as one more largest task, at
    least `PENDING_MIB` and `PENDING_LOAD` (`pending`) - and so is each of the `held` resumes placed there that the
    guest does not run yet (`VmEnv.held`). A root file system with less than `disk_min_mib` free is no room
    (`disk_low`, ADR-539)."""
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
    # a session the guest reports while it still starts and below `PENDING_MIB` has not loaded its agent yet
    # (`sandbox_ready` comes before the agent's unit, review of ADR-364 addendum 1): it holds its room like an
    # unreported one
    loading = sum(
        1
        for session in metrics.sessions
        if session.state in STARTING and (session.values.get("mem_current_bytes") or 0) < PENDING_MIB * MIB
    )
    unreported = sum(1 for session_id in known if session_id not in reported)
    pending = unreported + loading + held
    # the open sessions (`Room.open`): a loading session is reported and counted once among them, not again as pending
    running = [session for session in metrics.sessions if session.state not in ENDED and session.state != SUSPENDED]
    heavy = sum(1 for session in running if (session.values.get("mem_current_bytes") or 0) >= HEAVY_SESSION_MIB * MIB)
    largest = max(memory, key=lambda task: (memory[task], count[task]), default=None)
    need = 0 if largest is None else memory[largest]
    share = 0.0 if largest is None else metrics.load1 / sum(count.values()) * count[largest]
    held_bytes = pending * max(need, PENDING_MIB * MIB)
    held_load = pending * max(share, PENDING_LOAD)
    available = max(total - used - held_bytes, 0)
    vcpus = max(cpus, 1)
    load, after = (metrics.load1 + held_load) / vcpus, (metrics.load1 + held_load + share) / vcpus
    reserve = reserve_bytes(total)
    disk = vmdisk.judge(metrics.vm, disk_min_mib)
    fits = available - need >= reserve and after <= load_max and not pressured(metrics) and not disk.low
    found = psi(metrics)
    pressure = None if found is None else found[0]
    return Room(
        fits,
        available // MIB,
        need // MIB,
        load,
        after,
        pending,
        reserve // MIB,
        pressure,
        stalls(metrics),
        disk_free_mib=disk.free_bytes // MIB,
        disk_low=disk.low,
        open=len(running) + unreported + held,
        heavy=heavy,
    )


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
        if metrics is None:
            room = UNMEASURED
        else:
            room = judge(
                metrics,
                row.cpus,
                load_max,
                await tasks_of(row),
                held(env, row.id, metrics),
                disk_min_mib=disk_min_mib,
            )
        env.log("vm.session_room", {"vm_id": row.id, **room.fields()})
        return room

    return session_room


def held(env: Any, vm_id: str, metrics: GuestMetrics) -> int:
    """The resumes placed on the VM that its guest does not run yet (`VmEnv.held`). A resume the guest reports in a
    state other than `suspended` is dropped - while it still starts and is small `judge` counts it as loading, after
    that its memory is measured -, and so is one older than `HOLD_S` (started or ended)."""
    found = env.held.get(vm_id)
    if not found:
        return 0
    running = {session.session_id for session in metrics.sessions if session.state != "suspended"}
    now = env.clock()
    for session_id in [sid for sid, since in found.items() if sid in running or now - since >= HOLD_S]:
        del found[session_id]
    if not found:
        del env.held[vm_id]
    return len(found)
