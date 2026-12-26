"""The device a placed work VM runs on (ML-18 of docs/platform/runner-host-inventory.md, "Brief of ML-18", the target;
rule E-92, ADR-1774, ADR-2020 D-2020-13; the hub's side: `agent_hub.workplace.store`).

The device decides nothing (rule E-76): the hub lists the work VMs it placed here in `work_placements` of the desired
state - for sessions of other devices and of this one, by the same path -, and the reconcile step `work_placements`
(`agent_runner.workvm.reconcile`) hands the list to `PlacedTarget.follow`. One placement (`carry`):

1. **Admission**: a VM of scope `placed` with the placement's cores, by the same physical check as every start the hub
   granted (`WorkVms.obtain` with `hub_placed`: one check, no second ticket). A VM that does not fit now is reported
   `refused` with its reason. From the start a report `alive` every `REPORT_SECONDS` keeps the lease, also while the VM
   boots.
2. **Accepted, then started**: `accepted` once the VM runs, then the VM is handed to `Calls.add` (its calls come over
   the stream `calls`, joined at the hint `work.call`), then `started`: the source opens the stream only after it.
3. **Its life**: the VM idles, stops, keeps its disk and goes like the device's own work VMs, by the time of the last
   call it served (`_shell` counts each call); a call to a stopped VM starts it again. The holder is a session that has
   no row on this device, so no pass asks for one (`agent_runner.workvm.manager.PLACED_SCOPE`).
4. **The end**: a placement the list no longer names, one a report finds ended, and a VM that went (its keep time, its
   closed task) end the same way: the calls and the stream end, the VM is deleted, its scratch directory removed, and
   `ended` reported with the reason. Nothing of it stays.

**A missing section** while placements live (a hub that sends none any more) ends every one of them like a list that
names none. Without live placements it changes nothing.

**After a restart of this daemon** no running placement is taken up again. What makes a repeated call safe - the IDs of
the calls that ran and their kept answers (`remote.RemoteServer.ran`, `kept`) - lives in memory only, so a daemon that
took the VM up again could run a command twice. The work VM reconciliation deletes the VM a former daemon left
(`WorkVms._adoptable`), and a placement the hub still lists `running` is reported `ended` with the reason `restart`. One
listed `placed` or `accepted` served no call yet (the hub admits none before `started`) and is carried from its
beginning.

**The scratch directory** of a placement holds the input and the kept answers of its calls. `RemoteServer` reads and
writes them as plain files, so the directory is bound to no task (`bulkio.make_scratch` with None): with a task's seal
the VM's shell would read the plain input as sealed. It is private to the runner, goes with the placement, and one a
crash left goes at the daemon's next start with every scratch directory.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from agent_runner import bulkio
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import wiring
from agent_runner.runplace.stream import channel_for
from agent_runner.runplace.target import REPORT_SECONDS, REPORT_TRIES, UNTIL_ANSWERED, _reason, _stop
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import jobs, records
from agent_runner.workvm.calls import Calls, call_fields
from agent_runner.workvm.manager import PLACED_SCOPE, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import workvms_for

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

    # -- the reconcile pass ----------------------------------------------------------------------------------------

    def follow(self, orders: Sequence[Mapping[str, Any]]) -> None:
        """Carry every placement newly listed and end every one no longer listed (module docstring)."""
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
            self.log(f"runner.workvm placed_failed placement_id={placement} error={type(error).__name__}")
        finally:
            self.stops.pop(placement, None)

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

    async def _close(self, placement: str, event: str, reason: str) -> None:
        """The placement's last report; one the hub did not answer is kept for the next desired state (`over`)."""
        self.over[placement] = (event, reason)
        state = await self._report(placement, event, reason)
        if state != UNKNOWN:
            self.over[placement] = None
        self.log(f"runner.workvm placed_over placement_id={placement} event={event} reason={reason} state={state}")

    async def _alive(self, placement: str) -> None:
        """Keep the lease; an answer that names an ended placement ends it here."""
        while True:
            await asyncio.sleep(self.report_seconds)
            state = await self._report(placement, "alive")
            if state in OVER:
                self._end(placement, state)

    # -- one placement ---------------------------------------------------------------------------------------------

    async def carry(self, placement: str, order: Mapping[str, Any]) -> None:
        """One placement from its admission to its end (module docstring)."""
        holder = self._holder(order)
        alive = asyncio.ensure_future(self._alive(placement))
        event, reason = "refused", "failed"
        vm: WorkVm | None = None
        try:
            cpus = int(order["cpus"])
            self.workvms.within_cap(CAPPED_AS, cpus)
            vm = await self.workvms.obtain(holder, scope=PLACED_SCOPE, cpus=cpus, hub_placed=True)
            event = "ended"
            reason = await self._serve(placement, order, holder, vm)
        except OperationFailed as refused:
            reason = _reason(refused.code)
        except Exception as error:
            self.log(f"runner.workvm placed_failed placement_id={placement} error={type(error).__name__}")
        finally:
            try:
                if vm is not None:
                    await self.workvms.delete(vm, reason="placement_ended")
                    self.workvms.last_call.pop(vm.id, None)  # a call that ended after the VM went had set it again
            finally:
                await _stop(alive)
        await self._close(placement, event, reason)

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

    async def _serve(self, placement: str, order: Mapping[str, Any], holder: LocalSession, vm: WorkVm) -> str:
        """The obtained VM serves its placement's calls until it ends; returns why it ended."""
        stop = self.stops[placement]
        if stop.done():
            return stop.result()
        state = await self._report(placement, "accepted")
        if state != "accepted":  # `running`: a former daemon started it
            return "restart" if state == "running" else _reason(state)
        fields = call_fields(
            placement_id=placement, session_id=holder.id, source=str(order["source"]), target=self.device
        )
        scratch = await bulkio.run(bulkio.make_scratch, self.workvms.deps.scratch, None)
        try:
            self.calls.add(fields, org=holder.org_id, shell=self._shell(vm, holder), scratch=scratch)
            state = await self._report(placement, "started")
            if state != "running":
                return _reason(state)
            self.log(f"runner.workvm placed_started placement_id={placement} workvm_id={vm.id}")
            return await self._hold(vm, stop)
        finally:
            await self._leave(placement)
            await bulkio.run(bulkio.remove_scratch, scratch)

    async def _hold(self, vm: WorkVm, stop: asyncio.Future[str]) -> str:
        """Wait until the placement is to end, or the device's own passes deleted its VM."""
        while not stop.done():
            await asyncio.wait({stop}, timeout=self.report_seconds)
            current = await records.get(self.workvms.deps.db, vm.id)
            if not stop.done() and (current is None or current.state in ("deleting", "deleted")):
                return await records.delete_reason(self.workvms.deps.db, vm.id) or "failed"
        return stop.result()

    async def _leave(self, placement: str) -> None:
        """No call of the placement is served any more: its stream ends, then the calls that still run in the VM (they
        outlive a stream, `remote.RemoteServer`), and every kept answer goes."""
        server = self.calls.server(placement)
        await self.calls.remove(placement)
        if server is None:
            return
        running = list(server.running.values())
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        server.forget()

    # -- the VM's shell --------------------------------------------------------------------------------------------

    def _shell(self, vm: WorkVm, holder: LocalSession) -> jobs.Shell:
        """The VM's own shell for its placement's calls: each counts as a call in progress and as the VM's last use, as
        a tool call of a session of this device does (`WorkVms._call`), and finds the VM running (`_ready`)."""
        workvms, turn = self.workvms, asyncio.Lock()

        async def call(
            argv: Sequence[str],
            *,
            stdin: bytes | Path | None,
            timeout: float,
            limit: int,
            out: Path | BinaryIO | None = None,
        ) -> jobs.ShellResult:
            # counted before the state is read: an idle stop either sees the call or the call sees the VM stopping
            workvms.calls[vm.id] += 1
            try:
                async with turn:  # one resume at a time; the calls themselves run side by side
                    running = await self._ready(vm, holder)
                workvms.last_call[vm.id] = workvms.deps.now()
                try:
                    return await workvms.deps.shell_for(running)(
                        argv, stdin=stdin, timeout=timeout, limit=limit, out=out
                    )
                finally:
                    workvms.last_call[vm.id] = workvms.deps.now()
                    await records.update(workvms.deps.db, vm.id, last_used_at=workvms.last_call[vm.id])
            finally:
                workvms.calls -= Counter({vm.id: 1})  # drops the entry at zero

        return call

    async def _ready(self, vm: WorkVm, holder: LocalSession) -> WorkVm:
        """The VM running with its task volume open. A stopped one starts again, never without the organization's
        credit; a stop or deletion in progress is waited for (the VM's lock)."""
        async with self.workvms._lock(vm.id):
            current = await records.get(self.workvms.deps.db, vm.id)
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
