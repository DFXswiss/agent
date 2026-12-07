"""The deterministic scheduler (03-api.md section 4.6.2, ADR-002, ADR-009, ADR-013, ADR-049, ADR-075).

`choose(candidates, pinned=…)` picks the device for a new session from the devices assigned to the workgroup (directly
or through the organization). For each candidate the hub knows the workgroup's live VMs on that device with their
occupying sessions (`Vm`) and the sessions of the workgroup placed there without a VM yet (`pending`). The *room* of a
VM is unbounded: the runner measures the VM's free resources itself (ADR-075 addendum 2). Only an older runner that
still reports a fixed `capacity.sessions_per_vm` bounds it to that number minus its sessions. Pending sessions use the
room of the running VMs first, then of VMs in another state, then of stopped ones; what is left needs new VMs (one per
`sessions_per_vm` sessions, a single one without that number), each taking a free slot. No fixed number of VMs per
workgroup exists (the former `AGENT_HUB_VMS_PER_WG` is ignored): the free resources of the devices decide.

- Only **online** candidates count; without one the answer is `NoPlacement("device_offline")`.
- Level 1: a running VM of the workgroup with room left. Level 2: a stopped VM with room. Level 3: a VM in another
  state with room, else a new VM: a ready pool VM or a free slot (after the pending sessions' new VMs) and, when the
  device reports `disk_free_mib`, at least `NEW_VM_DISK_MIB` free. Levels 1-3 with an existing VM need a free slot
  after the device **refused** a session of the workgroup (`Candidate.refused`, KOR-14, ADR-049): the runner measured
  its VMs full (HOT-32), so the session goes to a device with a free slot. Such a device with a running VM is level 4
  (`LAST_RESORT`): asked again only when no other device can take the session. Otherwise the device is skipped.
- A device assigned only through the organization whose wrap of the workgroup's current key is missing
  (`Candidate.keys` False) is skipped as well (it could not open the task).
- A platform device of an org whose credit is used up (`Candidate.unpaid`, KOR-31, ADR-062) is never chosen; own
  devices of the org still are.
- The rest is ordered by the free room of the device first (ADR-471, rule E-50: sessions, and the work VMs that run
  beside them, go to the device with the most free room; ADR-626: the CPU load decides before the RAM): a device whose
  CPU load with its starts in flight is over its admission's bound (`Candidate.cpu_over`) after every device that is
  not, then a device short of memory (`Capacity.memory_short`) after one that is not, then the CPU headroom
  (`Candidate.cpu_headroom_pct`: the bound less the reported load less what the device's sessions that are still
  starting will add, `SESSION_LOAD_PCT` per session) measured from the device with the most of it in steps of
  `CPU_STEP_PCT` points, then the free RAM of the real host measured from the device with the most of it, in whole
  session VMs (`SPACE_STEP_MIB`: devices within one VM of the best one rank alike, so the level decides there; a runner
  that does not report `memory_free_mib` counts as having none). Each step is measured from the best device among those
  that tie on every key before it (the CPU step: last resort, work starts wait, catching up, CPU over, memory short; the
  RAM step: these and the CPU step), so a device that already lost on an earlier key never moves the step of the others.
  Then (level, most free slots, most free VM memory budget, smallest device ID); the first one wins. A runner that does
  not report its CPU load and bound counts as on its bound (headroom 0, not over). Every placement names the facts of
  the chosen device and, for every other usable device, the first key it lost on (`Placement.detail`, the hub's
  placement log). Before that order, a device whose inbox is still catching up on the workgroup's scope
  (`Candidate.catching_up`: its last pull did not drain the scope, so a new prompt would wait behind older events) goes
  after every device with room (levels 1-3) whose work starts do not wait and before a device whose work starts wait and
  the level-4 devices. It is still chosen when no other device with room has work starts that do not wait: no waiting
  reason is given for it, because the pull skips the epochs the device never held (`agent_hub.device.pull`) and its
  catch-up is short, while a waiting task would only start later. Before both, a device that cannot start a work VM now
  (`Candidate.work_waits`: its VM start queue, VM-QUEUE, fresh by `agent_hub.scheduler.load.fresh_queues`, holds a work
  start that had waited longer than `WORK_WAIT_SECONDS` when the device sampled it) goes after every other device with
  room (levels 1-3), also after one still catching up, over its CPU bound or short of memory, and before the level-4
  devices (the second key): the session's work VMs run on its device (13-work-vm.md), so they would wait there as well.
  It is still chosen when every device with room is such a device, without a waiting reason - the order changes, never
  whether a session is placed. This holds until ADR-631 moves tasks off a device that is short of room (the complete
  answer, which also covers the tasks already there). Estimates:
  level 1 2500 ms, level 2 6500 ms, level 3 3000 ms with `pool_ready > 0` and 8000 ms without.
- Nothing usable: `capacity_exhausted`, or `keys_pending` when only devices without the key had room;
  `credit_exhausted` when an online device was skipped for the credit (the task waits and is placed once credit is
  added). With a chosen device (`pinned`) the reasons are `placement_offline` and `placement_full`; with a chosen VM
  (`Candidate.pinned_vm`) only that VM's room counts.

The same inputs always give the same device (no clock, no randomness, no dictionary order). `Capacity.low` is the
capacity warning of every device list and `Capacity.reasons` says what is short, from the inputs the runner reports
(contracts/changes/DEVICE-CPU.md, CAPACITY-STATE.md), each figure short below a tenth of the RAM above the reserve:
`cpu` - the CPU load over the admission's bound (`cpu_load_pct > cpu_load_max_pct`); `memory` - the RAM really free
(`memory_measured_free_mib`); `promised` - the RAM is really free, but the room the promise leaves (`memory_free_mib`
below the measured figure) is not; `queued` - the work and CI VMs waiting in the device's queue leave too little once
they have their RAM (`memory_free_mib - memory_queued_mib`; alone when the RAM itself is free). A runner before
CAPACITY-STATE reports only `memory_free_mib`, already less its queue: `memory` then means that figure. A runner that
reports no free memory: `slots` - `vm_slots_free` is under 10 % of `vm_slots_total` (a device without them is low).
The device lists keep this warning (`Capacity.low`) as before; the reasons only name it. The placement order uses its
two halves separately (ADR-626): `Candidate.cpu_over`, which also counts the starts in flight, then
`Capacity.memory_short`, the memory reasons.
Every device list serves the warning with its reasons and the figures behind it (`Capacity.fields`: `capacity_low`,
`capacity_reasons`, `memory_use`, `cpu_use`, `session_limit`), so no client judges the inputs a second time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

ESTIMATE_RUNNING_MS = 2500
ESTIMATE_STOPPED_MS = 6500
ESTIMATE_POOL_MS = 3000
ESTIMATE_CLONE_MS = 8000
SPACE_STEP_MIB = 8192
"""The free RAM of a device counts as equal to the best device's while it is less than one session VM (ADR-075
addendum 5: 8 GiB) below it: there the level decides (a running VM of the workgroup before a new one), so one
workgroup does not start a VM on every device for a difference that would not hold one more VM. Measured from the best
device, not in fixed steps, so the best device and every device within one VM of it always rank alike."""
CPU_STEP_PCT = 20
"""The CPU headroom of a device counts as equal to the best device's while it is less than 20 points of load per core
below it (ADR-626): there the RAM and then the level decide, so a workgroup's running VM is used before a new VM is
started elsewhere for a small difference, and the order does not flip with the noise of the 1-minute load. 20 points
are about 10 sessions on a device of 36 cores and 3 on one of 12 (`SESSION_LOAD_PCT`)."""
SESSION_LOAD_PCT = 75
"""The CPU one session adds once it works, in percent of one core (ADR-626): the busiest device of 2026-12-04 ran 47
sessions and 26 work VMs at a load of 0.97 per core on 36 cores, 0.74 cores per session with its work VMs. A session
that is placed but not yet `working` adds nothing to the reported load yet, so the hub counts it with this figure."""
NEW_VM_DISK_MIB = 20480
"""Free disk a new VM needs when the device reports `disk_free_mib` (the default `VM_DISK_GIB` of 20 GiB)."""
WORK_WAIT_SECONDS = 60
"""A work start that waited longer than this in a device's VM start queue shows that the device cannot start a work VM
now (`Candidate.work_waits`): the runner's `SLOW_QUEUE_SECONDS`, after which it raises `runner.alert workvm_start_wait`,
and ADR-631's bound of a short device."""
DEVICE_OFFLINE = "device_offline"
CAPACITY_EXHAUSTED = "capacity_exhausted"
CREDIT_EXHAUSTED = "credit_exhausted"
WG_VM_LIMIT = "wg_vm_limit"
"""No longer given (the workgroup VM limit is gone, ADR-075 addendum 2); kept as a known reason of stored tasks."""
KEYS_PENDING = "keys_pending"
PLACEMENT_OFFLINE = "placement_offline"
PLACEMENT_FULL = "placement_full"
NO_DEVICE = "no_device"
PLATFORM_ACCESS_REQUIRED = "platform_access_required"
DEVICE_FAILED = "device_failed"
"""The task's main session is interrupted because its device failed (ADR-087; set by the task derivation)."""
RUNNING, STOPPED, OTHER = "running", "stopped", "other"
LAST_RESORT = 4
"""The level of a running VM on a device that refused the workgroup and has no free slot (HOT-32)."""
CAPACITY_KEYS = ("vm_memory_budget_mib", "vm_memory_used_mib", "vm_slots_total", "vm_slots_free", "pool_ready")
OPTIONAL_KEYS = (
    "cpus",
    "memory_total_mib",
    "disk_free_mib",
    "vms_running",
    "sessions_active",
    "work_vms_running",
    "sessions_per_vm",
    "vms_max",
    "memory_free_mib",
    "memory_measured_free_mib",
    "memory_promised_mib",
    "memory_promise_max_mib",
    "memory_queued_mib",
    "vms_queued",
    "cpu_load_pct",
    "cpu_load_max_pct",
)
LOW_DIVISOR = 10
"""A memory figure is short below a tenth of the RAM above the reserve (the runner's `LOW_FRACTION`)."""
REASON_CPU = "cpu"
"""The CPU load is over the admission's bound: no VM starts now."""
REASON_MEMORY = "memory"
"""Less than a tenth of the RAM above the reserve is really free (measured): the host is short of memory."""
REASON_PROMISED = "promised"
"""The RAM is really free, but the VMs were promised so much that the bound of the promise leaves less than a tenth."""
REASON_QUEUED = "queued"
"""The work and CI VMs waiting in the device's queue leave less than a tenth free once they have their RAM (named beside
`memory` and `promised` as well; alone it means the RAM is free and promisable, but taken by the queue)."""
REASON_SLOTS = "slots"
"""A runner that does not report its free memory (before DEVICE-CPU): less than a tenth of its VM slots are free."""
CAPACITY_REASONS = (REASON_CPU, REASON_MEMORY, REASON_PROMISED, REASON_QUEUED, REASON_SLOTS)
"""Every reason of the capacity warning, in the order a device's reasons are listed (`Capacity.reasons`)."""
CAPACITY_FIELDS = ("capacity", "capacity_low", "capacity_reasons", "memory_use", "cpu_use", "session_limit")
"""The fields `Capacity.fields` gives every device row of the API."""
MAX_COUNT = 9007199254740991
"""The largest `count` of the contracts (2^53 - 1)."""
UNBOUNDED = MAX_COUNT
WAITING_FOR_CAPACITY = "waiting_for_capacity"
WAITING_FOR_DEVICE = "waiting_for_device"
WAITING_FOR_CREDIT = "waiting_for_credit"
INTERRUPTED = "interrupted"
CATEGORIES: Mapping[str, str] = {
    CAPACITY_EXHAUSTED: WAITING_FOR_CAPACITY,
    WG_VM_LIMIT: WAITING_FOR_CAPACITY,
    PLACEMENT_FULL: WAITING_FOR_CAPACITY,
    DEVICE_OFFLINE: WAITING_FOR_DEVICE,
    PLACEMENT_OFFLINE: WAITING_FOR_DEVICE,
    KEYS_PENDING: WAITING_FOR_DEVICE,
    NO_DEVICE: WAITING_FOR_DEVICE,
    PLATFORM_ACCESS_REQUIRED: WAITING_FOR_DEVICE,
    CREDIT_EXHAUSTED: WAITING_FOR_CREDIT,
    DEVICE_FAILED: INTERRUPTED,
}
"""Waiting reason -> category of the situation view (contracts/enums/task-states.json `scheduling_categories`)."""


def _count(value: object) -> int:
    """A reported counter as a non-negative integer (anything else counts as 0)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return min(max(value, 0), MAX_COUNT)


@dataclass(frozen=True)
class Capacity:
    """The capacity a device reports (02-data-model.md section 2.1, `device.capacity`; ADR-075 section 2)."""

    vm_memory_budget_mib: int = 0
    vm_memory_used_mib: int = 0
    vm_slots_total: int = 0
    vm_slots_free: int = 0
    pool_ready: int = 0
    sessions_per_vm: int = 0
    """Occupying sessions per VM an older runner reports; 0 = no limit (every current runner: it measures the room)."""
    disk_free_mib: int | None = None
    optional: Mapping[str, int] = field(default_factory=dict)
    """The reported optional counters and settings (for the device lists)."""

    @classmethod
    def of(cls, value: Mapping[str, Any] | None) -> Capacity:
        """The capacity of a stored `device.capacity` (missing or malformed counters are 0)."""
        found = value if isinstance(value, Mapping) else {}
        optional = {key: _count(found[key]) for key in OPTIONAL_KEYS if key in found}
        return cls(
            **{key: _count(found.get(key)) for key in CAPACITY_KEYS},
            sessions_per_vm=optional.get("sessions_per_vm", 0),
            disk_free_mib=optional.get("disk_free_mib"),
            optional=optional,
        )

    @property
    def free_memory_mib(self) -> int:
        """The free part of the VM memory budget."""
        return max(self.vm_memory_budget_mib - self.vm_memory_used_mib, 0)

    @property
    def host_free_mib(self) -> int:
        """The RAM the real host has free for a new VM beyond its reserve (`memory_free_mib`, ADR-364), less what the
        work VMs waiting in its queue will take (`memory_queued_mib`, contracts/changes/CAPACITY-STATE.md: a device with
        a queue ranks lower); 0 for a runner that does not report it. A runner before CAPACITY-STATE reports no queue
        and took it out of `memory_free_mib` itself, so the figure is the same for both."""
        return max(self.optional.get("memory_free_mib", 0) - self.optional.get("memory_queued_mib", 0), 0)

    @property
    def cpu_short(self) -> bool:
        """The runner reports its CPU load over the admission's bound (`cpu_load_pct > cpu_load_max_pct`); False while
        it reports neither."""
        load, bound = self.optional.get("cpu_load_pct"), self.optional.get("cpu_load_max_pct")
        return load is not None and bound is not None and load > bound

    def _short(self, free_mib: int) -> bool:
        """`free_mib` is less than a tenth of the RAM above the reserve (exact integer form; a device without that RAM
        is short)."""
        return self.vm_memory_budget_mib == 0 or free_mib * LOW_DIVISOR < self.vm_memory_budget_mib

    def _memory_reasons(self) -> list[str]:
        """The memory part of `reasons`: what is short of the RAM a new VM needs, by the runner's counters."""
        free = self.optional.get("memory_free_mib")
        if free is None:
            # before DEVICE-CPU: the free VM slots under a tenth of the slots (CPU included, it cuts the slots)
            short = self.vm_slots_total == 0 or self.vm_slots_free * LOW_DIVISOR < self.vm_slots_total
            return [REASON_SLOTS] if short else []
        measured = self.optional.get("memory_measured_free_mib")
        if measured is None:
            # before CAPACITY-STATE: one figure, the room less the queue; the runner does not say which one is short
            return [REASON_MEMORY] if self._short(free) else []
        found = [REASON_MEMORY] if self._short(measured) else []
        # `memory_free_mib` is the smaller of the measured room and the promise room: below the measured room, the
        # promise is what bounds it
        if self._short(free) and free < measured:
            found.append(REASON_PROMISED)
        # the waiting VMs will take what is left: named whenever they leave too little, also beside the others
        if self.optional.get("memory_queued_mib", 0) > 0 and self._short(self.host_free_mib):
            found.append(REASON_QUEUED)
        return found

    @property
    def reasons(self) -> tuple[str, ...]:
        """The reasons of the capacity warning (module docstring, `CAPACITY_REASONS`): the CPU, then what is short of
        the memory - the really free RAM (`memory`), the promise (`promised`), and the queue whose VMs leave too little
        once they have their RAM (`queued`); `slots` for a runner that reports no free memory. Empty while nothing is
        short."""
        return (*([REASON_CPU] if self.cpu_short else []), *self._memory_reasons())

    @property
    def memory_short(self) -> bool:
        """The memory half of the capacity warning (ADR-626): one of the memory reasons of `reasons` (`memory`,
        `promised`, `queued`, or `slots` for a runner that reports no free memory) holds. The scheduler orders by it
        after the CPU with its starts in flight (`Candidate.cpu_over`), so the CPU half is left out here."""
        return bool(self._memory_reasons())

    @property
    def low(self) -> bool:
        """The capacity warning (module docstring): something is short (`reasons`)."""
        return bool(self.reasons)

    def warning(self) -> dict[str, Any]:
        """`capacity_low` and `capacity_reasons` of a device in the API's device lists (03-api.md section 4.6.2)."""
        reasons = self.reasons
        return {"capacity_low": bool(reasons), "capacity_reasons": list(reasons)}

    def memory_use(self) -> dict[str, Any]:
        """`memory_use` of the device lists: the memory the host really uses (`vm_memory_used_mib`, at most the budget)
        of the RAM above its reserve (`vm_memory_budget_mib`), the used share (0 without RAM), whether the host itself
        is short of memory (`short`: `reasons` names the really free memory or an older runner's VM slots, not the
        promise or the queue alone) and the free RAM under which a memory figure is short (`low_below_mib`, a tenth of
        the budget)."""
        budget = self.vm_memory_budget_mib
        used = min(budget, self.vm_memory_used_mib)
        return {
            "used_mib": used,
            "budget_mib": budget,
            "share": 0 if budget == 0 else used / budget,
            "short": not {REASON_MEMORY, REASON_SLOTS}.isdisjoint(self._memory_reasons()),
            "low_below_mib": budget / LOW_DIVISOR,
        }

    def cpu_use(self) -> dict[str, Any] | None:
        """`cpu_use` of the device lists (contracts/changes/DEVICE-CPU.md): the reported load per core and the
        admission's bound in percent, `cpu_short`, the busy share of the cores (at most 1) and, with the reported cores,
        load and bound in cores (else null); None while the runner does not report both percentages."""
        load, bound = self.optional.get("cpu_load_pct"), self.optional.get("cpu_load_max_pct")
        if load is None or bound is None:
            return None
        cores = self.optional.get("cpus") or None
        return {
            "load_pct": load,
            "bound_pct": bound,
            "short": self.cpu_short,
            "share": min(load / 100, 1),
            "cores": cores,
            "load_cores": None if cores is None else load * cores / 100,
            "bound_cores": None if cores is None else bound * cores / 100,
        }

    @property
    def session_limit(self) -> int | None:
        """The occupying sessions per VM an older runner reports (`sessions_per_vm`); None without a limit."""
        return self.sessions_per_vm or None

    def fields(self) -> dict[str, Any]:
        """The capacity fields of every device row of the API (03-api.md section 4.5): the reported `capacity`, the
        warning `capacity_low` with its `capacity_reasons` (`warning`), `memory_use`, `cpu_use` and `session_limit`
        (`CAPACITY_FIELDS`)."""
        warning = self.warning()
        values = (
            self.json(),
            warning["capacity_low"],
            warning["capacity_reasons"],
            self.memory_use(),
            self.cpu_use(),
            self.session_limit,
        )
        return dict(zip(CAPACITY_FIELDS, values, strict=True))

    @property
    def disk_ok(self) -> bool:
        """Room on the disk for a new VM (always when the device does not report its free disk)."""
        return self.disk_free_mib is None or self.disk_free_mib >= NEW_VM_DISK_MIB

    def room(self, sessions: int) -> int:
        """The room of a VM with `sessions` occupying sessions."""
        return UNBOUNDED if self.sessions_per_vm == 0 else max(self.sessions_per_vm - sessions, 0)

    def json(self) -> dict[str, Any]:
        """The capacity object of the API (the optional counters only when reported)."""
        found: dict[str, Any] = {key: getattr(self, key) for key in CAPACITY_KEYS}
        found.update(self.optional)
        return found


@dataclass(frozen=True)
class Vm:
    """A live VM of the workgroup on a candidate: `running`, `stopped` or `other`, and its occupying sessions."""

    vm_id: str
    state: str
    sessions: int = 0


@dataclass(frozen=True)
class Fit:
    """How a candidate can take one more session: its level (1-3, 0 = not at all), whether that needs a new VM, the
    free slots after the pending sessions' new VMs, and the new VMs the pending sessions need."""

    level: int
    new_vm: bool
    slots_free: int
    pending_new_vms: int


_ORDER = {RUNNING: 0, OTHER: 1, STOPPED: 2}


@dataclass(frozen=True)
class Candidate:
    """A device assigned to the workgroup: presence, capacity, the workgroup's VMs there and its pending sessions."""

    device_id: str
    online: bool
    capacity: Capacity
    vms: tuple[Vm, ...] = ()
    pending: int = 0
    """Sessions of the workgroup placed on this device that have no VM yet."""
    refused: bool = False
    """The newest session of the workgroup on this device was refused with `capacity_exhausted`."""
    keys: bool = True
    """False for a device assigned only through the organization that lacks a wrap it needs (workgroup, org or owner
    credential key)."""
    org_only: bool = False
    """Assigned only through the organization (its keys come by catch-up)."""
    pinned_vm: str | None = None
    """A chosen VM (only its room counts); None when no VM is chosen or the chosen one is gone."""
    unpaid: bool = False
    """A platform device while the org's credit is used up (KOR-31, ADR-062): never chosen."""
    catching_up: bool = False
    """The device's inbox is still catching up on the workgroup's scope (its last pull did not drain it): another
    device with room whose work starts do not wait goes first."""
    work_waits: bool = False
    """The device's VM start queue holds a work start that waits longer than `WORK_WAIT_SECONDS` (module docstring):
    another device with room goes first."""
    starting: int = 0
    """Sessions of every workgroup placed on this device that do not work yet (`agent_hub.scheduler.load.STARTING`,
    without a main session waiting at its terminal for the person, `agent_hub.scheduler.load.starting`): starts in
    flight whose CPU the reported load does not hold yet."""

    def cpu_load_pct(self) -> int | None:
        """The CPU load per core in whole percent with the starts in flight (each `SESSION_LOAD_PCT` of one core, over
        the device's cores, rounded up); None while the runner reports no load or no bound. A runner that reports no
        `cpus` adds nothing for them."""
        load = self.capacity.optional.get("cpu_load_pct")
        if load is None or self.capacity.optional.get("cpu_load_max_pct") is None:
            return None
        cpus = self.capacity.optional.get("cpus", 0)
        return load + (-(-self.starting * SESSION_LOAD_PCT // cpus) if cpus > 0 else 0)

    def cpu_headroom_pct(self) -> int:
        """The admission's bound less `cpu_load_pct` (negative: over the bound); 0 while the runner reports neither."""
        load = self.cpu_load_pct()
        return 0 if load is None else self.capacity.optional["cpu_load_max_pct"] - load

    @property
    def cpu_over(self) -> bool:
        """The CPU load with the starts in flight is over the admission's bound."""
        return self.cpu_headroom_pct() < 0

    def considered(self) -> list[Vm]:
        """The VMs whose room counts, in the order pending sessions use it (running, other, stopped; then by ID)."""
        found = [vm for vm in self.vms if self.pinned_vm is None or vm.vm_id == self.pinned_vm]
        return sorted(found, key=lambda vm: (_ORDER[vm.state], vm.vm_id))

    def fit(self) -> Fit:
        """The fit of one more session (module docstring)."""
        capacity = self.capacity
        remaining = self.pending
        left: dict[str, int] = {RUNNING: 0, OTHER: 0, STOPPED: 0}
        for vm in self.considered():
            room = capacity.room(vm.sessions)
            used = min(room, remaining)
            remaining -= used
            left[vm.state] += room - used
        pending_new = 0
        if remaining > 0 and self.pinned_vm is None:
            per_vm = capacity.sessions_per_vm
            pending_new = 1 if per_vm == 0 else -(-remaining // per_vm)
            left[OTHER] += UNBOUNDED if per_vm == 0 else pending_new * per_vm - remaining
        slots = capacity.vm_slots_free - pending_new
        exempt = not self.refused
        if left[RUNNING] > 0 and (exempt or slots > 0):
            return Fit(1, False, slots, pending_new)
        if left[STOPPED] > 0 and (exempt or slots > 0):
            return Fit(2, False, slots, pending_new)
        if left[OTHER] > 0 and (exempt or slots > 0):
            return Fit(3, False, slots, pending_new)
        # a new VM takes a ready pool VM (no further slot) or a free slot
        if self.pinned_vm is None and slots + capacity.pool_ready > 0 and capacity.disk_ok:
            return Fit(3, True, slots, pending_new)
        if left[RUNNING] > 0:
            # refused, no free slot: its running VM was measured full; asked again only when no device can do better
            # (its VMs may have room again: the refusal ends with the next session placed there)
            return Fit(LAST_RESORT, False, slots, pending_new)
        return Fit(0, False, slots, pending_new)

    def estimate_ms(self, fit: Fit) -> int:
        """The countdown estimate when this device is chosen with `fit`."""
        if fit.level in (1, LAST_RESORT):
            return ESTIMATE_RUNNING_MS
        if fit.level == 2:
            return ESTIMATE_STOPPED_MS
        return ESTIMATE_POOL_MS if self.capacity.pool_ready > 0 else ESTIMATE_CLONE_MS


@dataclass(frozen=True)
class Placement:
    """The chosen device and the countdown estimate."""

    device_id: str
    estimate_ms: int
    detail: str = field(default="", compare=False)
    """Why this device (`explain`): the placement log's text; not part of the decision."""


@dataclass(frozen=True)
class NoPlacement:
    """No device: the reason shown to the user (03-api.md section 4.6.2)."""

    reason: str


Decision = Placement | NoPlacement


KEY_NAMES = (
    "last_resort",
    "work_waits",
    "catching_up",
    "cpu_over",
    "memory_short",
    "cpu_step",
    "ram_step",
    "level",
    "slots",
    "vm_memory",
    "device_id",
)
"""The names of the keys of the scheduler order (`_keyed`), as the placement log names them."""


def _group(item: Candidate, fit: Fit) -> tuple[bool, bool, bool, bool, bool]:
    """The first five keys of the order (last resort, work starts wait, catching up, CPU over, memory short)."""
    return (fit.level == LAST_RESORT, item.work_waits, item.catching_up, item.cpu_over, item.capacity.memory_short)


def _best(values: Iterable[tuple[tuple[Any, ...], int]]) -> dict[tuple[Any, ...], int]:
    """The largest value per group: the reference a step is measured from."""
    best: dict[tuple[Any, ...], int] = {}
    for group, value in values:
        best[group] = max(best.get(group, value), value)
    return best


def _keyed(candidates: Iterable[Candidate]) -> list[tuple[tuple[Any, ...], Candidate, Fit]]:
    """The usable candidates with their sort key (module docstring; the names are `KEY_NAMES`) and fit, in scheduler
    order. Each step is measured from the best device among those that tie on every key before it, so a device that
    already lost on an earlier key never moves the step of the others: the CPU step within the devices that tie on the
    first five keys (`_group`), the RAM step within those that tie on these and the CPU step as well."""
    found = [(item, item.fit()) for item in candidates if item.online and item.keys and not item.unpaid]
    usable = [(item, fit, _group(item, fit)) for item, fit in found if fit.level > 0]
    best_cpu = _best((group, item.cpu_headroom_pct()) for item, _fit, group in usable)
    # steps of CPU headroom below the best device (ADR-626): within one step the RAM and the level decide
    stepped = [
        (item, fit, (*group, (best_cpu[group] - item.cpu_headroom_pct()) // CPU_STEP_PCT))
        for item, fit, group in usable
    ]
    best_ram = _best((head, item.capacity.host_free_mib) for item, _fit, head in stepped)
    rows = [
        (
            (
                *head,
                # whole session VMs less free RAM than the best device (ADR-471): within one VM the level decides
                (best_ram[head] - item.capacity.host_free_mib) // SPACE_STEP_MIB,
                fit.level,
                -fit.slots_free,
                -item.capacity.free_memory_mib,
                item.device_id,
            ),
            item,
            fit,
        )
        for item, fit, head in stepped
    ]
    return sorted(rows, key=lambda row: row[0])


def ranked(candidates: Iterable[Candidate]) -> list[tuple[Candidate, Fit]]:
    """The usable candidates with their fit, in scheduler order."""
    return [(item, fit) for _key, item, fit in _keyed(candidates)]


def order(candidates: Iterable[Candidate]) -> list[Candidate]:
    """The usable candidates in scheduler order."""
    return [item for item, _fit in ranked(candidates)]


def _cpu_text(item: Candidate) -> str:
    """The CPU of a device for the placement log: `<reported>+<starts_pct>/<bound>` (`starts_pct`: the percentage
    points its starts in flight add), or `unreported`."""
    load = item.cpu_load_pct()
    if load is None:
        return "unreported"
    reported = item.capacity.optional["cpu_load_pct"]
    return f"{reported}+{load - reported}/{item.capacity.optional['cpu_load_max_pct']}"


def explain(rows: list[tuple[tuple[Any, ...], Candidate, Fit]]) -> str:
    """The placement log's text for the first of `rows` (scheduler order): its level, CPU (reported load, what its
    starts in flight add, bound), starting sessions and free host RAM (`memory_free_mib=`: `Capacity.host_free_mib`,
    the reported `memory_free_mib` less `memory_queued_mib`), then every other usable device with the first
    key of `KEY_NAMES` it ranked lower on (`passed_over=<device>:<key>,...`, `-` for none)."""
    key, item, fit = rows[0]
    passed = [
        f"{other.device_id}:{next(KEY_NAMES[n] for n, value in enumerate(other_key) if value != key[n])}"
        for other_key, other, _fit in rows[1:]
    ]
    return (
        f"level={fit.level} new_vm={'yes' if fit.new_vm else 'no'} cpu={_cpu_text(item)} starting={item.starting}"
        f" memory_free_mib={item.capacity.host_free_mib} passed_over={','.join(passed) or '-'}"
    )


def _reason(items: list[Candidate], *, pinned: bool) -> str:
    online = [item for item in items if item.online]
    if not online:
        return PLACEMENT_OFFLINE if pinned else DEVICE_OFFLINE
    if any(item.unpaid for item in online):
        return CREDIT_EXHAUSTED
    if pinned:
        return KEYS_PENDING if not any(item.keys for item in online) else PLACEMENT_FULL
    if any(not item.keys and item.fit().level > 0 for item in online):
        return KEYS_PENDING
    return CAPACITY_EXHAUSTED


def choose(candidates: Iterable[Candidate], *, pinned: bool = False) -> Decision:
    """The placement of a new session (module docstring)."""
    items = list(candidates)
    found = _keyed(items)
    if not found:
        return NoPlacement(_reason(items, pinned=pinned))
    _key, item, fit = found[0]
    return Placement(device_id=item.device_id, estimate_ms=item.estimate_ms(fit), detail=explain(found))
