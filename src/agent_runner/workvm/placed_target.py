"""The device a placed work VM runs on (ML-18 of docs/platform/runner-host-inventory.md, "Brief of ML-18", the target;
rule E-92, ADR-1774, ADR-2020 D-2020-13; the hub's side: `agent_hub.workplace.store`).

The device decides nothing (rule E-76): the hub lists the work VMs it placed here in `work_placements` of the desired
state - for sessions of other devices and of this one, by the same path -, and the reconcile step `work_placements`
(`agent_runner.workvm.reconcile`) hands the list to `PlacedTarget.follow`. One placement (`carry`):

1. **Admission**: a VM of scope `placed` with the placement's cores, by the same physical check as every start the hub
   granted (`WorkVms.obtain` with `hub_placed`: one check, no second ticket). A VM that does not fit now is reported
   `refused` with its reason. From the start a report `alive` every `REPORT_SECONDS` keeps the lease, also while the VM
   boots. The order says what the VM is for (`scope`, `work_cap.placed_scope`; without it an ordinary work VM, while
   the hub names scopes at all): an ordinary one is held to the hub's cap (`work_max_cpus`) and to the bound of this
   device's work VMs, as on its session's device (`WorkVms.placed_within`), before it is obtained, at every try of its
   admission and at every resume of its kept disk, and last directly before the command that starts it, first boot
   and resume alike, with no await between (`WorkVms._boots_within`): from that command on it counts as running, as a
   VM of the device's own does, and a later cap holds it as one that booted before; the test VM of a `test.run` keeps
   the cores of the class table (13-work-vm.md sections 12.0b and 12.2d), at most what this device gives a test VM
   (`Settings.largest`). A VM that does not pass is reported `refused` with the reason, a refused resume keeps its disk.
   Its samples name the purpose of that scope from its first row on (`WorkVms.placed_scopes`), after a restart by the
   order the hub lists (`WorkVms.placed_orders`), so a placed test VM counts as a test VM. The order of a hub before
   the scopes names none: its VM keeps the bound of the test VMs alone (#4329).
2. **Accepted, then started**: `accepted` once the VM runs, then the VM is handed to `Calls.add` (its calls and
   long-lived processes come over the stream `calls`, joined at the hint `work.call`), then `started`: the source opens
   the stream only after it.
3. **Its life**: the VM idles, stops and keeps its disk like the device's own work VMs, by the time of the last call it
   served, of the last piece of a call's input or output, or of its last long-lived process (`_use`, `_moved`, `_held`),
   and after the device's keep time the hub is asked for the end of its placement (`_idled`); a call to a stopped VM
   starts it again, and so does the start of a process. A VM with a browser belongs to its browser session, as on the
   session's own device: no idle pass here stops it, its source ends it. The holder is a session that has no
   row on this device, so no pass asks for one (`agent_runner.workvm.manager.PLACED_SCOPE`). The start of a stopped VM
   goes on when the process it began for is given up meanwhile (`_running`).
4. **A stop keeps the disk** (`_keep`): the hub lists the placement `stopped`, or answers a report so. The calls and the
   stream end, the VM stops, and its disk stays, sealed with the task's key as before: no RAM, no slot, no report. The
   hub lists the placement `placed` again, with `kept_until`, when its session needs the VM: the kept disk starts, by
   the same physical check as every stopped VM of the device (`_again`), never a new one. A start that fails is
   `refused` and the disk stays; a disk that is gone is `ended`. When the disk goes, the hub alone says ("One rule for
   every disk" below).
   Every start of the disk is an attempt of its own, which the order names (`resumed_at`) and every report repeats
   (`attempts`). To a report of an older attempt the hub answers `stopped`: the session stopped the VM and may need it
   again already, so it stops, and the newer attempt starts from the disk (`_kept`). A VM that still runs when an
   attempt begins was never stopped, so it stops first, and nothing from before goes on in it (`_again`).
5. **The end**: a placement the list no longer names, one a report finds ended, and one whose VM is gone end the same
   way: the calls and the stream end, the VM is deleted, its scratch directory removed, and `ended` reported with the
   reason. Nothing of it stays but the contents of its workspace, sealed with the task's key, for the next VM of the
   task (`pieces.Store`).

**One rule for every disk**: once the hub may have counted the VM of a placement as running, its disk is deleted only
after the hub confirmed the end of the placement, or once the last time the hub named for it (`kept_until`) is over.

- One guard holds the rule for every deletion, whoever asks for it (`WorkVms._disk_goes`). It is closed unless the row
  holds the proof; the one proof outside the row is that the slot of the VM was retired. So this module only writes down
  what the hub said and never decides that a disk goes. What failed to be read or written leaves no proof: the disk
  stays, and the next list asks again.
- The proofs besides the time (`WorkVm.disk_proof`): the hub ended the placement (`ended`), no `started` was sent for
  the VM (`unstarted`, from its first row on until `started` is about to be sent or this daemon ends), or Lima has the
  instance no more (`gone`).
- An order `placed` or `accepted` may be older than the `started` whose answer was lost. It names the time of the stop
  before that start, so it brings no time back (`records.named`): only the word `stopped` does, of that attempt or a
  later one (`WorkVm.started_attempt`). After a start without an answer the disk therefore stays until the hub settled
  that start: `refused` is answered `stopped` with the time, or the next list says `running` and the device asks
  (`_left`).
- The end is confirmed by a report that finds the placement ended or unknown, by a list that names it no more, and by
  the answer to `ending`: this device can serve the VM no more and asks for its end. The hub decides that under the lock
  a stop and a resume take, so it never ends a placement stopped or resumed meanwhile, and answers it as it is.
- Orders and the answers `stopped` carry `kept_until`. The row of the VM keeps it as the hub said it, before the answer
  is acted on (`_named`), and it only moves on. While the placement may run at the hub no time holds: the row has none
  from before `started` is sent, so neither a resume that fails nor an answer that is lost renews or shortens anything.
- No age and no lack of room takes a disk before that time, without one, or while a placement is worked on here
  (`WorkVms.placed_deciding`). A device that never reaches the hub again keeps a disk the hub
  named no time for.
- After a restart no time counts before this daemon stored the hub's `stopped` of the placement with its time
  (`WorkVms.placed_heard`): a runner of before `kept_until` may have run meanwhile, resumed the disk and left the old
  time in the row. A restart that finds a VM that ran, and a list that says `running`, clear it; when that write fails
  the old time stays and counts no more than before. While the hub stays unreachable after a restart, every such disk
  stays.
- A VM in a slot the device lost without retiring it is only out of reach (`WorkVms._left_to_the_hub`): it stays as it
  is, is asked about like every other one, and a resume of it is refused. With the hub's word, or for a `stopped` row
  once the time passed, its row is `deleting`, and the disk goes with the next daemon that has the slot, or with the
  slot when `workvm install` retires it. A row left `stopping`, because its VM ran at the restart, goes by no time
  (`WorkVms.idle_pass` reads only `stopped` ones): it waits for the hub's word.
- A disk that is physically gone, because Lima no longer has the instance or its slot was retired, is reported `ended`.

**A failure of this device** before it sent `started` is reported `refused`, whatever the step (the hub takes it for a
placement `placed` or `accepted` and leaves this device out for a while, `agent_hub.workplace.store.REFUSAL_HOLD`), and
the VM of a first start goes. Once `started` was sent the hub may count the placement as running: without its answer the
VM stops with its disk, `refused` is reported, and the next list decides (`begun`).

**A task volume that does not open is no refusal**, neither at the first start nor at a resume: the hub would answer one
with another start, and nobody would hear of the failure. The placement goes on, and the first thing its session asks of
the VM, to open the volume (`crypt`), is answered with the code of this device's own call (`_opened`, `_shell`). So the
session reads which VM on which device failed and whether to ask again, as for a VM of its own device
(`manager.volume_failure`, `manager.volume_message`). No call runs in the VM while its volume is closed (`_ready`).

**No VM without an owner**: `owned` names what each carried placement holds. Before the last report of a placement and
in every pass every other VM of scope `placed` but those of the listed placements (`kept`) is deleted (`_clear`), so one
whose start failed after it ran goes before that report, and one whose deletion failed is tried again at every pass; the
last report is sent in any case. One the guard kept, because the hub's word could not be stored before, goes right after
the answer to that report or with the first list that names its placement no more.

**A missing section** says nothing about the placements, so it changes nothing (`reconcile.placements_step`): a running
one goes on by the answers to its reports, a kept disk by its `kept_until`. An empty list ends them all.

**After a restart of this daemon** no running placement is taken up again. What makes a repeated call safe - the IDs of
the calls that ran and their kept answers (`remote.RemoteServer.ran`, `kept`) - lives in memory only, so a daemon that
served the VM again under the same call key could run a command twice. A stopped VM outlives the daemon as every stopped
VM of the device does: nothing runs in it, and its session's device gives the calls after a resume a key of their own,
so none from before is repeated. Its row names its placement (`WorkVm.placement`), and the disk is judged once the work
VM reconciliation took it up (`_taken_up`), whatever else that daemon left.

The hub may have stopped a placement while this device was away, so the restart itself deletes no VM whose row names
one: the reconciliation stops a VM that still runs, with its disk (`WorkVms._adopt`), and the hub's list decides
(`_take_up`). While the hub is not reachable nothing decides, and the disk stays.

- `stopped`: the disk is kept as before the restart (`_stay`).
- `running`: the list may be older than a stop, so the hub is asked first (`_left`, `_asked`). For a VM that ran at the
  restart the device asks for the end (`ending` with the reason `restart`). One the device itself had stopped before
  the restart, as an idle one, keeps its disk: the device reports `stopped`, the hub counts the placement as stopped
  from then on, and its session's device resumes it under a new key. So does a resume the hub counted while its answer
  never came here, also without a restart. A hub that does not know one of these reports refuses it: the disk stays, the
  lease that is renewed no more ends the placement, and the list that names it no more ends the disk.
  When Lima cannot end such a VM (its stop fails, it is `Broken`, its slot cannot be listed), the disk stays as well and
  the placement keeps its lease (`alive`), but no call is served. Every list asks for the end again. One of three ends
  it: the end is confirmed and `stopped` reported, the hub lists the placement no more, or the device's own keep time
  since the stop has passed, and then the hub is asked for the end of the placement.
- `placed` or `accepted` without `kept_until`: the VM served no call yet, unless the list is older than the former
  daemon's last report. So the hub is asked (`ending`): only when it says that the placement did not start, what the
  former daemon left of it goes, and the placement is carried from its beginning (`_anew`).
- not listed: the VM goes (`_clear`).

**A refusal of the hub is no end of a placement** (`_report`): only `not_found` or the name of an ended state is one.
Any other refusal (`401`, for example) counts as no answer. The placement goes on after a refused `alive`, and the lease
decides. A resume whose `accepted` or `started` is refused, or that fails in any other way before the hub answered
`running`, did not start: the VM stops, its disk stays, and the next list decides. A first start keeps its disk that way
only from `started` on; before it, it ends like one that failed here.

A resume is over only once the hub counts it as running (the answer to `started`). Until then the row says `running`
with the time of the stop still set (`WorkVms.placed_resumes`, `_counted`): the disk is a kept one, so a daemon that
ends between the boot and that answer leaves a VM the reconciliation stops with its disk, never one it deletes. It
served no call, and its placement starts it again.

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
from agent_runner.crypto.encoding import parse_time
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import wiring
from agent_runner.runplace.stream import channel_for
from agent_runner.runplace.target import REPORT_SECONDS, REPORT_TRIES, UNTIL_ANSWERED, _reason, _stop
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import jobs, pieces, records, remote, work_cap
from agent_runner.workvm.browser_live import spawn_process
from agent_runner.workvm.calls import Calls, call_fields
from agent_runner.workvm.manager import CRYPT_TIMEOUT, PLACED_SCOPE, START_WITHIN, VolumeFailed, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import workvms_for
from agent_runner.workvm.shell import EXIT_REFUSED

REPORT = "/v1/device/work-placements/report"
SECTION = "work_placements"
ATTRIBUTE = "_workvm_placed_target"
OVER = frozenset({"cancelled", "lost", "ended", "refused", "gone"})
"""Answers to a report after which the placement no longer lives (`gone`: the hub knows no such placement here)."""
STOPPED = "stopped"
"""The hub's state of a placement whose VM is stopped and whose disk stays, and why a carried one stops."""
UNSTARTED = frozenset({"placed", "accepted"})
KEPT = "kept_until"
"""The field of an order whose disk is kept, a stopped placement or the start of its disk again, and of an answer
`stopped`: until when the hub has the disk kept."""
ENDING = "ending"
"""The report that asks the hub for the end of a placement whose VM this device can serve no more."""
ATTEMPT = "resumed_at"
"""The field of an order and of a report that names the resume it belongs to; neither has it for the first start."""
DISK_GONE = "disk_gone"
"""The reason of the last report of a placement whose kept disk is no longer here."""
UNKNOWN = "unknown"
"""No answer of the hub within the tries of a report (`agent_runner.runplace.target.REPORT_TRIES`), or a refusal that
says nothing about the placement (`PlacedTarget._report`)."""
RESTART = "restart"
"""The reason of a placement that ends because a daemon that no longer serves it left its VM."""
REOPEN_SECONDS = 60.0
"""How long a resume waits for the VM to open its task volume. The volume exists already, so this takes seconds; the
session's device waits `placed_source.RESUME_SECONDS` for the whole resume, and a longer wait here would end that one
before anybody hears of the volume."""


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
    """The carried placements the hub may count as running, because their `started` was sent: without its word they are
    not over here (`carry`). Their disk needs no entry here to stay: its row holds no proof (`WorkVms._disk_goes`)."""
    boots: dict[str, asyncio.Task[WorkVm]] = field(default_factory=dict)
    """Per VM its start, or the look that finds it running, while that goes on (`_running`)."""
    listed: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    """The orders of the last list by placement."""
    attempts: dict[str, Any] = field(default_factory=dict)
    """Per listed or carried placement the attempt its reports name (`ATTEMPT`), None for its first start."""
    asks: dict[str, asyncio.Event] = field(default_factory=dict)
    """Per carried placement: its next report `alive` is sent now (`_alive`)."""
    kept: set[str] = field(default_factory=set)
    """The listed placements that did not end here: no pass deletes a VM of theirs (`_clear`)."""
    clearing: asyncio.Task[None] | None = None
    """The deletion of the VMs without an owner the last pass began (`_pass`), one at a time."""
    contents: pieces.Store | None = None
    """What this device keeps of the workspaces of the tasks it served (`_store`), from the first placement on."""

    # -- the reconcile pass ----------------------------------------------------------------------------------------

    def follow(self, orders: Sequence[Mapping[str, Any]]) -> None:
        """Carry every placement newly listed, end every one no longer listed and delete what no placement owns (module
        docstring)."""
        if self.clearing is None or self.clearing.done():
            self.clearing = asyncio.ensure_future(self._pass())
        listed = self.listed = {str(order["placement_id"]): order for order in orders}
        # for the samples only the scope an order names itself: one without it stays unknown, never `work`
        named = {placement: work_cap.placed_scope(order, False) for placement, order in listed.items()}
        self.workvms.placed_orders = {placement: scope for placement, scope in named.items() if scope is not None}
        self.over = {placement: left for placement, left in self.over.items() if placement in listed}
        self.kept = listed.keys() - self.over.keys()
        for placement, task in list(self.tasks.items()):
            if task.done():
                del self.tasks[placement]
            elif placement not in listed:
                self._end(placement, "withdrawn")
        # after the finished tasks went: one that still ends reports its attempt
        self.attempts = {key: named for key, named in self.attempts.items() if key in listed or key in self.tasks}
        for placement, order in listed.items():
            if placement in self.tasks:
                if KEPT in order and (ask := self.asks.get(placement)) is not None:
                    ask.set()  # the hub's answer decides, never a list that may be older than a report
            elif placement in self.over:
                left = self.over[placement]
                if left is not None:
                    self._begin(placement, self._close(placement, *left))
            else:
                self._take_up(placement, order)
        self.workvms.placed_heard &= listed.keys()  # the end of one no longer listed needs no time

    def _take_up(self, placement: str, order: Mapping[str, Any]) -> None:
        """What the order asks of a placement this daemon carries not now. An order of an attempt before the one this
        daemon reported last is from a list made earlier: it says nothing any more."""
        state, named = order.get("state"), order.get(ATTEMPT)
        if (named or "") < (self.attempts.get(placement) or ""):  # the hub's times in one form, each later than before
            return
        self.attempts[placement] = named
        if state == STOPPED:  # looked at again with every list: a stop that failed is repeated, a lost disk ends it
            self._begin(placement, self._stay(placement, order))
        elif state == "running":
            self._begin(placement, self._left(placement))
        else:
            self._begin(placement, self.carry(placement, order))

    async def _stay(self, placement: str, order: Mapping[str, Any]) -> None:
        """A placement listed `stopped`: its disk stays until the time the order names."""
        await self._named(placement, STOPPED, order.get(KEPT))
        await self._kept(placement)

    async def _left(self, placement: str) -> None:
        """A placement the hub lists `running` and no task here carries: a former daemon did, or its disk is kept here
        and the list is from before the stop, or the hub counted a resume whose answer never came. The hub is told or
        asked by what is left of the VM (`_asked`), and its answer decides (module docstring, "After a restart").
        Without one the disk stays for the next list. Only a disk that is gone needs no question. A time in the row is
        from before the VM ran, so it counts no more; when the list is the older one, the answer names it again."""
        await self._named(placement, "running", None)
        stop, vm = self.stops[placement], await self._row(placement)
        if vm is not None:
            alive = asyncio.ensure_future(self._alive(placement))  # the lease holds until the VM was taken up and ended
            try:
                if await self._taken_up(placement):
                    vm = await self._at_rest(placement)
            finally:
                await _stop(alive)
        state = "ended"
        if vm is not None and not stop.done():
            state = await self._report(placement, *self._asked(vm))
        if stop.done():
            state = stop.result()
        if state == STOPPED:
            await self._kept(placement)
        elif state in OVER or stop.done():
            await self._close(placement, "ended", RESTART if state == "ended" else _reason(state))
        else:
            self.log(f"runner.workvm placed_unjudged placement_id={placement} state={state}")

    async def _row(self, placement: str) -> WorkVm | None:
        """The placement's VM, None once its disk is gone. A deletion under way is waited for (the VM's lock): one for
        the disk's age gives way to what the hub is asked now (`WorkVms.placed_deciding`) and puts the row back."""
        vm = await records.at_placement(self.workvms.deps.db, placement)
        if vm is not None:
            async with self.workvms._lock(vm.id):
                vm = await records.at_placement(self.workvms.deps.db, placement)
        return None if vm is None or vm.state == "deleting" else vm

    async def _at_rest(self, placement: str) -> WorkVm | None:
        """The placement's VM once more after its end was asked for again, when it may still run: the stop of the
        former daemon, of the reconciliation or of a resume that failed was not confirmed."""
        workvms = self.workvms
        with contextlib.suppress(OperationFailed):  # not confirmed: its row says so
            vm = await self._ended(placement)
            if vm is not None and vm.state == "running":
                await workvms.stop(vm, reason=RESTART)
        return await self._row(placement)

    async def _ended(self, placement: str) -> WorkVm | None:
        """`_row`, a VM whose end was not confirmed ended first (`WorkVms._settled`). One in a slot this daemon cannot
        act as is neither ended nor started: `workvm_unavailable`, its row and its disk stay
        (`WorkVms._left_to_the_hub`)."""
        vm = await self._row(placement)
        if vm is not None and self.workvms._left_to_the_hub(vm):
            raise OperationFailed("workvm_unavailable")
        return await self.workvms._settled(vm)

    def _asked(self, vm: WorkVm) -> tuple[str, str | None]:
        """What the hub hears of a VM it lists `running` and nobody serves: the event and its reason. Only of a VM that
        ran at a restart the stop is its last use as well (`WorkVms._adopt`): this device can serve it no more and asks
        for its end. Any other was stopped by this device, as an idle one, or its resume was not handed over, and the
        next use is a resume under a new key either way: once stopped it is reported so. While its end is not confirmed
        only `alive` is, and every list asks for the end again, until the device's keep time since the stop its row
        names has passed: then the hub is asked for the end of the placement."""
        ran = vm.last_used_at == vm.stopped_at
        if vm.state == STOPPED and not ran:
            return STOPPED, RESTART
        if ran or vm.stopped_at is None or self.workvms._kept_whole(vm):
            return ENDING, RESTART
        return "alive", None

    def _begin(self, placement: str, work: Coroutine[Any, Any, None]) -> None:
        self.workvms.placed_deciding.add(placement)
        self.stops[placement] = asyncio.get_running_loop().create_future()
        self.tasks[placement] = asyncio.ensure_future(self._guarded(placement, work))

    async def _guarded(self, placement: str, work: Coroutine[Any, Any, None]) -> None:
        try:
            await work
        except Exception as error:
            self._failed(placement, error)
        finally:
            self.workvms.placed_deciding.discard(placement)
            self.stops.pop(placement, None)
            self.asks.pop(placement, None)

    def _failed(self, placement: str, error: Exception) -> None:
        self.log(f"runner.workvm placed_failed placement_id={placement} error={type(error).__name__}")

    async def _pass(self) -> None:
        """Delete the VMs without an owner, not while the volume of the slot homes is away (`WorkVms.volume_away`)."""

        async def clear() -> None:
            if not await self.workvms.volume_away():
                await self._clear()

        await self.workvms._step("placed_pass", f"scope={PLACED_SCOPE}", clear())

    async def _clear(self) -> None:
        """Delete every VM of scope `placed` that no carried placement owns (`owned`) and that is none of a listed one
        (`kept`), each on its own: a deletion that fails is logged and tried again at the next pass. One being deleted
        now is waited for."""
        for vm in await records.live(self.workvms.deps.db):
            owned = {vm.id, vm.session_id} & set(self.owned.values()) or vm.placement in self.kept
            if vm.scope != PLACED_SCOPE or owned:
                continue
            await self.workvms._step("placed_end", f"workvm_id={vm.id}", self._unowned(vm))

    async def _unowned(self, vm: WorkVm) -> None:
        """Delete a VM without an owner. That the last list names its placement no more is the hub's word on its end and
        is stored first; whether the disk of one still listed goes, the guard says (`WorkVms._disk_goes`)."""
        if vm.placement is not None and vm.placement not in self.listed:
            await records.ended(self.workvms.deps.db, vm.placement)
        await self.workvms.delete(vm, reason="placement_ended")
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
        meanwhile; the others give up after `REPORT_TRIES` (`UNKNOWN`). A refusal is `gone` only as `not_found`; every
        other one says nothing about the placement and is `UNKNOWN` at once (module docstring). What the answer says of
        the time of the disk is stored before anybody acts on it (`_named`)."""
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - as `runplace.target`

        named = {"reason": reason, ATTEMPT: self.attempts.get(placement)}
        body = {"placement_id": placement, "event": event, **{key: value for key, value in named.items() if value}}
        stop = self.stops[placement]
        tries = 0
        while event in UNTIL_ANSWERED or tries < REPORT_TRIES:
            if tries and event in UNTIL_ANSWERED and stop.done():
                return stop.result()
            tries += 1
            try:
                answer = await self.post(REPORT, body)
                state = str(answer.get("state"))
                await self._named(placement, state, answer.get(KEPT))
                return state
            except HubTransportError:
                pass
            except HubRefusal as refused:
                if refused.status != 429 and refused.status < 500:
                    self.log(f"runner.workvm placed_refused placement_id={placement} event={event} code={refused.code}")
                    if refused.code != "not_found":
                        return UNKNOWN
                    await self._named(placement, "gone", None)
                    return "gone"
            await asyncio.sleep(self.pause)
        return UNKNOWN

    async def _named(self, placement: str, state: str, until: Any) -> None:
        """Store what the hub said of the placement at the attempt its reports name, before anybody acts on it: its end
        (`records.ended`), or what holds for the time of its disk (`records.named`). The time in the row counts only
        once a `stopped` that names it was stored by this daemon (`WorkVms.placed_heard`): a write that fails raises
        here and opens nothing."""
        db, attempt = self.workvms.deps.db, self.attempts.get(placement) or ""
        if state in OVER:
            await records.ended(db, placement)
        elif await records.named(db, placement, state, attempt, None if until is None else parse_time(until)):
            self.workvms.placed_heard.add(placement)

    async def _close(self, placement: str, event: str, reason: str, alive: asyncio.Task[None] | None = None) -> None:
        """The placement's last report, after what it left is deleted (`_clear`; `alive` keeps its lease until then);
        one the hub did not answer is kept for the next desired state (`over`), and one of an older attempt ended
        nothing: the next list is judged anew. A disk the guard kept until the hub confirmed the end goes after it."""
        self.over[placement] = (event, reason)
        self.kept.discard(placement)
        await self.workvms._step("placed_end", f"placement_id={placement}", self._clear())
        if alive is not None:
            await _stop(alive)
        state = await self._report(placement, event, reason)
        if state == STOPPED:
            self.over.pop(placement, None)
        elif state != UNKNOWN:
            self.over[placement] = None
            await self.workvms._step("placed_end", f"placement_id={placement}", self._clear())
        self.log(f"runner.workvm placed_over placement_id={placement} event={event} reason={reason} state={state}")

    async def _alive(self, placement: str) -> None:
        """Keep the lease; an answer that names an ended placement ends it here, and one that names a stopped one stops
        it, also when its session needs it again already. An unexpected failure of one report is logged, and the next
        one follows. A list with a kept disk asks at once."""
        ask = self.asks.setdefault(placement, asyncio.Event())
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(ask.wait(), self.report_seconds)
            ask.clear()
            try:
                state = await self._report(placement, "alive")
            except Exception as error:
                self._failed(placement, error)
                continue
            if state in OVER or state == STOPPED:
                self._end(placement, state)

    # -- one placement ---------------------------------------------------------------------------------------------

    async def carry(self, placement: str, order: Mapping[str, Any]) -> None:
        """One placement from its admission to its end (module docstring)."""
        stop, reason = self.stops[placement], "failed"
        alive, again = asyncio.ensure_future(self._alive(placement)), KEPT in order
        looked = again  # whether it is known what a former daemon left of a first start
        try:
            holder, cpus = self._holder(order), int(order["cpus"])
            scope = work_cap.placed_scope(order, self.workvms.deps.names_scope())
            self.owned[placement] = holder.id
            if again:
                await self._named(placement, str(order.get("state")), order[KEPT])
                vm = await self._again(placement, holder, scope, unnamed=order.get("scope") is None)
            else:
                await self._anew(placement)
                looked = True
                self.workvms.placed_within(scope, cpus)
                vm = await self.workvms.obtain(
                    holder,
                    scope=PLACED_SCOPE,
                    cpus=cpus,
                    hub_placed=True,
                    placed_as=scope,
                    placed_unnamed=order.get("scope") is None,
                    volume_later=True,
                )
                # before the hub hears of the VM: a disk the hub keeps is found again after a restart
                await records.update(self.workvms.deps.db, vm.id, placement=placement, disk_proof=records.UNSTARTED)
            self.owned[placement] = vm.id
            await self._serve(placement, order, holder, vm, closed=await self._opened(vm, holder, again=again))
        except OperationFailed as refused:
            reason = _reason(refused.code)
        except Exception as error:
            self._failed(placement, error)
        ended = stop.result() if stop.done() else None
        undecided = ended in (None, UNKNOWN) and (again or not looked or placement in self.begun)
        if ended == STOPPED or undecided:
            await self._kept(placement, alive, None if ended == STOPPED else reason, looked=looked)
            return
        self.owned.pop(placement, None)
        self.begun.discard(placement)
        await self._close(placement, "refused" if ended is None else "ended", _reason(ended or reason), alive)

    async def _anew(self, placement: str) -> None:
        """What a former daemon left of a placement that is to start for the first time goes: the hub admits no call
        before `started`. The list may be older than that daemon's `started`, so the hub is asked first, and only its
        word that the placement did not start deletes the VM. Until this returns nothing is known of a disk, so a
        failure in here ends none (`carry`, `looked`)."""
        left = await self._row(placement)
        if left is None:
            return
        if not await self._taken_up(placement):
            raise OperationFailed("workvm_unavailable")  # withdrawn: `carry` goes by that
        state = await self._report(placement, ENDING, RESTART)
        if state not in UNSTARTED:
            if state in OVER or state == STOPPED:
                self._end(placement, state)
            raise OperationFailed("workvm_unavailable")
        await records.prove(self.workvms.deps.db, left.id, records.UNSTARTED)
        await self.workvms.delete(left, reason=RESTART)
        if await self._row(placement) is not None:
            raise OperationFailed("workvm_unavailable")

    async def _kept(
        self,
        placement: str,
        alive: asyncio.Task[None] | None = None,
        refused: str | None = None,
        *,
        looked: bool = True,
    ) -> None:
        """`_keep`, then the newest attempt when the list names one its reports have not named yet: its session needs
        the VM again already, and the list that said so may have come while the disk was being kept."""
        await self._keep(placement, alive, refused, looked=looked)
        wanted = self.listed.get(placement, {})
        newer = wanted.get("state") in UNSTARTED and wanted.get(ATTEMPT) != self.attempts.get(placement)
        if placement in self.kept and newer:
            self.attempts[placement] = wanted.get(ATTEMPT)
            self.stops[placement] = asyncio.get_running_loop().create_future()
            await self.carry(placement, wanted)

    async def _keep(
        self, placement: str, alive: asyncio.Task[None] | None, refused: str | None, *, looked: bool
    ) -> None:
        """The VM of the placement stops and its disk stays (module docstring, "A stop keeps the disk"): the hub stopped
        it, or its start failed or got no answer, which `refused` reports. A disk that is gone ends the placement; a
        first start that failed before it was known whether there is one (not `looked`), and there is none, is only
        `refused`. `alive` keeps the lease until then, of a placement this daemon carried. A failure here leaves the
        disk to the next list."""
        self.kept.add(placement)  # before nothing owns the VM any more: `_clear` leaves it
        self.owned.pop(placement, None)
        self.begun.discard(placement)
        event, why = "ended", DISK_GONE
        if refused is not None and not looked:
            event, why = "refused", refused
        try:
            there = looked or await self._row(placement) is not None  # without one there is nothing to wait for
            there = there and (not await self._taken_up(placement) or await self._stop_with_disk(placement))
        except Exception as error:
            self._failed(placement, error)
            there = True
        if not there:
            await self._close(placement, event, why, alive)
            return
        if alive is not None:
            await _stop(alive)
        if refused is not None:
            state = await self._report(placement, "refused", refused)
            self.log(f"runner.workvm placed_kept placement_id={placement} reason={refused} state={state}")

    async def _stop_with_disk(self, placement: str) -> bool:
        """End the VM of the placement with its disk kept; False when it is no longer here. One that still runs or whose
        end is not confirmed is left to the next list."""
        workvms = self.workvms
        try:
            vm = await self._ended(placement)
        except OperationFailed:
            return True
        if vm is None or vm.state == "deleting":
            return False
        self._unmark(vm)
        if vm.state == "running":
            await workvms.stop(vm, reason=STOPPED)
        return True

    def _unmark(self, vm: WorkVm) -> None:
        """The stop ends what the placement's calls started in the VM: no job and no browser of theirs marks it any
        more, so the VM that runs again idles like any other (`WorkVms.placed_jobs`, `placed_browsers`)."""
        self.workvms.placed_jobs.discard(vm.id)
        self.workvms.placed_browsers.discard(vm.id)

    async def _taken_up(self, placement: str) -> bool:
        """Wait until the work VM reconciliation judged the placement's own VM, whatever other VM of the daemon before
        it still has to settle (`WorkVms.left`; None before its first round). False when the placement is stopped or
        withdrawn first: its disk is left to the next list."""
        stop, workvms = self.stops[placement], self.workvms

        def judged() -> bool:
            left = workvms.left
            return workvms.reconciled or (left is not None and all(vm.placement != placement for vm in left))

        while not judged() and not stop.done():
            await asyncio.wait({stop}, timeout=self.pause)
        return judged()

    async def _again(self, placement: str, holder: LocalSession, scope: str | None, *, unnamed: bool = False) -> WorkVm:
        """The kept disk of the placement runs again, its task volume still closed (`_opened` opens it), never without
        the organization's credit and never past the checks of its order's `scope` (`WorkVms.placed_within`: a cap that
        came while it was stopped refuses the resume, and the disk stays, `carry`), made here and last right before
        `limactl start`, after the queue and the admission (`WorkVms._boots_within`); one that is no longer here ends
        the placement (`DISK_GONE`). Its samples name the purpose of that scope from the resume on
        (`WorkVms.placed_scopes`), none for an order that names no scope (`unnamed`, `WorkVms.placed_unnamed`). A VM
        that runs before this attempt started it was not stopped - its stop failed, or a restart found it running -, so
        its jobs still run although its session counts them as lost: it stops first, and while its end is not confirmed
        the start is refused."""
        workvms = self.workvms
        if not await self._taken_up(placement):
            raise OperationFailed("workvm_unavailable")  # stopped or withdrawn: `carry` goes by that
        vm = await self._ended(placement)
        if vm is not None and vm.state == "running":
            self._unmark(vm)
            await workvms.stop(vm, reason=STOPPED)
            vm = await self._row(placement)
            if vm is not None and vm.state == "running":
                raise OperationFailed("workvm_unavailable")
        if vm is not None and vm.state == "stopped":
            workvms.check_credit(holder)
            workvms.placed_within(scope, vm.cpus)
            if scope is not None:
                workvms.placed_scopes[vm.id] = scope
            if unnamed:
                workvms.placed_unnamed.add(vm.id)
            else:
                workvms.placed_unnamed.discard(vm.id)
            disk = vm.id
            workvms.placed_resumes.add(disk)
            try:
                vm = await workvms._resume(vm, holder.id, wait=False)
            finally:
                workvms.placed_resumes.discard(disk)
        if vm is None or vm.state == "deleting":
            self._end(placement, DISK_GONE)
            raise OperationFailed("workvm_unavailable")
        return await workvms.ensure_running(vm)

    async def _opened(self, vm: WorkVm, holder: LocalSession, *, again: bool) -> int | None:
        """Open the task volume of a VM before its session hears of it; the code of the call when it did not open, for
        the session (module docstring, "A task volume that does not open is no refusal"). `again`: a resume, which
        waits `REOPEN_SECONDS` for the VM at most."""
        try:
            await self.workvms.volume_ready(vm, holder.task_id, timeout=REOPEN_SECONDS if again else CRYPT_TIMEOUT)
        except VolumeFailed as error:
            return error.returncode
        return None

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

    async def _serve(
        self, placement: str, order: Mapping[str, Any], holder: LocalSession, vm: WorkVm, *, closed: int | None
    ) -> None:
        """The obtained VM serves its placement's calls until the placement is to end (`stops`); a failure of this
        device is raised. `closed`: the code of the call that did not open its task volume (`_opened`)."""
        if self.stops[placement].done():
            return
        state = await self._report(placement, "accepted")
        if state != "accepted":
            if state == "running":  # a former daemon started it; a kept disk is left to the next list (`_left`)
                state = UNKNOWN if KEPT in order else RESTART
            self._end(placement, state)
            return
        fields = call_fields(
            placement_id=placement, session_id=holder.id, source=str(order["source"]), target=self.device
        )
        scratch = await bulkio.run(bulkio.make_scratch, self.workvms.deps.scratch, holder.task_id)
        contents: pieces.Task | None = None
        try:
            shell, spawn = self._shell(vm, holder, closed)
            held = functools.partial(self._held, vm)
            moved = functools.partial(self._moved, vm)
            if holder.task_id is not None:
                contents = await self._store().open(holder.task_id)
            self.calls.add(
                fields,
                org=holder.org_id,
                shell=shell,
                scratch=scratch,
                spawn=spawn,
                hold=held,
                now=self.workvms.deps.now,
                moved=moved,
                contents=contents,
            )
            # both before it is sent: a lost answer leaves it running at the hub, where no time of its disk counts
            if not await records.starts(self.workvms.deps.db, vm.id, self.attempts.get(placement) or ""):
                raise OperationFailed("workvm_unavailable")  # its VM went, or its placement ended, meanwhile
            self.begun.add(placement)
            state = await self._report(placement, "started")
            if state != "running":
                self._end(placement, state)
                return
            self.log(f"runner.workvm placed_started placement_id={placement} workvm_id={vm.id}")
            await self._hold(placement, vm, resumed=KEPT in order)
        finally:
            await self._leave(placement)
            if contents is not None:
                self._store().close(contents.task_id)
            await bulkio.run(bulkio.remove_scratch, scratch)

    def _store(self) -> pieces.Store:
        if self.contents is None:
            self.contents = pieces.Store(self.workvms.deps.scratch)
        return self.contents

    async def _hold(self, placement: str, vm: WorkVm, *, resumed: bool) -> None:
        """Wait until the placement, which the hub counts as running from here on (`_counted`), is to end; a VM that is
        gone ends it too, and one that was idle for its whole keep time asks for its end (`_idled`). A look at the VM's
        row that fails says nothing about the VM: it is logged, and the next interval looks again."""
        stop, db = self.stops[placement], self.workvms.deps.db
        while True:
            try:
                current = await records.get(db, vm.id)
                if current is None or current.state in ("deleting", "deleted"):
                    self._end(placement, await records.delete_reason(db, vm.id) or "failed")
                elif current.stopped_at is not None and (resumed or current.state == "running"):
                    await self._counted(vm, resumed=resumed)
                elif current.state == STOPPED and self.workvms._kept_whole(current):
                    await self._idled(placement, vm)
                resumed = False
            except Exception as error:
                self._failed(placement, error)
            if stop.done():
                return
            await asyncio.wait({stop}, timeout=self.report_seconds)

    async def _idled(self, placement: str, vm: WorkVm) -> None:
        """The VM of the running placement stands idle and stopped for the device's whole keep time: the hub is asked
        for the end, under the VM's lock, so no call starts the VM meanwhile. A call that waits for it keeps it."""
        workvms = self.workvms
        async with workvms._lock(vm.id):
            current = await records.get(workvms.deps.db, vm.id)
            used = workvms.calls[vm.id] or workvms.resuming[vm.id]
            if current is None or current.state != STOPPED or used or not workvms._kept_whole(current):
                return
            state = await self._report(placement, ENDING, "idle")
        if state in OVER or state == STOPPED:
            self._end(placement, "idle" if state == "ended" else state)

    async def _counted(self, vm: WorkVm, *, resumed: bool) -> None:
        """The hub counts the VM as running: the stop its row still names is over (module docstring, "After a
        restart"). One that stopped by itself between the boot of its resume and the hub's word (`resumed`) is an
        ordinary stopped VM of a running placement from now on."""
        workvms = self.workvms
        async with workvms._lock(vm.id):
            runs = await records.update(workvms.deps.db, vm.id, expect=("running",), stopped_at=None)
            if runs is None and resumed:
                await records.update(workvms.deps.db, vm.id, expect=(STOPPED,), stopped_at=workvms.deps.now())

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

    def _moved(self, vm: WorkVm) -> None:
        """A piece of a call's input came or one of its output went: the VM is in use, though nothing of the call runs
        in it, so no idle pass stops it while a large workspace travels. A transfer that stands still keeps no VM. Only
        in memory: the row of a stopped VM keeps its last use, and the call itself writes one (`_use`)."""
        self.workvms.last_call[vm.id] = self.workvms.deps.now()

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

    def _shell(self, vm: WorkVm, holder: LocalSession, closed: int | None = None) -> tuple[jobs.Shell, remote.Spawn]:
        """The VM's own shell for its placement's calls and the start of its long-lived processes, each a use of the VM
        (`_use`). A call that started a job marks the VM as one in which a job runs (`WorkVms.placed_jobs`), a browser's
        call as one that belongs to a browser session (`WorkVms.placed_browsers`); a process that runs keeps the VM in
        use as long as it lives (`_held`). Two kinds are answered here: `list` of a stopped VM (`_stopped`) and `crypt`
        (`_volume`). A start of a job that did not reach its ready VM `START_WITHIN` seconds after the call came
        (`jobs.CAME`: before its scratch files were opened) is refused, as one no process was started for: its source
        waits no longer and forgets it at `manager.START_SETTLED`, so it must not run after that. For the same reason
        the start itself, with its wait for a process of this device, ends within as long again. `closed` answers the
        first `crypt` (`_opened`) unless another call opened the volume meanwhile; the next one opens it anew."""
        turn = asyncio.Lock()

        async def call(
            argv: Sequence[str],
            *,
            stdin: bytes | Path | None,
            timeout: float,
            limit: int,
            out: Path | BinaryIO | None = None,
        ) -> jobs.ShellResult:
            nonlocal closed
            came, kind = jobs.CAME.get() or self.workvms.deps.now(), remote.classify(argv)
            if kind == "crypt" and closed is not None:
                code, closed = closed, None
                if vm.id not in self.workvms.volumes.opened:  # another call may have opened it since
                    return jobs.ShellResult(code, b"", False)
            if kind == "list" and await self._stopped(vm):
                return jobs.ShellResult(0, b"[]", False)
            try:
                async with self._use(vm, holder, turn) as (running, shell):
                    if kind == "crypt":
                        return await self._volume(running, holder)
                    if kind == "start" and (self.workvms.deps.now() - came).total_seconds() > START_WITHIN:
                        self.log(f"runner.workvm start_too_late workvm_id={vm.id}")
                        return jobs.ShellResult(EXIT_REFUSED, b"", False)
                    async with asyncio.timeout(START_WITHIN if kind == "start" else None):
                        result: jobs.ShellResult = await shell(argv, stdin=stdin, timeout=timeout, limit=limit, out=out)
                    if result.returncode == 0 and kind == "start":
                        self.workvms.placed_jobs.add(vm.id)
                    if result.returncode == 0 and kind.startswith("browser."):
                        self.workvms.placed_browsers.add(vm.id)
                    return result
            except VolumeFailed as error:  # the start of a stopped VM opens the volume too (`_ready`)
                if kind != "crypt":
                    raise
                return jobs.ShellResult(error.returncode, b"", False)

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
        idle pass asks for the list, and would otherwise start the VM at the moment both devices count it as unused. A
        stop in progress is waited for (the VM's lock) and settled first, as in `_ready`: the list must not wait for it
        there, where it would start the VM again."""
        async with self.workvms._lock(vm.id):
            current = await records.get(self.workvms.deps.db, vm.id)
        current = await self.workvms._settled(current)
        return current is not None and current.state == "stopped"

    async def _volume(self, running: WorkVm, holder: LocalSession) -> jobs.ShellResult:
        """The answer to a `crypt` call: the task volume opened with the key of this device's VM, never with the one
        the call brings. The source derives its key from its own VM ID, and after a reboot inside the VM that key
        would not open the volume this device made (`key_mismatch`). A volume that did not open is answered with the
        code of this device's call, so the source tells no answer of the VM from a failure it reported, as this device
        does (`VolumeFailed.silent`)."""
        try:
            await self.workvms.open_volume(running, holder.task_id)
        except VolumeFailed:
            raise  # answered by the call, like one of the VM's start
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
