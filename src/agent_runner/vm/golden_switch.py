"""Workgroup VMs move to the current golden by themselves; paused sessions move with them (ADR-093, KOR-70;
05-runner.md section 3.6).

A live workgroup VM (`running` or `stopped`) whose golden is not the newest `ready` one is **outdated**. `judge(env,
retire, row)` says whether it may move (`Verdict.holds` empty) and which paused sessions move with it:

- every session on the VM that is not `stopped` or `failed` is a main session in state `suspended` - else the hold
  `session_active` (a main session in any other state) or `subagent` (a child session on this VM: it has no context
  checkpoint, so it is never moved; it ends with its turn, `subagent.stop`, its parent's end, the task's close or the
  runtime setting). Such a VM still drains: a new subagent is placed by the rules of a new task, so it is not placed on
  an outdated VM while a VM of the newest golden can be had, also when its parent works there (`vm.lifecycle`, ADR-075
  addendum 9). An `idle` main session works no more than a suspended one (HOT-38): once nothing else keeps the VM,
  the switch pauses it first (`Retire.pause`, the prompts area: the guest's `suspend` like after the session's idle
  time, never for a session with an open prompt, the main orchestrator's session - except the hosted orchestrator's
  one the hub marks `orchestrator_kept` whose state is kept, 05-runner.md section 17.7 - or a session a person's
  terminal is attached to, ADR-544) and judges again - the paused
  session's checkpoint is taken at the stop of step 3 (`flush_vm`). A session that cannot be paused holds the VM
  as `session_active`; a working session is never touched. A `suspended` child whose parent rests (`suspended`,
  ending or ended, or idle on this VM and paused first) can only run again when its parent resumes and instructs it
  (addendum PR-540), unless the subagents area keeps it (`Retire.rests`: its lock is held, an instruction waits, or
  its parent waits for a prompt or for the continuation of an interrupted turn after a credit or model-quota pause).
  Such a *resting* child keeps the VM only until the last step - once the VM is stopped and nothing else keeps it, the
  switch ends it the way its parent's end does (`Retire.release`, which checks the same again; the parent gets a
  `subagent.finished` notice of its own for this end, and `get_subagent_result` answers `stopped` with the last
  result), judges again and only then goes on with step 4 (the new VM, or none). A working or idle child and a child
  of a parent that works hold the VM. Of a parent without a row on this device - it runs on another one, or its row is
  gone - the hub says in the device state whether it rests (`parent_rests` of the child, addendum PR-4761); without
  that word such a child holds the VM;
- each paused session has a complete newest checkpoint or nothing to save, as the retire hooks judge it
  (`Retire.checkpoints`: `checkpoint_due`, `checkpoint_missing`, `workspace_incomplete`, `checkpoint_impossible`; a
  session no hook vouches for is held). A session that never worked holds nothing (HOT-24);
- no resume is placed on the VM that its guest has not taken yet (`room.held_resumes`, `VmEnv.held`: its row still
  names the VM it left, so the store does not show it here) - else the hold `session_active` of that session, so the
  VM is neither stopped nor retired under it (ADR-093 addendum of 2026-12-22).

A VM set aside after a failed restart (`runner.vm_broken`, HOT-34) is never visited: it keeps its disk for the
analysis, and its paused sessions move with their next prompt (`vm.lifecycle`). While it is stopped and outdated it is
only reported, with the one hold `set_aside` (`_aside`, addendum PR-5895).

`GoldenSwitch.run_pass()` (task `vm-pool`, after every refill) visits the outdated VMs - the ones a member asked for
(`request`, from the desired state's `vm_switch`, section 5) first, then by VM ID - each held by a
claim (`vm.claims`), so no session start chooses the VM meanwhile (one a start works on now waits for the next pass):

1. a hold by a session, an incomplete workspace or a session that can never be checkpointed on this VM
   (`checkpoint_impossible`): the VM stays as it is (reported) - it is neither started nor stopped for the switch. A
   request by hand covers the `checkpoint_impossible` holds the device had reported before the time of the request
   (`forced`, only with a hub that knows the reason): those sessions move without the state of the old VM. On a VM
   whose guest is below the runner's minimum (`vm.guest_stand`) the switch covers them by itself (`outgrown`, HOT-38)
   when no session on the VM works (all paused, or idle and paused first) and the context of each is already there (a
   checkpoint of the session or its task, `Retire.fallbacks`): such a guest cannot export at all, and the runner can
   no longer serve it, so waiting would keep nothing; a session without any checkpoint still holds the VM until a
   request by hand. They continue from that checkpoint (`vm.guest_outgrown` is logged);
2. a stopped VM held only by a due or missing checkpoint (e.g. a checkpoint of before migration `0034_golden_switch`,
   whose completeness is unknown, or a final checkpoint the stop did not finish in time) is started to take fresh
   checkpoints, when there is room without stopping another workgroup's VM (`capacity` otherwise); attempts follow
   `retry_delay`, at most `MAX_REFRESHES` until a new request by hand or until the VM ran for its sessions (a start
   without room counts no attempt). The attempts and the requests taken over are kept in the store
   (`runner.golden_switch_attempt`, `runner.golden_switch_request`), so a restart neither starts the VM again nor
   counts a request still listed as new (HOT-24);
3. a running VM is stopped first (`VmManager._stop`: the retire hooks take the final checkpoints of its sessions) and
   judged again; a hold now leaves it stopped and as it is. Right before `limactl stop`, after those checkpoints, the
   switch reads the agent units that run in a VM with live sessions (`_still_free`, `VmManager.active_agents`): a unit
   of a session on the VM that has not ended, or a VM that cannot be asked (at most `MAX_UNREAD` passes in a row, then
   `vm.golden_stop_unread` and the store decides), leaves the VM **running** - reported `waiting` with
   `session_active`, logged `vm.golden_stop_held {vm_id, reason: agent_running|agent_unknown, holds}` - and the next
   pass tries again; a unit of an ended session holds nothing (`vm.golden_stop_strays {vm_id, units}`) and ends with
   the stop. The switch never ends a running agent of a live session, also one the store shows paused (2026-12-04);
4. the stopped VM without a paused session to carry over (`Verdict.sessions` empty) is deleted without a successor
   (`VmManager.retire_for_switch`, `vm_state` `deleted` without `replaced_by`, `vm.golden_retired {vm_id,
   golden_version}` with the golden it was on): nothing waits for a VM, and the workgroup's next session start makes a
   VM of the newest golden as for a new workgroup. Otherwise the new VM - a pool VM of the newest golden, else a clone
   (no other workgroup's VM is stopped for it) - is assigned, the switch recorded (`runner.golden_switch`) and the new
   VM stopped again unless a session lives on it (`replacement` with `running` False: none of the paused sessions runs
   before its next prompt); only then the old VM is deleted (`vm_state` `deleted` with `replaced_by`). So a switch
   never leaves more running VMs, or more disk and memory promised to running VMs, than it found (a production release
   of 2026-12 replaced every empty outdated VM by a running one until `capacity_exhausted`). A refusal for the disk
   (`capacity_exhausted` `disk`) retires the old VM without a successor as well (`vm.golden_retired` with `reason` and
   `sessions`): it holds the very room, and its golden's, so waiting never ended that refusal (addendum PR-5895); its
   paused sessions continue from their checkpoints on the workgroup's next VM. Every other failure deletes nothing:
   `capacity` or `switch_failed`, the next attempt after `retry_delay` (5 min doubling, at most 1 h; a request by hand
   tries again at once); a recorded successor is reused, a stopped one as it is, and a running one on which a resume
   is held (`room.held_resumes`) stays running.

**The bound** (addendum PR-5895, `vm.outdated`): a VM that is stopped and outdated for longer than the hub's
`decisions.vm_held_warn_s` (one day) is never kept in silence: what the steps above did not resolve by then is reported,
once per VM (`runner.alert vm_outdated_held {vm_id, wg_id, golden_version, holds, sessions, since}`) and by the metric
`agent_runner_device_outdated_held{kind="vm"}` as long as it lasts. The bound itself starts, stops and deletes nothing:
whether such a VM stays is the hub's to decide (rule E-110, #5880), and work that git does not hold is never deleted for
room.

The paused sessions keep their `vm_id`; their next prompt resumes them on another VM of the workgroup (normally the new
one, which the resume restarts: `VmManager.ensure_vm` step 3) from their checkpoint (`prompts.resume`,
`contexts.restore`, place `golden`).

Every outdated VM's status goes to the hub with its `vm_state` (`upgrade`: `{golden_version, golden_built_at, state:
waiting|switching, holds: [{reason, session_id?, since}], sessions}`), whenever it changes, and `upgrade: null` once a
VM that had one is current again - only to a hub that knows these fields (its desired state names `vm_switch`;
`hub_reads_status`, set by the reconcile step `vm_switch`), since an older hub refuses unknown fields. `since` is the
time the runner first saw the cause (`runner.golden_switch_hold`, kept across restarts). A `capacity` or `switch_failed`
hold keeps its time while the switch tries again (`RETRIED`): a `switching` status does not name it, and only the next
`waiting` one without it ends it. At most `MAX_HOLDS` holds and `MAX_SESSIONS` sessions are listed. `set_aside` goes
only to a hub whose desired state names `vm_upgrade_version` 3 or later (`hub_reads_aside`). A `checkpoint_impossible`
hold carries `checkpoint_at`, the checkpoint the session would continue from after a switch by hand (`Retire.fallbacks`;
absent: it starts fresh) - only to a hub whose desired state names `vm_upgrade_version` 2 or later
(`hub_reads_impossible`); an older one gets `checkpoint_missing` instead. Such a hub gets up to `MAX_HOLDS_SHOWN` holds,
those a request does not cover yet first, and the runner records when each hold was first reported to it
(`reported_at`): a request covers only holds reported before it.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.vm import guest_stand, outdated, records
from agent_runner.vm.extensions import Retire
from agent_runner.vm.lima import LimaError
from agent_runner.vm.pool import format_time
from agent_runner.vm.records import GoldenRef, VmRow
from agent_runner.vm.room import held_resumes

if TYPE_CHECKING:
    from agent_runner.vm.lifecycle import VmManager
    from agent_runner.vm.pool import VmEnv

SESSION_HOLDS = frozenset({"session_active", "subagent"})
REFRESHABLE = frozenset({"checkpoint_due", "checkpoint_missing"})
"""Holds a fresh checkpoint may end (the VM must run to take it)."""
FORCEABLE = frozenset({"checkpoint_impossible"})
"""Holds a switch requested by hand ignores: the session continues without the state of the old VM (HOT-24)."""
STAYING = frozenset({"workspace_incomplete"}) | FORCEABLE
"""Holds of a paused session that no start or stop of the VM can end."""
RETRIED = ("capacity", "switch_failed")
"""Holds of a failed attempt: the next attempt does not end them, only its success or another outcome does (PR-5895)."""
SET_ASIDE = "set_aside"
"""The hold of a VM set aside after a failed restart (HOT-34): its disk is kept for the analysis (PR-5895)."""
SWITCH_STATES = ("running", "stopped")
RESTING_PARENT = frozenset({"suspended", "stopping", "stopped", "failed"})
"""Parent states with which a `suspended` child rests (addendum PR-540): its parent cannot instruct it before it
resumes, and an ending parent ends it anyway."""
MAX_HOLDS = 16
"""Holds reported to a hub before HOT-24 (its contract allowed 16)."""
MAX_HOLDS_SHOWN = 64
"""Holds reported to a hub of `vm_upgrade_version` 2 or later (HOT-24): as many as sessions are listed."""
MAX_SESSIONS = 64
MAX_REFRESHES = 3
"""Starts of a stopped VM for fresh checkpoints before the switch gives up until a new request by hand (a checkpoint
that keeps being dropped never becomes complete; the VM is not started and stopped forever, also not across
restarts)."""
MAX_UNREAD = 3
"""Passes in a row in which the last check before the stop may fail to read the agent units of a VM with live
sessions and keep it running (`GoldenSwitch._still_free`); the next one stops it on the store's judgement."""
RETRY_BASE_S = 300.0
RETRY_CAP_S = 3600.0
_VM_ID_RE = re.compile(r"^vm-[0-9a-f]{8}$")


def retry_delay(failures: int) -> float:
    """5 min doubling per failed attempt, at most one hour."""
    return float(min(RETRY_CAP_S, RETRY_BASE_S * 2 ** min(failures - 1, 10)))


def vm_ids(value: Any) -> list[str]:
    """The VM IDs of the desired state's `vm_switch` (anything malformed is ignored)."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and _VM_ID_RE.fullmatch(item)]


def request_times(value: Any) -> dict[str, datetime]:
    """The times of the desired state's `vm_switch_at` (anything malformed is ignored)."""
    if not isinstance(value, dict):
        return {}
    found: dict[str, datetime] = {}
    for vm_id, text in value.items():
        if isinstance(vm_id, str) and _VM_ID_RE.fullmatch(vm_id) and isinstance(text, str):
            with contextlib.suppress(CryptoError):
                found[vm_id] = parse_time(text)
    return found


@dataclass(frozen=True)
class Hold:
    reason: str
    session_id: str | None = None


@dataclass(frozen=True)
class Verdict:
    holds: tuple[Hold, ...]
    sessions: tuple[str, ...]
    """The paused main sessions that move with the VM."""
    idle: tuple[str, ...] = ()
    """The `idle` main sessions: they hold the VM (`session_active`) until the switch pauses them (HOT-38)."""
    resting: tuple[str, ...] = ()
    """The `suspended` children whose parent rests - `suspended`, ending or ended, or one of `idle`, which the switch
    pauses first, or without a row here and resting by the hub's word - and that nothing else keeps (`Retire.rests`, the
    subagents area): they hold the VM (`subagent`) until the switch ends them, its last step before the new VM
    (`Retire.release`, addendum PR-540)."""

    def blocking(
        self, forced: frozenset[str] = frozenset(), *, pausing: bool = False, releasing: bool = False
    ) -> tuple[Hold, ...]:
        """The holds that keep the VM: all of them but the `FORCEABLE` ones of the sessions a request covers, those
        of the idle sessions when the switch is about to pause them (`pausing`), and those of the resting children
        when it is to end them before the new VM (`releasing`)."""
        return tuple(
            hold
            for hold in self.holds
            if not (hold.reason in FORCEABLE and hold.session_id in forced)
            and not (pausing and hold.reason == "session_active" and hold.session_id in self.idle)
            and not (releasing and hold.reason == "subagent" and hold.session_id in self.resting)
        )


async def judge(env: VmEnv, retire: Retire, row: VmRow) -> Verdict:
    """Whether the VM may move to a newer golden (module docstring)."""
    holds: list[Hold] = []
    paused: list[str] = []
    idle: list[str] = []
    children: list[records.SessionOnVm] = []
    for session in await records.sessions_on(env.db, row.id):
        if session.depth > 0:
            holds.append(Hold("subagent", session.id))
            children.append(session)
        elif session.state != "suspended":
            holds.append(Hold("session_active", session.id))
            if session.state == "idle":
                idle.append(session.id)
        else:
            paused.append(session.id)
    # a resume placed on the VM that its guest has not taken yet: its row still names the VM it left
    active = {hold.session_id for hold in holds if hold.reason == "session_active"}
    holds.extend(Hold("session_active", sid) for sid in held_resumes(env, row.id) if sid not in active)
    if paused:
        reasons = await retire.checkpoints(row, paused)
        holds.extend(Hold(reason, sid) for sid in paused if (reason := reasons[sid]) is not None)
    candidates = [
        child.id
        for child in children
        if child.state == "suspended"
        # a parent without a row here (another device, or gone) rests only by the hub's word, which `rests` asks
        and (child.parent_state is None or child.parent_state in RESTING_PARENT or child.parent_id in idle)
    ]
    rests = await retire.rests(row, candidates) if candidates else {}
    resting = tuple(sid for sid in candidates if rests[sid])
    return Verdict(tuple(holds), tuple(paused), tuple(idle), resting)


@dataclass
class GoldenSwitch:
    """The switch of outdated workgroup VMs of one `VmManager` (module docstring)."""

    manager: VmManager
    requested: list[str] = field(default_factory=list)
    hub_reads_status: bool = False
    """The hub knows `upgrade` and `replaced_by` (its desired state has `vm_switch`); an older hub refuses them."""
    hub_reads_impossible: bool = False
    """The hub knows `checkpoint_impossible` and `checkpoint_at` (its desired state has `vm_upgrade_version` >= 2)."""
    hub_reads_aside: bool = False
    """The hub knows the hold `set_aside` (its desired state has `vm_upgrade_version` >= 3, PR-5895)."""
    _reported: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    _unread: dict[str, int] = field(default_factory=dict)
    """VM ID -> passes in a row whose last check could not read the agent units (`_still_free`, `MAX_UNREAD`)."""
    _loaded: bool = False

    @property
    def env(self) -> VmEnv:
        return self.manager.env

    async def request(self, ids: Iterable[str], times: Mapping[str, datetime] | None = None) -> None:
        """VMs a member asked to switch now (desired state `vm_switch`, with `vm_switch_at`: the time of each request;
        without one the runner's time, once): first in the next pass, without waiting for a retry; a VM no longer
        listed is no longer requested. Only a request the store does not hold yet, or one with a newer time, is new
        (its attempts start again); one still listed after a restart, or listed without a time, is not."""
        wanted = list(dict.fromkeys(ids))
        found = times or {}
        new = await records.take_requests(self.env.db, [(vm_id, found.get(vm_id)) for vm_id in wanted], self.env.now())
        self.requested = wanted
        self._loaded = True
        if new:
            self.manager.wake_refill()

    async def run_pass(self) -> list[str]:
        """Visit every outdated VM once; returns the IDs of the VMs replaced or retired (step 4)."""
        env = self.env
        if not self._loaded:  # after a restart, before the first desired state: the requests taken over before
            self.requested = await records.switch_requests(env.db)
            self._loaded = True
        golden = await records.ready_golden(env.db)
        broken = {item.vm_id for item in await records.broken(env.db)}
        # a VM made for one task (ADR-112) is never switched: it goes with its task; a VM set aside after a failed
        # restart keeps its disk for the analysis: never started or deleted here (HOT-34), only reported (`_aside`)
        candidates = [
            row
            for row in await records.live(env.db, *SWITCH_STATES)
            if row.wg_id is not None and row.dedicated_task_id is None
        ]
        rows = [row for row in candidates if row.id not in broken]
        order = {vm_id: index for index, vm_id in enumerate(self.requested)}
        rows.sort(key=lambda row: (order.get(row.id, len(order)), row.id))
        # since when each VM is stopped and outdated: kept across restarts and the switch's own starts (`vm.outdated`)
        resting = [
            row
            for row in candidates
            if golden is not None and row.golden_version != golden.version and row.state == "stopped"
        ]
        aside = [row for row in resting if row.id in broken]
        await outdated.keep(env.db, outdated.VM, [row.id for row in resting])
        await outdated.seen(env.db, outdated.VM, [row.id for row in resting], env.now())
        if golden is not None:
            for row in aside:
                await self._aside(row, golden)
        switched: list[str] = []
        for row in rows:
            if env.stopping():
                break
            if golden is None or row.golden_version == golden.version:
                await self._report(row, None)
                continue
            if await self._visit(row, golden):
                switched.append(row.id)
            else:
                await self._alert(row)
        live = {row.id for row in (*rows, *aside)}
        for vm_id in [vm_id for vm_id in self._reported if vm_id not in live]:
            await self._forget(vm_id)
        await records.prune_attempts(env.db, [row.id for row in rows])
        return switched

    async def _aside(self, row: VmRow, golden: GoldenRef) -> None:
        """Report a stopped outdated VM that was set aside after a failed restart, and after the bound as a defect like
        any other (`_alert`): it and its golden keep their disk, and the switch never touches it (PR-5895)."""
        current = await records.get(self.env.db, row.id)
        if current is None or current.state != "stopped":
            return
        status = await self._status(current, golden, "waiting", None, (Hold(SET_ASIDE),))
        if self.hub_reads_aside:
            await self._send(current, status)
        await self._alert(current)

    async def _alert(self, row: VmRow) -> None:
        """Report a VM the switch could not resolve within the bound as a defect, once (`runner.alert
        vm_outdated_held`): its golden, what holds it, how many sessions that are and since when it is kept."""
        env = self.env
        since = await outdated.overdue(env.db, outdated.VM, row.id, env.now())
        current = None if since is None else await records.get(env.db, row.id)
        if since is None or current is None or current.state != "stopped":
            return
        causes = await records.hold_causes(env.db, row.id)
        if not causes or not await outdated.alert_due(env.db, outdated.VM, row.id, env.now()):
            return  # not judged yet (somebody works on the VM: the next pass), or reported before
        env.log(
            "alert vm_outdated_held",
            {
                "vm_id": row.id,
                "wg_id": str(row.wg_id),
                "golden_version": row.golden_version,
                "holds": ",".join(sorted({reason for reason, _session in causes})),
                "sessions": len({session for _reason, session in causes if session}),
                "since": _time(since),
            },
        )

    async def replace(self, row: VmRow) -> bool:
        """Replace the VM because an operator asked for it (`VmManager.replace_pass`, HOT-38): the steps of a switch
        (holds, pause, final checkpoints, a fresh stopped VM of the newest golden - none for a VM without paused
        sessions, step 4) also for a VM on the newest golden. Such a VM's status is never sent as an `upgrade`
        (`_report`): no newer version waits for it. False while it waits."""
        golden = await records.ready_golden(self.env.db)
        return golden is not None and await self._visit(row, golden)

    async def _visit(self, row: VmRow, golden: GoldenRef) -> bool:
        assert row.wg_id is not None
        async with self.manager.claims.alone(row.wg_id, row.id, "switch", cpus=row.cpus, wait=False) as mine:
            if not mine:
                return False  # a session starts it or it is being stopped: the next pass
            if self.manager.handles_unhealthy(row.id):
                return False  # its sessions are still to be reported (`VmManager._unhealthy`): the next pass
            current = await records.get(self.env.db, row.id)
            if current is None or current.state not in SWITCH_STATES:
                return False
            if await records.is_broken(self.env.db, current.id):
                # set aside by a session start after this pass read its list (HOT-34): its disk is kept
                return False
            try:
                return await self._switch(current, golden)
            except (RunnerError, LimaError) as exc:
                await self._failed(current, golden, "switch_failed", exc.code)
                return False

    async def forced(self, row: VmRow) -> frozenset[str]:
        """The sessions whose `checkpoint_impossible` hold a request by hand of the VM covers: the ones reported to a
        hub that shows the hold and its consequence (`vm_upgrade_version` 2 or later) before the time of the request -
        what the member saw when asking (HOT-24)."""
        if not self.hub_reads_impossible:
            return frozenset()
        at = await records.request_time(self.env.db, row.id)  # the store is the truth, also before a first pass
        if at is None:
            return frozenset()
        reported = await records.hold_reported(self.env.db, row.id)
        return frozenset(
            key for (reason, key), first in reported.items() if reason in FORCEABLE and key and first <= at
        )

    async def outgrown(self, row: VmRow, verdict: Verdict) -> frozenset[str]:
        """The sessions whose `checkpoint_impossible` hold the switch ends by itself on a VM whose guest is below the
        runner's minimum (`vm.guest_stand`, HOT-38): only when every session on the VM is a paused main session (or
        an idle one the switch pauses first, or a resting child it ends first) - no session works -, and only the
        sessions whose context is
        already there (`Retire.fallbacks`: a checkpoint of the session or its task to continue from). Such a guest has
        no export route at all (or refuses it), so waiting saves nothing: the runner can no longer serve the VM."""
        sessions = {hold.session_id for hold in verdict.holds if hold.reason in SESSION_HOLDS}
        impossible = [hold.session_id for hold in verdict.holds if hold.reason in FORCEABLE and hold.session_id]
        if not impossible or not sessions <= {*verdict.idle, *verdict.resting}:
            return frozenset()
        if not (await guest_stand.load(self.env.db)).unsupported(row.golden_version):
            return frozenset()
        times = await self.manager.retire.fallbacks(row, impossible)
        return frozenset(sid for sid in impossible if times[sid] is not None)

    async def covered(self, row: VmRow, verdict: Verdict) -> frozenset[str]:
        """The sessions whose `checkpoint_impossible` hold does not keep the VM: covered by a request by hand
        (`forced`) or outgrown (`outgrown`)."""
        return await self.forced(row) | await self.outgrown(row, verdict)

    async def _switch(self, row: VmRow, golden: GoldenRef) -> bool:
        env, manager = self.env, self.manager
        if row.state == "running":
            await records.forget_attempt(env.db, row.id, "refresh")  # it ran for its sessions: fresh chances
        verdict = await judge(env, manager.retire, row)
        forced = await self.covered(row, verdict)
        # resting children do not keep the VM until its last step: they are ended right before the new VM
        held = await self._held(row, verdict.blocking(forced, pausing=True, releasing=True))
        if held is None and verdict.idle:
            # nothing else keeps the VM: its idle sessions are paused (checkpointed like after their idle time)
            await self._pause(row, verdict)
            verdict = await judge(env, manager.retire, row)
            forced = await self.covered(row, verdict)
            held = () if verdict.idle else await self._held(row, verdict.blocking(forced, releasing=True))
        if held is not None:
            await self._report(row, golden, "waiting", verdict, *held)
            return False
        if row.state == "stopped" and verdict.blocking(forced, releasing=True):
            # only due or missing checkpoints: start the VM to take them (with a backoff between attempts)
            started = await self._refresh(row, golden, verdict)
            if started is None:
                return False
            row = started
        if row.state == "running":
            busy: list[Hold] = []

            async def still(current: VmRow) -> bool:
                # `switching` only once the last check let the stop go on: a VM held there keeps one `waiting` status
                # (its holds and their `since`) from pass to pass instead of alternating with `switching`
                free = await self._still_free(current, busy)
                if free:
                    await self._report(current, golden, "switching", verdict)
                return free

            row = await manager.stop_for_switch(row, still=still)
            verdict = await judge(env, manager.retire, row)
            if row.state == "running":
                # an agent still runs on the VM: it keeps running, the switch waits (never ends a working session)
                await self._report(row, golden, "waiting", verdict, *busy)
                return False
            if verdict.blocking(await self.covered(row, verdict), releasing=True):
                await self._report(row, golden, "waiting", verdict)
                return False
        if verdict.resting:
            # the VM is stopped and nothing else keeps it: the children that rest with their parent end (PR-540)
            await self._release(row, verdict)
            verdict = await judge(env, manager.retire, row)
            if verdict.blocking(await self.covered(row, verdict)):
                await self._report(row, golden, "waiting", verdict)
                return False
        return await self._replace(row, golden, verdict)

    async def _still_free(self, row: VmRow, busy: list[Hold]) -> bool:
        """The last check before the switch stops the running VM, after its final checkpoints (`stop_for_switch`): no
        agent of a session on the VM that has not ended runs in it (`VmManager.active_agents`, read past the session
        store, which follows the guest's journal: an agent the store shows paused still runs there; a VM that cannot be
        asked counts as busy, at most `MAX_UNREAD` passes in a row). The store's own judgement needs no second look:
        no start or resume takes a VM the switch holds (`vm.claims`), and a resume placed on it before whose guest has
        not taken it yet is a hold of `judge` (`room.held_resumes`). A VM without a live session is not asked at all: no
        unit there could hold it. A unit of an ended (or unknown) session holds nothing - it outlived a stop of its
        guest session that nobody waited for - and ends with the stop (`vm.golden_stop_strays`). A VM whose units cannot
        be read `MAX_UNREAD` passes in a row is stopped on the store's judgement alone (`vm.golden_stop_unread`): a read
        that keeps failing must not keep a VM on its old golden for ever, also not against a request by hand. What keeps
        the VM goes to `busy`; False leaves it running (ADR-093 addendum of 2026-12-04)."""
        live = {session.id for session in await records.sessions_on(self.env.db, row.id)}
        if not live:
            self._unread.pop(row.id, None)
            return True
        units = await self.manager.active_agents(row)
        if units is None:
            unread = self._unread[row.id] = self._unread.get(row.id, 0) + 1
            if unread > MAX_UNREAD:
                self._unread.pop(row.id, None)
                self.env.log("vm.golden_stop_unread", {"vm_id": row.id, "passes": unread})
                return True
            why, held = "agent_unknown", [Hold("session_active")]
        else:
            self._unread.pop(row.id, None)
            strays = sorted(units - live)
            if strays:
                self.env.log("vm.golden_stop_strays", {"vm_id": row.id, "units": len(strays)})
            why, held = "agent_running", [Hold("session_active", sid) for sid in sorted(units & live)]
        if not held:
            return True
        busy.extend(held)
        self.env.log("vm.golden_stop_held", {"vm_id": row.id, "reason": why, "holds": len(held)})
        return False

    async def _pause(self, row: VmRow, verdict: Verdict) -> None:
        """Pause the idle sessions of the VM before it moves (the retire hooks' `pause`, HOT-38)."""
        paused = await self.manager.retire.pause(row, list(verdict.idle))
        count = sum(1 for done in paused.values() if done)
        self.env.log("vm.golden_paused", {"vm_id": row.id, "sessions": count, "idle": len(verdict.idle)})

    async def _release(self, row: VmRow, verdict: Verdict) -> None:
        """End the children of the VM that rest with their parent before it moves (the retire hooks' `release`,
        addendum PR-540)."""
        ended = await self.manager.retire.release(row, list(verdict.resting))
        count = sum(1 for done in ended.values() if done)
        self.env.log("vm.golden_released", {"vm_id": row.id, "children": count, "resting": len(verdict.resting)})

    async def _held(self, row: VmRow, holds: tuple[Hold, ...]) -> tuple[Hold, ...] | None:
        """The extra holds when the VM must wait now (none: `()`), None when the switch may go on; `holds` are the
        ones that keep it (`Verdict.blocking`)."""
        if {hold.reason for hold in holds} & (SESSION_HOLDS | STAYING):
            return ()  # no start or stop can end these: the VM stays as it is
        failure = await records.attempt(self.env.db, row.id, "failure")
        if failure is not None and self.env.now() < failure.next_at:
            return (Hold(failure.reason),)
        refresh = await records.attempt(self.env.db, row.id, "refresh")
        if (
            row.state == "stopped"
            and holds
            and refresh is not None
            and (self.env.now() < refresh.next_at or refresh.count >= MAX_REFRESHES)
        ):
            return ()
        return None

    async def _refresh(self, row: VmRow, golden: GoldenRef, verdict: Verdict) -> VmRow | None:
        """Start the stopped VM so its checkpoints can be taken; None when there is no room (reported)."""
        env = self.env
        before = await records.attempt(env.db, row.id, "refresh")
        count = 1 if before is None else before.count + 1
        try:
            started = await self.manager.restart_for_switch(row)
        except RunnerError as exc:
            if exc.code != "capacity_exhausted":
                raise
            await self._report(row, golden, "waiting", verdict, Hold("capacity"))
            return None  # no room: no attempt counted
        next_at = env.now() + timedelta(seconds=retry_delay(count))
        await records.put_attempt(env.db, row.id, "refresh", records.Attempt(count, "refresh", next_at))
        env.log("vm.golden_refresh", {"vm_id": row.id, "attempt": count})
        return started

    async def _replace(self, row: VmRow, golden: GoldenRef, verdict: Verdict) -> bool:
        env, manager = self.env, self.manager
        await self._report(row, golden, "switching", verdict)
        if not verdict.sessions:
            # no paused session moves with the VM: it goes without a successor (step 4)
            await manager.retire_for_switch(row)
            await self._forget(row.id)
            env.log("vm.golden_retired", {"vm_id": row.id, "golden_version": row.golden_version})
            return True
        outgrown = await self.outgrown(row, verdict)
        if outgrown:
            env.log("vm.guest_outgrown", {"vm_id": row.id, "golden_version": row.golden_version,
                                          "sessions": len(outgrown)})  # fmt: skip
        try:
            new = await manager.replacement(golden, row, replaced_by=self.hub_reads_status, running=False)
        except RunnerError as exc:
            if exc.code != "capacity_exhausted":
                raise
            if exc.name != "disk":
                await self._failed(row, golden, "capacity", exc.code, verdict)
                return False
            # the VM itself holds the disk its successor needs: it goes first, without one, and its sessions continue
            # from their checkpoints on the workgroup's next VM (PR-5895)
            await manager.retire_for_switch(row)
            await self._forget(row.id)
            env.log(
                "vm.golden_retired",
                {
                    "vm_id": row.id,
                    "golden_version": row.golden_version,
                    "reason": "disk",
                    "sessions": len(verdict.sessions),
                },
            )
            return True
        await self._forget(row.id)
        env.log(
            "vm.golden_switched",
            {"vm_id": row.id, "new_vm_id": new.id, "golden_version": golden.version, "sessions": len(verdict.sessions)},
        )
        return True

    async def _failed(
        self, row: VmRow, golden: GoldenRef, reason: str, code: str, verdict: Verdict | None = None
    ) -> None:
        env = self.env
        before = await records.attempt(env.db, row.id, "failure")
        count = 1 if before is None else before.count + 1
        next_at = env.now() + timedelta(seconds=retry_delay(count))
        await records.put_attempt(env.db, row.id, "failure", records.Attempt(count, reason, next_at))
        env.log("vm.golden_switch_failed", {"vm_id": row.id, "reason": reason, "code": code, "attempt": count})
        current = await records.get(env.db, row.id)
        if current is not None and current.state != "deleted":
            found = verdict if verdict is not None else await judge(env, self.manager.retire, current)
            await self._report(current, golden, "waiting", found, Hold(reason))

    # -- status ------------------------------------------------------------------------------------------------

    async def _report(
        self,
        row: VmRow,
        golden: GoldenRef | None,
        state: str | None = None,
        verdict: Verdict | None = None,
        *extra: Hold,
    ) -> None:
        """Send the VM's `upgrade` status to the hub when it changed (`None`: current, also for a VM on the newest
        golden that an operator replaces)."""
        status: dict[str, Any] | None = None
        if golden is not None and state is not None and row.golden_version != golden.version:
            status = await self._status(row, golden, state, verdict, extra)
        await self._send(row, status)

    async def _send(self, row: VmRow, status: dict[str, Any] | None) -> None:
        if not self.hub_reads_status or self._reported.get(row.id, None) == status:
            return  # nothing new (a VM never reported counts as current), or a hub that would refuse the field
        self._reported[row.id] = status
        await self.env.emit(row, upgrade=status)

    async def _status(
        self, row: VmRow, golden: GoldenRef, state: str, verdict: Verdict | None, extra: tuple[Hold, ...]
    ) -> dict[str, Any]:
        env = self.env
        holds = [*(() if verdict is None else verdict.holds), *extra]
        keys = [(hold.reason, hold.session_id or "") for hold in holds]
        # an attempt that is under way ends no hold of the one before: its age survives the retries (PR-5895)
        retried = RETRIED if state == "switching" else ()
        since = await records.hold_times(env.db, row.id, keys, env.now(), retried=retried)
        built_at = await records.golden_built_at(env.db, golden.version)
        if self.hub_reads_impossible:
            # the holds a request does not cover yet first, so a member always sees what still keeps the VM
            covered = await (self.forced(row) if verdict is None else self.covered(row, verdict))
            holds.sort(key=lambda hold: hold.reason in FORCEABLE and hold.session_id in covered)
            shown = holds[:MAX_HOLDS_SHOWN]
            if self.hub_reads_status:
                await records.mark_reported(
                    env.db, row.id, [(hold.reason, hold.session_id or "") for hold in shown], env.now()
                )
        else:
            shown = holds[:MAX_HOLDS]
        impossible = [hold.session_id for hold in shown if hold.reason in FORCEABLE and hold.session_id is not None]
        fallbacks = await self.manager.retire.fallbacks(row, impossible) if impossible else {}
        return {
            "golden_version": golden.version,
            "golden_built_at": None if built_at is None else _time(built_at),
            "state": state,
            "holds": [self._hold_json(hold, since[(hold.reason, hold.session_id or "")], fallbacks) for hold in shown],
            "sessions": [] if verdict is None else list(verdict.sessions[:MAX_SESSIONS]),
        }

    def _hold_json(self, hold: Hold, since: datetime, fallbacks: dict[str, datetime | None]) -> dict[str, Any]:
        found: dict[str, Any] = {"reason": hold.reason, "since": _time(since)}
        if hold.session_id is not None:
            found["session_id"] = hold.session_id
        if hold.reason in FORCEABLE:
            if not self.hub_reads_impossible:
                found["reason"] = "checkpoint_missing"  # the nearest reason an older hub knows
            elif hold.session_id is not None and (at := fallbacks.get(hold.session_id)) is not None:
                found["checkpoint_at"] = _time(at)
        return found

    async def _forget(self, vm_id: str) -> None:
        self._reported.pop(vm_id, None)
        self._unread.pop(vm_id, None)
        await records.forget_attempts(self.env.db, vm_id)
        await records.forget_holds(self.env.db, vm_id)


def _time(value: datetime) -> str:
    return format_time(value)
