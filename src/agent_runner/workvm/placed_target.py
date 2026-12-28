"""The device a placed work VM runs on (ML-18 of docs/platform/runner-host-inventory.md, "Brief of ML-18", the target;
rule E-92, ADR-1774, ADR-2020 D-2020-13; the hub's side: `agent_hub.workplace.store`).

The device decides nothing (rule E-76): the hub lists the work VMs it placed here in `work_placements` of the desired
state - for sessions of other devices and of this one, by the same path -, and the reconcile step `work_placements`
(`agent_runner.workvm.reconcile`) hands the list to `PlacedTarget.follow`. One placement (`carry`):

1. **Admission**: a VM of scope `placed` with the placement's cores, by the same physical check as every start the hub
   granted (`WorkVms.obtain` with `hub_placed`: one check, no second ticket). A VM that does not fit now is reported
   `refused` with its reason. From the start a report `alive` every `REPORT_SECONDS` keeps the lease, also while the VM
   boots.
2. **Accepted, then started**: `accepted` once the VM runs, then the VM is handed to `Calls.add` (its calls and
   long-lived processes come over the stream `calls`, joined at the hint `work.call`), then `started`: the source opens
   the stream only after it.
3. **Its life**: the VM idles, stops, keeps its disk and goes like the device's own work VMs, by the time of the last
   call it served or of its last long-lived process (`_use`, `_held`); a call to a stopped VM starts it again, and so
   does the start of a process. A VM with a browser belongs to its browser session, as on the session's own device: no
   idle pass here stops it, its source ends it. The holder is a session that has no row on this device, so no pass asks
   for one (`agent_runner.workvm.manager.PLACED_SCOPE`). The start of a stopped VM goes on when the process it began
   for is given up meanwhile (`_running`).
4. **The end**: a placement the list no longer names, one a report finds ended, and a VM that went (its keep time, its
   closed task) end the same way: the calls and the stream end, the VM is deleted, its scratch directory removed, and
   `ended` reported with the reason. Nothing of it stays.

**A failure of this device** before it sent `started` is reported `refused`, whatever the step (the hub takes it for a
placement `placed` or `accepted` and leaves this device out for a while, `agent_hub.workplace.store.REFUSAL_HOLD`); once
`started` was sent the hub may count the placement as running, so the last report is `ended`. It is `ended` as well for
a placement the hub itself ended.

**No VM without an owner**: `owned` names what each carried placement holds. Before the last report of a placement and
in every pass every other VM of scope `placed` is deleted (`_clear`), so one whose start failed after it ran goes before
that report, and one whose deletion failed is tried again at every pass; the last report is sent in any case.

**A missing section** while placements live (a hub that sends none any more) ends every one of them like a list that
names none. Without live placements it changes nothing.

**After a restart of this daemon** no running placement is taken up again. What makes a repeated call safe - the IDs of
the calls that ran and their kept answers (`remote.RemoteServer.ran`, `kept`) - lives in memory only, so a daemon that
took the VM up again could run a command twice. The work VM reconciliation deletes the VM a former daemon left
(`WorkVms._adoptable`), and a placement the hub still lists `running` is reported `ended` with the reason `restart`. One
listed `placed` or `accepted` served no call yet (the hub admits none before `started`) and is carried from its
beginning.

**The scratch directory** of a placement holds the input and the kept answers of its calls, sealed with the key of the
placement's task, to which the directory is bound (`bulkio.make_scratch`, ADR-776 section 2b). It goes with the
placement, and one a crash left goes at the daemon's next start with every scratch directory; what the disk still holds
of it is ciphertext.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from agent_runner import bulkio, spawner
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import wiring
from agent_runner.runplace.stream import channel_for
from agent_runner.runplace.target import REPORT_SECONDS, REPORT_TRIES, UNTIL_ANSWERED, _reason, _stop
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import jobs, records, remote
from agent_runner.workvm.browser_live import spawn_process
from agent_runner.workvm.calls import Calls, call_fields
from agent_runner.workvm.manager import PLACED_SCOPE, START_WITHIN, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import workvms_for
from agent_runner.workvm.shell import EXIT_REFUSED

REPORT = "/v1/device/work-placements/report"
SECTION = "work_placements"
ATTRIBUTE = "_workvm_placed_target"
CAPPED_AS = "session"
"""The scope whose cap of the hub holds a placed VM (ADR-1836): it is a session's ordinary work VM."""
OVER = frozenset({"cancelled", "lost", "ended", "refused", "gone"})
"""Answers to a report after which the placement no longer lives (`gone`: the hub knows no such placement here)."""
UNKNOWN = "unknown"
"""No answer of the hub within the tries of a report (`agent_runner.runplace.target.REPORT_TRIES`)."""


@dataclass
class PlacedTarget:
    """The placed side of the work VMs (module docstring). Production wiring: `placed_target_for`."""

    device: str
    workvms: WorkVms
    calls: Calls
    post: Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
    log: Callable[[str], None]
    report_seconds: float = REPORT_SECONDS
    pause: float = 2.0
    """Seconds between two tries of a report the hub did not answer."""
    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    stops: dict[str, asyncio.Future[str]] = field(default_factory=dict)
    """Per carried placement why it is to end, once it is (`_end`)."""
    over: dict[str, tuple[str, str] | None] = field(default_factory=dict)
    """The placements that ended under this daemon and are still listed: the last report the hub has not answered yet
    (sent again at the next desired state), None once it did. None of them is ever carried again."""
    owned: dict[str, str] = field(default_factory=dict)
    """What each carried placement holds: its session while its VM is obtained (the row exists before the VM is handed
    over), then its VM."""
    begun: set[str] = field(default_factory=set)
    """The carried placements whose `started` was sent: they are never reported `refused` (module docstring)."""
    boots: dict[str, asyncio.Task[WorkVm]] = field(default_factory=dict)
    """Per VM its start, or the look that finds it running, while that goes on (`_running`)."""
    clearing: asyncio.Task[None] | None = None
    """The deletion of the VMs without an owner the last pass began (`_pass`), one at a time."""

    # -- the reconcile pass ----------------------------------------------------------------------------------------

    def follow(self, orders: Sequence[Mapping[str, Any]]) -> None:
        """Carry every placement newly listed, end every one no longer listed and delete what no placement owns (module
        docstring)."""
        if self.clearing is None or self.clearing.done():
            self.clearing = asyncio.ensure_future(self._pass())
        listed = {str(order["placement_id"]): order for order in orders}
        self.over = {placement: left for placement, left in self.over.items() if placement in listed}
        for placement, task in list(self.tasks.items()):
            if task.done():
                del self.tasks[placement]
            elif placement not in listed:
                self._end(placement, "withdrawn")
        for placement, order in listed.items():
            if placement in self.tasks:
                continue
            if placement in self.over:
                left = self.over[placement]
                if left is not None:
                    self._begin(placement, self._close(placement, *left))
            elif order.get("state") == "running":  # of a former daemon (module docstring, "After a restart")
                self._begin(placement, self._close(placement, "ended", "restart"))
            else:
                self._begin(placement, self.carry(placement, order))

    def _begin(self, placement: str, work: Coroutine[Any, Any, None]) -> None:
        self.stops[placement] = asyncio.get_running_loop().create_future()
        self.tasks[placement] = asyncio.ensure_future(self._guarded(placement, work))

    async def _guarded(self, placement: str, work: Coroutine[Any, Any, None]) -> None:
        try:
            await work
        except Exception as error:
            self._failed(placement, error)
        finally:
            self.stops.pop(placement, None)

    def _failed(self, placement: str, error: Exception) -> None:
        self.log(f"runner.workvm placed_failed placement_id={placement} error={type(error).__name__}")

    async def _pass(self) -> None:
        """Delete the VMs without an owner, not while the volume of the slot homes is away (`WorkVms.volume_away`)."""

        async def clear() -> None:
            if not await self.workvms.volume_away():
                await self._clear()

        await self.workvms._step("placed_pass", f"scope={PLACED_SCOPE}", clear())

    async def _clear(self) -> None:
        """Delete every VM of scope `placed` that no carried placement owns (`owned`), each on its own: a deletion that
        fails is logged and tried again at the next pass. One being deleted now is waited for."""
        for vm in await records.live(self.workvms.deps.db):
            if vm.scope != PLACED_SCOPE or {vm.id, vm.session_id} & set(self.owned.values()):
                continue
            deletion = self.workvms.delete(vm, reason="placement_ended")
            await self.workvms._step("placed_end", f"workvm_id={vm.id}", deletion)
            self.workvms.last_call.pop(vm.id, None)  # a call that ended after the VM went had set it again

    def _end(self, placement: str, reason: str) -> None:
        """The placement is to end; the first reason stays."""
        stop = self.stops.get(placement)
        if stop is not None and not stop.done():
            stop.set_result(reason)

    # -- reports ---------------------------------------------------------------------------------------------------

    async def _report(self, placement: str, event: str, reason: str | None = None) -> str:
        """The placement's state after the report. `accepted` and `started` are asked until the hub answers, so its
        lease decides when a placement ends, never a count of this device (rule E-76) - unless the placement is to end
        meanwhile; the others give up after `REPORT_TRIES` (`UNKNOWN`)."""
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - as `runplace.target`

        body = {"placement_id": placement, "event": event, **({} if reason is None else {"reason": reason})}
        stop = self.stops[placement]
        tries = 0
        while event in UNTIL_ANSWERED or tries < REPORT_TRIES:
            if tries and event in UNTIL_ANSWERED and stop.done():
                return stop.result()
            tries += 1
            try:
                return str((await self.post(REPORT, body)).get("state"))
            except HubTransportError:
                pass
            except HubRefusal as refused:
                if refused.status != 429 and refused.status < 500:
                    self.log(f"runner.workvm placed_refused placement_id={placement} event={event} code={refused.code}")
                    return "gone"
            await asyncio.sleep(self.pause)
        return UNKNOWN

    async def _close(self, placement: str, event: str, reason: str, alive: asyncio.Task[None] | None = None) -> None:
        """The placement's last report, after what it left is deleted (`_clear`; `alive` keeps its lease until then);
        one the hub did not answer is kept for the next desired state (`over`)."""
        self.over[placement] = (event, reason)
        await self.workvms._step("placed_end", f"placement_id={placement}", self._clear())
        if alive is not None:
            await _stop(alive)
        state = await self._report(placement, event, reason)
        if state != UNKNOWN:
            self.over[placement] = None
        self.log(f"runner.workvm placed_over placement_id={placement} event={event} reason={reason} state={state}")

    async def _alive(self, placement: str) -> None:
        """Keep the lease; an answer that names an ended placement ends it here. An unexpected failure of one report is
        logged, and the next one follows."""
        while True:
            await asyncio.sleep(self.report_seconds)
            try:
                state = await self._report(placement, "alive")
            except Exception as error:
                self._failed(placement, error)
                continue
            if state in OVER:
                self._end(placement, state)

    # -- one placement ---------------------------------------------------------------------------------------------

    async def carry(self, placement: str, order: Mapping[str, Any]) -> None:
        """One placement from its admission to its end (module docstring)."""
        stop, reason = self.stops[placement], "failed"
        alive = asyncio.ensure_future(self._alive(placement))
        try:
            holder, cpus = self._holder(order), int(order["cpus"])
            self.workvms.within_cap(CAPPED_AS, cpus)
            self.owned[placement] = holder.id
            vm = await self.workvms.obtain(holder, scope=PLACED_SCOPE, cpus=cpus, hub_placed=True)
            self.owned[placement] = vm.id
            await self._serve(placement, order, holder, vm)
        except OperationFailed as refused:
            reason = _reason(refused.code)
        except Exception as error:
            self._failed(placement, error)
        self.owned.pop(placement, None)
        event = "ended" if stop.done() or placement in self.begun else "refused"
        self.begun.discard(placement)
        await self._close(placement, event, _reason(stop.result()) if stop.done() else reason, alive)

    def _holder(self, order: Mapping[str, Any]) -> LocalSession:
        """The session the VM belongs to as the hub's order names it: this device bills and samples the VM under it,
        and seals the VM's volume with the key of its task; it need not run here."""
        return LocalSession(
            id=str(order["session_id"]),
            task_id=str(order["task_id"]),
            org_id=str(order["org_id"]),
            wg_id=str(order["wg_id"]),
            vm_id=None,
            parent_id=None,
            depth=0,
            state="running",
            claude_session_id=None,
            model_access=None,
            model_id=None,
            owner_id=None,
            created_at=self.workvms.deps.now(),
            ready_at=None,
            ended_at=None,
        )

    async def _serve(self, placement: str, order: Mapping[str, Any], holder: LocalSession, vm: WorkVm) -> None:
        """The obtained VM serves its placement's calls until the placement is to end (`stops`); a failure of this
        device is raised."""
        if self.stops[placement].done():
            return
        state = await self._report(placement, "accepted")
        if state != "accepted":  # `running`: a former daemon started it
            self._end(placement, "restart" if state == "running" else state)
            return
        fields = call_fields(
            placement_id=placement, session_id=holder.id, source=str(order["source"]), target=self.device
        )
        scratch = await bulkio.run(bulkio.make_scratch, self.workvms.deps.scratch, holder.task_id)
        try:
            shell, spawn = self._shell(vm, holder)
            held = functools.partial(self._held, vm)
            self.calls.add(fields, org=holder.org_id, shell=shell, scratch=scratch, spawn=spawn, hold=held)
            self.begun.add(placement)  # before it is sent: an answer that is lost leaves it running at the hub
            state = await self._report(placement, "started")
            if state != "running":
                self._end(placement, state)
                return
            self.log(f"runner.workvm placed_started placement_id={placement} workvm_id={vm.id}")
            await self._hold(placement, vm)
        finally:
            await self._leave(placement)
            await bulkio.run(bulkio.remove_scratch, scratch)

    async def _hold(self, placement: str, vm: WorkVm) -> None:
        """Wait until the placement is to end; a VM the device's own passes deleted ends it too. A look at the VM's row
        that fails says nothing about the VM: it is logged, and the next interval looks again."""
        stop, db = self.stops[placement], self.workvms.deps.db
        while not stop.done():
            await asyncio.wait({stop}, timeout=self.report_seconds)
            try:
                current = await records.get(db, vm.id)
                if current is None or current.state in ("deleting", "deleted"):
                    self._end(placement, await records.delete_reason(db, vm.id) or "failed")
            except Exception as error:
                self._failed(placement, error)

    async def _leave(self, placement: str) -> None:
        """No call of the placement is served any more: its stream ends, then the calls and processes that still run in
        the VM, and every kept answer goes. A start of the VM that goes on without them ends last (`_running`)."""
        await self.calls.remove(placement)
        boot = self.boots.pop(self.owned[placement], None)
        if boot is not None:
            boot.cancel()
            await asyncio.wait({boot})

    # -- the VM's shell --------------------------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def _use(self, vm: WorkVm, holder: LocalSession, turn: asyncio.Lock) -> AsyncIterator[tuple[WorkVm, Any]]:
        """The VM, running (`_ready`), and its shell for one call or the start of one long-lived process: it counts as a
        call in progress and as the VM's last use, as a tool call of a session of this device does (`WorkVms._call`).
        A time of the last use that cannot be written is logged and takes nobody the answer of what ran."""
        workvms = self.workvms
        # counted before the state is read: an idle stop either sees the call or the call sees the VM stopping
        workvms.calls[vm.id] += 1
        try:
            async with turn:  # one resume at a time; the calls themselves run side by side
                running = await self._running(vm, holder)
            workvms.last_call[vm.id] = workvms.deps.now()
            try:
                yield running, workvms.deps.shell_for(running)
            finally:
                await self._used(vm)
        finally:
            workvms.calls -= Counter({vm.id: 1})  # drops the entry at zero

    @contextlib.asynccontextmanager
    async def _held(self, vm: WorkVm) -> AsyncIterator[None]:
        """The VM in use by one long-lived process from before its start to its end (the relay of a job, a watched
        browser, a person at its screen): no idle pass takes the VM under it (`WorkVms.placed_processes`), and the idle
        time counts from its end."""
        self.workvms.placed_processes[vm.id] += 1
        try:
            try:
                yield
            finally:
                await self._used(vm)
        finally:
            self.workvms.placed_processes -= Counter({vm.id: 1})  # drops the entry at zero

    async def _used(self, vm: WorkVm) -> None:
        """Now is the VM's last use. One that went meanwhile keeps no time of it, and one that cannot be written is
        logged: the time in memory holds as long as this daemon, which no placed VM outlives."""
        workvms = self.workvms
        now = workvms.last_call[vm.id] = workvms.deps.now()
        try:
            row = await records.update(workvms.deps.db, vm.id, last_used_at=now)
            if row is not None and row.state == "deleted":
                workvms.last_call.pop(vm.id, None)
        except Exception as error:
            self.log(f"runner.workvm placed_use_unwritten workvm_id={vm.id} error={type(error).__name__}")

    def _shell(self, vm: WorkVm, holder: LocalSession) -> tuple[jobs.Shell, remote.Spawn]:
        """The VM's own shell for its placement's calls and the start of its long-lived processes, each a use of the VM
        (`_use`). A call that started a job marks the VM as one in which a job runs (`WorkVms.placed_jobs`), a browser's
        call as one that belongs to a browser session (`WorkVms.placed_browsers`); a process that runs keeps the VM in
        use as long as it lives (`_held`). Two kinds are answered here: `list` of a stopped VM (`_stopped`) and `crypt`
        (`_volume`). A start of a job whose VM was not ready `START_WITHIN` seconds after the call came is refused, as
        one no process was started for: its source waits no longer and forgets it at `manager.START_SETTLED`, so it must
        not run after that."""
        turn = asyncio.Lock()

        async def call(
            argv: Sequence[str],
            *,
            stdin: bytes | Path | None,
            timeout: float,
            limit: int,
            out: Path | BinaryIO | None = None,
        ) -> jobs.ShellResult:
            came, kind = self.workvms.deps.now(), remote.classify(argv)
            if kind == "list" and await self._stopped(vm):
                return jobs.ShellResult(0, b"[]", False)
            async with self._use(vm, holder, turn) as (running, shell):
                if kind == "crypt":
                    return await self._volume(running, holder)
                if kind == "start" and (self.workvms.deps.now() - came).total_seconds() > START_WITHIN:
                    self.log(f"runner.workvm start_too_late workvm_id={vm.id}")
                    return jobs.ShellResult(EXIT_REFUSED, b"", False)
                result: jobs.ShellResult = await shell(argv, stdin=stdin, timeout=timeout, limit=limit, out=out)
                if result.returncode == 0 and kind == "start":
                    self.workvms.placed_jobs.add(vm.id)
                if result.returncode == 0 and kind.startswith("browser."):
                    self.workvms.placed_browsers.add(vm.id)
                return result

        async def spawn(argv: Sequence[str]) -> Any:
            process = None
            try:
                async with self._use(vm, holder, turn) as (_running, shell):
                    process = await spawn_process(shell, argv)
                return process
            except BaseException:  # cancelled after the start: nobody else holds the process
                if process is not None:
                    spawner.end(process)
                raise

        return call, spawn

    async def _running(self, vm: WorkVm, holder: LocalSession) -> WorkVm:
        """The VM running (`_ready`), for the one that has the turn. The start of a stopped VM is a task of its own, so
        it goes on when that one is given up: the source of a process waits only `remote.START_SECONDS` for it, and in
        a VM that takes longer to start no process would ever run if each try began anew. Nothing is started in the VM
        for the one given up; the next call or process waits for the rest of the same start. Only the end of the
        placement ends it (`_leave`)."""
        boot = self.boots.get(vm.id)
        if boot is None:
            boot = self.boots[vm.id] = asyncio.ensure_future(self._boot(vm, holder))
            boot.add_done_callback(lambda ended: ended.cancelled() or ended.exception())  # nobody may wait for it
        await asyncio.wait({boot})
        return boot.result()

    async def _boot(self, vm: WorkVm, holder: LocalSession) -> WorkVm:
        """`_ready` as a use of the VM of its own, so no idle stop takes a VM that starts for nobody."""
        self.workvms.calls[vm.id] += 1
        try:
            return await self._ready(vm, holder)
        finally:
            self.workvms.calls -= Counter({vm.id: 1})
            self.boots.pop(vm.id, None)

    async def _stopped(self, vm: WorkVm) -> bool:
        """Whether the VM is stopped: no job runs in it, so its job list is answered empty, as a device answers for a
        stopped VM of its own (`WorkVms._status`). The answer neither starts the VM nor is a use of it: the source's
        idle pass asks for the list, and would otherwise start the VM at the moment both devices count it as unused."""
        current = await records.get(self.workvms.deps.db, vm.id)
        return current is not None and current.state == "stopped"

    async def _volume(self, running: WorkVm, holder: LocalSession) -> jobs.ShellResult:
        """The answer to a `crypt` call: the task volume opened with the key of this device's VM, never with the one
        the call brings. The source derives its key from its own VM ID, and after a reboot inside the VM that key
        would not open the volume this device made (`key_mismatch`)."""
        try:
            await self.workvms.open_volume(running, holder.task_id)
        except jobs.WorkVmError:
            return jobs.ShellResult(1, b"", False)
        plain = running.id in self.workvms.volumes.plain
        return jobs.ShellResult(jobs.UNKNOWN_COMMAND if plain else 0, b"", False)

    async def _ready(self, vm: WorkVm, holder: LocalSession) -> WorkVm:
        """The VM running with its task volume open. A stopped one starts again, never without the organization's
        credit; a stop or deletion in progress is waited for (the VM's lock)."""
        async with self.workvms._lock(vm.id):
            current = await records.get(self.workvms.deps.db, vm.id)
        current = await self.workvms._settled(current)
        if current is not None and current.state == "stopped":
            self.workvms.check_credit(holder)
            await self.workvms._resume(current, holder.id, wait=False)
        running = await self.workvms.ensure_running(vm)
        await self.workvms.volume_ready(running, holder.task_id)
        return running


# -- wiring ------------------------------------------------------------------------------------------------------------


def existing_placed_target(context: Any) -> PlacedTarget | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, PlacedTarget) else None


def placed_target_for(context: Any) -> PlacedTarget | None:
    """The daemon's placed side (built once) over its work VMs, its signed hub client, its device socket's channel and
    the peers' keys of its verified logs (`agent_runner.runplace.wiring`); None while the device cannot take part: not
    enrolled, no hub client yet, no work VMs."""
    found = existing_placed_target(context)
    if found is not None:
        return found
    parts = wiring._parts(context)
    workvms = None if parts is None else workvms_for(context)
    if parts is None or workvms is None:
        return None
    device, post, kem, _signing = parts
    log = wiring._log(context)
    calls = Calls(channel_for(context), kem=kem, peer_keys=wiring._peer_keys(context), log=log)
    made = PlacedTarget(device=device, workvms=workvms, calls=calls, post=post, log=log)
    setattr(context, ATTRIBUTE, made)
    return made
