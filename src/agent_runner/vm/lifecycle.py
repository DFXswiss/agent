"""VM lifecycle of the runner (docs/platform/spec/05-runner.md sections 3.2-3.5 and 6.1 step 1, 03-api.md section
4.6.2, ADR-009).

`VmManager.ensure_vm(org_id, wg_id, vm=..., session_id=...)` carries out the VM the hub **named** for a session
(`vm.named`, rule E-110, 05-runner.md section 3.3) and returns it running. The device chooses nothing: it measures no
room, prefers no VM, passes none over, puts none in the place of the named one and repeats nothing. What it does with
the named VM follows from the VM's state alone:

- running: the session is booked there;
- stopped: it is restarted (`limactl start`) and the session booked there, also a VM of an older golden (the golden
  switch moves it in a pass of its own);
- not on the device and the order says what to make (`create`): a fresh clone of the newest ready golden under the ID
  and with the cores, RAM and disk of the order. A VM of the warm pool has an ID of the device's and is never given;
- somebody works on it now (`vm.claims`: its clone, its restart, a stop): this work is waited for, then the VM is looked
  at again. Two sessions named the same new VM get one VM.

Everything else ends the request with a `RunnerError`, which the session reports to the hub, and the hub decides what
happens next:

- `vm_start_failed` `sessions.vm`: the order names no VM (`decision_missing sessions.vm`, ADR-820 section 4);
- `vm_start_failed` `instance_missing`: the named VM is not on the device and the order does not say to make it, it is
  deleted, or its instance turned out to be gone when it was restarted (HOT-38);
- `vm_start_failed` `vm_foreign`: the VM is another workgroup's, a pool VM, or made for another task (ADR-112): the
  check against an order that would mix workgroups (ADR-820 section 3) stays on the device;
- `vm_start_failed` `vm_size_invalid`: the VM to make has a number of cores the device's class does not have;
- `vm_start_failed` `guest_unsupported`: its guest is below the minimum this runner supports while a supported golden is
  ready (`vm.guest_stand`, HOT-38): a session would hang there;
- `vm_set_aside`: it was set aside after a failed restart;
- `vm_start_failed`: its clone or its restart failed;
- `capacity_exhausted`: there is no room in memory or on the disk to make or start the VM (section 3.4, never for the
  cores, ADR-819 section 8), or the device has no ready golden yet (`golden`, KOR-67).

A VM whose restart failed (`limactl start` twice, e.g. `lima_timeout` both times, or a guest that never became
healthy for its workgroup) is **set aside** (HOT-34, `runner.vm_broken`): it stays stopped with its disk for the
analysis and never starts again, and the switch to a newer golden (which would delete it) leaves it alone. Setting
aside is logged (`runner.alert vm_broken`, once per VM) and shown in the metric `agent_runner_device_vms_broken`, which
the alert `agent-runner-vm-broken` watches. The VM goes only when the operator deleted its instance after the analysis
(`limactl delete`; the reconciliation then marks it `deleted`) or its workgroup is removed.

A VM **closed** by an operator (`agent-runner vm cordon VM_ID`, `runner.vm_cordon`; ADR-075 addendum 10) is a mark the
metrics and the doctor show; it changes nothing here: a session the hub names the VM for starts there. The cordon ends
with `vm uncordon`, or by itself once the VM is deleted or replaced (`replace_pass`, `vm.cordon_ended`).

A VM made for a session of a test workgroup (`dedicated=<task>`, the hub's `vm_dedicated`, ADR-112) is marked as made
for this task (`runner.vm.dedicated_task_id`): the golden switch leaves it alone, and `dedicated_pass()` (task
`vm-pool`) deletes it once no session on it lives any more and it was not used for `DEDICATED_GRACE_S`.

Every request is logged and counted (`VmEnv.placements`, `agent_runner_vm_placements_total{reason}`, 08-monitoring.md):
`runner.vm.placement wg_id= vm_id= reason=running|restart|new_vm|refused session_id= [cpus= memory_mib=] [code=
detail=] [vm_ms=]` - `vm_ms` from `WAIT_NOTED_S` on what the VM took, a wait for somebody else's work included (that
wait is also logged when it begins: `runner.vm.start_waits wg_id= for= vm_id= session_id=`).

The VM is held by a claim (`vm.claims`, ADR-2928) until the session row names it (`records.assign_session`), so nobody
stops it in between. A resume is not booked here (`book` False): its row keeps the VM it had until the guest of the
named one took it (`prompts.resume`), and `VmEnv.arriving` names it on the VM until `arrived` ends the attempt, so the
golden switch does not stop the VM under it.

Further rules:
- `health_pass()` (task `vm-idle`, every 5 s): a running VM whose guest fails the health probe 3 times in a row
  (unreachable, `broken`, or not assigned to its workgroup) is reported through `on_unreachable` (the session area
  leaves suspended and resuming sessions as they are and fails every other one with `guest_unreachable`, also an
  idle one, `SessionService.vm_unreachable`) and restarted once; when it fails
  again after that restart, or the restart fails, it stays stopped and is reported (`vm.unhealthy_stopped`). A VM left
  stopped is reported through `on_unreachable` once more after the stop, before anybody may start it again: a session
  that was suspended or resuming at the first report and ran by then fails like the others (`_left_stopped`). Until
  that report is done the session area suspends no session that runs in the VM (`handles_unhealthy`).
- A VM whose instance is gone when it is stopped (`LimaNotFound`, HOT-38) is never put back to `running`: its row is
  deleted at once (`_lost`, `vm.instance_missing`) and `rebuild_pass()` (task `vm-pool`) makes a fresh VM of the
  newest golden for its workgroup; the sessions continue from their checkpoints at their next prompt. A lost VM without
  a session that has not ended gets none: the workgroup's next session start makes its VM. The health probe finds a
  running VM without its instance, `missing_pass()` (task `vm-pool`) a stopped one, both without a restart.
- `replace_pass()` (task `vm-pool`) carries out `agent-runner vm replace VM_ID` with the steps of the golden switch
  and ends the cordons of VMs that are no longer live.
- `idle_pass()` (task `vm-idle`, every 60 s): a running VM without an active session whose last use is
  `decisions.idle.vm_s` ago is stopped; a running VM of an older size is stopped as soon as it has no session left that
  has not ended (neither active nor suspended; `vm.resized_stopped`), it takes no new ones. A restart of the runner
  ends no VM and no session (05-runner.md section 1.1): `reconcile()` only aligns the rows with Lima.
  "Last use" is the newest of creation, assignment, `last_session_at` (set by
  `touch(vm_id)`, which the session start calls on every session transition) and the session timestamps.
- `delete_workgroup(wg_id)`: every VM of an unassigned or archived workgroup (trigger: RUN-06) is deleted
  (`limactl delete -f`, row `deleted`, token file and journal cursor removed).
- Before a running workgroup VM is stopped (`_stop`: idle, LRU, unhealthy) or deleted (`delete_workgroup`) the retire
  hooks of `vm.extensions` run (`Retire.flush`, bounded in time; KOR-33 takes the due context checkpoints of its
  sessions there).
- `report()`: the heartbeat's `capacity` with the counters and settings of ADR-075 section 2 (the features go with
  the live channel's `Agent-Features` header, `agent_runner.sync.ws`).
- `reconcile()` (start of task `vm-pool`, before any other VM work): `limactl list --json` against `runner.vm`.
  Rows whose instance is gone become `deleted` like every deletion (`VmEnv.mark_missing`: token file and journal
  cursor removed, the VM's guest links end, ML-06); `assigning` rows of a crashed process and pool VMs that do not run
  are deleted; states follow the instance (`running` <-> `stopped`); unknown `<prefix>arp-<8 hex>` instances are
  deleted (one that Lima cannot delete is logged, `vm.unknown_delete_failed`, and does not stop the
  reconciliation); token files without a live row are removed.
- `refill()` (task `vm-pool`, after every assignment and every 60 s): pool VMs of a retired golden or of an older
  size are deleted (a pool VM is free) - every ready one while the hub's device state names no warm reserve VMs
  (`warm_pool` false, ADR-1824; logged once per change as `vm.warm_pool state=on|off|unknown`, a value that is no
  boolean as `state=unreadable cause=decision_missing`) -, then the pool is
  filled (`Pool.refill`, nothing while the pool keeps no VM); then `golden_switch.run_pass()` moves outdated workgroup
  VMs whose sessions are all paused with complete checkpoints to the newest golden (`vm.golden_switch`, ADR-093; it
  uses `restart_for_switch`, `stop_for_switch`, `replacement` and `retire_for_switch`, which never stop another
  workgroup's VM for its room; the successor is left stopped, and a VM without paused sessions gets none).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import NoReturn

from agent_runner import registry, vm_size
from agent_runner.admission import SESSION, Demand, central_start, requesting
from agent_runner.errors import RunnerError
from agent_runner.guestlink.client import GuestClient, Health
from agent_runner.guestlink.errors import GuestError
from agent_runner.vm import diskfit, guest_stand, records
from agent_runner.vm.capacity import (
    Candidate,
    Capacity,
    lru_victim,
    vm_footprint_mib,
)
from agent_runner.vm.claims import Claims, Work
from agent_runner.vm.extensions import Retire
from agent_runner.vm.golden_cleanup import GoldenCleanup
from agent_runner.vm.golden_switch import SWITCH_STATES, GoldenSwitch
from agent_runner.vm.guest_hub import States
from agent_runner.vm.lima import LimaError, LimaNotFound
from agent_runner.vm.named import MISSING, NamedVm, NewVm
from agent_runner.vm.on_demand import OnDemand
from agent_runner.vm.pool import (
    HEALTH_CALL_S,
    WARM_POOL_KEY,
    Pool,
    Provisioner,
    VmEnv,
    clone_disk_gib,
    failure_fields,
    warm_pool_fields,
    warm_pool_state,
)
from agent_runner.vm.records import GoldenRef, VmRow

UNHEALTHY_LIMIT = 3
STOPPED_STATES = ("stopped", "stopping")
YIELDING = "yielding"
"""A new workgroup VM fits once the idle work VMs gave their room back (`_take_slot`)."""
SHORT = "short"
"""A new workgroup VM fits only once a pool VM, idle work VMs or an idle VM of another workgroup gave way."""
AGENT_PROBE_ARGV = (
    "systemctl",
    "list-units",
    "agent-session-*",
    "--state=active",
    "--no-legend",
    "--plain",
    "--no-pager",
)
"""The read of the active agent units of a VM (`active_agents`); a unit is `agent-session-<session id>`."""
AGENT_PROBE_TIMEOUT_S = 15.0
AGENT_UNIT_RE = re.compile(
    r"^agent-session-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.service\s", re.MULTILINE
)
# A session start never waits longer than this for the startup reconciliation (task `vm-pool`).
RECONCILE_WAIT_S = 60.0


class LastingRefusal(RunnerError):
    """A refusal `disk` by the measured disk room (`Pool.disk_room_mib`, ADR-2928): only a VM that is deleted gives this
    space back. Its code and name are `capacity_exhausted` `disk`, as for a volume a golden build fills."""


LOCK_WAIT_S = 30.0
"""How long the start of a session's VM waits for the turn to give room back (`_room_turn`): behind more it is refused
and the hub decides again (ADR-2928)."""
FOREIGN = "vm_foreign"
"""The name of the refusal of a VM that is not the workgroup's, or made for another task (module docstring)."""
# A VM made for one task (ADR-112) is deleted at the earliest this long after its last use, so a resume that has made
# it but not yet named it on the session row never loses it.
DEDICATED_GRACE_S = 300.0
WAIT_NOTED_S = 1.0
"""From this duration on the placement line names what the named VM took (`vm_ms`)."""

Unreachable = Callable[[VmRow], Awaitable[None]]


async def _ignore(_row: VmRow) -> None:
    return None


class InstanceLost(RunnerError):
    """The VM is not on the device (any more), or has no instance when it is restarted (HOT-38: its row is deleted)."""

    def __init__(self) -> None:
        super().__init__("vm_start_failed", "instance_missing")


class VmManager:
    def __init__(self, env: VmEnv, *, on_unreachable: Unreachable = _ignore, retire: Retire | None = None) -> None:
        self.env = env
        self.on_unreachable = on_unreachable
        # The sessions of a VM whose instance is gone (HOT-38): the session area's `vm_lost` lets them continue.
        self.on_lost: Callable[[VmRow], Awaitable[object]] = _ignore
        self.retire = retire if retire is not None else Retire()
        self.provisioner = Provisioner(env)
        self.claims = Claims()
        """Who works on which VM (`vm.claims`): the workgroups' locks cover decisions only (ADR-2928)."""
        self.pool = Pool(
            env,
            self.provisioner,
            on_change=self.wake_refill,
            reserved=lambda: self.reserved,
            on_take=self.claims.claim,
        )
        # Slots claimed by a running restart or hot-path clone (counted as used until it finished).
        self.reserved = 0
        self.reserved_mib = 0
        """The footprints (`vm_footprint_mib`) of the VMs of `reserved`, each of its own size (ADR-1085 D5)."""
        # the workgroup VMs admitted and still in flight count for every kind (the device's one admission): the pool's
        # VMs with the pool's size, a clone or restart with the RAM of its own size
        env.admission.pending = lambda: (
            (self.pool.filling * vm_footprint_mib(env.settings.memory_mib) if self.pool.filling else 0)
            + self.reserved_mib
        )
        # the disk in flight likewise: a restart's growth, a clone before its row (ADR-1085 D3, review 1 of #1306)
        env.admission.pending_disk = self.pool.disk_in_flight
        env.admission.counters[SESSION] = self.active
        env.admission.store = env.db
        self.room_lock = asyncio.Lock()
        """Workgroup VMs that give room back do so one after the other (`_slot`); work VM starts never wait for it."""
        self._reconciled = asyncio.Event()
        self._refill_wanted = asyncio.Event()
        self._failures: dict[str, int] = {}
        self._recovered: set[str] = set()
        self._in_handling: set[str] = set()  # the unhealthy VMs handled right now (`handles_unhealthy`)
        # Workgroup VMs whose instance was found missing, waiting for their fresh successor (`rebuild_pass`).
        self._rebuild: dict[str, VmRow] = {}
        self._implausible = False  # the last listing of `missing_pass` was not believed (logged once)
        self._arp_re = re.compile("^" + re.escape(env.lima.prefix) + r"arp-[0-9a-f]{8}$")
        self.golden_switch = GoldenSwitch(self)
        self.golden_cleanup = GoldenCleanup(env, env.golden_records)
        # an own device's golden only on demand (`vm.on_demand`, HOT-50 rule); None on a platform device
        self.on_demand: OnDemand | None = None
        self.warm_seen: str | None = None
        """The state of the hub's `warm_pool` (`vm.pool.warm_pool_state`) the last `refill` recorded (ADR-1824), so
        each change is logged once; None before the first `refill`."""

    # -- coordination ------------------------------------------------------------------------------------------

    def lock(self, wg_id: str) -> asyncio.Lock:
        """The lock of the workgroup's decisions (`vm.claims`); never held during a clone, a restart or a stop."""
        return self.claims.lock(wg_id)

    def wake_refill(self) -> None:
        self._refill_wanted.set()

    async def wait_refill(self, timeout: float) -> None:
        """Return after a `wake_refill()` or `timeout` seconds (the env's sleep), whichever comes first."""
        if not self._refill_wanted.is_set():
            waiter = asyncio.ensure_future(self._refill_wanted.wait())
            sleeper = asyncio.ensure_future(self.env.sleep(timeout))
            try:
                await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiter.cancel()
                sleeper.cancel()
                await asyncio.gather(waiter, sleeper, return_exceptions=True)
        self._refill_wanted.clear()

    async def wait_reconciled(self) -> None:
        await self._reconciled.wait()

    @property
    def reconciled(self) -> bool:
        return self._reconciled.is_set()

    async def capacity(self) -> Capacity:
        return await self.env.capacity(self.pool.filling + self.reserved)

    async def report(self, *, measure: bool = True) -> dict[str, object]:
        """The heartbeat's `capacity`: the three base counters plus the counters and settings of ADR-075
        section 2 (`cpus` and `disk_free_mib` only when known), every input of the capacity warning - the memory free
        for a new VM, the really free memory, the promise and its bound, and the queue
        (contracts/changes/CAPACITY-STATE.md) - and the load measurement of the device (`cpu_use_pct` and
        `memory_use_pct`, both or neither; `vm.hostload`, ADR-819, contracts/changes/E-71.md); no free RAM without a
        ready golden and a VM. The runner only measures and reports: it compares neither figure with a bound, and it
        names no number of VM places (contracts/changes/VM-SLOTS.md).

        `measure` False (an early heartbeat, `vm.heartbeat.capacity`): no load measurement, and the CPU counters are
        not read - the device measures with its regular heartbeat every 15 s, so the next measurement still covers
        the whole 15 s since the previous one."""
        env = self.env
        admission = env.admission
        capacity = await env.capacity(self.pool.filling + self.reserved)
        vms, sessions = await records.load(env.db)
        free = capacity.heartbeat()
        if vms == 0 and await records.ready_golden(env.db) is None and self._golden_awaited():
            # a device without a ready golden (a new one builds it, KOR-67) can start no VM yet: it reports no free RAM,
            # so the hub places nothing here (ADR-2928)
            free |= {"pool_ready": 0}
            capacity = replace(capacity, memory_free_mib=0, measured_free_mib=0)
        report: dict[str, object] = {
            **free,
            "memory_total_mib": env.physical_mib(),
            "vms_running": vms,
            "sessions_active": sessions,
            "work_vms_running": capacity.other_vms,
            # every input of the warning on its own, so the hub names what is short (contracts/changes/
            # CAPACITY-STATE.md): the room, the really free RAM, the promise and its bound, and the queue - the work VMs
            # waiting here will take their RAM
            "memory_free_mib": capacity.memory_free_mib,
            "memory_measured_free_mib": capacity.measured_free_mib,
            "memory_promised_mib": capacity.promised_mib,
            "memory_promise_max_mib": capacity.promise_max_mib,
            "memory_queued_mib": admission.queued_mib(),
            "vms_queued": admission.queued(),
        }
        if measure:
            # the real CPU use since the previous regular heartbeat and the RAM use of the whole device: the two
            # figures the hub computes the device's load score from (the capacity above just probed the memory, so
            # the reading is this heartbeat's; a failed probe gives no measurement)
            report.update(env.host_load(env.physical_mib(), env.measured_now_mib()))
        # `vm_pool_cpus`: the cores of the ready agent pool VMs - the hub counts one as a session VM without new disk
        # only where the session VM has these cores (`Pool.take`; #1855, contracts/changes/DISK-MEASURED.md)
        if env.settings.size_known():  # absent while the hub names no `vm_size` (ADR-820), as from an older runner
            report["vm_pool_cpus"] = env.settings.cpus
        for name, value in (("cpus", env.cpus()), ("disk_free_mib", env.disk_free_mib())):
            if value is not None:
                report[name] = value
        for provider in registry.capacity_reports():
            report.update(await provider(env.db))  # the areas' own counters (ADR-325: the dedicated Macs)
        report.update(await env.figures())  # the work VMs' disk figures (WORK-DISK.md), measured only
        return report

    def _golden_awaited(self) -> bool:
        """A golden is built or awaited: always on a platform device; on an own device only once a VM session asked
        for it (`vm.on_demand`) - before, it reports its room, so the hub may place the VM session that is the
        demand."""
        return self.on_demand is None or self.on_demand.is_wanted()

    async def _want_golden(self) -> None:
        """No ready golden for a new VM: an own device notes the demand and starts the build (the session waits with
        `capacity_exhausted` `golden`, as on every device without a golden)."""
        if self.on_demand is not None:
            await self.on_demand.want()

    async def touch(self, vm_id: str) -> None:
        """Record session activity on the VM (idle stop and LRU, sections 3.4 and 3.5)."""
        await records.touch(self.env.db, vm_id, self.env.now())

    async def client(self, row: VmRow) -> GuestClient:
        """A control client for the VM (for the session start and the journal task of RUN-04)."""
        return await self.env.client(row)

    async def active_agents(self, row: VmRow) -> set[str] | None:
        """The IDs of the sessions whose agent unit (`agent-session-<id>`) is active in the VM, read with
        `limactl shell ... systemctl list-units` - past the guest's control process, which may hang exactly when its
        agents end (HOT-51: a VM without free memory answered `Request timed out` while six agents had ended). None
        when the VM cannot be asked now (no answer within `AGENT_PROBE_TIMEOUT_S`, Lima failed): nothing concluded."""
        try:
            done = await self.env.blocking(
                self.env.lima.shell, row.lima_name, AGENT_PROBE_ARGV, timeout=AGENT_PROBE_TIMEOUT_S, check=False
            )
        except LimaError:
            return None
        if done.returncode != 0:
            return None
        return {match.group(1) for match in AGENT_UNIT_RE.finditer(done.stdout)}

    # -- ensure_vm ---------------------------------------------------------------------------------------------

    async def ensure_vm(
        self,
        org_id: str,
        wg_id: str,
        *,
        vm: NamedVm | None,
        session_id: str,
        task_id: str | None = None,
        dedicated: str | None = None,
        book: bool = True,
    ) -> VmRow:
        """The VM the hub named for the session, running (module docstring): this one or a refusal, never another VM.
        `dedicated` names the task of a test workgroup a new VM is made for (ADR-112). `book` False (a resume): the
        session row keeps its VM, and the session is `arriving` on the named one until `arrived`."""
        try:
            await asyncio.wait_for(self._reconciled.wait(), RECONCILE_WAIT_S)
        except TimeoutError:
            raise RunnerError("vm_start_failed", "reconcile") from None
        env, begun = self.env, self.env.clock()
        fields: dict[str, str | int] = {"wg_id": wg_id, "vm_id": "none" if vm is None else vm.id}
        try:
            if vm is None:
                raise RunnerError("vm_start_failed", MISSING)
            holder = self.claims.holder(vm.id)
            if holder is not None:
                env.log("vm.start_waits", {**fields, "for": holder.what, "session_id": session_id})
            # the hub places the next attempt of a start refused here: nothing is kept in the device's start queue
            with requesting(task_id or dedicated, central=True):
                async with self.claims.alone(wg_id, vm.id, "session"):
                    row, reason = await self._carry_out(org_id, wg_id, vm, task_id or dedicated, dedicated)
                    if book:
                        await records.assign_session(env.db, session_id, row.id)
                    else:
                        env.arriving.setdefault(row.id, set()).add(session_id)
        except RunnerError as exc:
            if exc.code == "capacity_exhausted":
                await env.admission.placed(SESSION)
            self._placed(fields, "refused", session_id, begun, {"code": exc.code, "detail": exc.name or "none"})
            raise
        # the task's session starts here: a hold a refused VM start left in the start queue ends (VM-QUEUE, ADR-075
        # addenda 8 and 9)
        await env.admission.placed(SESSION)
        self._placed(fields, reason, session_id, begun, {"cpus": row.cpus, "memory_mib": row.memory_mib})
        return row

    def arrived(self, session_id: str) -> None:
        """The attempt to resume the session ended - its guest runs it, or it failed: it is on its way no more."""
        arriving = self.env.arriving
        for vm_id in [vm_id for vm_id, sessions in arriving.items() if session_id in sessions]:
            arriving[vm_id].discard(session_id)
            if not arriving[vm_id]:
                del arriving[vm_id]

    async def _carry_out(
        self, org_id: str, wg_id: str, vm: NamedVm, task_id: str | None, dedicated: str | None
    ) -> tuple[VmRow, str]:
        """The named VM running and how it got there (`running`, `restart`, `new_vm`); the caller holds it."""
        env = self.env
        row = await records.get(env.db, vm.id)
        if row is None:
            if vm.create is None:
                raise InstanceLost
            return await self._make(org_id, wg_id, vm.id, vm.create, dedicated), "new_vm"
        if row.state == "deleted":
            raise InstanceLost
        if row.wg_id != wg_id or row.dedicated_task_id not in (None, task_id):
            raise RunnerError("vm_start_failed", FOREIGN)
        await self._refuse_set_aside(row, "named")
        stand = await guest_stand.load(env.db)
        if stand.unsupported(row.golden_version):
            guest = stand.guest(row.golden_version) or "unknown"
            env.log("vm.guest_unsupported", {"vm_id": row.id, "guest_version": guest,
                                             "min_guest": guest_stand.MIN_GUEST_TEXT})  # fmt: skip
            raise RunnerError("vm_start_failed", "guest_unsupported")
        if row.state == "running":
            await self.touch(row.id)
            return row, "running"
        return await self._restart(row), "restart"

    async def _make(self, org_id: str, wg_id: str, vm_id: str, new: NewVm, dedicated: str | None) -> VmRow:
        """The new VM of the order: its ID and its size, a clone of the newest ready golden."""
        env = self.env
        try:
            vm_size.cpus(new.cpus, env.settings.vm_class)
        except vm_size.VmSizeInvalid:
            raise RunnerError("vm_start_failed", vm_size.CODE) from None
        golden = await records.ready_golden(env.db)
        if golden is None:
            await self._want_golden()
            raise RunnerError("capacity_exhausted", "golden")
        disk_gib = await clone_disk_gib(env, golden, new.cpus, new.disk_gib)
        row = await self._clone(
            golden, org_id, wg_id, vm_id=vm_id, cpus=new.cpus, memory_mib=new.memory_mib, disk_gib=disk_gib
        )
        if dedicated is not None:
            row = await records.update(env.db, row.id, dedicated_task_id=dedicated)
            env.log("vm.dedicated", {"vm_id": row.id, "task_id": dedicated, "golden_version": row.golden_version})
        return row

    def _placed(
        self,
        fields: dict[str, str | int],
        reason: str,
        session_id: str,
        begun: float,
        more: dict[str, str | int],
    ) -> None:
        """Log and count one request (module docstring)."""
        env = self.env
        env.placements[reason] = env.placements.get(reason, 0) + 1
        took = env.clock() - begun
        waited: dict[str, str | int] = {"vm_ms": round(took * 1000)} if took >= WAIT_NOTED_S else {}
        env.log("vm.placement", {**fields, "reason": reason, "session_id": session_id, **more, **waited})

    async def _new_vm(self, golden: GoldenRef, org_id: str, wg_id: str, *, cpus: int) -> VmRow:
        """A VM of `cpus` cores for the golden switch or the rebuild of a lost VM: a pool VM when the pool has that size
        (`decisions.vm_size.cpus`), else a fresh clone; no other workgroup's VM is stopped for it."""
        taken = await self.pool.take(golden, org_id, wg_id, cpus)
        if taken is not None:
            return taken
        self.wake_refill()
        env = self.env
        disk_gib = await clone_disk_gib(env, golden, cpus)  # a larger golden of an older build: its own disk
        memory_mib = env.settings.memory_of(cpus)
        return await self._clone(
            golden, org_id, wg_id, cpus=cpus, memory_mib=memory_mib, disk_gib=disk_gib, evict=False
        )

    # -- the switch to a newer golden (`vm.golden_switch`, ADR-093; callers hold the VM, `vm.claims`) -------------

    async def replacement(self, golden: GoldenRef, old: VmRow, *, replaced_by: bool) -> VmRow:
        """A VM of `golden` for the workgroup of the stopped VM `old` (pool or clone; no other workgroup's VM is stopped
        for it), the switch recorded, then `old` is deleted. A failure before the record leaves `old` as it is; after it
        (the delete failed, or the daemon stopped) the next attempt reuses the recorded successor while it is live
        instead of making another VM. The new VM keeps the cores of `old` when they are a size of the device's class
        (`_kept_cpus`, `agent_runner.vm_size`), else the pool's `decisions.vm_size.cpus`.
        The successor is left stopped before `old` is deleted - its paused sessions resume only with their next
        prompt -, unless a session lives on it or a resume is on its way to it (`VmEnv.arriving`): a switch never leaves
        more running VMs than it found; the next resume the hub names it for restarts it."""
        env = self.env
        assert old.org_id is not None
        assert old.wg_id is not None
        await self._refuse_set_aside(old, "replacement")
        recorded = await records.switched_to(env.db, old.id)
        if recorded is not None:
            await self.claims.own(old.wg_id, recorded)  # nobody else starts or stops the successor meanwhile
        found = None if recorded is None else await records.get(env.db, recorded)
        if found is not None and found.state in ("running", *STOPPED_STATES):
            new = found
        else:
            new = await self._new_vm(golden, old.org_id, old.wg_id, cpus=self._kept_cpus(old))
            await records.record_switch(env.db, old.id, new.id, golden.version, env.now())
        if new.state == "running" and not await records.sessions_on(env.db, new.id) and new.id not in env.arriving:
            new = await self._stop(new)
        self._forget(old.id)
        await env.delete(old, replaced_by=new.id if replaced_by else None)
        return new

    async def retire_for_switch(self, old: VmRow) -> None:
        """Delete the stopped VM `old` without a successor (the golden switch, ADR-093 step 4): no paused session on it
        needs a VM; the hub names one for the workgroup's next session. A VM set aside is refused like in
        `replacement`."""
        await self._refuse_set_aside(old, "replacement")
        self._forget(old.id)
        await self.env.delete(old)

    def _kept_cpus(self, old: VmRow) -> int:
        """The cores of the successor of `old` made without a placement (the golden switch, the rebuild of a lost VM):
        those of `old` when they are a size of the device's class (`agent_runner.vm_size`), else the pool's
        `decisions.vm_size.cpus`."""
        return old.cpus if old.cpus in vm_size.offered(self.env.settings.vm_class) else self.env.settings.cpus

    async def restart_for_switch(self, row: VmRow) -> VmRow:
        """Start a stopped VM so its checkpoints can be taken (no other workgroup's VM is stopped for it)."""
        await self._refuse_set_aside(row, "restart")
        return await self._restart(row, evict=False)

    async def _refuse_set_aside(self, row: VmRow, step: str) -> None:
        """A VM set aside after a failed restart is neither replaced (deleted) nor started for the golden switch: it
        keeps its disk for the analysis (HOT-34). Checked here as well, so no caller can do it by mistake."""
        if await records.is_broken(self.env.db, row.id):
            raise RunnerError("vm_set_aside", step)

    async def stop_for_switch(self, row: VmRow, *, still: Callable[[VmRow], Awaitable[bool]] | None = None) -> VmRow:
        """Stop a running VM; the retire hooks take the final checkpoints of its sessions first. `still` is asked after
        them, right before `limactl stop`: when it answers False (something on the VM works now), the VM is not stopped
        and the row comes back as it was, `running` (`golden_switch`, 2026-12-04)."""
        return await self._stop(row, still=still)

    async def _clone(
        self,
        golden: GoldenRef,
        org_id: str,
        wg_id: str,
        *,
        cpus: int,
        memory_mib: int,
        disk_gib: int,
        vm_id: str | None = None,
        evict: bool = True,
    ) -> VmRow:
        """Clone a VM of this size on the hot path, under the ID `vm_id` the hub ordered (None: an ID of the device's,
        for the golden switch and the rebuild); its disk must fit the device's disk room (`_take_slot`)."""
        env = self.env
        async with self._slot(wg_id, (cpus, memory_mib), evict=evict, disk_gib=disk_gib) as release:
            own_id, name = env.new_ids()
            vm_id = own_id if vm_id is None else vm_id
            self.claims.claim(vm_id)  # nobody books it before the start it is made for
            token = env.random_token()
            row = await records.insert(
                env.db,
                vm_id=vm_id,
                lima_name=name,
                golden_version=golden.version,
                state="assigning",
                token_sha256=records.token_hash(token),
                cpus=cpus,
                memory_mib=memory_mib,
                disk_gib=disk_gib,
                created_at=env.now(),
                org_id=org_id,
                wg_id=wg_id,
            )
            release()  # the `assigning` row holds the slot now
            # its guest boots from here and touches its memory only later: it settles (ADR-364 addendum of 2026-12-15)
            env.admission.settle(vm_footprint_mib(memory_mib), vm_id)

            async def record_name(lima_name: str) -> None:
                await records.update(env.db, vm_id, lima_name=lima_name)

            try:
                await env.emit(row)
                env.tokens.write(vm_id, token)
                created = await self.provisioner.create(
                    golden,
                    vm_id=vm_id,
                    token=token,
                    pool=False,
                    before_clone=record_name,
                    cpus=cpus,
                    memory_mib=memory_mib,
                    disk_gib=disk_gib,
                )
                row = await records.update(env.db, vm_id, assigned_at=env.now())
                async with env.client_factory(await env.socket_path(created), token) as client:
                    await client.assign(vm_id, org_id, wg_id)
                return await env.set_state(row, "running", expect=("assigning",), last_session_at=env.now())
            except BaseException as exc:
                # Also on cancellation or an unexpected error: never leave an `assigning` row holding the workgroup.
                current = await self._quiet_get(vm_id)
                if current is not None:
                    with contextlib.suppress(Exception):
                        await env.delete(current)
                if not isinstance(exc, (RunnerError, GuestError)):
                    raise
                env.log("vm.clone_failed", failure_fields(vm_id, exc))
                raise RunnerError("vm_start_failed") from None

    async def _quiet_get(self, vm_id: str) -> VmRow | None:
        with contextlib.suppress(Exception):
            return await records.get(self.env.db, vm_id)
        return None

    async def _restart(self, row: VmRow, *, evict: bool = True) -> VmRow:
        """Start a stopped (or interrupted `stopping`) VM of the workgroup again."""
        env = self.env
        # the VM keeps its size: the admission counts its own RAM, and the disk it may grow by again (`_slot`)
        async with self._slot(row.wg_id, (row.cpus, row.memory_mib), evict=evict, restart_of=row.id):
            # its guest boots again and touches its memory only later: it settles (ADR-364 addendum of 2026-12-15)
            env.admission.settle(vm_footprint_mib(row.memory_mib), row.id)
            try:
                await self._start_assigned(row)
            except (RunnerError, GuestError) as exc:
                # `limactl start` (or the lookup of its parameters) failed twice, its `lima.yaml` cannot be read
                # (ADR-465 addendum) or the guest never became healthy: the VM is set aside (HOT-34)
                await self._restart_failed(row, exc, set_aside=True)
            try:
                running = await env.set_state(row, "running", expect=("stopped", "stopping"), last_session_at=env.now())
            except (RunnerError, GuestError) as exc:
                # the row was changed meanwhile: nothing is wrong with the VM itself
                await self._restart_failed(row, exc, set_aside=False)
        self._failures.pop(row.id, None)
        return running

    async def _restart_disk(self, vm_id: str) -> int:
        """The disk a restart of the VM `vm_id` books, read under the slot lock from the store's row (`_slot`): a
        stopped VM takes nothing more while it is stopped, so its restart is charged like a clone (`_slot`,
        `diskfit.start_gib`) and checked against the measured room (`_take_slot`). A `stopping` row books the same: its
        stop may end before the VM runs again. 0 for a row in any other state or gone."""
        env = self.env
        row = await records.get(env.db, vm_id)
        if row is None or row.state not in ("stopped", "stopping"):
            return 0
        return await records.disk_of(env.db, vm_id)

    async def _restart_failed(self, row: VmRow, exc: RunnerError | GuestError, *, set_aside: bool) -> NoReturn:
        env = self.env
        env.log("vm.restart_failed", {"vm_id": row.id, "code": exc.code})
        if isinstance(exc, LimaNotFound):
            # The instance is gone (HOT-38): the row goes and the caller reports it (`InstanceLost`). Nothing is left to
            # analyse: never set aside.
            await self._lost(row)
            raise InstanceLost from None
        with contextlib.suppress(LimaError):
            await env.blocking(env.lima.stop, row.lima_name)
        if row.state != "stopped":
            await env.set_state(row, "stopped")
        if set_aside:
            await self._set_aside(row, exc.code)
        raise RunnerError("vm_start_failed") from None

    async def _set_aside(self, row: VmRow, code: str) -> None:
        """The restart failed: the VM keeps its disk for the analysis but gets no session any more (HOT-34)."""
        env = self.env
        self._forget(row.id)
        if not await records.mark_broken(env.db, row.id, code, env.now()):
            return
        sessions = await records.sessions_on(env.db, row.id)
        # the runner's alert line (08-monitoring.md section 5); the metric `agent_runner_device_vms_broken` follows
        env.log(
            "alert vm_broken",
            {
                "vm_id": row.id,
                "lima_name": row.lima_name,
                "wg_id": row.wg_id or "",
                "code": code,
                "sessions": len(sessions),
            },
        )

    async def broken(self) -> list[records.BrokenVm]:
        """The VMs set aside after a failed restart (metric `agent_runner_device_vms_broken`)."""
        return await records.broken(self.env.db)

    async def _start_assigned(self, row: VmRow) -> None:
        """`limactl start` (one retry) with the device's guest parameters (`VmEnv.guest_params`: the operator's root of
        a golden that knows it, ADR-465 addendum), then health: assigned to the row's workgroup (assigned again if
        needed). The parameters are resolved for each attempt: a failed instance lookup (`LimaError`) counts as a
        failed attempt like a failed start, a `lima.yaml` that cannot be read fails at once."""
        env = self.env
        try:
            await env.blocking(env.lima.start, row.lima_name, params=await env.guest_params(row.lima_name))
        except LimaError as first:
            self._start_failed(row, 1, first)
            with contextlib.suppress(LimaError):
                await env.blocking(env.lima.stop, row.lima_name)
            try:
                await env.blocking(env.lima.start, row.lima_name, params=await env.guest_params(row.lima_name))
            except LimaError as second:
                self._start_failed(row, 2, second)
                raise
        env.dirs.pop(row.lima_name, None)
        async with await env.client(row) as client:
            health = await env.wait_health(client, lambda h: self._ours(row, h) or h.state == "unassigned")
            if health.state == "unassigned":
                assert row.org_id is not None
                assert row.wg_id is not None
                await client.assign(row.id, row.org_id, row.wg_id)

    def _start_failed(self, row: VmRow, attempt: int, exc: LimaError) -> None:
        self.env.start_failures += 1
        self.env.log("vm.start_failed", {"vm_id": row.id, "lima_name": row.lima_name, "attempt": attempt,
                                         "code": exc.code})  # fmt: skip

    @staticmethod
    def _ours(row: VmRow, health: Health) -> bool:
        return health.state == "assigned" and health.wg_id == row.wg_id

    @contextlib.asynccontextmanager
    async def _slot(
        self,
        wg_id: str | None,
        size: tuple[int, int],
        *,
        evict: bool = True,
        disk_gib: int = 0,
        restart_of: str | None = None,
    ) -> AsyncIterator[Callable[[], None]]:
        """Claim one slot for a restart or clone while it runs (section 3.4), or raise `capacity_exhausted`; without
        `evict` no other workgroup's VM is stopped for it (a pool VM may still be given up). `size` is `(cpus,
        memory_mib)` of the VM's own size - the placed size of a clone, the size a restarted VM has (ADR-1085 D5), never
        the warm pool's: the admission, the room given back and a refusal count it. `disk_gib` is the disk of a clone
        (ADR-1085 D3: it must fit the device's disk room, `_take_slot`). `restart_of` is the VM ID of a restart: the
        disk it may grow by again is read under the lock from the store's row (`_restart_disk`, addendum of
        2026-12-15), never from the caller's snapshot.

        Yields `release`: a clone calls it once its `assigning` row exists, because from then on the row occupies the
        slot (`capacity.SLOT_STATES`); counting both would take two slots per clone (PFM-01, PERF-05). A restart keeps
        its reservation to the end (a `stopping` row it restarts counts twice meanwhile, on the safe side), and both
        keep their disk charged to the end: the measured free space does not show a VM that is being made (ADR-2928).
        """
        # Check and claim under the pool's slot lock (the check awaits the store): a concurrent clone, restart or
        # refill sees the slot as used. The lock is the device's one admission, shared with every work VM start: what
        # gives room back (Lima stops and deletes, the idle work VMs) runs outside it, so no work VM start waits for a
        # `limactl stop` of another VM (owner, 2026-12-03).
        # The slot is reserved at the look, under the lock, also while its room is still being given back: the
        # reservation counts as admitted and in flight (`admission.pending`), so a work VM start woken by the freed room
        # does not take it meanwhile; a refusal or a cancellation gives the reservation back. Workgroup VMs give room
        # back one after the other (`room_lock`, not the device's lock): two of them never pick the same idle victim.
        # The boot core is booked under
        # the lock with the slot (`Admission.booting`): a start judged while this one still gives room back counts it
        # (review 2 of c789f2e0); a refusal or a cancellation gives the core back with the slot.
        footprint = vm_footprint_mib(size[1])
        async with self.pool.slot_lock:
            if restart_of is not None:
                # the growth of a restart from the store's row now, under the lock (review 1 of #1306)
                disk_gib = await self._restart_disk(restart_of)
            # charged as every start (ADR-2928), at the check and while it is in flight
            disk_gib = diskfit.start_gib(disk_gib)
            short = await self._free_slot(wg_id, size, disk_gib)
            self.reserved += 1
            self.reserved_mib += footprint
            self.pool.disk_reserved += disk_gib
            booked = self.env.admission.booting()
        try:
            if short is not None:
                await self._room_turn(wg_id, size)
                try:
                    await self._give_room(short, wg_id, size, evict=evict)
                finally:
                    self.room_lock.release()
            # the boot: the core counts from now, and a cancellation below gives this booking back (review 2, 70b85912)
            booked = self.env.admission.rebook(booked)
            # its memory settles once its row exists (`_clone`, `_restart`): the key is the VM's id
            await self.env.admission.started(SESSION, booked=True)
        except BaseException:
            self.reserved -= 1
            self.reserved_mib -= footprint
            self.pool.disk_reserved -= disk_gib
            self.env.admission.unbook(booked)
            raise
        held = True

        def release() -> None:
            nonlocal held
            if held:
                held = False
                self.reserved -= 1
                self.reserved_mib -= footprint

        try:
            yield release
        finally:
            release()
            self.pool.disk_reserved -= disk_gib

    async def _room_turn(self, wg_id: str | None, size: tuple[int, int]) -> None:
        """Take `room_lock`, the turn to give room back. A start the hub places again waits `LOCK_WAIT_S` for it, then
        it is refused `memory`: the others before it still stop VMs, and another device may have room (ADR-2928)."""
        try:
            await asyncio.wait_for(self.room_lock.acquire(), LOCK_WAIT_S if central_start() else None)
        except TimeoutError:
            exc = RunnerError("capacity_exhausted", "memory")
            self._log_refusal(wg_id, "memory", {"room_wait_ms": round(LOCK_WAIT_S * 1000)})
            try:
                await self._refused(exc, size)
                raise exc from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del exc

    async def _free_slot(self, wg_id: str | None, size: tuple[int, int], disk_gib: int = 0) -> str | None:
        """The device's one admission for a workgroup VM of `size` (`(cpus, memory_mib)`, kind `SESSION`, 05-runner.md
        section 3.8): a refusal keeps the session's place (its age) while the hub places its next attempt, here or on
        another device. None when the VM fits now; else what must give room first (`_take_slot`), done outside the
        lock by `_give_room`."""
        try:
            return await self._take_slot(wg_id, size[1], disk_gib)
        except RunnerError as exc:
            await self._refused(exc, size)
            raise

    async def _refused(self, exc: RunnerError, size: tuple[int, int]) -> None:
        """The refusal of a workgroup VM, recorded with the cores and RAM of its own size (`(cpus, memory_mib)`)."""
        cpus, memory_mib = size
        await self.env.admission.refused(SESSION, memory_mib, cpus=cpus, reason=exc.name)

    async def _give_room(self, short: str, wg_id: str | None, size: tuple[int, int], *, evict: bool) -> None:
        """Give the room a workgroup VM needs back, outside the device's lock (`_slot`, its slot already reserved):
        `yielding` - the idle work VMs hold it and give way; `short` - a pool VM, else the idle work VMs, else (with
        `evict`) the least recently used idle VM of another workgroup is stopped. Raises `capacity_exhausted`
        (`memory`) when nothing gave way, or when the room measured again afterwards is still short (`_room_given`)."""
        try:
            await self._make_room(short, wg_id, size[1], evict=evict)
            await self._room_given(wg_id, size[1])
        except RunnerError as exc:
            await self._refused(exc, size)
            raise

    async def _room_given(self, wg_id: str | None, memory_mib: int) -> None:
        """After VMs gave way, the room is read again with this VM's own reservation set aside: a stopped VM frees what
        it really used, not its configured size, so the room it was counted with may be short still (ADR-364 addendum
        of 2026-12-15, review of DFXswiss/agent#1313). Short: refused with `memory`, the session keeps its place."""
        need = vm_footprint_mib(memory_mib)
        capacity = await self.env.capacity(max(self.pool.filling + self.reserved - 1, 0))
        # without a measurement the promise of the VMs that gave way is gone with them: nothing to read again
        if capacity.measured and not capacity.fits(need, now=True):
            self._refuse(wg_id, "memory", **self._numbers(capacity, need))

    async def active(self) -> int:
        """Workgroup VMs that hold a slot (a pool entry is not active: it is speculative)."""
        return len(await records.live(self.env.db, "assigning", "running", "stopping"))

    def _refuse(self, wg_id: str | None, reason: str, **numbers: float | int | str) -> NoReturn:
        """Refuse a slot with `capacity_exhausted` and the reason, and log the numbers the refusal was decided with
        (`vm.slot_refused`; Release 44: three starts were refused with 337 GiB really free and no line said why)."""
        self._log_refusal(wg_id, reason, numbers)
        raise RunnerError("capacity_exhausted", reason)

    def _refuse_lasting(self, wg_id: str | None, reason: str, **numbers: float | int | str) -> NoReturn:
        """`_refuse` for a refusal only a deleted VM ends: the disk booking (`LastingRefusal`)."""
        self._log_refusal(wg_id, reason, numbers)
        raise LastingRefusal("capacity_exhausted", reason)

    def _log_refusal(self, wg_id: str | None, reason: str, numbers: Mapping[str, float | int | str]) -> None:
        """The line `vm.slot_refused` with the numbers a refusal was decided with."""
        fields: dict[str, str | int] = {"wg_id": wg_id or "none", "reason": reason}
        fields |= {key: f"{value:g}" if isinstance(value, float) else value for key, value in numbers.items()}
        self.env.log("vm.slot_refused", fields)

    async def _take_slot(self, wg_id: str | None, memory_mib: int, disk_gib: int = 0) -> str | None:
        """The checks under the device's lock (store reads and the host's measurement, never a Lima call) for a VM of
        `memory_mib` (its own size, `_slot`): None when the VM fits now, `yielding` when idle work VMs hold the room,
        `short` when room must be given back. A clone's or a restart's disk (`disk_gib`) must fit the device's
        measured disk room (`Pool.disk_room_mib`, ADR-2928: the measured free space less the reserve and the VMs being
        started, the hub's rule), else `disk`; both disk checks are the same on every class. `disk_gib` is what a start
        is charged (`diskfit.start_gib`, `_slot`)."""
        env = self.env
        need = vm_footprint_mib(memory_mib)  # with its host share
        # no check of the CPU: a session the hub placed is not sent back because the device is busy (ADR-819 section 8)
        disk = env.disk_free_mib()
        # a passing refusal (a golden build fills the volume for a while): the free space holds this VM's own disk now -
        # the clone's or the restart's (`disk_gib`, a larger golden's included), never the pool's size: a 1-core clone
        # of 15 GiB fits the last 15 GiB however large the pool VMs are; a slot without a new disk needs none (#1855)
        if disk_gib and disk is not None and disk < disk_gib * 1024:
            self._refuse(wg_id, "disk", disk_free_mib=disk, need_mib=disk_gib * 1024)
        if disk_gib:
            room = await self.pool.disk_room_mib()
            if room is not None and room < disk_gib * 1024:
                self._refuse_lasting(wg_id, "disk", disk_room_mib=room, need_mib=disk_gib * 1024)
        capacity = await self.capacity()
        numbers = self._numbers(capacity, need)
        # fewest active first: waiting requests of another kind that go first keep the RAM they need
        demand = Demand(SESSION, need)
        ahead = await env.admission.ahead_mib(demand, env.admission.hold(SESSION))
        if ahead and capacity.room_now_mib - ahead < demand.memory_mib:
            self._refuse(wg_id, "turn", ahead_mib=ahead, **numbers)
        # the real host decides, no count of slots (ADR-364): the VM fits into the measured room
        if capacity.fits(demand.memory_mib):
            # idle work VMs hold the room: they give way (outside the lock)
            return None if capacity.fits(demand.memory_mib, now=True) else YIELDING
        return SHORT

    def _numbers(self, capacity: Capacity, need: int) -> dict[str, float | int | str]:
        """The numbers a slot is decided with, for the log line of a refusal (`vm.slot_refused`)."""
        return {
            "need_mib": need,
            "room_mib": capacity.room_mib,
            "room_now_mib": capacity.room_now_mib,
            "used_mib": capacity.used_mib,
            "promised_mib": capacity.promised_mib,
            "budget_mib": capacity.budget_mib,
            "in_flight": self.pool.filling + self.reserved,
        }

    async def _make_room(self, short: str, wg_id: str | None, memory_mib: int, *, evict: bool) -> None:
        """Give back the room a workgroup VM of `memory_mib` (its own size) needs (`_give_room`)."""
        env = self.env
        if short == YIELDING:
            released = await env.reclaim(memory_mib)
            env.log("vm.slot_from_work_vms", {"released_mib": released})
            return
        need = vm_footprint_mib(memory_mib)
        for candidate in await records.live(env.db, "pool"):
            if await env.delete(candidate, expect=("pool",)) is not None:
                env.log("vm.slot_from_pool", {"vm_id": candidate.id})
                # the reported free RAM counts every warm VM (`Capacity.measured_free_mib`): go on until the VM fits
                room = await env.capacity(max(self.pool.filling + self.reserved - 1, 0))
                if not room.measured or room.fits(need, now=True):
                    return
        # idle work VMs give way (stopped, disk kept); running work is never ended
        released = await env.reclaim(memory_mib)
        if released >= memory_mib:
            env.log("vm.slot_from_work_vms", {"released_mib": released})
            return
        numbers = self._numbers(await self.capacity(), need)
        if not evict:
            self._refuse(wg_id, "memory", released_mib=released, **numbers)
        victim = lru_victim(
            await records.usage(env.db), exclude_wg=wg_id, now=env.now(), idle_seconds=env.settings.vm_idle_seconds
        )
        # Never wait for another workgroup here: one that is choosing now and a VM somebody works on are no victims.
        if victim is not None and victim.wg_id is not None and not self.lock(victim.wg_id).locked():
            async with self.claims.alone(victim.wg_id, victim.vm_id, "stop", wait=False) as mine:
                current = await records.get(env.db, victim.vm_id) if mine else None
                if current is not None and current.state == "running":
                    env.log("vm.lru_stop", {"vm_id": current.id})
                    with contextlib.suppress(LimaNotFound):  # its instance was gone: the row is gone too
                        await self._stop(current)
                    return
        # the host is really full: nothing idle gave room back (ADR-364)
        self._refuse(wg_id, "memory", released_mib=released, **numbers)

    # -- stop and delete ---------------------------------------------------------------------------------------

    async def _stop(self, row: VmRow, *, still: Callable[[VmRow], Awaitable[bool]] | None = None) -> VmRow:
        """`running` -> `stopping` -> `limactl stop` -> `stopped` (the caller holds the VM, `vm.claims`); `still` (the
        switch's last check, `stop_for_switch`) False after the retire hooks leaves the VM running."""
        env = self.env
        await self.retire.flush(row)
        if still is not None and not await still(row):
            return row  # left running: its mark of an unhealthy restart (`_recovered`) stays as it is
        self._recovered.discard(row.id)
        stopping = await env.set_state(row, "stopping")
        try:
            await env.blocking(env.lima.stop, row.lima_name)
        except LimaNotFound:
            await self._lost(stopping)  # never back to `running`: the next probe would only find it gone again
            raise
        except LimaError:
            await env.set_state(stopping, "running")
            raise
        self._failures.pop(row.id, None)
        return await env.set_state(stopping, "stopped")

    async def _lost(self, row: VmRow) -> None:
        """The instance of the VM is gone (deleted or moved away outside the runner, HOT-38): the row is deleted at
        once and a fresh VM of the newest golden is made for its workgroup by `rebuild_pass` (outside the slot lock
        this may run under) when a session of it waits to continue (else none, `vm.rebuild_unneeded`); the sessions
        keep their `vm_id` and continue from their checkpoints on another VM of the workgroup at their next prompt
        (`prompts.resume`). A VM made for one task (ADR-112) is not rebuilt: its task's
        next session gets a fresh VM of its own anyway."""
        env = self.env
        env.log("vm.instance_missing", {"vm_id": row.id, "lima_name": row.lima_name})
        await self.on_lost(row)  # its sessions: suspended to continue elsewhere, never failed while they rest
        self._forget(row.id)
        await env.delete(row)
        if row.dedicated_task_id is None and row.wg_id is not None and row.org_id is not None:
            self._rebuild[row.id] = row
            self.wake_refill()

    async def replace_pass(self) -> list[str]:
        """Carry out the operators' requests to replace a workgroup VM (`agent-runner vm replace`, HOT-38) with the
        rules of the switch to the newest golden (`GoldenSwitch.replace`): its idle sessions are paused, the final
        checkpoints taken at the stop, a fresh VM of the newest golden takes over stopped (none for a VM without paused
        sessions: it is only deleted), then the old one is deleted - never
        while a session on it works (the request waits for the next pass). A request for a VM that is no longer a live
        workgroup VM (replaced, deleted, a pool VM, made for one task) ends; so does the cordon of such a VM
        (`agent-runner vm cordon`, `vm.cordon_ended`). Returns the IDs of the VMs replaced."""
        env = self.env
        replaced = []
        for vm_id in await records.replace_requests(env.db):
            if env.stopping():
                break
            row = await records.get(env.db, vm_id)
            if row is None or row.state not in SWITCH_STATES or row.wg_id is None or row.dedicated_task_id:
                await records.forget_replace(env.db, vm_id)
                env.log("vm.replace_ended", {"vm_id": vm_id})
                continue
            if await self.golden_switch.replace(row):
                await records.forget_replace(env.db, vm_id)
                env.log("vm.replaced", {"vm_id": vm_id})
                replaced.append(vm_id)
        for vm_id in await records.prune_cordons(env.db):
            env.log("vm.cordon_ended", {"vm_id": vm_id})  # the closed VM was deleted or replaced
        return replaced

    async def missing_pass(self) -> list[str]:
        """Find the `stopped` workgroup VMs whose Lima instance is gone (deleted or moved away outside the runner) and
        treat each like a running one found missing (`_lost`, HOT-38); returns their IDs. The health probe sees running
        VMs only, so without this pass such a row lived until the next restart of the daemon and kept its golden.

        One `limactl list` per pass, and none without a stopped workgroup VM; the rows are read before it, so a VM made
        meanwhile is never judged. A missing answer never deletes a row: a failed listing changes nothing, and one that
        names no instance of any VM or golden the store knows (an empty or a wrong Lima home) is not believed
        (`vm.listing_implausible`, logged once until a listing is believed again). Each VM is held by a claim (one
        somebody works on waits for the next pass), read again and looked up a second time by its name before it counts
        as gone. A VM set aside after a failed restart (HOT-34) is treated alike: without its instance there is no disk
        left to analyse."""
        env = self.env
        stopped = [row for row in await records.live(env.db, "stopped") if row.wg_id is not None]
        if not stopped:
            return []
        expected = {row.lima_name for row in await records.live(env.db)}
        expected.update((await records.golden_names(env.db)).values())
        try:
            names = {instance.name for instance in await env.blocking(env.lima.list)}
        except LimaError as exc:
            env.log("vm.listing_failed", {"code": exc.code})
            return []
        missing = [row for row in stopped if row.lima_name not in names]
        if missing and not names & expected:
            if not self._implausible:
                env.log("vm.listing_implausible", {"instances": len(names), "missing": len(missing)})
            self._implausible = True
            return []
        self._implausible = False
        found = []
        for row in missing:
            if env.stopping():
                break
            assert row.wg_id is not None
            async with self.claims.alone(row.wg_id, row.id, "lost", wait=False) as mine:
                if not mine:
                    continue
                current = await records.get(env.db, row.id)
                if current is None or current.state != "stopped" or not await self._gone(current):
                    continue
                await self._lost(current)
                found.append(row.id)
        return found

    async def rebuild_pass(self) -> list[str]:
        """Make the fresh VM of every workgroup VM whose instance was found missing (`_lost`): from the pool or a
        clone of the newest golden, recorded as the lost VM's successor (`runner.golden_switch`); without a golden or
        room (no other workgroup's VM is stopped for it) it waits for the next pass. A lost VM on which no
        session lives that has not ended gets none (`vm.rebuild_unneeded`): nothing waits to continue, and the
        workgroup's next session start makes its VM. Returns the new VM IDs."""
        env = self.env
        made = []
        for old_id, old in list(self._rebuild.items()):
            assert old.wg_id is not None
            assert old.org_id is not None
            golden = await records.ready_golden(env.db)
            if golden is None:
                break
            async with self.lock(old.wg_id):
                if self.claims.of_workgroup(old.wg_id):
                    continue  # a start is making a VM for the workgroup: the next pass sees whether one is missing
                aside = {item.vm_id for item in await records.broken(env.db)}  # takes no session (HOT-34)
                others = await records.of_workgroup(env.db, old.wg_id)
                if any(row.dedicated_task_id is None and row.id not in aside for row in others) or not (
                    await records.sessions_on(env.db, old_id)
                ):
                    # a session start made a VM for the workgroup meanwhile: its sessions continue there; or no session
                    # of the lost VM waits to continue: a running VM for nobody would only hold room
                    del self._rebuild[old_id]
                    env.log("vm.rebuild_unneeded", {"vm_id": old_id})
                    continue
                cpus = self._kept_cpus(old)
                work = self.claims.begin(Work(old.wg_id, "rebuild"))
            with self.claims.scope(work):
                try:
                    new = await self._new_vm(golden, old.org_id, old.wg_id, cpus=cpus)
                except RunnerError as exc:
                    env.log("vm.rebuild_waiting", {"vm_id": old_id, "code": exc.code})
                    continue
                await records.record_switch(env.db, old_id, new.id, golden.version, env.now())
            del self._rebuild[old_id]
            env.log("vm.rebuilt", {"vm_id": old_id, "new_vm_id": new.id, "golden_version": golden.version})
            made.append(new.id)
        return made

    async def stop_vm(self, vm_id: str) -> VmRow | None:
        """Stop a running VM (idle stop, operator action); None when it is not running."""
        row = await records.get(self.env.db, vm_id)
        if row is None or row.state != "running" or row.wg_id is None:
            return None
        async with self.claims.alone(row.wg_id, vm_id, "stop"):
            current = await records.get(self.env.db, vm_id)
            if current is None or current.state != "running":
                return None
            return await self._stop(current)

    async def delete_workgroup(self, wg_id: str) -> list[VmRow]:
        """Delete every VM of an unassigned or archived workgroup (section 3.5); returns the deleted rows."""
        deleted: list[VmRow] = []
        while rows := await records.of_workgroup(self.env.db, wg_id):  # again: a start may have made one meanwhile
            for found in rows:
                async with self.claims.alone(wg_id, found.id, "delete"):
                    row = await records.get(self.env.db, found.id)
                    if row is None or row.state == "deleted":
                        continue
                    if row.state == "running":
                        await self.retire.flush(row)
                    self._forget(row.id)
                    gone = await self.env.delete(row)
                    assert gone is not None  # without `expect` the row is always deleted
                    deleted.append(gone)
        return deleted

    def _forget(self, vm_id: str) -> None:
        self._failures.pop(vm_id, None)
        self._recovered.discard(vm_id)

    # -- periodic passes ---------------------------------------------------------------------------------------

    async def refill(self) -> int:
        """Delete pool VMs of a retired golden (every one while the hub names no warm reserve VMs, ADR-1824), then fill
        the pool (section 3.2)."""
        state = warm_pool_state(self.env.warm_pool(), self.env.warm_pool_unreadable())
        if state != self.warm_seen:
            # what `pool status` and `status` report, which run without the device state (one row, at a change only);
            # the change counts as seen only once it is recorded, so a failed write is retried by the next pass
            async with self.env.db.connection() as conn:
                await conn.execute(
                    "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
                    " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                    (WARM_POOL_KEY, state),
                )
            self.warm_seen = state
            self.env.log("vm.warm_pool", warm_pool_fields(state))
        golden = await records.ready_golden(self.env.db)
        await self.pool.purge(golden)
        if self.env.pool_size() == 0:
            return 0
        if golden is None:
            if self.on_demand is None:  # an own device without demand keeps no pool and has nothing to say
                self.env.log("vm.pool_no_golden", {})
            return 0
        return await self.pool.refill(golden)

    async def dedicated_pass(self) -> list[str]:
        """Delete every VM made for one task (ADR-112) on which no session lives any more - its task was closed, or
        its sessions ended -, with the final checkpoints of a running one; returns their IDs."""
        env = self.env
        deleted = []
        before = env.now() - timedelta(seconds=DEDICATED_GRACE_S)
        for row in await records.dedicated_done(env.db, before):
            assert row.wg_id is not None
            async with self.claims.alone(row.wg_id, row.id, "delete", wait=False) as mine:
                if not mine:
                    continue  # a session of its task starts it now
                again = {item.id: item for item in await records.dedicated_done(env.db, before)}.get(row.id)
                if again is None:
                    continue  # a session of its task came back meanwhile
                if await records.is_broken(env.db, again.id):
                    continue  # set aside after a failed restart: its disk stays for the analysis (HOT-34)
                if again.state == "running":
                    await self.retire.flush(again)
                self._forget(again.id)
                try:
                    await env.delete(again)
                except LimaError as exc:
                    env.log("vm.dedicated_delete_failed", {"vm_id": again.id, "code": exc.code})
                    continue
                env.log("vm.dedicated_deleted", {"vm_id": again.id, "task_id": str(again.dedicated_task_id)})
                deleted.append(again.id)
        return deleted

    async def idle_pass(self) -> list[str]:
        """Stop running VMs that were idle for `decisions.idle.vm_s` (section 3.5); returns their IDs. A VM of another
        size than its workgroup's newest sessions ask for stops by this rule like any other."""
        env = self.env
        limit = env.now() - timedelta(seconds=env.settings.vm_idle_seconds)

        def due(item: Candidate) -> str | None:
            if item.active_sessions:
                return None
            return "vm.idle_stopped" if item.last_used <= limit else None

        stopped = []
        for item in await records.usage(env.db):
            if due(item) is not None and item.wg_id is not None:
                async with self.claims.alone(item.wg_id, item.vm_id, "stop", wait=False) as mine:
                    if not mine:
                        continue  # somebody works on it: it is not idle
                    again = {c.vm_id: c for c in await records.usage(env.db)}.get(item.vm_id)
                    event = None if again is None else due(again)
                    if event is None:
                        continue
                    current = await records.get(env.db, item.vm_id)
                    assert current is not None
                    try:
                        await self._stop(current)
                    except LimaError as exc:
                        env.log("vm.idle_stop_failed", {"vm_id": item.vm_id, "code": exc.code})
                        continue
                    env.log(event, {"vm_id": item.vm_id})
                    stopped.append(item.vm_id)
        return stopped

    async def health_pass(self) -> None:
        """Probe every running VM once; act after UNHEALTHY_LIMIT failures in a row (section 3.3).

        With the session VMs' own links (`VmEnv.guest_links`, ML-06 second part) the hub's states are read once beside
        the probes: a VM that answered an own probe before waits for that read and is not probed while the hub reads
        its link `live` within the hub's bound (`SessionLinks.spares`); every other VM is probed at once. A VM that
        answered and that the hub names no enrolled link of is queued for a code (`SessionLinks.want`), which work of
        its own asks and hands over: the pass never waits for the hub's codes (Review 2 of #2885 at fff51d75). A read
        that fails spares no VM; a cancelled pass cancels the read. The ends of VMs deleted before the device state was
        known are sent first (`SessionLinks.flush_ends`), and what concerns VMs that stopped is forgotten at once, also
        in a pass without a running VM (`SessionLinks.prune`)."""
        rows = await records.live(self.env.db, "running")
        links = self.env.guest_links
        if links is not None:
            links.flush_ends()
            links.prune({row.id for row in rows})
        read = None if links is None else asyncio.ensure_future(links.read({row.id for row in rows}))
        try:
            healthy = await asyncio.gather(*(self._probe(row, read) for row in rows))
        finally:
            if read is not None and not read.done():
                read.cancel()
                await asyncio.wait({read})
        unhealthy = []
        for row, ok in zip(rows, healthy, strict=True):
            if ok:
                self._failures.pop(row.id, None)
                continue
            count = self._failures.get(row.id, 0) + 1
            self._failures[row.id] = count
            if count >= UNHEALTHY_LIMIT:
                self._failures.pop(row.id, None)
                unhealthy.append(row)
        # Concurrently: one slow restart does not hold back the handling of another VM.
        await asyncio.gather(*(self._unhealthy(row) for row in unhealthy))

    async def _probe(self, row: VmRow, read: asyncio.Future[States | None] | None = None) -> bool:
        links = self.env.guest_links
        if links is not None and read is not None and row.id in links.answered and links.spares(row.id, await read):
            return True  # the hub's `live` stands for its answer (`health_pass`)
        try:
            async with await self.env.client(row) as client:
                ok = self._ours(row, await client.health(timeout=HEALTH_CALL_S))
                if ok and links is not None and read is not None:
                    links.heard(row.id)
                    if links.wants_code(row.id, await read):
                        links.want(row.id, functools.partial(self.env.client, row))  # never awaited here
        except (GuestError, RunnerError):
            ok = False
        if not ok and links is not None:
            links.failed(row.id)
        return ok

    async def _gone(self, row: VmRow) -> bool:
        """Lima knows the VM's instance no more (a failing `limactl` answers "not known to be gone")."""
        try:
            return await self.env.blocking(self.env.lima.get, row.lima_name) is None
        except LimaError:
            return False

    async def _unhealthy(self, row: VmRow) -> None:
        env = self.env
        assert row.wg_id is not None
        if await self._gone(row):
            # HOT-38: the sessions continue from their checkpoints (`_lost`), on a VM rebuilt for them - never a
            # restart
            async with self.claims.alone(row.wg_id, row.id, "lost"):
                current = await records.get(env.db, row.id)
                if current is not None and current.state != "deleted":
                    await self._lost(current)
            return
        self._in_handling.add(row.id)
        try:
            await self.on_unreachable(row)
            async with self.claims.alone(row.wg_id, row.id, "restart"):
                try:
                    await self._restart_unhealthy(row)
                except BaseException:  # also on cancellation: the VM may be stopped already
                    with contextlib.suppress(Exception):  # the failure itself is raised, never one of the report
                        await self._left_stopped(row)
                    raise
                await self._left_stopped(row)
        finally:
            self._in_handling.discard(row.id)

    def handles_unhealthy(self, vm_id: str) -> bool:
        """Whether the handling of the unhealthy VM runs, from before its first `on_unreachable` until after its last:
        a session that runs in the VM meanwhile is failed by that report, and nobody else suspends it
        (`SessionService.vms_stopped`, `vm_lost`). Only in memory: a restarted daemon handles no VM."""
        return vm_id in self._in_handling

    async def _restart_unhealthy(self, row: VmRow) -> None:
        """Stop the VM and start it again once; at the second failure it stays stopped (the caller holds the VM)."""
        env = self.env
        current = await records.get(env.db, row.id)
        if current is None or current.state != "running":
            return
        if row.id in self._recovered:
            self._recovered.discard(row.id)
            with contextlib.suppress(LimaError):
                await self._stop(current)
            env.log("vm.unhealthy_stopped", {"vm_id": row.id})
            return
        env.log("vm.unhealthy_restart", {"vm_id": row.id})
        try:
            stopped = await self._stop(current)
            self._recovered.add(row.id)
            await self._restart(stopped)
        except (RunnerError, LimaError) as exc:
            self._recovered.discard(row.id)
            env.log("vm.unhealthy_stopped", {"vm_id": row.id, "code": exc.code})

    async def _left_stopped(self, row: VmRow) -> None:
        """Report the VM through `on_unreachable` once more when it does not run now, whatever left it so: a session
        resumed between the first report and the stop has lost its agent, and no guest reports its end. The caller
        still holds the VM, so nobody has started it again and no session runs on it. A VM that runs again reports its
        sessions itself; those of a lost one were handled by `_lost`."""
        current = await records.get(self.env.db, row.id)
        if current is not None and current.state in ("stopping", "stopped"):
            await self.on_unreachable(current)

    # -- startup reconciliation --------------------------------------------------------------------------------

    async def reconcile(self) -> dict[str, int]:
        """Align `runner.vm` with `limactl list --json` (section 3.5); returns counts per action."""
        env = self.env
        counts = {"deleted": 0, "missing": 0, "state": 0, "unknown": 0, "tokens": 0}
        instances = {instance.name: instance for instance in await env.blocking(env.lima.list)}
        env.dirs.update({name: instance.dir for name, instance in instances.items()})
        rows = await records.live(env.db)
        for row in rows:
            instance = instances.get(row.lima_name)
            if instance is None:
                await env.mark_missing(row)  # as every deletion: token file, cursor and its guest links end
                counts["missing"] += 1
            elif row.state == "assigning" or (row.state == "pool" and not instance.running):
                await env.delete(row)
                counts["deleted"] += 1
            elif row.state in ("running", "stopping") and not instance.running:
                await env.set_state(row, "stopped")
                counts["state"] += 1
            elif row.state in ("stopped", "stopping") and instance.running:
                await env.set_state(row, "running")
                counts["state"] += 1
        known = {row.lima_name for row in rows}
        for name in instances:
            if self._arp_re.fullmatch(name) and name not in known:
                try:
                    await env.destroy(name)
                except LimaError as exc:
                    # Never block the VM area on one instance Lima cannot delete; the next start tries again.
                    env.log("vm.unknown_delete_failed", {"lima_name": name, "code": exc.code})
                    continue
                env.log("vm.unknown_deleted", {"lima_name": name})
                counts["unknown"] += 1
        live_ids = {row.id for row in await records.live(env.db)}
        for vm_id in env.tokens.known() - live_ids:
            env.tokens.remove(vm_id)
            counts["tokens"] += 1
        env.log("vm.reconciled", dict(counts))
        self._reconciled.set()
        return counts
