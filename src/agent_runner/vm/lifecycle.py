"""VM lifecycle of the runner (docs/platform/spec/05-runner.md sections 3.2-3.5 and 6.1 step 1, 03-api.md section
4.6.2, ADR-009).

`VmManager.ensure_vm(org_id, wg_id, session_id=..., prefer=[...])` returns a running VM of the
workgroup for a session, in the deterministic order of ADR-075 section 4 (05-runner.md section 3.3):

0. no check of the host comes before the choice (ADR-819 section 8): the hub placed the session on this device by
   the device's load score, and the runner does not send it back because it finds itself busy. It refuses only what
   is physically impossible - no RAM or disk for the VM, the macOS VM limit, a VM that cannot be cloned or booted
   (steps 2-4, `_free_slot`);
   A VM holds the sessions of one agent program (ADR-3028): a VM with a session of another program that has not ended
   is passed over as `program` in every step below, running or stopped, preferred or not, and nobody waits for one on
   its way; only a resume goes back to its own VM whatever runs there. A test task's own VM (`dedicated`) is the
   task's alone, for its sessions of every program;
1. the VMs of `prefer` in their order - the hub's `vm_id_pref` (a user's choice), then the VM of the parent session
   (subagent) or of the `resume_from` session, or for a resume the session's own VM - when it is a live VM of
   **this** workgroup, regardless of its size: stopped -> restart it (no golden replacement); running -> measured by
   the room check of new tasks (`vm.room`, step 2) and taken when it has room. A VM without room - below its reserve,
   under memory pressure or not measured - never gets a start (ADR-364 addendum 1). A new session (a new task, a new
   main session of a task, a new subagent with its own empty workspace) leaves it for the next preference or the
   steps below - a running VM with room, a stopped VM, a new VM -, also when sessions of its task work there; so does
   a resume of a main session with a complete checkpoint (`Retire.checkpoints`, the rule of the golden switch; it
   continues from it, `prompts.resume`, `contexts.restore`, as after HOT-34), also away from working sessions of its
   task. A resume tied to its own VM (`Bond`, `_stays`: `subagent_resume` for a resumed subagent, whose conversation
   exists only there; a main session without a complete checkpoint - `task_active` when another session of its task
   works there, else the checkpoint's hold such as `checkpoint_due`) needs room for itself only, its task being there
   already (`Room.takes_resume`: `PENDING_MIB` above the reserve, no memory pressure): then it resumes there (`stay=`),
   and so does a resume with a complete checkpoint that would otherwise leave (no move and restore while its VM has
   room for it); without that it is refused with `vm_full` and the reason as `stay=`, and `prompts.resume` waits for
   room (before any transition: the session stays `suspended`, the prompt queued). A resume placed on a VM holds room
   there until its guest runs it (`VmEnv.held`, `room.held`, at most `room.HOLD_S`), so concurrent placements see it;
   a hold of its own earlier attempt never counts against it. A resume that left its own VM and found no room
   anywhere (`capacity_exhausted`) waits the same way (`vm_full`); a new session that found none is refused with the
   code (e.g. `capacity_exhausted`, the hub places the next attempt), and so is every real failure.
   A new subagent follows the rules of a new task also in what it passes over (ADR-075 addendum 9,
   `_new_task_rule`): its parent's VM is only a preference, passed over before any room is measured when it is
   of another size than the placement's (`size`) or of an older golden (`golden`) - a stopped one is then left to
   steps 3 and 4 -, and a parent's
   VM of an older golden that has room is taken before any other VM of an older golden (step 2's fallback);
2. for a new task: a running VM of the workgroup of the placement's size - the hub's `vm_cpus` (the workgroup's
   `session_vm_cpus`, N cores and `2048 * N` MiB RAM, `agent_runner.vm_size`) - whose room is
   measured before the placement and still takes one more task as large as its largest one, with its subagents
   (`env.session_room`, `vm.room`: the reserve for the subagents of the tasks already there; no fixed number of
   sessions per VM, ADR-075 addendum 2; a VM that cannot be measured has no room), smallest VM ID first - or, where
   the hub names its order for the workgroup (`session_vm_order` of the device state, ADR-1872: the hub decides it by
   its soft target of open sessions, `agent_hub.placement.density`), first the VMs of its `order` in that order, then
   the other running VMs by ID; a VM the hub `withheld` is passed over as `withheld` (the steps below take the
   session). The runner carries the order out and decides nothing of it: each VM still passes the room check before
   it is taken, and the preferred VMs of step 1 are not affected. A VM of
   another size takes no new task: it keeps its sessions until it stops by the idle rule (HOT-32, after the model of
   the golden switch, ADR-093; a shared VM is never resized). A VM of an older golden than the newest ready one takes
   no new task either (passed over as `golden`): its guest knows only the contracts of its golden (an operation type
   added later is `unknown_type` there), and a VM that keeps taking tasks never drains to move to the newest golden.
   Only when steps 3 and 4 end `capacity_exhausted` does such a VM with room take the task;
3. a stopped VM of the workgroup of the placement's size, in store order -> restart it (`limactl start`, health
   `assigned` to this workgroup), unless its golden is not the newest ready one, no retire hook keeps it
   (`vm.extensions`: e.g. context checkpoints still due, KOR-33) and it may move (`golden_switch.judge`: every session
   on it is a paused main session with a complete checkpoint, ADR-093): then a new VM (pool or clone, as in 4.)
   replaces it and only then it is deleted (a failed clone leaves it as it is) - refused for the disk alone it is
   deleted first, and the new VM is made in its room (`_in_freed_room`). A stopped VM of an older golden whose
   sessions may not move is not restarted for a new task: it is passed over as `golden` and stays for its own
   sessions (their preference restarts it, step 1). Then a stopped VM of another size
   whose sessions may move by the same rule: a new VM of the placement's size replaces it (`vm.size_replaced`); one
   whose sessions may not move stays for them;
4. a new VM of the placement's size (no fixed number of VMs per workgroup; an older hub's `vm_new_allowed` is read
   past, ADR-075 addendum 2): warm pool (`Pool.take`, only when its `decisions.vm_size.cpus` are the placement's), else
   clone + start on the hot path (`Provisioner.create`); while the device has no ready golden yet (a device just added
   builds it, KOR-67) this is `capacity_exhausted` (`golden`): the hub places the next attempt and the task waits
   instead of failing. Such a device reports no free RAM in its heartbeat (`report`), so the hub places nothing on
   it until the golden is ready; the refusal only covers the time before that heartbeat;
5. else `capacity_exhausted` (the hub places the next attempt).

A VM whose restart failed (`limactl start` twice, e.g. `lima_timeout` both times, or a guest that never became
healthy for its workgroup) is **set aside** (HOT-34, `runner.vm_broken`): it stays stopped with its disk for the
analysis and is never chosen again - neither as a preference nor as a stopped VM, and the switch to a newer golden
(which would delete it) leaves it alone. The request that hit the failure goes on with the next step of the order
above, so the session starts on another VM of the workgroup or on a new one (pool, else clone; there is no fixed
number of VMs per workgroup); the sessions of the VM set aside move there with their next prompt and continue from
their checkpoints (`prompts.resume`, `contexts.restore`). A failed replacement ends the request with `vm_set_aside`
(a clear reason instead of `vm_start_failed`); no room (`capacity_exhausted`) and no ready golden wait as before.
Setting aside is logged (`runner.alert vm_broken`, once per VM) and shown in the metric
`agent_runner_device_vms_broken`, which the alert `agent-runner-vm-broken` watches. The VM goes only when the
operator deleted its instance after the analysis (`limactl delete`; the reconciliation then marks it `deleted`) or
its workgroup is removed.

A VM whose guest is below the minimum this runner supports (`vm.guest_stand`, HOT-38) takes part in none of these
steps once a supported golden is ready (logged `vm.guest_unsupported`): a session never starts or resumes on it - it
would hang there - but gets a running, stopped or new VM of a current guest; a resumed session moves to it like after a
switch (restored from its checkpoint, `prompts.resume`). A VM whose instance turns out to be gone when it is restarted
(`InstanceLost`, HOT-38) is deleted and the choice starts over without it.

A VM **closed for new sessions** by an operator (`agent-runner vm cordon VM_ID`, `runner.vm_cordon`; also while a
requested `vm replace` waits, `runner.vm_replace_request`; `records.cordoned`, ADR-075 addendum 10) takes no new
session in any step: steps 2 and 3 pass it over as `cordoned` (running or stopped, never restarted or replaced for a new
session), and in step 1 it is left like a preferred VM without room when nothing live ties the session there
(`_stays`: a resume only with a complete checkpoint). A session tied to it stays (`stay=`, e.g. `subagent_resume`)
with room for a new task or, a resume on its own VM, room for itself (`Room.takes_resume`), else it waits (`vm_full`,
ADR-364 addendum 1). A resume that left its own closed VM and found no other one takes it back with that room as the
last resort - a stopped one is restarted for it -, else it waits as well; a new session is refused
(`capacity_exhausted`). The placement names the closed VM (`cordoned=cordon|replace|cordon,replace`). The sessions on
it are not touched: it drains. The cordon ends with `vm uncordon`, or by itself once the VM is deleted or replaced
(`replace_pass`, `vm.cordon_ended`).

`avoid` names VMs the choice leaves out altogether (HOT-42: the VM a start of the session just failed on; the start
is set up again on another VM of the workgroup or a new one, `sessions.start.Starter.restart`).

A session of a test workgroup (`dedicated=<task>`, the hub's `vm_dedicated`, ADR-112) skips these steps: it takes a
VM of `prefer` made for the same task (its parent's for a subagent, its own for a resume), else a fresh VM of the
newest golden (pool or clone) that is made for this task only (`runner.vm.dedicated_task_id`). No other session ever
chooses such a VM (the steps above leave it out), the golden switch leaves it alone, and `dedicated_pass()` (task
`vm-pool`) deletes it once no session on it lives any more and it was not used for `DEDICATED_GRACE_S` - its task was
closed or its sessions ended.

Every placement is logged with the chosen VM, its size, the room measured there, the VMs passed over with the
reason (`full`, `disk`, `unmeasured`, `size`, `golden`, `cordoned`, `withheld`, `program`, `busy`; `program`: it holds
a session of another agent program, ADR-3028; `busy`: somebody starts, stops or replaces it now (`vm.claims`);
`disk`: the guest's free disk is below
`VM_DISK_FREE_MIN_MIB`, ADR-539 - a VM without room like a full one; `withheld`: the hub withheld it, ADR-1872) and
the reason of the choice:
`runner.vm.placement wg_id= vm_id= reason=preferred|room|restart|replaced|new_vm|moved|refused cpus= memory_mib=
fits= available_mib= need_mib= load_pct= disk_free_mib= [hub_order=<position>] passed_over= [from= via=] [stay=]
[cordoned=] [code=] [wg_wait_ms=] [joined_ms=] [vm_ms=]` - `hub_order` the place of the chosen VM in the hub's order
(from 1); from `WG_WAIT_NOTED_S` on what the start waited for: `wg_wait_ms` the workgroup's lock, behind the choices of
its other sessions, `joined_ms` VMs others were making or restarting (each wait is also logged when it begins:
`runner.vm.start_waits wg_id= for= vm_id= session_id=`), `vm_ms` its own clones and restarts;
`moved` names the full (or closed) preferred VM left (`from=`) and how the new one was found (`via=`), `stay=` why a
resume is tied to its VM (taken with room for itself, `fits=no`, or refused with `vm_full`) or why a resume took back
its closed VM as the last resort, `cordoned=` that the chosen VM (or the one a `vm_full` refusal waits for) is closed
for new sessions. A refusal with `vm_full` also writes the alert line `runner.alert vm_full_wait vm_id= wg_id= stay=
fits= ...` (the VM it waits for). Placements are counted for the metrics (`VmEnv.placements` by reason,
`VmEnv.room_checks` by result;
`agent_runner_vm_placements_total{reason}`, `agent_runner_vm_room_checks_total{result}`, 08-monitoring.md). A VM of a
test task is logged like any other (`preferred` for the task's own, `new_vm` for a fresh one).

The choice runs under an asyncio lock per `wg_id`, and the session row names its VM (`records.assign_session`) before
the lock is released, so two starts of one workgroup never both take the last place of a VM. The lock covers this short
decision only: a clone, a restart, a replacement and every stop or deletion run without it, their VMs held by a claim
(`vm.claims`, ADR-2928). A start that finds no running VM with room while another one is making a VM it could use waits
for that one, `JOIN_WAIT_S` in all, then it makes its own; one the hub places again that does not get its turn within
`LOCK_WAIT_S` is refused (`workgroup_busy`) and goes to another device. A restart or a clone needs room (section
3.4): when there is none, a pool VM is given up first, then the least recently used idle VM of another workgroup is
stopped, else the request fails with `capacity_exhausted`. Failures are `RunnerError`s with the session failure
reasons `vm_start_failed` and `capacity_exhausted`.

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
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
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
from agent_runner.vm.claims import Claims, Joining, Turn, Work
from agent_runner.vm.extensions import Retire
from agent_runner.vm.golden_cleanup import GoldenCleanup
from agent_runner.vm.golden_switch import SWITCH_STATES, GoldenSwitch, judge
from agent_runner.vm.guest_hub import States
from agent_runner.vm.lima import LimaError, LimaNotFound
from agent_runner.vm.on_demand import OnDemand
from agent_runner.vm.pool import (
    HEALTH_CALL_S,
    WARM_POOL_KEY,
    Pool,
    Provisioner,
    VmEnv,
    clone_disk_gib,
    failure_fields,
    has_size,
    warm_pool_fields,
    warm_pool_state,
)
from agent_runner.vm.records import GoldenRef, VmRow
from agent_runner.vm.room import HOLD_S, Room, held_resumes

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
PASSING = frozenset({"disk", "turn"})
"""Refusals of a slot that pass on their own within a minute (`ensure_vm`): disk freed by a finished build, the turn of
a request of another kind. Memory is not among them: its refusal comes only after idle VMs were asked to give room
back. The CPU refuses no session's VM (ADR-819 section 8)."""


class LastingRefusal(RunnerError):
    """A refusal `disk` by the measured disk room (`Pool.disk_room_mib`, ADR-2928): unlike a full volume after a golden
    build it does not pass within a minute - only a VM that is deleted gives space back -, so a session start is
    refused at once (2026-12-15: a subagent waited `SLOT_WAIT_S` for it and then failed). The hub places the next
    attempt of a main session (`agent_hub.sessions.retry`); a refused child session ends `failed`, and gets a next
    attempt only with the hub's child retry of pull request 1310, a follow-up. Its code and name stay
    `capacity_exhausted` `disk`."""


LOCK_WAIT_S = 30.0
"""How long a start the hub places again waits on this device for its turn to choose (`_turn`) and for the turn to give
room back (`_room_turn`): both are short, so behind more it is refused and another device takes it (ADR-2928)."""
LOCK_BUSY = "workgroup_busy"
"""The name of the refusal of a start that did not get its turn (`capacity_exhausted`)."""
JOIN_WAIT_S = 30.0
"""How long a start waits in all for VMs others of its workgroup are making or restarting (`_join`), so that one new VM
serves the starts that come together; after that it makes its own (ADR-2928)."""
SLOT_WAIT_S = 60.0
"""How long a session start waits for a passing refusal (`PASSING`) before it is refused `capacity_exhausted`: twice the
boot of a VM (`admission.START_S`), and after a golden build the starts got through 32 s after the first refusal
(Release 44)."""
SLOT_WAIT_STEP_S = 2.0
# A VM made for one task (ADR-112) is deleted at the earliest this long after its last use, so a resume that has made
# it but not yet named it on the session row never loses it.
DEDICATED_GRACE_S = 300.0
WG_WAIT_NOTED_S = 1.0
"""From this duration on the placement line names what a start waited for: the workgroup's lock (`wg_wait_ms`), a VM
somebody else was making (`joined_ms`), its own clone or restart (`vm_ms`)."""

FIRST_PROGRAM = "claude-code"
"""The agent program of a session for which none is named or recorded (`sessions.desired.FIRST_PROGRAM`)."""
PROGRAMS_KEPT = 1000
"""How many sessions placed and not provisioned yet keep their program (`VmManager._remember_program`)."""

Unreachable = Callable[[VmRow], Awaitable[None]]


@dataclass
class Placement:
    """What one placement found: the running or stopped VMs passed over (`<vm_id>:<result>`), the reason of the choice
    and the room measured on the chosen VM."""

    checked: list[str] = field(default_factory=list)
    reason: str = "refused"
    room: Room | None = None
    moved_from: str | None = None
    """The first preferred VM left without room or closed for new sessions (HOT-48)."""
    stay: str | None = None
    """Why a resume refused with `vm_full` is tied to its VM without room (or the code its move found nothing with),
    or why a resume took back its own VM closed for new sessions as the last resort."""
    tied: str | None = None
    """The VM without room a resume refused with `vm_full` waits for."""
    left: dict[str, VmRow] = field(default_factory=dict)
    """The preferred VMs left without room or closed for new sessions, with their room in `rooms` (not measured again;
    a stopped closed one has none)."""
    rooms: dict[str, Room] = field(default_factory=dict)
    cordoned: dict[str, str] = field(default_factory=dict)
    """The VMs of the workgroup closed for new sessions, with the reason (`records.cordoned`: `cordon`, `replace`)."""
    outdated: list[VmRow] = field(default_factory=list)
    """The preferred VMs a new subagent passed over as `golden` (ADR-075 addendum 9): first in the fallback of
    `capacity_exhausted`, before the other VMs of an older golden; never a closed VM."""
    sized: list[VmRow] = field(default_factory=list)
    """The preferred VMs a new subagent passed over as `size` (not measured then): taken back in their order when no
    other VM can be had and one has room (`VmManager._size_fallback`)."""
    waited_s: float = 0.0
    """How long the start waited for the workgroup's lock, under which every choice of the workgroup runs, without the
    clones and restarts (logged as `wg_wait_ms` from `WG_WAIT_NOTED_S` on)."""
    joined_s: float = 0.0
    """How long the start waited for VMs others of its workgroup were making (`_join`, logged as `joined_ms`)."""
    vm_s: float = 0.0
    """How long its own clones and restarts took (`_apart`, logged as `vm_ms`)."""
    turn: Turn | None = None
    """The workgroup's lock held for the choice; left while a VM is made or restarted (`_apart`)."""
    works: list[Work] = field(default_factory=list)
    """The work of others on the workgroup's VMs when the choice began (`vm.claims`)."""
    gone: set[str] = field(default_factory=set)
    """The VMs this start lost on the way: a failed restart, an instance that is gone (HOT-34, HOT-38)."""
    cpus: int = 4
    """The cores of a new VM of this placement: the hub's `vm_cpus` (the workgroup's `session_vm_cpus`, a size of the
    device's class with the RAM and disk of its row, `agent_runner.vm_size`). A running or stopped VM of another size
    keeps its sessions and takes no new task (HOT-32)."""
    program: str = FIRST_PROGRAM
    """The agent program of the session: it shares a VM only with sessions of the same one (ADR-3028)."""
    session: str | None = None
    """The session being placed; its own booking of an earlier try never counts as another session's program."""
    decided: bool = True
    """False for a session whose size the hub named nowhere (`ensure_vm` with `size_named` False): `cpus` is no
    decision, only a preferred VM may take the session, and every other choice is refused `vm_start_failed`
    `vm_size_invalid`."""
    hub_order: dict[str, int] = field(default_factory=dict)
    """The place (from 1) of each VM in the hub's order for the workgroup (`session_vm_order`, ADR-1872); empty: the
    order by VM ID."""
    withheld: tuple[str, ...] = ()
    """The VMs the hub withheld from step 2 for new sessions of the workgroup, in its order (`session_vm_order`,
    ADR-1872): taken only when steps 3 and 4 give no VM (`_withheld_last`)."""
    held: dict[str, VmRow] = field(default_factory=dict)
    """The running VMs of `withheld` step 2 passed over; while there is one, steps 3 and 4 stop no VM of another
    workgroup for its room (the hub's instruction, ADR-1872)."""

    def check(self, env: VmEnv, vm_id: str, result: str) -> None:
        """Count one room check (`room`, `full`, `disk`, `unmeasured`, `size`, `golden`, `cordoned`) and keep a VM
        passed over."""
        env.room_checks[result] = env.room_checks.get(result, 0) + 1
        if result != "room":
            self.passed(vm_id, result)

    def passed(self, vm_id: str, result: str) -> None:
        """Keep a VM passed over, once: a choice that starts over finds the same ones again."""
        if f"{vm_id}:{result}" not in self.checked:
            self.checked.append(f"{vm_id}:{result}")

    def waits(self) -> dict[str, int]:
        """What the start waited for, in milliseconds, each from `WG_WAIT_NOTED_S` on (the placement's log line)."""
        found = {"wg_wait_ms": self.waited_s, "joined_ms": self.joined_s, "vm_ms": self.vm_s}
        return {name: round(seconds * 1000) for name, seconds in found.items() if seconds >= WG_WAIT_NOTED_S}

    def working(self, vm_id: str) -> Work | None:
        """The work somebody else did on the VM when the choice began."""
        return next((work for work in self.works if vm_id in work.vms), None)


async def _ignore(_row: VmRow) -> None:
    return None


def _aside_reason(vm_id: str, aside: set[str]) -> dict[str, str]:
    """The log detail of a preference skipped because its VM was set aside (HOT-34)."""
    return {"reason": "broken"} if vm_id in aside else {}


def _need_size(placement: Placement) -> None:
    """Refuse a session the hub named no size for once its preferred VMs gave none (Review 2 of #1085).

    Another running VM, a restart of a stopped one and a new VM are each a choice by size. A preferred VM passed over
    (full, closed, of an older golden: `placement.left`) is a lack of room like any other - `capacity_exhausted`, which
    `_choose` turns into the resume's wait (`vm_full`) or its fallbacks and the hub into the child's next attempt
    (Review 1 of #1226); only without any preferred VM is the size missing - refused, never a VM of a guessed size.
    """
    if placement.decided:
        return
    if placement.left:
        raise RunnerError("capacity_exhausted", "room")
    raise RunnerError("vm_start_failed", vm_size.CODE)


def hub_vm_order(desired: Mapping[str, object] | None, wg_id: str) -> tuple[dict[str, int], tuple[str, ...]]:
    """The hub's order of the running VMs of the workgroup for a new session (`session_vm_order` of the device state,
    ADR-1872): each VM of its `order` with its place from 1, and the VMs it `withheld`, in its order. Nothing without
    the field (an older hub) or for a workgroup it does not name; an entry that does not have the contract's form is
    read as none (the contract test keeps the hub's side to that form)."""
    found = (desired or {}).get("session_vm_order")
    entry = found.get(wg_id) if isinstance(found, Mapping) else None
    if not isinstance(entry, Mapping):
        return {}, ()
    order, withheld = entry.get("order"), entry.get("withheld")
    if not isinstance(order, list) or not isinstance(withheld, list):
        return {}, ()
    if not all(isinstance(vm_id, str) for vm_id in [*order, *withheld]):
        return {}, ()
    places: dict[str, int] = {}
    for vm_id in order:
        places.setdefault(vm_id, len(places) + 1)
    return places, tuple(dict.fromkeys(vm_id for vm_id in withheld if vm_id not in places))


def hub_programs(desired: Mapping[str, object] | None) -> dict[str, str]:
    """The agent program of each session the hub's device state lists with one (`agent_program`)."""
    entries = (desired or {}).get("sessions")
    return {
        str(item.get("session_id")): str(item["agent_program"])
        for item in (entries if isinstance(entries, list) else [])
        if isinstance(item, Mapping) and item.get("agent_program") is not None
    }


@dataclass(frozen=True)
class Bond:
    """What ties the session being placed to the VMs of its preference (HOT-48): its task, its depth and, for a
    resume, its own VM `vm_id`, whose workspace goes along only in a complete checkpoint. A new subagent (`depth` > 0,
    no own VM yet) is placed like a new task (ADR-075 addendum 9): its sandbox is new and its own, so nothing on its
    parent's VM ties it there; a resumed child keeps its own VM, since a child has no context checkpoint (ADR-072),
    and waits there for room (ADR-364 addendum 1)."""

    session_id: str
    task_id: str
    depth: int = 0
    vm_id: str | None = None

    @property
    def new_child(self) -> bool:
        """A subagent being started (not resumed): it follows the rules of a new task (ADR-075 addendum 9)."""
        return self.depth > 0 and self.vm_id is None


@dataclass(frozen=True)
class Asked:
    """What a caller of `ensure_vm` asks for, the same in each of its turns (`VmManager._place`)."""

    org_id: str
    wg_id: str
    session_id: str | None
    prefer: Sequence[str]
    dedicated: str | None
    bond: Bond | None
    avoid: frozenset[str]
    logged: str | None
    """The session the log lines name."""
    central: bool
    """The hub places the start again when it is refused here."""
    resume: bool


class InstanceLost(RunnerError):
    """A VM to be restarted has no instance any more (HOT-38): its row is deleted; a choice goes on without it."""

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
        # Stopped outdated VM -> the last refusal of its replacement at a session start, logged once per change.
        self._unreplaced: dict[str, str] = {}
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
        session_id: str | None = None,
        prefer: Sequence[str] = (),
        dedicated: str | None = None,
        bond: Bond | None = None,
        avoid: Sequence[str] = (),
        task_id: str | None = None,
        cpus: int | None = None,
        size_named: bool = True,
        program: str | None = None,
    ) -> VmRow:
        """A running VM of the workgroup, booked for `session_id` (see the module docstring for the order); a new VM has
        `cpus` cores - the hub's `vm_cpus` of the placement (`sessions.desired`, a size of the table of the device's
        class, else `vm_start_failed` `vm_size_invalid`, logged `vm.placement`); None the pool's
        `decisions.vm_size.cpus` for a caller that places no session of the hub. `size_named` False
        (`desired.vm_size_choice`): a session whose size the hub named nowhere - it gets a preferred VM (its own, its
        parent's) and nothing else; every other choice would need a size, so the placement is refused `vm_start_failed`
        `vm_size_invalid`, never a VM of a guessed size (Review 2 of #1085). With `dedicated` (a task of a test
        workgroup, ADR-112) a VM made for that task only. `bond` says what ties the session to a preferred VM without
        room (HOT-48). The VMs of `avoid` are left out (HOT-42: the VM a start just failed on - its session starts again
        elsewhere). Every placement, also a refused one, is logged (`vm.placement`) and counted (`placements`). A resume
        (`bond.vm_id`: the session has a VM already; it is not booked here, `prompts.resume` moves its row once the
        guest took it) is held on the chosen VM instead (`VmEnv.held`) until its guest runs it, so concurrent placements
        see its room taken (ADR-364 addendum 1). `task_id` is the session's task: with it (or `dedicated`) a refusal for
        lack of capacity goes back to the hub at once and leaves no hold in the device's VM start queue
        (`admission.requesting` with `central`, WORK-START: the hub keeps the order of the task's starts), and a
        placement that ends with a VM ends a hold there (`admission.placed`). `program` is the session's agent program
        as the hub named it (ADR-3028); None: the one known here (`_known_program`)."""
        try:
            await asyncio.wait_for(self._reconciled.wait(), RECONCILE_WAIT_S)
        except TimeoutError:
            raise RunnerError("vm_start_failed", "reconcile") from None
        logged = session_id if session_id is not None or bond is None or bond.vm_id is None else bond.session_id
        try:
            # a size of the table of the device's class (12 cores only on M6, 16 only on M5)
            cores = self.env.settings.cpus if cpus is None else vm_size.cpus(cpus, self.env.settings.vm_class)
        except vm_size.VmSizeInvalid:
            self._placed(wg_id, logged, None, Placement(), code="vm_start_failed", detail=vm_size.CODE)
            raise RunnerError("vm_start_failed", vm_size.CODE) from None
        resume = session_id is None and bond is not None and bond.vm_id is not None
        central = task_id is not None or dedicated is not None  # the hub owns the retry
        asked = Asked(org_id, wg_id, session_id, prefer, dedicated, bond, frozenset(avoid), logged, central, resume)
        if program is None:
            program = await self._known_program(logged)
        waited = locked = joined = 0.0
        with requesting(task_id or dedicated, central=central):
            while True:
                # no size named: the placement compares no size and ends after the preferred VMs (`Placement.decided`)
                placement = Placement(
                    cpus=cores, decided=size_named, waited_s=locked, joined_s=joined, program=program, session=logged
                )
                found = await self._place(asked, placement, last=waited >= SLOT_WAIT_S)
                if isinstance(found, VmRow):
                    return found
                locked = placement.waited_s
                if isinstance(found, Joining):  # outside the lock: the others of the workgroup choose meanwhile
                    joined += await self._join(found, wg_id, logged, JOIN_WAIT_S - joined)
                    continue
                # A slot refused for a passing peak (`PASSING`): wait outside the workgroup lock - the workgroup's
                # resumes and starts that need no new slot go on meanwhile - and choose again with fresh measurements.
                self.env.log("vm.slot_wait", {"wg_id": wg_id, "reason": found, "waited_s": int(waited)})
                await self.env.sleep(SLOT_WAIT_STEP_S)
                waited += SLOT_WAIT_STEP_S

    async def _place(self, asked: Asked, placement: Placement, *, last: bool) -> VmRow | Joining | str:
        """One turn of a start (`ensure_vm`): its VM, chosen and booked; the work of somebody else it waits for
        (`Joining`); or the name of a passing refusal it waits for (`PASSING`, not when it is the `last` try and never
        for a start the hub places again). Every other refusal is logged and raised."""
        wg_id, logged = asked.wg_id, asked.logged
        async with self._turn(wg_id, bound=asked.central and not asked.resume, placement=placement, logged=logged):
            if asked.resume:
                self._release(str(logged))  # a hold of an earlier attempt never counts against the session
            try:
                if asked.dedicated is None:
                    row = await self._choose(
                        asked.org_id, wg_id, asked.prefer, placement, asked.bond, avoid=asked.avoid
                    )
                else:
                    row = await self._dedicated(asked.org_id, wg_id, asked.prefer, asked.dedicated, placement)
            except Joining as joining:
                return joining.with_traceback(None)  # `ensure_vm` keeps it: no cycle with the frames it passed
            except RunnerError as exc:
                full = exc.code == "capacity_exhausted"
                if asked.central and full:
                    # The hub owns the retry. Do not retain a reservation or sleep on this host.
                    await self.env.admission.placed(SESSION)
                elif full and exc.name in PASSING and not isinstance(exc, LastingRefusal) and not last:
                    return str(exc.name)
                self._placed(wg_id, logged, None, placement, code=exc.code, detail=exc.name)
                raise
            if asked.session_id is not None:
                await records.assign_session(self.env.db, asked.session_id, row.id)
                self._remember_program(asked.session_id, placement.program)
            elif asked.resume:
                self.env.held.setdefault(row.id, {})[str(logged)] = self.env.clock()
            # the task's session starts here: a hold a refused VM start left in the start queue ends (VM-QUEUE, ADR-075
            # addenda 8 and 9), as no next attempt of the hub follows - `placed`, not `started`: a new VM's boot was
            # counted where its slot was taken (`_free_slot`), and a running VM boots nothing
            await self.env.admission.placed(SESSION)
            self._placed(wg_id, logged, row, placement)
            return row

    @asynccontextmanager
    async def _turn(self, wg_id: str, *, bound: bool, placement: Placement, logged: str | None) -> AsyncIterator[None]:
        """The workgroup's lock for one placement, held for its choice and its booking and left while a VM is made or
        restarted (`_apart`). `bound` (a start the hub places again): one that waited `LOCK_WAIT_S` for its turn is
        refused `capacity_exhausted` (`LOCK_BUSY`), so the hub gives it to another device at once (ADR-2928). A resume
        and a placement without the hub wait on."""
        lock = self.lock(wg_id)
        asked = self.env.clock()
        try:
            await asyncio.wait_for(lock.acquire(), LOCK_WAIT_S if bound else None)
        except TimeoutError:
            placement.waited_s += LOCK_WAIT_S
            self._placed(wg_id, logged, None, placement, code="capacity_exhausted", detail=LOCK_BUSY)
            raise RunnerError("capacity_exhausted", LOCK_BUSY) from None
        placement.waited_s += self.env.clock() - asked
        placement.turn = Turn(lock)
        try:
            yield
        finally:
            placement.turn.end()

    @asynccontextmanager
    async def _apart(
        self,
        placement: Placement,
        wg_id: str,
        what: str,
        *,
        row: VmRow | None = None,
        cpus: int,
        golden_version: str | None,
        shared: bool = True,
    ) -> AsyncIterator[None]:
        """Make a VM of `cpus` cores, or restart or replace the stopped VM `row`, for this placement without the
        workgroup's lock (`vm.claims`): the VM is held until the lock is taken again, so the placement books it before
        anybody else sees it free. The rows read before are old afterwards: a choice that goes on without the VM starts
        over (`InstanceLost`) or looks again (`_current`). A cancelled start does not take the lock again."""
        turn = placement.turn
        assert turn is not None  # every choice runs in its turn (`ensure_vm`)
        begun = self.env.clock()
        work = self.claims.begin(
            Work(
                wg_id,
                what,
                set() if row is None else {row.id},
                cpus,
                golden_version,
                shared=shared,
                program=placement.program,
            )
        )
        with self.claims.scope(work):
            turn.leave()
            try:
                yield
            except Exception:
                placement.vm_s += self.env.clock() - begun
                await turn.back()
                raise
            placement.vm_s += self.env.clock() - begun
            await turn.back()

    async def _join(self, joining: Joining, wg_id: str, logged: str | None, left: float) -> float:
        """Wait outside the lock for the work a start chose to wait for, at most `left` seconds unless it is tied to
        that VM; the seconds waited. What it waits for is logged when it begins (`vm.start_waits`)."""
        work, begun = joining.work, self.env.clock()
        fields: dict[str, str | int] = {"wg_id": wg_id, "for": work.what, "vm_id": ",".join(sorted(work.vms)) or "none"}
        if logged is not None:
            fields["session_id"] = logged
        self.env.log("vm.start_waits", fields)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(work.done.wait(), None if joining.tied else max(left, 0.0))
        return self.env.clock() - begun

    def _joinable(self, placement: Placement, golden: GoldenRef | None, avoid: frozenset[str]) -> Work | None:
        """The work of another start or pass that ends with a VM this placement could use (its cores, the newest golden,
        its agent program, not made for one task, not avoided, not closed): waited for instead of making one more VM,
        for `JOIN_WAIT_S` in
        all."""
        if placement.joined_s >= JOIN_WAIT_S:
            return None
        for work in placement.works:
            if (
                work.shared
                and work.cpus == placement.cpus
                and work.program in (None, placement.program)
                and (golden is None or work.golden_version in (None, golden.version))
                and not work.vms & (avoid | placement.cordoned.keys())
            ):
                return work
        return None

    async def _current(self, row: VmRow) -> VmRow | None:
        """The row again when nobody works on the VM and it is still in the state it was read in; None otherwise. For a
        VM looked at again after the lock was left (`_apart`)."""
        if self.claims.holder(row.id) is not None:
            return None
        found = await records.get(self.env.db, row.id)
        return found if found is not None and found.state == row.state else None

    def _release(self, session_id: str) -> None:
        """Drop the hold of `session_id` (`VmEnv.held`) and every hold older than `room.HOLD_S`, also on VMs no
        longer measured (a VM deleted or stopped would otherwise keep them)."""
        now, held = self.env.clock(), self.env.held
        for vm_id in list(held):
            found = held[vm_id]
            for sid in [sid for sid, since in found.items() if sid == session_id or now - since >= HOLD_S]:
                del found[sid]
            if not found:
                del held[vm_id]

    async def _known_program(self, session_id: str | None) -> str:
        """The agent program of a session whose caller names none: the device's record of it (a resume of a session the
        hub does not list), else the first program."""
        found = None if session_id is None else await records.program(self.env.db, session_id)
        return found or FIRST_PROGRAM

    def _remember_program(self, session_id: str, program: str) -> None:
        """Keep the program of a session just placed until the device recorded it (`VmEnv.programs`). Its record comes
        within the start (`model.access.remember`); of starts that failed before, the oldest beyond
        `PROGRAMS_KEPT` go."""
        kept = self.env.programs
        kept.pop(session_id, None)
        kept[session_id] = program
        while len(kept) > PROGRAMS_KEPT:
            del kept[next(iter(kept))]

    async def _foreign(self, row: VmRow, placement: Placement) -> bool:
        """Whether the VM holds a session of another agent program than the one being placed (ADR-3028): of its sessions
        that have not ended, the suspended ones and the resumes on their way to it included. The program of a session is
        the device's record, before that the one of its placement (`VmEnv.programs`), after a restart of the runner the
        hub's entry, else the first program. Counted and logged as `program`."""
        env = self.env
        found = await records.programs(env.db, row.id, held_resumes(env, row.id))
        found.pop(placement.session or "", None)
        listed = hub_programs(env.desired()) if None in found.values() else {}
        for session_id, recorded in found.items():
            if (recorded or env.programs.get(session_id) or listed.get(session_id, FIRST_PROGRAM)) != placement.program:
                placement.check(env, row.id, "program")
                return True
        return False

    async def _dedicated(
        self, org_id: str, wg_id: str, prefer: Sequence[str], task_id: str, placement: Placement
    ) -> VmRow:
        """The VM of a session of a test workgroup's task (ADR-112): one of `prefer` made for the same task (its
        parent's VM for a subagent, its own for a resume), else a fresh VM of the current golden - from the pool or a
        clone, never a VM another session used - made for this task. No room check: the VM is the task's alone."""
        env = self.env
        placement.works = self.claims.of_workgroup(wg_id)  # before the rows are read (`vm.claims`)
        aside = {item.vm_id for item in await records.broken(env.db)}  # never again a VM set aside (HOT-34)
        mine = [
            row
            for row in await records.of_workgroup(env.db, wg_id)
            if row.dedicated_task_id == task_id and row.id not in aside
        ]
        own = {row.id: row for row in await self._supported(mine)}
        placement.reason = "preferred"
        for vm_id in prefer:
            found = own.get(vm_id)
            work = placement.working(vm_id)
            if found is not None and work is not None:
                raise Joining(work, tied=True)  # the task's own VM, being started or stopped: no other one will do
            if found is not None and found.state == "running":
                await self.touch(found.id)
                return found
            if found is not None and found.state in STOPPED_STATES:
                try:
                    async with self._apart(
                        placement, wg_id, "restart", row=found, cpus=found.cpus, golden_version=found.golden_version,
                        shared=False,
                    ):  # fmt: skip
                        return await self._restart(found)
                except InstanceLost:
                    pass  # its instance is gone: a fresh VM of the task's own below
                except RunnerError as exc:
                    await self._unless_aside(exc, found)  # set aside: a fresh VM of the task's own below
        if not placement.decided:
            # a running VM of the task is always taken above (no room check here), so this is reached only when the task
            # has no usable VM of its own: a fresh VM needs the size the hub did not name
            raise RunnerError("vm_start_failed", vm_size.CODE)
        golden = await records.ready_golden(env.db)
        if golden is None:
            await self._want_golden()
            raise RunnerError("capacity_exhausted", "golden")
        placement.reason = "new_vm"
        async with self._apart(
            placement, wg_id, "new_vm", cpus=placement.cpus, golden_version=golden.version, shared=False
        ):
            row = await self._new_vm(golden, org_id, wg_id, cpus=placement.cpus)
            row = await records.update(env.db, row.id, dedicated_task_id=task_id)
        env.log("vm.dedicated", {"vm_id": row.id, "task_id": task_id, "golden_version": row.golden_version})
        return row

    async def _choose(
        self,
        org_id: str,
        wg_id: str,
        prefer: Sequence[str],
        placement: Placement,
        bond: Bond | None = None,
        *,
        avoid: frozenset[str] = frozenset(),
    ) -> VmRow:
        """`_choose_once` again whenever the VM it took had lost its instance (HOT-38: that VM is deleted now). A
        session that left a full preferred VM and found no other one never goes back to it (ADR-364 addendum 1): a new
        session is refused with the code (e.g. `capacity_exhausted`, the hub places the next attempt), a resume that
        left its own VM waits for room (`vm_full` with the code as its detail, `prompts.resume`). A new subagent that
        passed over its parent's VM for its older size only (ADR-075 addendum 9) takes it back when no other VM can be
        had and it has room; a full one it never takes. So does a resume with its own VM closed for new sessions, the
        last resort of addendum 10 (`_closed_fallback`); a closed stopped VM restarted for it whose instance turns out
        to be gone is left out and the choice starts over without it, like every other lost instance."""
        while True:
            try:
                return await self._choose_once(org_id, wg_id, prefer, placement, bond, avoid=avoid)
            except InstanceLost:
                continue
            except RunnerError as exc:
                try:
                    back = await self._size_fallback(placement, bond, exc) or await self._closed_fallback(
                        placement, bond, exc
                    )
                except InstanceLost:
                    continue  # the closed VM restarted as the last resort lost its instance: start over
                if back is not None:
                    return back
                left = placement.moved_from is not None and bond is not None and bond.vm_id == placement.moved_from
                if not left or exc.code != "capacity_exhausted":
                    raise  # a new session, or a real failure (a clone, a VM set aside): not a wait for room
                tied = str(placement.moved_from)
                placement.room, placement.stay, placement.tied, placement.moved_from = (
                    placement.rooms[tied],
                    exc.code,
                    tied,
                    None,
                )
                raise RunnerError("vm_full", exc.code) from None

    async def _size_fallback(self, placement: Placement, bond: Bond | None, exc: RunnerError) -> VmRow | None:
        """The first preferred VM a new subagent passed over for its older size (`placement.sized`, not measured then)
        that has room now, when no other VM could be had (`capacity_exhausted`, ADR-075 addendum 9); None otherwise - a
        full VM never gets a start (ADR-364 addendum 1)."""
        if exc.code != "capacity_exhausted" or bond is None or not bond.new_child:
            return None
        for passed in placement.sized:
            row = await self._current(passed)
            if row is None:
                continue
            room = placement.rooms[row.id] = await self.env.session_room(row)  # measured now, also on a new round
            if room.fits and not await self._foreign(row, placement):
                return await self._stay(placement, row, exc.code)
        return None

    async def _closed_fallback(self, placement: Placement, bond: Bond | None, exc: RunnerError) -> VmRow | None:
        """The last resort of ADR-075 addendum 10 within the reserve: when no other VM could be had
        (`capacity_exhausted`), a resume takes back its own VM closed for new sessions, which it had left with a
        complete checkpoint - a running one with room for itself (`Room.takes_resume`) or for a new task, a stopped one
        restarted (`_stay`). The room is the one measured when the VM was left (`placement.rooms`), not measured
        again (unlike `_size_fallback`). A closed VM without that room never does (it waits, `vm_full`), and a new
        session is refused instead (ADR-364 addendum 1; a closed VM is restarted for no new session). A restarted one
        whose instance turns out to be gone is dropped from `placement.left` and `InstanceLost` raised: the caller
        starts the choice over without it."""
        if exc.code != "capacity_exhausted" or bond is None or bond.vm_id is None:
            return None
        left = placement.left.get(bond.vm_id)
        row = None if left is None or left.id not in placement.cordoned else await self._current(left)
        if row is None:
            return None
        if row.state == "running":
            room = placement.rooms.get(row.id)
            if room is None or not (room.fits or room.takes_resume()):
                return None
        try:
            return await self._stay(placement, row, exc.code)
        except InstanceLost:
            del placement.left[row.id]
            placement.moved_from = next(iter(placement.left), None)
            raise

    async def _stay(self, placement: Placement, row: VmRow, why: str) -> VmRow:
        """The session stays on the preferred VM `row` it had left for the reason `why` (HOT-48): without room, closed
        for new sessions, or - a new subagent - of an older size or golden (ADR-075 addendum 9); a closed stopped VM is
        restarted for it, the last resort (addendum 10). Every caller has measured a running VM before (its room is in
        `placement.rooms`, the log names it). The placement names the stay only once the VM is taken: a failed restart
        leaves no `stay=` on the refusal. Only a last resort with room uses it - the fallbacks of `capacity_exhausted`
        to a parent's VM of an older golden or size and to a closed VM (`_closed_fallback`); a VM without room never
        gets a start (ADR-364 addendum 1, `_choose`)."""
        room = placement.rooms.get(row.id)
        if row.state in STOPPED_STATES:
            assert row.wg_id is not None
            async with self._apart(
                placement, row.wg_id, "restart", row=row, cpus=row.cpus, golden_version=row.golden_version
            ):
                row = await self._restart(row)
        else:
            await self.touch(row.id)
        placement.reason, placement.room, placement.stay, placement.moved_from = ("preferred", room, why, None)
        return row

    async def _choose_once(
        self,
        org_id: str,
        wg_id: str,
        prefer: Sequence[str],
        placement: Placement,
        bond: Bond | None,
        *,
        avoid: frozenset[str] = frozenset(),
    ) -> VmRow:
        env = self.env
        placement.works = self.claims.of_workgroup(wg_id)  # before the rows are read (`vm.claims`)
        # never a VM made for one task (ADR-112), never a guest below the minimum (HOT-38), never again a VM set aside
        # after a failed restart (HOT-34)
        aside = {item.vm_id for item in await records.broken(env.db)}
        shared = [row for row in await records.of_workgroup(env.db, wg_id) if row.dedicated_task_id is None]
        usable = [row for row in shared if row.id not in aside]
        lost = len({row.id for row in shared if row.id in aside} | placement.gone)
        # never the VM a start of the session just failed on (HOT-42: it starts again elsewhere)
        live = [row for row in await self._supported(usable) if row.id not in avoid]
        # closed for new sessions by an operator (`vm cordon`, a requested `vm replace`): passed over as `cordoned`
        placement.cordoned = await records.cordoned(env.db)
        placement.reason = "preferred"
        found = await self._preferred(prefer, live, wg_id, aside, placement, bond=bond)
        if found is not None:
            return found
        _need_size(placement)
        for row in [row for row in live if placement.working(row.id) is not None]:
            placement.passed(row.id, "busy")  # somebody starts, stops or replaces it now
            live.remove(row)
        # Room check before every placement (HOT-32): no fixed number of sessions per VM, the running VM's own measured
        # resources decide (`vm.room`); a VM of another size than the placement's `vm_cpus` takes no new session, it
        # keeps the ones it has. Neither
        # does a VM of an older golden while a newer one is ready: its guest lacks what came later (operation types such
        # as `github.bundle`), and only a VM that drains can move to the newest golden (`vm.golden_switch`, ADR-093).
        golden = await records.ready_golden(env.db)
        outdated: list[VmRow] = []
        # the hub's order of the workgroup's running VMs (`session_vm_order`, ADR-1872): its VMs first in its order, the
        # others after them by ID; a VM it withheld takes no new session here (the room check stays for every VM)
        placement.hub_order, placement.withheld = hub_vm_order(env.desired(), wg_id)
        placement.held = {}  # a choice started over (`InstanceLost`) collects them anew
        unnamed = len(placement.hub_order) + 1
        running = sorted(
            (row for row in live if row.state == "running"),
            key=lambda row: (placement.hub_order.get(row.id, unnamed), row.id),
        )
        for row in running:
            measured = self._open(row, placement) and not self._passed_over(row, placement, golden, outdated)
            if measured and await self._room_on(row, placement):
                return row
        work = self._joinable(placement, golden, avoid)
        if work is not None:
            raise Joining(work)
        return await self._beyond_running(org_id, wg_id, live, golden=golden, placement=placement, lost=lost,
                                          outdated=outdated)  # fmt: skip

    def _passed_over(self, row: VmRow, placement: Placement, golden: GoldenRef | None, outdated: list[VmRow]) -> bool:
        """Whether step 2 passes the running VM `row` over before its room is measured: another size (`size`), an older
        golden while a newer one is ready (`golden`, kept in `outdated` for the last resort), or withheld by the hub
        (`withheld`, `session_vm_order`, ADR-1872; kept in `placement.held`) - a VM of another size or an older golden
        is passed over for that whether the hub withheld it or not, so it keeps the last resort it has on develop."""
        env = self.env
        if not has_size(row, placement.cpus, env.settings.vm_class):
            placement.check(env, row.id, "size")
            return True
        if golden is not None and row.golden_version != golden.version:
            placement.check(env, row.id, "golden")
            outdated.append(row)
            return True
        if row.id in placement.withheld:
            placement.check(env, row.id, "withheld")
            placement.held[row.id] = row
            return True
        return False

    async def _beyond_running(
        self,
        org_id: str,
        wg_id: str,
        live: list[VmRow],
        *,
        golden: GoldenRef | None,
        placement: Placement,
        lost: int,
        outdated: list[VmRow],
    ) -> VmRow:
        """Steps 3 and 4 and the last resorts after them. While the hub withheld a VM of step 2 (`placement.held`),
        steps 3 and 4 stop no VM of another workgroup for its room; when they give no VM - for any reason: no room, a
        clone or restart that failed, a VM set aside - the withheld VMs are taken in the hub's order through the room
        check (`_withheld_last`). When none of them has room either and the refusal was for lack of capacity, steps 3
        and 4 run once more as without the hub's order, eviction included. So the hub's order never refuses or evicts
        a session the order by ID would have placed (ADR-1872). Then, for lack of capacity, the VMs of an older golden
        with room (`_outdated_last`); every other refusal is raised."""
        try:
            return await self._from_stopped_or_new(org_id, wg_id, live, golden=golden, placement=placement, lost=lost)
        except InstanceLost:
            raise
        except RunnerError as exc:
            found = await self._withheld_last(placement)
            if found is not None:
                return found
            if placement.held and exc.code == "capacity_exhausted":
                placement.held = {}  # none of them has room: as without the hub's order, eviction included
                return await self._beyond_running(org_id, wg_id, live, golden=golden, placement=placement, lost=lost,
                                                  outdated=outdated)  # fmt: skip
            # no room for a VM of the newest golden: a running VM of an older golden with room takes the task rather
            # than refusing it (it keeps the older guest until it drains) - a new subagent's own preferred VM first,
            # where it stays with the code (ADR-075 addendum 9)
            if exc.code == "capacity_exhausted":
                found = await self._outdated_last(placement, outdated, exc.code)
            if found is None:
                raise
            return found

    async def _outdated_last(self, placement: Placement, outdated: list[VmRow], code: str) -> VmRow | None:
        """When steps 3 and 4 gave no VM: a new subagent's own preferred VM of an older golden with room (it stays there
        with the code `code`, ADR-075 addendum 9), else a running VM of an older golden with room; None when none
        has room."""
        for passed in placement.outdated:
            row = await self._current(passed)
            if row is None:
                continue
            room = placement.rooms[row.id] = await self.env.session_room(row)
            if room.fits and not await self._foreign(row, placement):
                return await self._stay(placement, row, code)
        for row in outdated:
            if await self._room_on(row, placement):
                return row
        return None

    def _open(self, row: VmRow, placement: Placement) -> bool:
        """Whether steps 2 and 3 may give a new session the VM `row`: not a preferred VM left already (HOT-48: measured
        and passed over), not closed for new sessions by an operator (`vm cordon`, a requested `vm replace`; passed
        over as `cordoned`)."""
        if row.id in placement.left:
            return False
        if row.id in placement.cordoned:
            placement.check(self.env, row.id, "cordoned")
            return False
        return True

    async def _room_on(self, row: VmRow, placement: Placement) -> bool:
        """Measure the room of the running VM `row` for a new task (`vm.room`, HOT-32); True (and the placement's
        reason `room`) when the task fits there, else the VM is passed over as `full`, `disk` (its free disk is below
        `VM_DISK_FREE_MIN_MIB`, ADR-539) or `unmeasured`. One somebody works on now is not measured (`busy`), nor is one
        with a session of another program (`program`)."""
        env = self.env
        if self.claims.holder(row.id) is not None:
            placement.passed(row.id, "busy")
            return False
        if await self._foreign(row, placement):
            return False
        room = await env.session_room(row)
        if room.fits:
            placement.check(env, row.id, "room")
            placement.reason, placement.room = "room", room
            await self.touch(row.id)
            return True
        placement.check(env, row.id, room.result)
        return False

    async def _withheld_last(self, placement: Placement) -> VmRow | None:
        """The hub's instruction for the VMs it withheld (`session_vm_order`, ADR-1872): when steps 3 and 4 gave no
        VM, the ones step 2 passed over for it (`placement.held`: running, of the placement's size and the newest
        golden) are taken in the hub's order, only through the room check (`_room_on`); None when none passes. A
        withheld VM that is not among them (not running, unknown) is left out."""
        for vm_id in placement.withheld:
            row = placement.held.get(vm_id)
            if row is not None and await self._room_on(row, placement):
                return row
        return None

    async def _from_stopped_or_new(
        self,
        org_id: str,
        wg_id: str,
        live: list[VmRow],
        *,
        golden: GoldenRef | None,
        placement: Placement,
        lost: int,
    ) -> VmRow:
        """Steps 3 and 4: a stopped VM of the workgroup (restarted or replaced), else a new VM. A stopped VM of an older
        golden whose sessions may not move is passed over as `golden` and left for its own sessions (their preference
        restarts it), like a running one; a stopped VM closed for new sessions (`cordoned`) is neither restarted nor
        replaced for a new session."""
        env = self.env
        # a VM the hub withheld is still there for the session (`_withheld_last`): no VM of another workgroup is stopped
        # for its room (the hub's instruction, ADR-1872)
        evict = not placement.held
        candidates = [
            row
            for row in live
            if row.state in STOPPED_STATES and self._open(row, placement) and not await self._foreign(row, placement)
        ]
        stopped = [row for row in [await self._current(row) for row in candidates] if row is not None]
        for row in list(stopped):
            if has_size(row, placement.cpus, env.settings.vm_class):
                if golden is not None and row.golden_version != golden.version and not await self._movable(row):
                    placement.check(env, row.id, "golden")
                    stopped.remove(row)
                    continue
                try:
                    async with self._apart(
                        placement, wg_id, "restart", row=row, cpus=placement.cpus,
                        golden_version=row.golden_version if golden is None else golden.version,
                    ):  # fmt: skip
                        chosen = await self._from_stopped(row, golden, cpus=placement.cpus, evict=evict)
                except RunnerError as exc:
                    await self._unless_aside(exc, row)
                    # set aside (HOT-34): the session goes on with the next VM, on the rows as they are now
                    placement.gone.add(row.id)
                    raise InstanceLost from None
                placement.reason = "restart" if chosen.id == row.id else "replaced"
                return chosen
        for row in stopped:
            # a stopped VM of another size: replaced by a new VM of the placement's `vm_cpus` when its sessions may move
            # (the golden switch's rule, ADR-093), else it stays for its own sessions (their preference restarts it)
            if golden is not None and await self._movable(row):
                env.log("vm.size_replaced", {"vm_id": row.id, "cpus": row.cpus, "memory_mib": row.memory_mib})
                placement.reason = "replaced"
                async with self._apart(
                    placement, wg_id, "replace", row=row, cpus=placement.cpus, golden_version=golden.version
                ):
                    return await self.replacement(
                        golden, row, replaced_by=self.golden_switch.hub_reads_status, evict=evict, cpus=placement.cpus
                    )
            placement.check(env, row.id, "size")
        if golden is None:
            await self._want_golden()
            raise RunnerError("capacity_exhausted", "golden")
        placement.reason = "new_vm"
        async with self._apart(placement, wg_id, "new_vm", cpus=placement.cpus, golden_version=golden.version):
            if not lost:
                return await self._new_vm(golden, org_id, wg_id, cpus=placement.cpus, evict=evict)
            return await self._replacement_of_lost(golden, org_id, wg_id, cpus=placement.cpus, evict=evict)

    async def _preferred(
        self,
        prefer: Sequence[str],
        live: list[VmRow],
        wg_id: str,
        aside: set[str],
        placement: Placement,
        *,
        bond: Bond | None = None,
    ) -> VmRow | None:
        """Step 1: the first preferred VM that runs with room (or that the session may not leave) or restarts. One lost
        on the way (set aside by its failed restart or gone, HOT-34) is kept in `placement.gone` and the choice starts
        over without it (`InstanceLost`). One somebody works on now (`placement.works`: it starts, stops or is
        replaced) is waited for (`Joining`): by a resume on its own VM until that ended, by every other session for
        `JOIN_WAIT_S` in all, then it is passed over (`busy`). A running one without room that the session may leave is
        kept in `placement.left`, and so is a running one a new subagent passes over before its room is measured
        (`_new_task_rule`); a stopped one it passes over is left to steps 3 and 4. A running or stopped one closed for
        new sessions (`cordoned`) is judged first, before `_new_task_rule`: the session leaves it like a full VM when
        `_stays` finds nothing that ties it there (kept in `placement.left`, never in `placement.outdated`), else it
        stays with the reason. One that holds a session of another agent program is left before any of that
        (`_foreign`), except by a resume on its own VM."""
        by_id = {row.id: row for row in live}
        for vm_id in prefer:
            found = by_id.get(vm_id)
            own = bond is not None and bond.vm_id == vm_id  # a resume goes back to its own VM whatever runs there
            if (
                found is not None
                and found.id not in placement.left
                and not own
                and await self._foreign(found, placement)
            ):
                placement.left[found.id] = found  # logged by `_foreign`; no other step takes it
                placement.moved_from = placement.moved_from or found.id
                continue
            work = None if found is None else placement.working(vm_id)
            if work is not None:
                tied = bond is not None and bond.vm_id == vm_id
                if tied or placement.joined_s < JOIN_WAIT_S:
                    raise Joining(work, tied=tied)
                placement.passed(vm_id, "busy")
                continue
            if found is not None and found.id in placement.left:
                continue  # named twice, or a choice started over (HOT-38): left already
            # closed for new sessions (`vm cordon`, ADR-075 addendum 10): judged before every other rule
            closed = found is not None and found.id in placement.cordoned
            if found is not None and found.state == "running":
                if await self._takes_running(found, bond, placement, closed=closed):
                    return found
                continue
            if found is not None and found.state in STOPPED_STATES:
                why = await self._stays(found, bond) if closed else None
                if closed and why is None:
                    self._leave(found, "cordoned", placement)  # not restarted for a session that may go elsewhere
                    continue
                if not closed and await self._new_task_rule(found, bond, placement) is not None:
                    continue  # a new subagent: steps 3 and 4 judge this stopped VM as for a new task
                try:
                    async with self._apart(
                        placement, wg_id, "restart", row=found, cpus=found.cpus, golden_version=found.golden_version
                    ):
                        restarted = await self._restart(found)
                except RunnerError as exc:
                    await self._unless_aside(exc, found)
                    # set aside: the session goes on on another VM of the workgroup, on the rows as they are now
                    placement.gone.add(found.id)
                    raise InstanceLost from None
                placement.stay = why
                return restarted
            self.env.log("vm.preference_skipped", {"vm_id": vm_id, "wg_id": wg_id, **_aside_reason(vm_id, aside)})
        return None

    async def _takes_running(self, found: VmRow, bond: Bond | None, placement: Placement, *, closed: bool) -> bool:
        """Whether the running preferred VM `found` takes the session (step 1): with room for a new task and not
        closed for new sessions; closed, with that room only for a session `_stays` ties to it; or - a resume on its own
        VM - with room for itself (`Room.takes_resume`; on a closed VM only when it is tied there). A session tied to it
        without that room is refused with `vm_full` (ADR-364 addendum 1: never a start on a VM below its reserve).
        Otherwise the VM is left (`_leave`) - passed over as `size` or `golden` before its room is measured when the
        session is a new subagent (`_new_task_rule`; kept in `placement.sized` or `placement.outdated`)."""
        result = None if closed else await self._new_task_rule(found, bond, placement)
        if result is None:
            # the room check of new tasks (05-runner.md section 3.3.1): a preferred VM is no exception (HOT-48)
            room = placement.rooms[found.id] = await self.env.session_room(found)
            if room.fits and not closed:
                placement.room = room
                await self.touch(found.id)
                return True
            why = await self._stays(found, bond)
            own = bond is not None and bond.vm_id == found.id
            stays = why is not None or not closed  # a closed VM keeps only a session that may not leave it
            if (why is not None and room.fits) or (stays and own and room.takes_resume()):
                # a session tied to a closed VM with room stays (ADR-075 addendum 10); a resume on its own VM needs room
                # for itself only, its task is there already (`Room`) - on an open VM also one that could leave with a
                # complete checkpoint: no move, no restore, no new VM for nothing
                placement.room, placement.stay = room, why
                await self.touch(found.id)
                return True
            result = "cordoned" if closed else room.result
            if why is not None:
                # ADR-364 addendum 1: never a start on a VM below its reserve - the resume waits for room
                placement.check(self.env, found.id, result)
                placement.room, placement.stay, placement.tied = room, why, found.id
                raise RunnerError("vm_full", why)
        elif result == "golden":
            placement.outdated.append(found)
        else:  # "size", the only other answer of `_new_task_rule`
            placement.sized.append(found)
        self._leave(found, result, placement)
        return False

    def _leave(self, row: VmRow, result: str, placement: Placement) -> None:
        """Pass over the preferred VM `row` for the reason `result` and keep it for the last resort (`_stay`)."""
        placement.check(self.env, row.id, result)
        placement.left[row.id] = row
        placement.moved_from = placement.moved_from or row.id

    async def _new_task_rule(self, row: VmRow, bond: Bond | None, placement: Placement) -> str | None:
        """Why a new subagent passes over its preferred running VM `row` before its room is measured, the rules of a
        new task (step 2, ADR-075 addendum 9): a VM of another size than the placement's `cpus` (`size`; not judged
        when the hub named no size, `Placement.decided`) or of an older golden than the newest ready one (`golden`,
        addendum 8) takes no new session. None when it does not, and for every other session: their preferences go to
        their VM regardless of its size and golden."""
        if bond is None or not bond.new_child:
            return None
        if placement.decided and not has_size(row, placement.cpus, self.env.settings.vm_class):
            return "size"
        golden = await records.ready_golden(self.env.db)
        if golden is not None and row.golden_version != golden.version:
            return "golden"
        return None

    async def _stays(self, row: VmRow, bond: Bond | None) -> str | None:
        """Why a resume may not leave its own VM `row` without room (HOT-48), None when the session may leave it. A new
        session - a new task, a new main session of a task, a new subagent with its own empty workspace - has nothing
        on the VM and always leaves (ADR-364 addendum 1: a VM below its reserve is filled no further, also not for a
        task that works there). A resume of a session on its own VM is tied to it while its conversation exists only
        there: a resumed subagent (no checkpoint, `subagent_resume`) or a main session without a complete checkpoint
        (the golden switch's rule, ADR-093) - named `task_active` when another session of its task works there, else by
        the checkpoint's hold such as `checkpoint_due`. A complete checkpoint moves along, also away from working
        sessions of its task (they reach it through the runner). Such a resume starts there only with room for itself
        (`Room.takes_resume`), else it waits for room (`vm_full`, `_preferred`)."""
        if bond is None or bond.vm_id != row.id:
            return None
        if bond.depth > 0:
            return "subagent_resume"
        hold = (await self.retire.checkpoints(row, [bond.session_id]))[bond.session_id]
        if hold is None:
            return None  # a complete checkpoint moves along; its task's other sessions reach it through the runner
        if await records.task_active_on(self.env.db, row.id, bond.task_id, bond.session_id):
            return "task_active"
        return hold

    async def _unless_aside(self, exc: RunnerError, row: VmRow) -> None:
        """Raise `exc` again unless the failed restart set the VM aside (HOT-34) or its row went away meanwhile; a VM
        whose instance is gone (`InstanceLost`, HOT-38) always raises: the choice starts again without it."""
        try:
            if isinstance(exc, InstanceLost) or exc.code != "vm_start_failed":
                raise exc
            current = await records.get(self.env.db, row.id)
            gone = current is None or current.state == "deleted"
            if not gone and not await records.is_broken(self.env.db, row.id):
                raise exc
        finally:  # no cycle with its traceback (`GitHubClient._ask`)
            del exc

    async def _replacement_of_lost(
        self, golden: GoldenRef, org_id: str, wg_id: str, *, cpus: int, evict: bool = True
    ) -> VmRow:
        """A new VM of `cpus` cores for a workgroup whose VM was set aside (or gone); a failure is `vm_set_aside`
        (HOT-34). `evict` False: no VM of another workgroup is stopped for its slot (a VM the hub withheld is still
        there, ADR-1872); the refusal then stays `capacity_exhausted`, so the withheld VM can take the session."""
        env = self.env
        try:
            new = await self._new_vm(golden, org_id, wg_id, cpus=cpus, evict=evict)
        except RunnerError as exc:
            if exc.code != "vm_start_failed":
                raise
            env.log("vm.broken_replace_failed", {"wg_id": wg_id})
            raise RunnerError("vm_set_aside", "replace") from None
        env.log("vm.broken_replaced", {"wg_id": wg_id, "new_vm_id": new.id})
        return new

    async def _supported(self, live: list[VmRow]) -> list[VmRow]:
        """The VMs of `live` whose guest this runner supports (`vm.guest_stand`, HOT-38): no session starts or resumes
        on a VM below the minimum once a supported golden is ready; each one left out is logged."""
        stand = await guest_stand.load(self.env.db)
        kept = []
        for row in live:
            if stand.unsupported(row.golden_version):
                guest = stand.guest(row.golden_version) or "unknown"
                self.env.log("vm.guest_unsupported", {"vm_id": row.id, "guest_version": guest,
                                                      "min_guest": guest_stand.MIN_GUEST_TEXT})  # fmt: skip
            else:
                kept.append(row)
        return kept

    def _placed(
        self,
        wg_id: str,
        session_id: str | None,
        row: VmRow | None,
        placement: Placement,
        *,
        code: str | None = None,
        detail: str | None = None,
    ) -> None:
        """Log and count one placement: the chosen VM, the room measured there, the VMs passed over and the reason
        (`preferred`, `room`, `restart`, `replaced`, `new_vm`, `moved` from a full or closed preferred VM; `refused`
        with the code of the refusal); a resume that waits for room on its VM (`vm_full`) also writes an alert line
        (ADR-364 addendum 1)."""
        reason = placement.reason if row is not None else "refused"
        if row is not None and placement.moved_from is not None:
            reason = "moved"
        env = self.env
        env.placements[reason] = env.placements.get(reason, 0) + 1
        fields: dict[str, str | int] = {"wg_id": wg_id, "vm_id": "none" if row is None else row.id, "reason": reason}
        if session_id is not None:
            fields["session_id"] = session_id
        if row is not None:
            fields |= {"cpus": row.cpus, "memory_mib": row.memory_mib}
        if placement.room is not None:
            fields |= placement.room.fields()
        if row is not None and row.id in placement.hub_order and placement.reason == "room":
            fields["hub_order"] = placement.hub_order[row.id]  # the place in the hub's order (ADR-1872)
        fields["passed_over"] = ",".join(placement.checked) or "none"
        if reason == "moved":
            fields |= {"from": str(placement.moved_from), "via": placement.reason}
        if placement.stay is not None:
            fields["stay"] = placement.stay
        named = row.id if row is not None else placement.tied if code == "vm_full" else None
        if named is not None and named in placement.cordoned:
            # a session tied to a closed VM, the last resort, or a resume that waits for room on its closed VM
            fields["cordoned"] = placement.cordoned[named]
        if code is not None:
            fields["code"] = code
        if detail is not None:
            fields["detail"] = detail  # e.g. `cpu`: `vm.slot_refused` before it names the numbers
        fields |= placement.waits()
        env.log("vm.placement", fields)
        if code == "vm_full":
            # both places that refuse with `vm_full` name the VM and its room (`_preferred`, `_choose`)
            assert placement.tied is not None
            assert placement.room is not None
            # only a resume waits, and its placement names it (`ensure_vm`)
            alert: dict[str, str | int] = {
                "vm_id": placement.tied,
                "wg_id": wg_id,
                "stay": str(placement.stay),
                "session_id": str(session_id),
            }
            env.log("alert vm_full_wait", alert | placement.room.fields())

    async def _movable(self, row: VmRow) -> bool:
        """Whether every session of the stopped VM may move to another VM (no retire hook keeps it and
        `golden_switch.judge` finds nothing blocking: the rule of the golden switch, ADR-093, with the holds a request
        by hand or an outgrown guest covers, HOT-24/HOT-38)."""
        if await self.retire.pending(row):
            return False
        verdict = await judge(self.env, self.retire, row)
        return not verdict.blocking(await self.golden_switch.covered(row, verdict))

    async def _from_stopped(self, row: VmRow, golden: GoldenRef | None, *, cpus: int, evict: bool = True) -> VmRow:
        """Step 3: restart the stopped VM, or replace it by a VM of `cpus` cores of the newest golden when it is of an
        older one (the caller passed over such a VM whose sessions may not move); `evict` False: no VM of another
        workgroup is stopped for its slot (a VM the hub withheld is still there, ADR-1872).

        `vm.golden_replaced` is logged once the VM is replaced, never before: a refusal is `vm.golden_replace_failed`
        alone. A start refused for room is tried again every `SLOT_WAIT_STEP_S` and by every later attempt, so the same
        refusal of a VM is logged once until its reason changes or the VM is replaced (`_unreplaced`, PR-5895). A
        failure after the VM was deleted for its successor (`_in_freed_room`) is raised: nothing is left to restart,
        and the next attempt makes a new VM."""
        env = self.env
        if golden is None or row.golden_version == golden.version:
            return await self._restart(row, evict=evict)
        try:
            new = await self.replacement(
                golden, row, replaced_by=self.golden_switch.hub_reads_status, evict=evict, cpus=cpus
            )
        except RunnerError as exc:
            full, reason = exc.code == "capacity_exhausted", exc.name or "none"
            if not full or self._unreplaced.get(row.id) != reason:
                env.log("vm.golden_replace_failed", {"vm_id": row.id, "code": exc.code, "reason": reason})
            left = await records.get(env.db, row.id)
            if left is None or left.state == "deleted":
                raise
            if full:
                self._unreplaced[row.id] = reason
                # the restart needs the same slot the replacement was refused (`_take_slot`): a second check would only
                # refuse again at once; a passing peak is waited for by `ensure_vm` (Release 44)
                raise
            # a failed clone: the session goes on on the old golden; the switch tries again later
            self._unreplaced.pop(row.id, None)
            return await self._restart(row, evict=evict)
        env.log("vm.golden_replaced", {"vm_id": row.id, "golden_version": golden.version})
        return new

    async def _new_vm(self, golden: GoldenRef, org_id: str, wg_id: str, *, cpus: int, evict: bool = True) -> VmRow:
        """A new VM of `cpus` cores: a pool VM when the pool has that size (`decisions.vm_size.cpus`), else a fresh
        clone."""
        taken = await self.pool.take(golden, org_id, wg_id, cpus)
        if taken is not None:
            return taken
        self.wake_refill()
        return await self._clone(golden, org_id, wg_id, cpus=cpus, evict=evict)

    # -- the switch to a newer golden (`vm.golden_switch`, ADR-093; callers hold the VM, `vm.claims`) -------------

    async def replacement(
        self,
        golden: GoldenRef,
        old: VmRow,
        *,
        replaced_by: bool,
        evict: bool = False,
        cpus: int | None = None,
        running: bool = True,
    ) -> VmRow:
        """A VM of `golden` (running unless `running` is False) for the workgroup of the stopped VM `old` (pool or
        clone; another workgroup's VM is stopped for it only with `evict`, a session start), the switch recorded, then
        `old` is deleted. A failure before the record leaves `old` as it is; after it (the delete failed, or the daemon
        stopped) the next attempt reuses the recorded successor while it is live instead of making another VM. The new
        VM has `cpus` cores (a
        placement's `vm_cpus`); None - the golden switch, which has no placement - keeps the cores of `old` when they
        are a size of the device's class (`_kept_cpus`, `agent_runner.vm_size`), else the pool's
        `decisions.vm_size.cpus`.
        `running` False - the golden switch, whose paused sessions resume only with their next prompt - leaves the
        successor stopped before `old` is deleted, unless a session lives on it (a recorded successor a session start
        took meanwhile): a switch never leaves more running VMs than it found; the next resume restarts it (`_choose`,
        step 3). A resume placed on the successor that its guest has not taken yet (`room.held_resumes`) keeps it
        running as well.

        Refused for the disk alone, a session start (`running`) deletes `old` first and makes the new VM in the room
        that gives back (`_in_freed_room`, PR-5895): `old` held the room its own successor needs, so nothing else ever
        ended that refusal. Callers pass only a VM whose sessions may all move (`_movable`), and a restart of `old`
        needs the same room, so no session loses a place it could have had. The golden switch has no session that waits
        and retires `old` instead (`GoldenSwitch._replace`)."""
        if cpus is None:
            cpus = self._kept_cpus(old)
        env = self.env
        assert old.org_id is not None
        assert old.wg_id is not None
        await self._refuse_set_aside(old, "replacement")
        recorded = await records.switched_to(env.db, old.id)
        if recorded is not None:
            await self.claims.own(old.wg_id, recorded)  # nobody else starts or stops the successor meanwhile
        found = None if recorded is None else await records.get(env.db, recorded)
        try:
            new = await self._successor(golden, old, found, cpus=cpus, evict=evict, running=running)
        except RunnerError as exc:
            if not running or (exc.code, exc.name) != ("capacity_exhausted", "disk"):
                raise
            return await self._in_freed_room(golden, old, found, cpus=cpus, evict=evict, replaced_by=replaced_by)
        if (
            not running
            and new.state == "running"
            and not await records.sessions_on(env.db, new.id)
            and not held_resumes(env, new.id)  # a resume placed there that its guest has not taken yet
        ):
            new = await self._stop(new)
        self._refuse_unhealthy(old)
        self._forget(old.id)
        await env.delete(old, replaced_by=new.id if replaced_by else None)
        return new

    async def _successor(
        self, golden: GoldenRef, old: VmRow, found: VmRow | None, *, cpus: int, evict: bool, running: bool
    ) -> VmRow:
        """The VM that takes over from `old`: its recorded successor `found` while that is live (a stopped one started
        only with `running`), else a new one, recorded at once."""
        assert old.org_id is not None
        assert old.wg_id is not None
        if found is not None and found.state == "running":
            return found
        if found is not None and found.state in STOPPED_STATES:
            return await self._restart(found, evict=evict) if running else found
        new = await self._new_vm(golden, old.org_id, old.wg_id, cpus=cpus, evict=evict)
        await records.record_switch(self.env.db, old.id, new.id, golden.version, self.env.now())
        return new

    async def _in_freed_room(
        self, golden: GoldenRef, old: VmRow, found: VmRow | None, *, cpus: int, evict: bool, replaced_by: bool
    ) -> VmRow:
        """Delete `old` and start its successor in the room that gives back (`replacement`, a session start refused for
        the disk). Still refused - the blocks `old` shared with its golden come back only with the golden
        (`vm.golden_cleanup`) -, the start is refused as before and the next one needs no replacement any more. The
        successor is reported to the hub in a second `deleted` state of `old`, since `old` went before it was there."""
        env = self.env
        self._refuse_unhealthy(old)
        self._forget(old.id)
        gone = await env.delete(old)
        assert gone is not None  # without `expect` the row is always deleted
        env.log("vm.golden_deleted_first", {"vm_id": old.id, "golden_version": old.golden_version, "reason": "disk"})
        new = await self._successor(golden, old, found, cpus=cpus, evict=evict, running=True)
        if replaced_by:
            await env.emit(gone, replaced_by=new.id)
        return new

    async def retire_for_switch(self, old: VmRow) -> None:
        """Delete the stopped VM `old` without a successor (the golden switch, ADR-093 step 4): no paused session on it
        needs a VM, or there is no room for one before `old` is gone (PR-5895). The workgroup's next session start
        makes a VM of the newest golden as for a new workgroup (`_choose`, step 4), and a paused session continues there
        from its checkpoint. A VM set aside, and one handled as unhealthy, is refused like in `replacement`."""
        await self._refuse_set_aside(old, "replacement")
        self._refuse_unhealthy(old)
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

    def _refuse_unhealthy(self, old: VmRow) -> None:
        """Right before a VM is deleted for its switch or its successor: one whose handling as unhealthy runs
        (`handles_unhealthy`) is not deleted. That handling still has to report the sessions that ran in the VM, and it
        may have begun while the caller, which holds the VM, made the new one; the next attempt reuses a recorded
        successor (PR-5895)."""
        if self.handles_unhealthy(old.id):
            raise RunnerError("vm_start_failed", "unhealthy")

    async def stop_for_switch(self, row: VmRow, *, still: Callable[[VmRow], Awaitable[bool]] | None = None) -> VmRow:
        """Stop a running VM; the retire hooks take the final checkpoints of its sessions first. `still` is asked after
        them, right before `limactl stop`: when it answers False (something on the VM works now), the VM is not stopped
        and the row comes back as it was, `running` (`golden_switch`, 2026-12-04)."""
        return await self._stop(row, still=still)

    async def _clone(self, golden: GoldenRef, org_id: str, wg_id: str, *, cpus: int, evict: bool = True) -> VmRow:
        """Clone a VM of `cpus` cores with the RAM and disk per core of the device's class (`VmSettings.memory_of`,
        `disk_of`, `agent_runner.vm_size`) on the hot path; its disk must fit the device's disk room (`_take_slot`)."""
        env = self.env
        disk_gib = await clone_disk_gib(env, golden, cpus)  # a larger golden of an older build: its own disk
        memory_mib = env.settings.memory_of(cpus)
        async with self._slot(wg_id, (cpus, memory_mib), evict=evict, disk_gib=disk_gib) as release:
            vm_id, name = env.new_ids()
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
                    golden, vm_id=vm_id, token=token, pool=False, before_clone=record_name, cpus=cpus, disk_gib=disk_gib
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
            # The instance is gone (HOT-38): the row goes, its sessions continue elsewhere; the caller's choice goes on
            # with the next candidate or a fresh VM (`InstanceLost`). Nothing is left to analyse: never set aside.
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
        # A refusal for a passing peak is waited for by `ensure_vm`, outside every lock. The boot core is booked under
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
        """`_refuse` for a refusal that does not pass on its own within a minute although its reason is `PASSING`: the
        disk booking (`LastingRefusal`, not waited for by `ensure_vm`)."""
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
            async with self.claims.alone(row.wg_id, row.id, "lost", shared=False, wait=False) as mine:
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
                work = self.claims.begin(Work(old.wg_id, "rebuild", cpus=cpus, golden_version=golden.version))
            with self.claims.scope(work):
                try:
                    new = await self._new_vm(golden, old.org_id, old.wg_id, cpus=cpus, evict=False)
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
        async with self.claims.alone(row.wg_id, vm_id, "stop", cpus=row.cpus):
            current = await records.get(self.env.db, vm_id)
            if current is None or current.state != "running":
                return None
            return await self._stop(current)

    async def delete_workgroup(self, wg_id: str) -> list[VmRow]:
        """Delete every VM of an unassigned or archived workgroup (section 3.5); returns the deleted rows."""
        deleted: list[VmRow] = []
        while rows := await records.of_workgroup(self.env.db, wg_id):  # again: a start may have made one meanwhile
            for found in rows:
                async with self.claims.alone(wg_id, found.id, "delete", shared=False):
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
        self._unreplaced.pop(vm_id, None)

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
            async with self.claims.alone(row.wg_id, row.id, "delete", shared=False, wait=False) as mine:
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
        """Stop running VMs that were idle for `decisions.idle.vm_s` (section 3.5); returns their IDs. The size of a new
        VM is the `vm_cpus` of each placement (the workgroup's `session_vm_cpus`), so no size is older on the device: a
        VM of another size than its workgroup's newest placement keeps its sessions and stops by this rule like any
        other."""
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
            async with self.claims.alone(row.wg_id, row.id, "lost", shared=False):
                current = await records.get(env.db, row.id)
                if current is not None and current.state != "deleted":
                    await self._lost(current)
            return
        self._in_handling.add(row.id)
        try:
            await self.on_unreachable(row)
            async with self.claims.alone(row.wg_id, row.id, "restart", cpus=row.cpus):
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
