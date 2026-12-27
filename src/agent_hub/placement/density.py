"""The hub's order of the running session VMs of a device by a soft target of open sessions (ADR-1872, 05-runner.md
section 3.3.3).

The hub decides it (rule E-76, ADR-820: a device decides nothing) and names it in the device state as
`session_vm_order`: per workgroup of the device, `order` - the running VMs of a package with a target in the order the
runner takes them for a new session - and `withheld` - the VMs the runner passes over for a new session. The runner
carries it out and keeps every gate it has: it measures each VM before it takes it (`agent_runner.vm.room`), and a VM
the hub names no order for keeps its place after the named ones, by ID.

The inputs are what the hub stores already, read for the whole device in one statement (`STATEMENT`): the running VMs
of the device (`hub.vm`), their occupying sessions (`hub.session` through the index `session_vm_occupying`) and the
newest sample of each VM and of each of its sessions with its figures (`hub.metric_latest` by its primary key). No
guest is asked anything for it.

Only a package with a target takes part (`OPEN_TARGETS`): 12 open sessions for 4 cores and 8 GiB, from 21 days of
8474 session assignments on 146 such VMs (2026-11-29 to 2026-12-19, ADR-1872). The target is no limit: no session is
refused and no VM is started for the count alone, and the hub's own fit of a device (`agent_hub.scheduler.core`)
counts no open sessions against it.

1. **Open sessions** (`VmFacts.open`): the occupying sessions of the VM (`OCCUPYING`: neither ended nor suspended),
   each main session and each subagent on its own, a starting or resuming one once.
2. **Crowded** (`crowded`), from the VM's newest sample when it is at most `FRESH_SECONDS` old:
   - `pressure`: its kernel reports memory pressure (`some avg60` above 0.1 % or any `full avg60`);
   - `full`: less than the reserve stays available after one more largest task;
   - `heavy`: `HEAVY_PLAN` or more of its sessions use `HEAVY_SESSION_MIB` or more, and less than one more largest
     task stays above the reserve after one more largest task - whatever its CPU;
   - `dense`: at or above the target, less than `CROWD_STEP_MIB` per open session from the target on stays above the
     reserve after one more largest task (13 open: 128 MiB, 16: 320 MiB, 20: 576 MiB);
   - `load`: at or above the target, its load per vCPU after one more session's share exceeds `SOFT_LOAD`;
   - `unmeasured`: at or above the target without a fresh sample (fail safe; below the target the runner's own
     measurement before the placement decides as before).
   The reserve is the runner's placement reserve, the larger of 25 % of the VM's RAM and 2 GiB, raised only by a larger
   reserve a sample names (`VmFacts.floor_mib`); the `mem_reserve_bytes` of a sample is the monitoring light's 10 %
   (about 793 MiB) and never lowers it.
3. **Order** (`decide`): the VMs that are not crowded, below the target the fullest first (one VM is filled toward the
   target before another one is opened), then at or above it the least full first; ties by VM ID.
4. **Last or withheld**: a VM crowded only by the target (`MILD`: `dense`, `load`) follows the others in the order -
   a running VM with room is taken before a cold start. A VM under real pressure or full of heavy work (`pressure`,
   `full`, `heavy`, `unmeasured`) is withheld while the device can start a VM without stopping another one (`new_vm`,
   `can_start_vm`: its free RAM, CPU and disk hold one more VM of this package, by the judgement of the scheduler's
   `Candidate`, or a pool VM of its cores is ready), so a stopped or new VM is started earlier; else it follows the
   others. The VM the hub reserved for the workgroup's own waiting sessions is the one asked about, so it takes no room
   from it. The runner takes a withheld VM, in this order and through its room check, when no stopped or new VM can be
   had, and stops no VM of another workgroup for its room while one is there - so the target never refuses a session and
   never evicts one. Within each group the VM with the most room above its reserve comes first.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from agent_hub import vm_size
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Candidate, Capacity, Load
from agent_hub.scheduler.occupancy import OCCUPYING, cores

FIELD = "session_vm_order"
OPEN_TARGETS: Mapping[tuple[int, int], int] = {(4, 8192): 12}
"""Open sessions per running session VM by its package (cores, MiB of RAM): only a measured package has a target."""
MIB = 1024 * 1024
FRESH_SECONDS = STALE_SECONDS
"""A VM or session sample counts while it is at most this old: the monitoring's own bound of a fresh sample
(`agent_hub.monitoring.read.STALE_SECONDS`, 60 s, four samples of 15 s), which `agent_hub.capacity.room` reads as
fresh as well - no window of its own."""
RESERVE_MIB = 2048
RESERVE_FRACTION = 0.25
"""The placement's reserve, as the runner's room check keeps it (`agent_runner.vm.room.reserve_bytes`): the floor of
every judgement here (`VmFacts.floor_mib`), whatever reserve a sample names."""
PRESSURE_SOME = 0.1
"""`some avg60` of the VM's memory pressure (percent) above which it is crowded, as the runner's room check refuses."""
CROWD_STEP_MIB = 64
"""Room above the reserve a VM at or above the target keeps per open session from the target on, after one more
largest task (`dense`). 13-14 open had 3.36 GiB available in the median, 15-16 had 3.05 GiB, 17-22 had 2.60 GiB, with a
largest task of 300-450 MiB: 16 open keep about 675 MiB above the reserve (320 asked), 17-22 open about 200 MiB
(384-704 asked)."""
HEAVY_SESSION_MIB = 400
"""A session that uses this much or more counts as heavy: working sessions used 274 MiB in the median and 400-450 MiB
when heavy, idle ones 219 MiB."""
HEAVY_PLAN = 8
"""From this many heavy sessions on a VM it keeps room for one of them to grow (`heavy`): plan with 8 to 10."""
SOFT_LOAD = 0.70
"""Load per vCPU after one more session's share above which a VM at or above the target is crowded (`load`); the
runner's gate stays at `VM_LOAD_MAX_PERCENT`."""
MILD = frozenset({"dense", "load"})
"""Crowded only by the soft target (module docstring, point 4): such a VM is named last in the order - a running VM
with room before a cold start. Every other reason (`pressure`, `full`, `heavy`, `unmeasured`) is real resource
pressure or a heavy workload: the VM is withheld, so a new VM is started earlier."""

_PACKAGES = " OR ".join(f"(v.cpus = {cpus} AND v.memory_mib = {memory})" for cpus, memory in sorted(OPEN_TARGETS))
_OCCUPYING_SQL = ", ".join(f"'{state}'" for state in OCCUPYING)
STATEMENT = (
    "SELECT v.id, v.wg_id::text, v.cpus, v.memory_mib,"
    " (SELECT count(*) FROM hub.session s WHERE s.vm_id = v.id AND s.vm_id IS NOT NULL"
    f" AND s.state IN ({_OCCUPYING_SQL})),"
    " l.ts, l.guest_mem_available_bytes, l.mem_reserve_bytes, l.load1, l.mem_psi_some_avg60, l.mem_psi_full_avg60,"
    " t.largest, t.heavy"
    " FROM hub.vm v"
    " LEFT JOIN hub.metric_latest l ON l.entity_kind = 'vm' AND l.entity_id = v.id AND l.ts > %(fresh)s"
    " LEFT JOIN LATERAL (SELECT max(k.used) AS largest, sum(k.heavy) AS heavy FROM ("
    "  SELECT sum(sl.mem_used_bytes) AS used, count(*) FILTER (WHERE sl.mem_used_bytes >= %(heavy)s) AS heavy"
    "  FROM hub.session s"
    "  JOIN hub.metric_latest sl ON sl.entity_kind = 'session' AND sl.entity_id = s.id::text AND sl.ts > %(fresh)s"
    f"  WHERE s.vm_id = v.id AND s.vm_id IS NOT NULL AND s.state IN ({_OCCUPYING_SQL}) GROUP BY s.task_id) k) t ON true"
    f" WHERE v.device_id = %(device)s AND v.state = 'running' AND v.wg_id IS NOT NULL AND ({_PACKAGES})"
    " ORDER BY v.id"
)
"""The running VMs of a package with a target on the device with their facts (module docstring), in one statement:
the VMs by `vm_device`, the counts by `session_vm_occupying`, the newest sample of each VM and session with its figures
by the primary key of `metric_latest` (`agent_hub.outbox.handlers_metrics.LATEST_VALUES`), never a raw sample of
`metric_sample`: the raw rows lie each on a page of its own, and reading them cost the first device state after a cold
cache one page per session (V1, migration `20261223013000_metric_latest_values`). A task's sessions are summed to its
use (main session and subagents together)."""


@dataclass(frozen=True)
class VmFacts:
    """What the hub knows of one running session VM (module docstring); the memory figures in MiB, None without a fresh
    sample."""

    vm_id: str
    wg_id: str
    cpus: int
    memory_mib: int
    open: int
    available_mib: int | None = None
    reserve_mib: int | None = None
    largest_mib: int = 0
    heavy: int = 0
    load1: float | None = None
    pressure_some: float | None = None
    pressure_full: float | None = None

    @property
    def target(self) -> int | None:
        return OPEN_TARGETS.get((self.cpus, self.memory_mib))

    @property
    def floor_mib(self) -> int:
        """The reserve that stays after one more largest task: the larger of `RESERVE_MIB`, `RESERVE_FRACTION` of the
        VM's RAM and a larger reserve the VM's sample names. The reserve of a sample (`mem_reserve_bytes`) is the
        monitoring light's, `VM_FREE_FRACTION` 10 % (`agent_runner.metrics.memory`, about 793 MiB of a 4-core guest):
        it can only raise the floor, never lower it below the placement's reserve."""
        return max(RESERVE_MIB, int(self.memory_mib * RESERVE_FRACTION), self.reserve_mib or 0)

    @property
    def spare_mib(self) -> int | None:
        """What stays available above `floor_mib` after one more largest task; None without a fresh sample."""
        if self.available_mib is None:
            return None
        return self.available_mib - self.largest_mib - self.floor_mib


def crowded(vm: VmFacts) -> str | None:
    """Why the VM is crowded (module docstring, point 2), None when it is not or has no target."""
    target = vm.target
    if target is None:
        return None
    spare = vm.spare_mib
    above = vm.open >= target
    if spare is None:
        return "unmeasured" if above else None
    after = None if vm.load1 is None or vm.open == 0 else (vm.load1 + vm.load1 / vm.open) / max(vm.cpus, 1)
    reasons = (
        ("pressure", (vm.pressure_some or 0.0) > PRESSURE_SOME or (vm.pressure_full or 0.0) > 0),
        ("full", spare < 0),
        ("heavy", vm.heavy >= HEAVY_PLAN and spare < vm.largest_mib),
        ("dense", above and spare < (vm.open + 1 - target) * CROWD_STEP_MIB),
        ("load", above and after is not None and after > SOFT_LOAD),
    )
    return next((reason for reason, holds in reasons if holds), None)


def decide(vms: Iterable[VmFacts], *, new_vm: bool) -> dict[str, dict[str, list[str]]]:
    """The order and the withheld VMs per workgroup (module docstring, points 3 and 4); `new_vm`: the device can start
    a VM without stopping another one."""
    by_wg: dict[str, list[VmFacts]] = {}
    for vm in vms:
        if vm.target is not None:
            by_wg.setdefault(vm.wg_id, []).append(vm)
    found: dict[str, dict[str, list[str]]] = {}
    for wg_id, listed in sorted(by_wg.items()):
        reasons = {vm.vm_id: crowded(vm) for vm in listed}

        def key(vm: VmFacts) -> tuple[int, int, str]:
            target = vm.target or 0
            return (0, -vm.open, vm.vm_id) if vm.open < target else (1, vm.open, vm.vm_id)

        def roomiest(vms: Iterable[VmFacts]) -> list[str]:
            ranked = sorted(vms, key=lambda vm: (vm.spare_mib is None, -(vm.spare_mib or 0), vm.vm_id))
            return [vm.vm_id for vm in ranked]

        order = [vm.vm_id for vm in sorted((vm for vm in listed if reasons[vm.vm_id] is None), key=key)]
        mild = roomiest(vm for vm in listed if reasons[vm.vm_id] in MILD)
        held = roomiest(vm for vm in listed if reasons[vm.vm_id] not in MILD and reasons[vm.vm_id] is not None)
        if new_vm:
            found[wg_id] = {"order": order + mild, "withheld": held}
        else:
            found[wg_id] = {"order": order + mild + held, "withheld": []}
    return found


LOAD = (
    "SELECT d.load_score, d.load_measured_at,"
    " (SELECT l.cpu_use_pct FROM hub.device_load l WHERE l.device_id = d.id AND l.measured_at = d.load_measured_at)"
    " FROM hub.device d WHERE d.id = %s"
)
"""The device's newest load measurement with its CPU use: two probes of a primary key (as the placement reads it,
`agent_hub.scheduler.load.candidates`)."""


def pool_serves(capacity: Capacity, cpus: int) -> bool:
    """A ready pool VM has the cores of the session VM asked for: a placement takes one of these cores only, another
    size is cloned (`agent_runner.vm.pool.Pool.take`, 05-runner.md section 3.2). A device that does not name the cores
    of its pool (`vm_pool_cpus`, contracts/changes/DISK-MEASURED.md) is judged by its free resources."""
    return capacity.pool_ready > 0 and capacity.optional.get("vm_pool_cpus") == cpus


def can_start_vm(device: Candidate) -> bool:
    """Whether the device can start one more session VM (`Candidate.session_cpus`, `session_memory_mib`,
    `session_disk_mib`) without stopping another one: a pool VM of its cores is ready (`pool_serves`), or its free CPU,
    RAM and disk hold it by the same judgement as a placement (`Candidate.fit`). Then a crowded VM is withheld rather
    than taken (module docstring, point 4). A device that does not report its free RAM is not known to have room."""
    if pool_serves(device.capacity, device.session_cpus):
        return True
    if device.capacity.measured_ram_mib is None:
        return False
    return not (
        device.cpu_short(device.session_cpus) or device.memory_short(device.session_memory_mib) or device.disk_short()
    )


def room(
    connection: Any,
    device_id: object,
    now: datetime,
    capacity: Capacity,
    *,
    vm_class: str | None,
    package: tuple[int, int],
) -> Candidate:
    """The device as the scheduler judges it for one more VM of `package` (cores, MiB of RAM): its stored `capacity`,
    its newest load while it is fresh, and what the hub promised there since its last measurement
    (`diskroom.reservations`)."""
    key = str(device_id)
    row = connection.execute(LOAD, (device_id,)).fetchone()
    load = None
    if row is not None and row[0] is not None and row[1] is not None:
        load = Load(score=int(row[0]), measured_at=row[1], cpu_use_pct=None if row[2] is None else int(row[2]))
    cpus, memory_mib = package
    return Candidate(
        device_id=key,
        online=True,
        capacity=capacity,
        load=load if load is not None and load.fresh(now) else None,
        cores=cores(capacity.optional),
        session_cpus=cpus,
        session_memory_mib=memory_mib,
        session_disk_mib=vm_size.disk_gib(cpus, str(vm_class)) * 1024 if vm_class in vm_size.CLASSES else 0,
        reserved=diskroom.reservations(connection, [key], now).get(key, diskroom.NONE),
    )


def facts(connection: Any, device_id: object, now: datetime) -> list[VmFacts]:
    """The running VMs of a package with a target on the device with their facts, in one statement (`STATEMENT`)."""
    rows = connection.execute(
        STATEMENT,
        {"device": device_id, "fresh": now - timedelta(seconds=FRESH_SECONDS), "heavy": HEAVY_SESSION_MIB * MIB},
    ).fetchall()
    found: list[VmFacts] = []
    for row in rows:
        vm_id, wg_id, cpus, memory, open_, ts, available, reserve, load1, some, full, largest, heavy = row
        measured = ts is not None and available is not None
        found.append(
            VmFacts(
                vm_id=str(vm_id),
                wg_id=str(wg_id),
                cpus=int(cpus),
                memory_mib=int(memory),
                open=int(open_),
                available_mib=int(available) // MIB if measured else None,
                reserve_mib=int(reserve) // MIB if measured and reserve is not None else None,
                largest_mib=int(largest or 0) // MIB,
                heavy=int(heavy or 0),
                load1=None if load1 is None else float(load1),
                pressure_some=None if some is None else float(some),
                pressure_full=None if full is None else float(full),
            )
        )
    return found


def section(
    connection: Any, device_id: object, now: datetime, capacity: Mapping[str, Any] | None, vm_class: str | None
) -> dict[str, Any]:
    """`session_vm_order` of the device state (module docstring): by workgroup, only for workgroups with running VMs of
    a package with a target on the device; empty without one. The device's room (`room`: two statements more,
    three while the switch `central_images` is on) is read only while a VM is under real pressure and no pool VM of
    its cores is ready: nothing else depends on it. It is judged per workgroup without the VM its own waiting sessions
    reserve (`Reserved.without_pending`): that is the VM they would start."""
    vms = facts(connection, device_id, now)
    held = [vm for vm in vms if crowded(vm) not in (None, *MILD)]
    starts = {vm.wg_id for vm in held}
    stored = Capacity.of(capacity)
    package = max(((vm.cpus, vm.memory_mib) for vm in held), default=(0, 0))
    if held and not pool_serves(stored, package[0]):
        device = room(connection, device_id, now, stored, vm_class=vm_class, package=package)
        starts = {wg for wg in starts if can_start_vm(replace(device, reserved=device.reserved.without_pending(wg)))}
    decided = decide((vm for vm in vms if vm.wg_id in starts), new_vm=True)
    decided |= decide((vm for vm in vms if vm.wg_id not in starts), new_vm=False)
    return dict(sorted(decided.items()))
