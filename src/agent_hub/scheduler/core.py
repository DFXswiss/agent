"""The deterministic scheduler (03-api.md section 4.6.2, ADR-002, ADR-009, ADR-013, ADR-049, ADR-075, ADR-819).

`choose(candidates, now=…, preferred=…)` picks the device for a new session from the devices assigned to the
workgroup (directly or through the organization). The rule is the owner's (E-71 as changed on 2026-12-16, ADR-1452,
amending ADR-819 section 4): all work is distributed symmetrically across the eligible devices. The session goes to
the **eligible device with the smallest occupancy once it takes the work** (`occupancy.after`: its active and reserved
work units across every organization, `Candidate.occupancy`, plus one, per its weight from `Candidate.cores`); among
equal occupancies the **lowest stored load score** (ADR-819) - while the switch `placement_free_figure` is on and every
eligible device has a free figure, the **highest free figure** instead (ADR-2020 D-2020-15, package ML-22:
`free_ordered`, `free_key`; the figure counts the disk, the score does not) -, and among those the devices **take
turns** by the
decision's round (`occupancy.turn`) - no device ID is preferred for good. Only when
every eligible device is strained (point 7) does how strained it is come before the occupancy (`room_key`, ADR-1284).

The score (`score`) is the larger of the two percentages a device measures and reports in its heartbeat every 15
seconds - the CPU use and the RAM use of the whole device (`cpu_use_pct`, `memory_use_pct`) - a whole number from 0 to
100. The hub computes it at the receipt of the heartbeat, stores every measurement (`hub.device_load`) and keeps the
newest one on the device (`Candidate.load`, `agent_hub.stream.presence`). A score is fresh while it was measured at most
`LOAD_FRESH_SECONDS` before the hub's clock; the hub never falls back to an older score, another figure or a default.

Whether a device can take the session at all is a yes or a no before the order (`judge` with `_absent`); a device
that fails one point is no candidate, whatever its score:

1. **online** (`Candidate.online`: connected, heartbeat within the online window, not closed for new sessions);
1a. **runs the minimum runner version** (`Candidate.below_minimum`, KONZEPT E-89, ADR-1299): a device whose running
   runner is below the version this hub release expects, or named none, gets no work
   (`agent_hub.device.runner_version`); the placement log names it `below_minimum_version`;
2. **keys** (`Candidate.keys`: a device assigned only through the organization holds the wraps it needs);
2a. **opens a subscription the session may run on** (`Candidate.reaches`, `agent_hub.scheduler.reach`, task 01a29cae):
   for a session whose access may be a subscription, a device that holds the key of none of the subscriptions it may
   run on (for `auto` also the owner's own API key), or whose runner refused each of them, is no candidate while
   another candidate the scheduler could choose opens one (`agent_hub.scheduler.load.with_reach`) - the session then
   waits for room there rather than fail on a device that opens none; the placement log names it `subscriptions`. The
   point is the same for both agent programs and every kind of organization; for a session of an admin's private
   organization, while the switch `admin_private_accesses` is on, the subscriptions of the admin organizations served
   on a device count there as well (`agent_hub.scheduler.reach`, "An admin's private organization", ADR-1907), and for
   a hosted orchestrator those of the organization of its owner that serves it there ("The hosted orchestrator");
3. **paid** (`Candidate.unpaid`: a platform device of an org whose credit is used up is never chosen, KOR-31, ADR-062);
   **runs the task's model** (`Candidate.runs_model`, ADR-641 section 2 as amended 2026-12-12): a task whose model is
   chosen goes only to a device that announced `task.model` - an older runner reads past `model_required` and would
   run the access default instead (`agent_hub.scheduler.load.with_model`); a task without a chosen model goes anywhere;
4. **a fresh score** (`Load.fresh`);
5. **room for the session** (`Candidate.fit`, ADR-3028): a running session VM of the workgroup and of the session's
   program there has room for it (`Vm.room`, `agent_hub.scheduler.sessionvms`), or such a VM is on its way and has
   (`Candidate.awaited`): the session joins it and is charged nothing of the device. Else its really free CPU, RAM and
   disk hold one new session VM of the workgroup's size, the same question for every device (KONZEPT E-78 and E-84
   point 1, ADR-2928), also for a stopped VM that is restarted:
   - *CPU* (`Candidate.cpu_short`): the device's cores times the share its fresh load measurement leaves free hold the
     VM's cores;
   - *RAM* (`Candidate.memory_short`): the measured free RAM beyond the host's reserve, less the RAM of the work VMs
     waiting in the device's queue and of everything the hub promised there since the measurement, holds the VM's RAM
     and its host share (`diskroom.footprint_mib`, what the device's own check asks for, ADR-5880 section 4);
   - *disk* (`Candidate.disk_short`, `agent_hub.scheduler.diskroom`): the measured free space less the reserve and less
     every promise and the VMs the device was starting holds what a new VM takes at its start;
   - *no standing refusal* (`refusals.holds`): the device refused no VM of this need or a smaller one while the figure
     it was judged by has not changed since (ADR-5880 section 2).
   No number decides: no slot, no pool VM, no session and no VM is counted, no promise of RAM or disk already in a
   measurement is weighed again, and no worst case is assumed. A figure the device does not report is not judged and
   never guessed. The countdown estimate (`Candidate.estimate_ms`) is 2500 ms in a running VM, 6500 ms in a stopped
   one, else 3000 ms with a ready pool VM and 8000 ms without;
5a. **a VM that is there before a new one** (ADR-3028, `_reusing`; only for a new session, `choose`): while a device has
   a running VM the session joins, a device without one is no candidate; then one with a VM on its way, then one with a
   stopped VM of the program, then a new VM. A running VM that drains for a newer image takes a session only where no
   device can make a new one. A chosen device goes before it (below), and a device that is avoided, fails (point 8) or
   delivers late (point 9) offers nothing to join while another one is there;
6. **not refused since its last report** (`Candidate.refused`, KOR-14, ADR-049, ADR-2928): a device that refused a
   session of any workgroup for lack of capacity is no candidate until its next heartbeat; then it is judged from its
   report like every other device, and by its refusals that still stand (point 5). There is no last resort: when no
   device is eligible the session waits.
7. **room for the session's work while another device has it** (ADR-819 section 5 point 8, ADR-910, the owner's
   decision of 2026-12-10; only for a new session, `choose`): a device that is *strained* (`Capacity.strain`) - RAM is
   asked for by work VMs that wait in its queue (`queue`, `memory_queued_mib`), its really free RAM is short (`memory`),
   or its disk holds not even the smallest work VM now (`disk`, contracts/changes/WORK-DISK.md) - is no candidate while
   at least one device that passed the points above is not strained. This is an order, not a refusal: when every device
   that passed the points above is strained, all of them stay eligible, so nothing waits that has room, and the least
   strained one comes first (`room_key`, ADR-1284, the owner's rule of 2026-12-15): one whose RAM is not short before
   one whose RAM is, then the disk alike, then the less RAM waiting in the queue, and only then the occupancy. Devices
   that are alike keep their order. The targets of ADR-631 (`agent_hub.capacity.room.eligible`: a move, a child) judge
   without this point: their own room test (`agent_hub.capacity.room.has_room`) already asks for the RAM the start
   needs, and this point must not take a strained device with that room from them.
8. **no repeated start failures while another device has fewer** (rule E-78 point 6; `agent_hub.scheduler.health`): a
   device with at least `health.FAILING_THRESHOLD` start failures in the window (`Candidate.start_failures`) is no
   candidate while at least one device that passed the points above has fewer; when every such device fails, all stay
   eligible, so a workgroup with one device is never stopped by it. Judged with and without `strain`. A placed test run
   and a placed work VM are tested for their room only after the order, so there such a device comes after every other
   one instead (`failing_last`, ADR-4588): it still takes the work when no other device has the room for it.
9. **no delayed runner while another device delivers** (`agent_hub.scheduler.delivery`): a device on which at least
   `delivery.DELAYED_THRESHOLD` prompts wait longer than `delivery.SLOW_SECONDS` for their delivery
   (`Candidate.prompts_waiting`, measured by the hub, never reported), or whose reports run more than
   `delivery.BEHIND_SECONDS` behind (`Candidate.reports_behind`), is no candidate of a new session (`choose`) while at
   least one device that passed the points above is not delayed; when every such device is delayed, all stay eligible,
   so a workgroup with one device is never stopped by it. The load score does not show it: the runner is one process, so
   the machine can be free while the runner is at its limit. The targets of ADR-631 (a move, a child), a placed test run
   and a placed work VM are tested for their room only after the order, so there such a device comes after every other
   one instead (`order`): it still takes the work when no other device has the room for it.

**An attempt after a start failure goes elsewhere** (`choose(avoid=...)`, `agent_hub.scheduler.health.avoided`): the
device the failed start was on is left out of the devices the whole judgment (points 1-9 over all candidates) found
eligible while another one of them remains, and the placement log names it (`avoided=<device>`); without another
eligible device it is judged as always. Avoiding a device never makes a strained or failing one eligible.

Nothing eligible: `device_outdated` when no candidate runs the task's model (a device must be updated or the task's
model cleared; the devices that do not run it count for no other reason, and a chosen device that does not run it is
left like any other that is not eligible, below), and likewise when every online candidate that runs it is below the
minimum runner version (point 1a: its runner must be updated; the work waits and is never placed on the old device);
`device_offline` without an online device; `credit_exhausted` when
an online device was skipped for the credit (the task waits and is placed once credit is added); `load_unknown` when
the online devices with the keys have no fresh score; `keys_pending` when only devices without the key had room; else
`capacity_exhausted`.

**A chosen device is a preference, never a bond** (rule E-78 point 6: a platform operator may place a single piece of
work by hand, and when it fails there the hub gives it to another device). A chosen device (`preferred`, with a chosen
VM `Candidate.pinned_vm` whose room alone counts there) is taken when it is eligible among all candidates - its score
decides nothing then. When it is not (offline, closed, without keys, unpaid, without a fresh score, full, refused, or
strained while another device is not, point 7, so a task placed by hand does not come back to a device the moves of
ADR-631 take it off), the decision is made among all candidates as without a choice, the chosen device judged without
its chosen VM, and the
placement log names the chosen device with the point it failed on (`preferred=<device>:<reason>`). So a session never
waits for one device; `placement_offline` and `placement_full` are no longer given (kept as known reasons of stored
tasks).

The same inputs always give the same device (no randomness, no dictionary order; the clock only judges the
freshness). Every placement names the scores of all candidates, their occupancy (`occupied=`) and the devices that
were not eligible with the first point they failed on (`Placement.detail`, `NoPlacement.detail`: the hub's placement
log).

`Capacity.low` is the capacity warning of every device list and `Capacity.reasons` says what is short of the room for a
new VM, from the inputs the runner reports (contracts/changes/CAPACITY-STATE.md), each figure short below a tenth of
the RAM above the reserve: `memory` - the RAM really free (`memory_measured_free_mib`); `promised` - the RAM is really
free, but the room the promise leaves (`memory_free_mib` below the measured figure) is not; `queued` - the work and CI
VMs waiting in the device's queue leave too little once they have their RAM (alone when the RAM itself is free). A
runner before CAPACITY-STATE reports only `memory_free_mib`, already less its queue: `memory` then means that figure. A
device whose stored capacity holds no `memory_free_mib`: `unreported` - the hub knows nothing about its free RAM and
says so (contracts/changes/VM-SLOTS.md). The warning is shown and decides no placement; `promised` and `unreported`, a
promise and a missing report, decide nothing anywhere (`Capacity.ram_short` is what the moves of ADR-631 and ADR-1284
read).
Every device list serves the warning with its reasons and the figures behind it, and the load (`Capacity.fields`:
`capacity_low`, `capacity_reasons`, `memory_use`, `load`), so no client judges the inputs a second time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.device.runner_version import BELOW_MINIMUM_VERSION
from agent_hub.scheduler import counters, diskroom, occupancy, refusals, sessionroom
from agent_hub.scheduler.delivery import BEHIND_SECONDS, DELAYED_THRESHOLD
from agent_hub.scheduler.health import FAILING_THRESHOLD
from agent_hub.vm_size import SIZES, SOLD, disk_gib

if TYPE_CHECKING:
    from agent_hub.sessions.effects import Effects

ESTIMATE_RUNNING_MS = 2500
ESTIMATE_STOPPED_MS = 6500
ESTIMATE_POOL_MS = 3000
ESTIMATE_CLONE_MS = 8000
NEW_VM_DISK_MIB = 20480
"""Free disk a new VM needs when the device reports `disk_free_mib` (the default `VM_DISK_GIB` of 20 GiB)."""
LOAD_FRESH_SECONDS = 30
"""A stored load score is fresh while it was measured at most this long before the hub's clock: two heartbeat
intervals of 15 s (ADR-819 section 6). Both times are the hub's.

Two windows exist already and have other jobs, so neither is reused (REVIEW.md, "Use what already exists"):
`agent_hub.monitoring.read.STALE_SECONDS` with `is_stale` is the monitoring display's 60 s on chart samples, which are
stamped by the device's clock and arrive late through the outbox; the presence online window
(`HubConfig.device_online_seconds`, `scheduler.load.online_after`, default 30 s, a setting of up to an hour) says
whether the device is connected, not whether its load measurement is current - a heartbeat without a measurement keeps
a device online while its score ages. This constant follows neither."""
LOAD_FULL_PCT = 100
"""The largest load figure and score: a percentage of the whole device."""
LOAD_KEYS = ("cpu_use_pct", "memory_use_pct")
"""The two figures of a load measurement in a heartbeat's capacity (ADR-819 section 2): both or neither."""
DEVICE_OFFLINE = "device_offline"
CAPACITY_EXHAUSTED = "capacity_exhausted"
CREDIT_EXHAUSTED = "credit_exhausted"
WG_VM_LIMIT = "wg_vm_limit"
"""No longer given (the workgroup VM limit is gone, ADR-075 addendum 2); kept as a known reason of stored tasks."""
KEYS_PENDING = "keys_pending"
PLACEMENT_OFFLINE = "placement_offline"
"""No longer given (a chosen device is a preference, rule E-78); kept as a known reason of stored tasks."""
PLACEMENT_FULL = "placement_full"
"""No longer given (a chosen device is a preference, rule E-78); kept as a known reason of stored tasks."""
NO_DEVICE = "no_device"
PLATFORM_ACCESS_REQUIRED = "platform_access_required"
LOAD_UNKNOWN = "load_unknown"
"""Devices are online, hold the keys and are paid, but none of them has a fresh load score (ADR-819 section 6)."""
DEVICE_OUTDATED = "device_outdated"
"""The task's model is chosen and no device of the workgroup announced `task.model` (ADR-641 section 2 as amended
2026-12-12), or every online device of the workgroup runs a runner below the minimum version (KONZEPT E-89): the task
waits until such a device is updated or its model is cleared (no `waiting_action`)."""
DEVICE_FAILED = "device_failed"
"""The task's main session is interrupted because its device failed (ADR-087; set by the task derivation)."""
COMBINATION_UNAVAILABLE = "combination_unavailable"
"""The workgroup has devices, but none announces the runtime of the agent program the task is pinned to (ADR-1027,
`agent_hub.scheduler.load.no_runtime`): the session waits for such a device."""
NO_SUBSCRIPTION = "subscriptions"
"""The point a device that opens none of the subscriptions the session may run on fails on in the placement log
(point 2a, `Candidate.reaches`)."""
RUNNING, STOPPED, OTHER = "running", "stopped", "other"
REUSE_JOIN, REUSE_AWAIT, REUSE_RESTART, REUSE_NONE, REUSE_LAST = range(5)
"""What a new session uses on a device, the first that applies (`Fit.reuse`, ADR-3028)."""
NEW_VM_ELSEWHERE = "running_vm_elsewhere"
"""The point a device fails on in the placement log while another one has a VM the session joins (point 5a)."""
CAPACITY_KEYS = ("vm_memory_budget_mib", "vm_memory_used_mib", "pool_ready")
OPTIONAL_KEYS = (
    "cpus",
    "memory_total_mib",
    "disk_free_mib",
    "vms_running",
    "sessions_active",
    "work_vms_running",
    "memory_free_mib",
    "memory_measured_free_mib",
    "memory_promised_mib",
    "memory_promise_max_mib",
    "memory_queued_mib",
    "vms_queued",
    "workvm_disk_room_mib",
    "workvm_disk_reclaim_mib",
    "workvm_disk_pool_mib",
    "workvm_disk_max_mib",
    "workvm_disk_base_mib",
    "disk_container_free_mib",
    "disk_container_growth_mib",
    "disk_container_size_mib",
    "disk_container_starting_mib",
    "disk_work_free_mib",
    "disk_work_growth_mib",
    "vm_pool_cpus",
    "disk_measured_s",
)
"""The optional counters the hub reads from a stored capacity (the five disk figures of a work start:
`agent_hub.capacity.disk`; the container's size of the free figure, `free_share`). The load measurement of a heartbeat
(`LOAD_KEYS`) is
not among them: it is stored in `hub.device_load` and on the device's two load columns, never in `device.capacity`
(`agent_hub.stream.presence.heartbeat`). Neither are `cpu_load_pct` and `cpu_load_max_pct` (the load average and the
bound of ADR-626): a stored capacity that still holds them gives no figure (ADR-819 section 3). The same holds for the
VM slots and the two VM limits of an older runner, stored before the hub dropped them (contracts/changes/VM-SLOTS.md):
a stored capacity that still holds them is read without them."""
LOW_DIVISOR = 10
"""A memory figure is short below a tenth of the RAM above the reserve (the runner's `LOW_FRACTION`)."""
REASON_MEMORY = "memory"
"""Less than a tenth of the RAM above the reserve is really free (measured): the host is short of memory."""
REASON_PROMISED = "promised"
"""The RAM is really free, but the VMs were promised so much that the bound of the promise leaves less than a tenth."""
REASON_QUEUED = "queued"
"""The work and CI VMs waiting in the device's queue leave less than a tenth free once they have their RAM (named beside
`memory` and `promised` as well; alone it means the RAM is free and promisable, but taken by the queue)."""
REASON_UNREPORTED = "unreported"
"""The device reported no free memory (`memory_free_mib`; a runner before DEVICE-CPU, or no heartbeat yet): the hub does
not know whether it is short. It stands alone, says nothing about the RAM and decides nothing."""
CAPACITY_REASONS = (REASON_MEMORY, REASON_PROMISED, REASON_QUEUED, REASON_UNREPORTED)
"""Every reason of the capacity warning, in the order a device's reasons are listed (`Capacity.reasons`)."""
STRAIN_QUEUE = "queue"
"""Work or CI VMs wait in the device's queue for their RAM (`memory_queued_mib` above 0)."""
STRAIN_MEMORY = "memory"
"""The really free RAM is short, alone or once the queue has its RAM (`Capacity.ram_short`)."""
STRAIN_DISK = "disk"
"""The device reports its disk figures and not even the smallest work VM of the class sold fits its disk now
(`_disk_strained`): a new session placed there could start no work VM. A device that reports no figure is never strained
by its disk."""
STRAINS = (STRAIN_QUEUE, STRAIN_MEMORY, STRAIN_DISK)
"""Every strain of a device, in the order `Capacity.strain` lists them (module docstring, point 7 of its list)."""
WORK_DISK_MIN_MIB = disk_gib(SIZES[0], SOLD) * 1024
"""The disk of the smallest work VM of the class sold (1 core, 15 GiB): the bound of `STRAIN_DISK`."""
CAPACITY_FIELDS = ("capacity", "capacity_low", "capacity_reasons", "memory_use", "load")
"""The fields `Capacity.fields` gives every device row of the API."""
MAX_COUNT = 9007199254740991
"""The largest `count` of the contracts (2^53 - 1)."""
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
    LOAD_UNKNOWN: WAITING_FOR_DEVICE,
    DEVICE_OUTDATED: WAITING_FOR_DEVICE,
    COMBINATION_UNAVAILABLE: WAITING_FOR_DEVICE,
    CREDIT_EXHAUSTED: WAITING_FOR_CREDIT,
    DEVICE_FAILED: INTERRUPTED,
}
"""Waiting reason -> category of the situation view (contracts/enums/task-states.json `scheduling_categories`)."""


def score(cpu_use_pct: int, memory_use_pct: int) -> int:
    """The load score of a device (ADR-819 section 1): the larger of its CPU use and its RAM use in whole percent, at
    most 100. A device is as loaded as its scarcer resource."""
    return min(LOAD_FULL_PCT, max(cpu_use_pct, memory_use_pct))


def measurement(capacity: Mapping[str, Any]) -> tuple[int, int] | None:
    """The load measurement of a heartbeat's capacity (`cpu_use_pct`, `memory_use_pct`); None for a heartbeat that
    carries none (`agent_hub.stream.ws.parse_heartbeat` accepts both figures or neither)."""
    cpu, memory = (capacity.get(key) for key in LOAD_KEYS)
    return None if cpu is None or memory is None else (cpu, memory)


FREE_FULL_MILLI = 1000
"""A wholly free share in thousandths (ADR-2020 D-2020-15): the free figure and its shares run from 0 to this."""
FREE_CPU, FREE_MEMORY, FREE_DISK = "cpu", "memory", "disk"
FREE_BINDINGS = (FREE_CPU, FREE_MEMORY, FREE_DISK)
"""The resources of the free figure, in the order a tie names the binding one (`free_share`)."""
DISK_SIZE = "disk_container_size_mib"
"""The size of the APFS container of the VM storage in a heartbeat's capacity (contracts/changes/FREE-FIGURE.md),
measured by the device; the whole the disk share of the free figure is relative to."""


@dataclass(frozen=True)
class Free:
    """The free capacity of a device at one measurement (ADR-2020 D-2020-15, `free_share`), in thousandths: the figure
    (`milli`), the resource that binds it and its three shares. `milli` and `binding` are None while the disk share is
    unknown (`disk_milli` None): the hub never falls back to the two other shares or a default."""

    milli: int | None
    binding: str | None
    cpu_milli: int
    memory_milli: int
    disk_milli: int | None


def _share_milli(free: int, whole: int) -> int:
    """`free / whole` in thousandths, rounded down and clamped to 0..`FREE_FULL_MILLI` (`whole` above 0)."""
    return min(max(free, 0) * FREE_FULL_MILLI // whole, FREE_FULL_MILLI)


def free_share(
    cpu_use_pct: int, memory_use_pct: int, figures: Mapping[str, Any], reserved: diskroom.Reserved = diskroom.NONE
) -> Free:
    """The free capacity of a device (ADR-2020 D-2020-15, the owner's change of E-71 of 2026-12-22): the smallest of
    three free shares of the whole device, each clamped to 0..1 and kept in thousandths, rounded down so no rounding
    calls a device freer than it is. CPU `1 - cpu_use_pct / 100` and memory `1 - memory_use_pct / 100`, the load
    measurement of the same heartbeat (`LOAD_KEYS`); disk the room a new session VM may still be promised in the
    container (`diskroom.session_room_mib`: the measured free space less the reserve less the hub's `reserved` disk on
    the device) divided by the container's size (`DISK_SIZE`). The binding resource is the one with
    the smallest share, the first of `FREE_BINDINGS` among equal ones. Without the size (or a size of 0), without the
    disk figures or with incomplete ones (`diskroom.incomplete`) the disk share is unknown and the figure is None;
    beside figures the reservation was not judged against (`diskroom.REFUSED`) the disk share is 0. The device
    measures, the hub computes (E-76)."""
    cpu = _share_milli(LOAD_FULL_PCT - cpu_use_pct, LOAD_FULL_PCT)
    memory = _share_milli(LOAD_FULL_PCT - memory_use_pct, LOAD_FULL_PCT)
    size = figures.get(DISK_SIZE)
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0 or not diskroom.complete(figures):
        return Free(None, None, cpu, memory, None)
    room = diskroom.session_room_mib(figures, reserved)
    disk = _share_milli(room, size) if isinstance(room, int) else 0  # refused: no room is offered
    shares = dict(zip(FREE_BINDINGS, (cpu, memory, disk), strict=True))
    binding = min(FREE_BINDINGS, key=lambda name: shares[name])
    return Free(shares[binding], binding, cpu, memory, disk)


@dataclass(frozen=True)
class Load:
    """The newest stored load measurement of a device (`hub.device.load_score`, `load_measured_at`; with its two
    figures from the history row `hub.device_load` where a device list reads them), and the free figure of the same
    measurement (`hub.device.free_milli`, `free_binding`, with the three shares of the history row; ADR-2020
    D-2020-15)."""

    score: int
    measured_at: datetime
    """The hub's clock at the receipt of the heartbeat that carried the measurement."""
    cpu_use_pct: int | None = None
    memory_use_pct: int | None = None
    free: Free | None = None
    """The free figure of the measurement where a device list reads it; None for a placement, which reads the stored
    figure alone into `Candidate.free_milli` (ML-22)."""

    def age_seconds(self, now: datetime) -> int:
        """The seconds since the measurement, by the hub's clock, rounded up to whole seconds (0 for a time ahead of
        it): a score that is no longer fresh is never named with an age of `LOAD_FRESH_SECONDS` or less."""
        return max(-(-(now - self.measured_at) // timedelta(seconds=1)), 0)

    def fresh(self, now: datetime) -> bool:
        """The score was measured at most `LOAD_FRESH_SECONDS` before `now`."""
        return now - self.measured_at <= timedelta(seconds=LOAD_FRESH_SECONDS)


@dataclass(frozen=True)
class Capacity:
    """The capacity a device reports (02-data-model.md section 2.1, `device.capacity`; ADR-075 section 2)."""

    vm_memory_budget_mib: int = 0
    vm_memory_used_mib: int = 0
    pool_ready: int = 0
    disk_free_mib: int | None = None
    optional: Mapping[str, int] = field(default_factory=dict)
    """The reported optional counters and settings (for the device lists)."""

    @classmethod
    def of(cls, value: Mapping[str, Any] | None) -> Capacity:
        """The capacity of a stored `device.capacity` (missing or malformed counters are 0, `counters.count`)."""
        found = value if isinstance(value, Mapping) else {}
        optional = {key: counters.count(found[key]) for key in OPTIONAL_KEYS if key in found}
        return cls(
            **{key: counters.count(found.get(key)) for key in CAPACITY_KEYS},
            disk_free_mib=optional.get("disk_free_mib"),
            optional=optional,
        )

    @property
    def free_memory_mib(self) -> int:
        """The free part of the VM memory budget."""
        return max(self.vm_memory_budget_mib - self.vm_memory_used_mib, 0)

    @property
    def measured_ram_mib(self) -> int | None:
        """The RAM the real host has free for a new VM beyond its reserve, as the device measured it
        (`memory_measured_free_mib`; a runner before CAPACITY-STATE reports only `memory_free_mib`); None for a runner
        that reports neither. Never the room a promise leaves."""
        found = self.optional
        return found.get("memory_measured_free_mib", found.get("memory_free_mib"))

    @property
    def host_free_mib(self) -> int:
        """The measured free RAM (`measured_ram_mib`) less what the work VMs waiting in the device's queue will take
        (`memory_queued_mib`, contracts/changes/CAPACITY-STATE.md); 0 for a runner that does not report it. A runner
        before CAPACITY-STATE reports no queue and took it out of `memory_free_mib` itself, so the figure is the same
        for both."""
        return max((self.measured_ram_mib or 0) - self.optional.get("memory_queued_mib", 0), 0)

    @property
    def free_ram_mib(self) -> int:
        """The RAM free for a new VM: the measured one less the queue (`host_free_mib`), for a runner that reports no
        measurement the free part of the VM memory budget (`free_memory_mib`)."""
        return self.free_memory_mib if self.measured_ram_mib is None else self.host_free_mib

    def _short(self, free_mib: int) -> bool:
        """`free_mib` is less than a tenth of the RAM above the reserve (exact integer form; a device without that RAM
        is short)."""
        return self.vm_memory_budget_mib == 0 or free_mib * LOW_DIVISOR < self.vm_memory_budget_mib

    def _memory_reasons(self) -> list[str]:
        """The memory part of `reasons`: what is short of the RAM a new VM needs, by the runner's counters."""
        free = self.optional.get("memory_free_mib")
        if free is None:
            return [REASON_UNREPORTED]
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
        """The reasons of the capacity warning (module docstring, `CAPACITY_REASONS`): what is short of the memory - the
        really free RAM (`memory`), the promise (`promised`), and the queue whose VMs leave too little once they have
        their RAM (`queued`); `unreported` for a device that reported no free memory. Empty while nothing is short."""
        return tuple(self._memory_reasons())

    @property
    def low(self) -> bool:
        """The capacity warning (module docstring): something is short or not known (`reasons`)."""
        return bool(self.reasons)

    @property
    def ram_short(self) -> bool:
        """The really free RAM is short, alone or once the queue has its RAM (the reasons `memory` and `queued`): what
        a decision may read of the capacity warning. The promise and a missing report are shown only."""
        return not {REASON_MEMORY, REASON_QUEUED}.isdisjoint(self._memory_reasons())

    def strain(self) -> tuple[str, ...]:
        """Why a new session's work would wait on this device (module docstring, point 7 of its list; `STRAINS`):
        `queue` while work VMs wait there for their RAM, `memory` while the really free RAM is short (`ram_short`),
        `disk` while its disk holds not even the smallest work VM. Empty for a device with room for the work."""
        found: list[str] = []
        figures = self.optional
        if figures.get("memory_queued_mib", 0) > 0:
            found.append(STRAIN_QUEUE)
        if self.ram_short:
            found.append(STRAIN_MEMORY)
        if _disk_strained(figures, max(WORK_DISK_MIN_MIB, figures.get(diskroom.BASE, 0))):
            found.append(STRAIN_DISK)
        return tuple(found)

    def warning(self) -> dict[str, Any]:
        """`capacity_low` and `capacity_reasons` of a device in the API's device lists (03-api.md section 4.6.2)."""
        reasons = self.reasons
        return {"capacity_low": bool(reasons), "capacity_reasons": list(reasons)}

    def memory_use(self) -> dict[str, Any]:
        """`memory_use` of the device lists: the memory the host really uses (`vm_memory_used_mib`, at most the budget)
        of the RAM above its reserve (`vm_memory_budget_mib`), the used share (0 without RAM), whether the host itself
        is short of memory (`short`: `reasons` names the really free memory, not the promise, the queue alone or a
        missing report) and the free RAM under which a memory figure is short (`low_below_mib`, a tenth of the
        budget)."""
        budget = self.vm_memory_budget_mib
        used = min(budget, self.vm_memory_used_mib)
        return {
            "used_mib": used,
            "budget_mib": budget,
            "share": 0 if budget == 0 else used / budget,
            "short": REASON_MEMORY in self._memory_reasons(),
            "low_below_mib": budget / LOW_DIVISOR,
        }

    def fields(self, load: Mapping[str, Any] | None) -> dict[str, Any]:
        """The capacity fields of every device row of the API (03-api.md section 4.5): the reported `capacity`, the
        warning `capacity_low` with its `capacity_reasons` (`warning`), `memory_use` and the device's `load`
        (`agent_hub.scheduler.load.load_json`; null for a device that never reported a measurement)
        (`CAPACITY_FIELDS`)."""
        warning = self.warning()
        values = (
            self.json(),
            warning["capacity_low"],
            warning["capacity_reasons"],
            self.memory_use(),
            None if load is None else dict(load),
        )
        return dict(zip(CAPACITY_FIELDS, values, strict=True))

    @property
    def disk_ok(self) -> bool:
        """Room on the disk for a new VM of an unknown size (always when the device does not report its free disk): the
        bound of a device's own list, never of a placement, which knows its need (`Candidate.disk_short`)."""
        return self.disk_free_mib is None or self.disk_free_mib >= NEW_VM_DISK_MIB

    def json(self) -> dict[str, Any]:
        """The capacity object of the API (the optional counters only when reported)."""
        found: dict[str, Any] = {key: getattr(self, key) for key in CAPACITY_KEYS}
        found.update(self.optional)
        return found


@dataclass(frozen=True)
class Vm:
    """A live VM of the workgroup on a candidate: `running`, `stopped` or `other`, its occupying sessions and whether it
    takes one more (`agent_hub.scheduler.sessionvms`)."""

    vm_id: str
    state: str
    sessions: int = 0
    disk_mib: int = 0
    """Its disk (`hub.vm.disk_gib`); 0 when unknown."""
    programs: frozenset[str] = frozenset()
    """The agent programs of its sessions that have not ended, also of the ones on their way to it; empty: any."""
    room: bool = False
    """It runs and really has room for one more session (`agent_hub.scheduler.sessionroom.takes`)."""
    outdated: bool = False
    """Its device reports a newer image for it: it drains, and takes a session only where no new VM can be had."""
    place: tuple[int, int] = (0, 0)
    """Its place among the VMs that take a session, smaller first (the order of ADR-1872)."""

    def of(self, program: str) -> bool:
        """A session of `program` may share it: it holds no session of another program (ADR-3028)."""
        return self.programs <= {program}


def best_vm(vms: Iterable[Vm], program: str, *, first: str | None = None, outdated: bool = False) -> Vm | None:
    """The VM a new session of `program` joins: of the running ones of its program with room (`outdated`: of those that
    drain instead) the VM `first` when it is one of them, else the first by `place`, ties by VM ID."""
    fitting = [vm for vm in vms if vm.room and vm.outdated == outdated and vm.of(program)]
    return min(fitting, key=lambda vm: (vm.vm_id != first, vm.place, vm.vm_id), default=None)


def _disk_strained(figures: Mapping[str, int], smallest: int) -> bool:
    """`STRAIN_DISK`: not even the smallest work VM fits the device's disk now. From the measured figures (the room per
    volume, `diskroom.binding_room_mib`; incomplete ones count as no room), else from the former figure of a runner
    before DISK-MEASURED.md (`workvm_disk_room_mib` plus what a start reclaims); a device without either is never
    strained by its disk."""
    if any(key in figures for key in diskroom.MEASURED):
        measured = diskroom.binding_room_mib(figures, work=True)
        return measured is None or measured < diskroom.start_mib(smallest)
    room = figures.get(diskroom.ROOM)
    return room is not None and room + figures.get(diskroom.RECLAIM, 0) < smallest


@dataclass(frozen=True)
class Fit:
    """Whether a candidate has room for one more session and where it would start: its level (1 a running VM of the
    workgroup, 2 a stopped one, 3 a new VM; 0 = no room) and whether that needs a new VM. The level says yes or no
    (`level > 0`) and gives the countdown estimate; `reuse` orders (ADR-3028)."""

    level: int
    new_vm: bool
    short: str = field(default="", compare=False)
    """What was short where there is no room (level 0), for the placement log: `cpu need=… free=…` in cores,
    `memory need_mib=… free_mib=…` or `disk need_mib=… free_mib=…`; not part of the decision."""
    reuse: int = field(default=REUSE_NONE, compare=False)
    """What the session uses there, the cheaper first: `REUSE_JOIN` a running VM of its program with room,
    `REUSE_AWAIT` one on its way, `REUSE_RESTART` a stopped one, `REUSE_NONE` a new VM, `REUSE_LAST` a running one that
    drains for a newer image, because nothing else fits."""

    @property
    def charged(self) -> bool:
        """The session needs the CPU, RAM and disk of a whole VM: a new one or a restarted one."""
        return self.reuse in (REUSE_RESTART, REUSE_NONE)


@dataclass(frozen=True)
class Candidate:
    """A device assigned to the workgroup: presence, capacity, the workgroup's VMs there and its pending sessions."""

    device_id: str
    online: bool
    capacity: Capacity
    vms: tuple[Vm, ...] = ()
    pending: int = 0
    """Sessions of the workgroup placed on this device that have no VM yet; shown, and decides nothing."""
    program: str = CLAUDE_CODE
    """The agent program of the session being placed: it shares a VM only with sessions of that program (ADR-3028)."""
    awaiting: Mapping[str, int] = field(default_factory=dict)
    """By program the workgroup's sessions placed on this device a moment ago that wait for a VM of their own there
    (`agent_hub.scheduler.sessionvms.AWAIT`)."""
    refused: bool = False
    """The device refused a session of any workgroup with `capacity_exhausted` and has not reported since: no
    candidate until its next heartbeat (ADR-819 section 5, point 7, ADR-2928)."""
    standing: tuple[refusals.Refused, ...] = ()
    """The refused VM starts of the device whose figures have not changed since (`agent_hub.scheduler.refusals`): it
    gets no new VM of their need or more."""
    keys: bool = True
    """False for a device assigned only through the organization that lacks a wrap it needs (workgroup, org or owner
    credential key)."""
    org_only: bool = False
    """Assigned only through the organization (its keys come by catch-up)."""
    reaches: bool = True
    """False for a device that opens none of the subscriptions the session may run on while another candidate does
    (point 2a, `agent_hub.scheduler.load.with_reach`)."""
    pinned_vm: str | None = None
    """A chosen VM (its state gives the estimate); None when no VM is chosen or the chosen one is gone."""
    unpaid: bool = False
    """A platform device while the org's credit is used up (KOR-31, ADR-062): never chosen."""
    load: Load | None = None
    """The device's newest stored load measurement; None for a device that never reported one."""
    start_failures: int = 0
    """Start failures on the device in the window of `agent_hub.scheduler.health` (point 8)."""
    prompts_waiting: int = 0
    """Prompts that wait too long for their delivery on the device (`agent_hub.scheduler.delivery`, point 9)."""
    reports_behind: float = 0.0
    """The seconds the reports of the device run behind, 0 up to `delivery.BEHIND_SECONDS` (point 9)."""
    runs_model: bool = True
    """False for a device that has not announced `task.model` while the task's model is chosen (point 3)."""
    below_minimum: bool = False
    """The device's running runner is below the minimum runner version or named none (point 1a, KONZEPT E-89)."""
    occupancy: int = 0
    """The device's active and reserved work units across every organization (`agent_hub.scheduler.occupancy.counts`,
    ADR-1452): what the order balances."""
    cores: int = 0
    """The CPU cores the device reports (`occupancy.cores`); 0 when it reports none. Its weight in the order
    (`occupancy.weights`)."""
    turn: int = -1
    """The decision's round, the same for every candidate of it (`occupancy.next_turn`, from 0, set by
    `agent_hub.scheduler.load.refreshed`); -1 outside a decision of the database."""
    session_cpus: int = 0
    """The cores of the workgroup's session VM (`hub.wg.session_vm_cpus`); 0 when unknown."""
    session_disk_mib: int = 0
    """The disk of one new session VM of the workgroup on this device: 15 GiB per core of its class
    (`agent_hub.vm_size.disk_gib`); 0 when unknown (then `NEW_VM_DISK_MIB` stands in)."""
    session_memory_mib: int = 0
    """The RAM of one new session VM of the workgroup on this device (`agent_hub.vm_size.memory_mib` of its class); 0
    when unknown."""
    reserved: diskroom.Reserved = diskroom.NONE
    """What the hub promised on the device that its last measurement does not hold (`diskroom.reservations`), of every
    workgroup alike; read again after the placement lock (`load.refreshed`)."""
    read_at: datetime | None = None
    """The hub clock of `load.candidates`: `load.refreshed` reads `reserved` again at it; None: kept as given."""
    free_milli: int | None = None
    """The device's stored free figure in thousandths (`hub.device.free_milli`, ADR-2020 D-2020-15), which the order
    takes in the place of the score (`order`, ML-22); None for a device without a figure and while the switch
    `placement_free_figure` is off (`agent_hub.scheduler.load.candidates`): then the device is ordered as before."""

    def cpu_short(self, cpus: int) -> str:
        """The CPU the device lacks for a VM of `cpus` cores, as `Fit.short` names it; empty when its cores times the
        share its load measurement leaves free hold them (exact integer form) beside the cores of the image builds its
        report does not show yet (`diskroom.Reserved.image_cpus`), which are part of the need it names. A device that
        does not report its cores or whose CPU use is not known is not judged by it (`judge` asks for a fresh
        measurement of its own)."""
        used = None if self.load is None else self.load.cpu_use_pct
        if self.cores <= 0 or used is None:
            return ""
        cpus += self.reserved.image_cpus
        free_pct = self.cores * max(LOAD_FULL_PCT - used, 0)
        if cpus * LOAD_FULL_PCT <= free_pct:
            return ""
        return f"cpu need={cpus} free={free_pct // LOAD_FULL_PCT}.{free_pct % LOAD_FULL_PCT:02d}"

    @property
    def memory_need_mib(self) -> int:
        """The RAM one new session VM takes on the device: its memory and its host share (`diskroom.footprint_mib`); 0
        when its size is unknown."""
        return diskroom.footprint_mib(self.session_memory_mib) if self.session_memory_mib else 0

    @property
    def disk_need_mib(self) -> int:
        """The disk one new session VM is charged at its start (`diskroom.start_mib`)."""
        return diskroom.start_mib(self.session_disk_mib or NEW_VM_DISK_MIB)

    def start_short(self) -> str:
        """What keeps a new session VM off the device, as `Fit.short` names it: its CPU, its RAM, its disk, or a refusal
        of such a VM that still stands (`refusals.holds`); empty when it holds the VM."""
        return (
            self.cpu_short(self.session_cpus)
            or self.memory_short(self.memory_need_mib)
            or self.disk_short()
            or refusals.holds(self.standing, self.memory_need_mib, self.disk_need_mib)
        )

    def memory_short(self, need_mib: int) -> str:
        """The RAM the device lacks for a VM of `need_mib`, as `Fit.short` names it; empty when the measured free RAM
        less the queue (`Capacity.host_free_mib`) and less every promise since the measurement
        (`diskroom.Reserved.memory_mib`) holds it. A device that does not report its free RAM is not judged by it (no
        figure is guessed)."""
        if self.capacity.measured_ram_mib is None:
            return ""
        free = self.capacity.host_free_mib - self.reserved.memory_mib
        return "" if need_mib <= free else f"memory need_mib={need_mib} free_mib={free}"

    def disk_short(self) -> str:
        """The disk the device lacks for one new session VM (`diskroom.start_mib` of its disk), as `Fit.short` names it;
        empty when it fits: the container's room less every reservation (`diskroom.session_room_mib`), for an older
        runner its free disk less the reserve and them. Incomplete figures never fit, nor figures the reservation was
        not judged against (`diskroom.REFUSED`, `free_mib=unknown`); a device that reports no disk always does."""
        need = self.disk_need_mib
        room = diskroom.session_room_mib(self.capacity.optional, self.reserved)
        if isinstance(room, diskroom.Refusal):
            return f"disk need_mib={need} free_mib=unknown"
        if room is None:
            if self.capacity.disk_free_mib is None:
                return ""
            room = self.capacity.disk_free_mib - diskroom.reserve_mib() - self.reserved.container_mib
        return "" if need <= room else f"disk need_mib={need} free_mib={room}"

    def awaited(self) -> bool:
        """A VM of the session's program is on its way on this device, already charged there, and still has room for
        this session once the ones that wait for it run (`sessionroom`): the runner lets it wait for that VM."""
        waiting = self.awaiting.get(self.program, 0)
        if waiting == 0 or not self.session_cpus or not self.session_memory_mib:
            return False
        return waiting % sessionroom.burst(self.session_cpus, self.session_memory_mib) != 0

    def fit(self) -> Fit:
        """The room for one more session (module docstring, point 5): in a running session VM of its program there, in
        one on its way, else in a stopped or a new one, which the device's free CPU, RAM and disk must hold."""
        if best_vm(self.vms, self.program, first=self.pinned_vm) is not None:
            return Fit(1, False, reuse=REUSE_JOIN)
        if self.awaited():
            return Fit(3, False, reuse=REUSE_AWAIT)
        short = self.start_short()
        if short:
            last = best_vm(self.vms, self.program, first=self.pinned_vm, outdated=True)
            return Fit(0, False, short) if last is None else Fit(1, False, reuse=REUSE_LAST)
        if any(vm.state == STOPPED and vm.of(self.program) for vm in self.vms):
            return Fit(2, False, reuse=REUSE_RESTART)
        return Fit(3, True)

    def estimate_ms(self, fit: Fit) -> int:
        """The countdown estimate when this device is chosen with `fit`."""
        if fit.level == 1:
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
    """The placement log's text (`_placed`): the chosen device's score, the scores of all candidates and the devices
    that were not eligible; not part of the decision."""


@dataclass(frozen=True)
class NoPlacement:
    """No device: the reason shown to the user (03-api.md section 4.6.2)."""

    reason: str
    detail: str = field(default="", compare=False)
    """The devices that were not eligible, each with the first point it failed on (`not_eligible=…`, the hub's log
    of a session that waits with `load_unknown`); empty where no candidates were judged. Not part of the decision."""


Decision = Placement | NoPlacement

AFTER_ANSWER = NoPlacement("")
"""The decision of a new session that a request creates and leaves for the scheduler's worker right after its answer
(ADR-2431): the session waits without a device, its task `scheduling` without a reason (`state_reason` null, the
situation view's `queued`), until the worker places it by the rule of every waiting session
(`agent_hub.scheduler.reschedule`) or gives it the scheduler's reason. The empty reason is stored as null
(`agent_hub.sessions.lifecycle.place`); `after_answer` records the worker's signal."""
WAITING_SIGNAL = "sessions.waiting"
"""The internal signal `{wg_id}` of a request that left waiting sessions of the workgroup for the scheduler's worker
(`after_answer`; its subscriber is `agent_hub.scheduler.signals.on_waiting`)."""
RETRY_SIGNAL = "sessions.model_retry"
"""The internal signal `{owner_id}` of a credential write that left attempts of the owner's tasks for the scheduler's
worker (`agent_hub.sessions.model_retry.after_credential` beyond its `IN_REQUEST`; its subscriber is
`agent_hub.scheduler.signals.on_model_retry`, ADR-2431)."""


def after_answer(effects: Effects, wg_id: Any) -> None:
    """Leave the placement of the workgroup's waiting sessions for the scheduler's worker right after the answer
    (ADR-2431): the signal `WAITING_SIGNAL` goes out with the request's other effects after its commit, once per
    workgroup and request, and its subscriber queues the re-scheduling of the workgroup on the worker."""
    ids: dict[str, UUID | int | str] = {"wg_id": UUID(str(wg_id))}
    if (WAITING_SIGNAL, ids) not in effects.signals:
        effects.signal(WAITING_SIGNAL, **ids)


@dataclass(frozen=True)
class Judged:
    """The candidates of one decision: the eligible ones with the score the decision uses and their fit, in the order
    of the decision (`order`), and every other one with the first point it failed on; the weight of every eligible
    device (`occupancy.weights`)."""

    eligible: tuple[tuple[int, Candidate, Fit], ...]
    not_eligible: tuple[tuple[Candidate, str], ...]
    weights: Mapping[str, int] = field(default_factory=dict)


def _absent(item: Candidate) -> str | None:
    """The first of the points online, the minimum runner version, keys, a subscription it opens, paid and the task's
    model a candidate fails on (module docstring, points 1-3)."""
    if not item.online:
        return "offline"
    if item.below_minimum:
        return BELOW_MINIMUM_VERSION
    if not item.keys:
        return "keys"
    if not item.reaches:
        return NO_SUBSCRIPTION
    if item.unpaid:
        return "unpaid"
    return None if item.runs_model else "outdated"


def delayed(item: Candidate) -> bool:
    """Too many prompts wait for their delivery on the device, or its reports run behind (module docstring, point 9)."""
    return item.prompts_waiting >= DELAYED_THRESHOLD or item.reports_behind > BEHIND_SECONDS


def _delay(item: Candidate) -> str:
    """The reason of a delayed device in the placement log: its late prompts, else the seconds its reports run
    behind."""
    if item.prompts_waiting >= DELAYED_THRESHOLD:
        return f"delayed({item.prompts_waiting})"
    return f"behind({item.reports_behind:.0f}s)"


def judge(
    candidates: Iterable[Candidate],
    now: datetime,
    *,
    strain: bool = False,
    reuse: bool = False,
    avoid: str | None = None,
) -> Judged:
    """Which candidates are eligible at `now` (module docstring): the yes or no of every point in its order, the
    first failed point named as the placement log names it - `offline`, `below_minimum_version` (its runner is below
    the minimum runner version, KONZEPT E-89), `keys`, `subscriptions` (it opens no subscription the session may run
    on while another candidate does, point 2a), `unpaid`, `outdated` (it does not run
    the task's chosen model), `none` (the device never
    reported a score), `stale(<seconds>)` (its score is older than `LOAD_FRESH_SECONDS`), `full(<what>)` (no room for
    the session, and what is short with the need and what is free, `Fit.short`), `refused` (it refused a session
    since its last report), and with `strain` (a new session, `choose`) `strained(<strains>)` (its work would wait while
    another device that passed the points before has room for it, point 7 of the module docstring, ADR-910; the strains
    joined by `+`). Without `strain` (the targets of ADR-631, `agent_hub.capacity.room.eligible`) that point is left
    out: their own room test decides. With `reuse` (a new session, `choose`) before it `running_vm_elsewhere` (point 5a,
    `_reusing`; `avoid` as `choose` takes it). Then `failing(<n>)` (point 8, with and without `strain`). The eligible
    ones are in the order of the decision (`order`, ADR-1452), a delayed device last; `choose` leaves it out
    (point 9)."""
    eligible: list[tuple[int, Candidate, Fit]] = []
    others: list[tuple[Candidate, str]] = []
    for item in candidates:
        fit = item.fit()
        load = item.load
        reason = _absent(item)
        if reason is not None:
            others.append((item, reason))
        elif load is None:
            others.append((item, "none"))
        elif not load.fresh(now):
            others.append((item, f"stale({load.age_seconds(now)})"))
        elif fit.level == 0:
            others.append((item, f"full({fit.short})"))
        elif item.refused:
            others.append((item, "refused"))
        else:
            eligible.append((load.score, item, fit))
    if reuse:
        eligible, passed = _reusing(eligible, avoid)
        others.extend((item, NEW_VM_ELSEWHERE) for item in passed)
    # a strained device only while every device that passed the points before is strained (ADR-910)
    strains = {row[1].device_id: row[1].capacity.strain() for row in eligible} if strain else {}
    if strain and not all(strains.values()):
        others.extend(
            (item, f"strained({'+'.join(strains[item.device_id])})")
            for _score, item, _fit in eligible
            if strains[item.device_id]
        )
        eligible = [row for row in eligible if not strains[row[1].device_id]]
    # a device with repeated start failures only while every device that passed the points before fails (point 8)
    failing = {row[1].device_id for row in eligible if row[1].start_failures >= FAILING_THRESHOLD}
    if failing and len(failing) < len(eligible):
        others.extend(
            (item, f"failing({item.start_failures})") for _score, item, _fit in eligible if item.device_id in failing
        )
        eligible = [row for row in eligible if row[1].device_id not in failing]
    weights = occupancy.weights({row[1].device_id: row[1].cores for row in eligible})
    return Judged(tuple(order(eligible, weights, strain=strain)), tuple(others), weights)


def _reusing(
    eligible: list[tuple[int, Candidate, Fit]], avoid: str | None
) -> tuple[list[tuple[int, Candidate, Fit]], list[Candidate]]:
    """Point 5a (ADR-3028): the devices where the session uses what is there best (`Fit.reuse`), and the others, which
    are left out. The device `avoid`, one that keeps failing (point 8) and one whose runner delivers late (point 9)
    offer nothing to join while another device is there: then only the others are compared, and those points judge them
    as before."""
    steady = [row for row in eligible if row[1].start_failures < FAILING_THRESHOLD] or eligible
    prompt = [row for row in steady if not delayed(row[1])] or steady
    sound = [row for row in prompt if row[1].device_id != avoid] or eligible
    best = min((row[2].reuse for row in sound), default=REUSE_NONE)
    if best == REUSE_NONE:
        # a new VM everywhere: only a device whose last resort is a draining VM is left out
        kept = [row for row in eligible if row[2].reuse != REUSE_LAST]
    else:
        kept = [row for row in sound if row[2].reuse == best]
    ids = {row[1].device_id for row in kept}
    return kept, [row[1] for row in eligible if row[1].device_id not in ids]


def order(
    eligible: Iterable[tuple[int, Candidate, Fit]], weights: Mapping[str, int], *, strain: bool
) -> list[tuple[int, Candidate, Fit]]:
    """The whole order of the eligible devices (ADR-1452 amending ADR-819 section 4; ADR-1284): every device whose
    runner is not delayed before one whose runner is (`delayed`, point 9; every caller that orders the devices again
    keeps this first), then, with `strain`, the least strained device (`room_key`; equal for every device that is not
    strained), then the smallest occupancy once it takes
    the work (`occupancy.after`), then the lowest stored score - or the highest free figure
    (`free_key`, ML-22) -, then the turn of the decision's round (`occupancy.turn` with `occupancy.round_of`: the hub's
    counter the candidates carry, `Candidate.turn` from `occupancy.next_turn`; for candidates of no database decision
    the sum of their units), so equal devices take turns."""
    rows = list(eligible)
    round_ = occupancy.round_of((row[1].occupancy for row in rows), (row[1].turn for row in rows))
    ranks = occupancy.turns(row[1].device_id for row in rows)
    by_free = free_ordered(row[1] for row in rows)

    def key(row: tuple[int, Candidate, Fit]) -> tuple[Any, ...]:
        value, item, fit = row
        return (
            delayed(item),
            room_key(item, fit) if strain else NOT_STRAINED,
            occupancy.after(item.occupancy, weights.get(item.device_id, 1)),
            free_key(item, value, by_free=by_free),
            occupancy.turn(ranks, round_, item.device_id),
        )

    return sorted(rows, key=key)


def failing_last(candidates: Iterable[Candidate]) -> list[Candidate]:
    """`candidates` in the order of a decision that tests their room only afterwards (a placed test run, a placed work
    VM; `order` without `strain`): the devices without repeated start failures, then the ones with them (point 8,
    ADR-4588). Each group is weighed and ordered by itself, so a failing device decides neither the weights nor whose
    turn it is among the others. One without a load score is left out."""
    rows = [(item.load.score, item, item.fit()) for item in candidates if item.load is not None]
    steady = [row for row in rows if row[1].start_failures < FAILING_THRESHOLD]
    failing = [row for row in rows if row[1].start_failures >= FAILING_THRESHOLD]
    return [
        item
        for group in (steady, failing)
        for _score, item, _fit in order(
            group, occupancy.weights({row[1].device_id: row[1].cores for row in group}), strain=False
        )
    ]


def free_ordered(items: Iterable[Candidate]) -> bool:
    """Whether a decision orders its devices of equal occupancy by the free figure (ADR-2020 D-2020-15, ML-22): when
    every one of them has one (`Candidate.free_milli`, set only while the switch `placement_free_figure` is on). A
    device without a figure is never given one - no fallback, no default (D-2020-15) -, and a score and a free figure
    measure different things, so while one device lacks it the whole decision keeps the score, as before."""
    found = list(items)
    return bool(found) and all(item.free_milli is not None for item in found)


def free_key(item: Candidate, score_pct: int, *, by_free: bool) -> int:
    """The place of the score in the order (`order`, `free_ordered`): the free figure, the freer device first (its
    negative), when the decision orders by it; else the score, the lower first, as before."""
    return -(item.free_milli or 0) if by_free else score_pct


NOT_STRAINED = (0, 0, 0)
"""The `room_key` of a device that is not strained: every such device is ordered by its score alone."""


def room_key(item: Candidate, _fit: Fit | None = None) -> tuple[int, int, int]:
    """How strained a device is for a new session's work (ADR-1284, the owner's rule of 2026-12-15 "always where the
    device is least loaded"), smaller first (`strain_key` of its capacity). `NOT_STRAINED` for a device that is not
    strained (`Capacity.strain` empty). So among devices that are all strained, one with RAM and a short queue comes
    before a full one, whatever their scores; the occupancy and the score order only what this key leaves equal."""
    return strain_key(item.capacity)


def strain_key(capacity: Capacity) -> tuple[int, int, int]:
    """`room_key` of a device's capacity alone (also of a device a task waits on, `agent_hub.capacity.stuck`): whether
    its really free RAM is short, whether its disk holds no work VM now, and the RAM its queue waits for in MiB."""
    strains = capacity.strain()
    if not strains:
        return NOT_STRAINED
    return (int(STRAIN_MEMORY in strains), int(STRAIN_DISK in strains), capacity.optional.get("memory_queued_mib", 0))


def _not_eligible(judged: Judged) -> str:
    """`not_eligible=<device>:<reason>,...` of the placement log (`-` for none)."""
    return f"not_eligible={','.join(f'{item.device_id}:{reason}' for item, reason in judged.not_eligible) or '-'}"


def _placed(judged: Judged, *, pinned: bool, left: str = "") -> str:
    """The placement log's text for the first eligible candidate of `judged` (ADR-819 section 11): its score, whether
    the session needs a new VM there, whether it is the chosen device (`pinned`), the chosen device that was left with
    the point it failed on (`left`: `preferred=<device>:<reason>`, rule E-78), every eligible device with the score the
    decision used in the order of the decision, every other device with the first point it failed on, and - for a
    decision of the database - its round (`round=`, the hub's counter `occupancy.next_turn`), so a tie between equal
    devices can be replayed from the log (ADR-1452); when the decision orders by the free figure (`free_ordered`, ML-22)
    also every eligible device's figure in thousandths (`free=`)."""
    score_pct, _item, fit = judged.eligible[0]
    listed = ",".join(f"{item.device_id}:{value}" for value, item, _fit in judged.eligible)
    occupied = occupancy.text(
        (item.device_id, item.occupancy, judged.weights.get(item.device_id, 1))
        for _value, item, _fit in judged.eligible
    )
    counter = max((item.turn for _value, item, _fit in judged.eligible), default=-1)
    free = (
        " free=" + ",".join(f"{item.device_id}:{item.free_milli}" for _value, item, _fit in judged.eligible)
        if free_ordered(item for _value, item, _fit in judged.eligible)
        else ""
    )
    return (
        f"score={score_pct} new_vm={'yes' if fit.new_vm else 'no'} pinned={'yes' if pinned else 'no'}"
        f"{f' {left}' if left else ''} candidates={listed} {occupied}{free} {_not_eligible(judged)}"
        f"{f' round={counter}' if counter >= 0 else ''}"
    )


def _fresh(item: Candidate, now: datetime) -> bool:
    return item.load is not None and item.load.fresh(now)


def _reason(items: list[Candidate], now: datetime) -> str:
    """Why nothing is eligible (module docstring): `device_outdated` when no candidate runs the task's model, or when
    the candidates that run it have an online device only below the minimum runner version (KONZEPT E-89), else the
    reason among the candidates that run it and meet the minimum - a device that does not counts for no other
    reason."""
    if items and not any(item.runs_model for item in items):
        return DEVICE_OUTDATED
    running = [item for item in items if item.runs_model]
    current = [item for item in running if not item.below_minimum]
    if not any(item.online for item in current) and any(item.online for item in running):
        return DEVICE_OUTDATED
    return _reason_among(current, now)


def _reason_among(items: list[Candidate], now: datetime) -> str:
    online = [item for item in items if item.online]
    if not online:
        return DEVICE_OFFLINE
    if any(item.unpaid for item in online):
        return CREDIT_EXHAUSTED
    keyed = [item for item in online if item.keys]
    # online, with the keys and paid, but none of them with a fresh score: nothing is known about their load
    if keyed and not any(_fresh(item, now) for item in keyed):
        return LOAD_UNKNOWN
    if any(not item.keys and item.fit().level > 0 for item in online):
        return KEYS_PENDING
    return CAPACITY_EXHAUSTED


def _delivering(judged: Judged) -> Judged:
    """`judged` for a new session (point 9): without the delayed devices, each named with its `_delay`, while another
    eligible one is not delayed. The others are weighed and ordered among themselves (`order`), so a device left out
    decides neither their weights nor whose turn it is."""
    late = [item for _score, item, _fit in judged.eligible if delayed(item)]
    if not late or len(late) == len(judged.eligible):
        return judged
    kept = [row for row in judged.eligible if not delayed(row[1])]
    weights = occupancy.weights({row[1].device_id: row[1].cores for row in kept})
    return Judged(
        tuple(order(kept, weights, strain=True)),
        (*judged.not_eligible, *((item, _delay(item)) for item in late)),
        weights,
    )


def choose(
    candidates: Iterable[Candidate], *, now: datetime, preferred: str | None = None, avoid: str | None = None
) -> Decision:
    """The placement of a new session at the hub's time `now` (module docstring): the chosen device `preferred` when
    it is eligible among all candidates, else the first eligible device in the order of the decision (`order`: the
    smallest occupancy once it takes the work, then the lowest stored score, then the turn of the round); `avoid`: a
    device the session's failed start - or a resume the hub's watchdog ended (`health.avoided`) - was on, left out of
    the devices the whole judgment found eligible while another one is (module docstring): points 7 to 9 are judged
    over all candidates first, so avoiding a device never makes one they leave out eligible. A chosen device
    the session's failed start was on is no preference for that attempt: it is avoided like any other device (rule
    E-78 point 6, the log names `preferred=<device>:avoided`)."""
    items = list(candidates)
    left = ""
    if preferred is not None and preferred == avoid and any(item.device_id == preferred for item in items):
        left = f"preferred={preferred}:avoided"
        # without its chosen VM the chosen device is judged like every other one
        items = [replace(item, pinned_vm=None) if item.device_id == preferred else item for item in items]
    elif any(item.device_id == preferred for item in items):
        judged = _delivering(judge(items, now, strain=True))
        for row in judged.eligible:
            if row[1].device_id == preferred:
                # the chosen device first, every other candidate as judged
                shown = Judged(
                    (row, *(other for other in judged.eligible if other is not row)),
                    judged.not_eligible,
                    judged.weights,
                )
                return Placement(row[1].device_id, row[1].estimate_ms(row[2]), detail=_placed(shown, pinned=True))
        reason = next(why for item, why in judged.not_eligible if item.device_id == preferred)
        left = f"preferred={preferred}:{reason}"
        # without its chosen VM the chosen device is judged like every other one
        items = [replace(item, pinned_vm=None) if item.device_id == preferred else item for item in items]
    judged = _delivering(judge(items, now, strain=True, reuse=True, avoid=avoid))
    if not judged.eligible:
        detail = _not_eligible(judged)
        return NoPlacement(_reason(items, now), detail=f"{left} {detail}" if left else detail)
    note = ""
    rest = tuple(row for row in judged.eligible if row[1].device_id != avoid)
    if avoid is not None and rest and len(rest) < len(judged.eligible):
        judged = replace(judged, eligible=rest)
        note = f" avoided={avoid}"
    _score, item, fit = judged.eligible[0]
    return Placement(
        device_id=item.device_id,
        estimate_ms=item.estimate_ms(fit),
        detail=_placed(judged, pinned=False, left=left) + note,
    )
