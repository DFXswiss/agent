"""The device a placed `test.run` runs on (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776 section 6).

The device decides nothing (rule E-76): the hub lists the attempts it placed here in `run_placements` of the desired
state (`agent_hub.runplace.device_state`), and the reconcile step `run_placements` (`step`) carries each out in a task
of its own (`Target.carry`); an attempt the list no longer names (cancelled, lost, ended) is stopped. One attempt:

1. **Admission**: a fresh VM of scope `run` with the attempt's cores, by the same physical check as every start the hub
   placed (`WorkVms.obtain` with `hub_placed`: one check, no second ticket). A VM that does not fit now is reported
   `refused` with its reason, and the hub gives the run to another device; the session's device and its VMs are not
   touched. Else `accepted`; from here a report every `REPORT_SECONDS` keeps the attempt's lease.
   A VM whose task volume does not open is no refusal, which the hub would answer with another start nobody hears of:
   the run skips step 2 (`_unread`), starts by step 3 and ends `error` before its command, and its tail names the VM,
   this device and whether to ask again (`_closed`, `manager.volume_message`).
2. **Workspace**: over the stream `workspace` in the role `target` (on the daemon's device socket,
   `agent_runner.runplace.stream`): the order's signature is checked against the
   source's key from this runner's verified logs and the order opened with this device's key, every part opened
   in order and written to the run's scratch directory (sealed with the task's key, `bulkio.scratch_dir`), the whole
   checked against `bytes` and `sha256` (`seal.Assembler`); then `S`. An order or part that does not open or verify is
   refused (`X`) and the attempt reported `refused` - nothing ran.
   A run that asked for **model access** (ADR-2970) then gets its grant (`modelaccess`): the VM's key goes with the
   report `alive`, the sealed grant comes back in its answer, and only the VM can open it. Without one the run still
   starts by step 3 and ends `error` before its command, with the reason as its tail. An attempt whose key was bound
   before a restart of this daemon is given back (`refused`, `run_key_taken`) before its start: the new VM cannot open
   a grant for the old key, and the hub places the run again.
3. **Start, exactly once**: `started` with a fresh token; only the hub's `go: true` starts the command
   (`agent_hub.runplace.store`), and a lost answer is asked again with the same token. A `go: false` (the attempt
   ended, or the operation started under another attempt) deletes the VM without running anything.
4. **Run**: the job runs exactly as on the session's device - the workspace mirrored into `/workspace` with its files
   and execute bits, the vault items opened in the VM's turn through the platform's per-task release, the time limit,
   the output mirror, the cancel - by the same code (`TestRuns._execute_job`, `TestRuns.conclude`), so one device or two
   gives the same result. The device writes no row and no event of the run: those stay with the session's device.
5. **Result**: sealed to the source's key and signed, kept in this device's store (`runner.placed_result`) before the
   hub hears `ended`, and offered over the stream `result` until the source took it (`T`, sent only once the source
   recorded it) or the time the hub keeps it open passed (`keep_until` of its answer to `ended`, the hub's
   `RESULT_KEEP`); then the kept copy is deleted. An attempt the hub ended otherwise (cancelled, lost) or no longer
   knows gets no further offer: the hub would admit none, so the copy goes at once.

The archive of a run's result files (ADR-2488) is sealed for the source as parts right after the run and kept as one
file next to the result (`_seal_files`, `<placement>.<task>.parts` below `resultfiles.directory`: ciphertext this device
cannot open again, its key is in the sealed result); it is offered after the result and goes with its copy.

After a restart of this daemon a command that runs goes on (ADR-3021): it needs only its VM. Right before the job starts
its record is kept (`TestRuns._begin`, `runkeep.PLACED`); a daemon that stops then leaves job and VM (`_attend`) and
renews the lease once more; the next one spares the VM (`TestRuns._placed_go_on`) and follows the job to its result
with the time limit and the lifetime fixed at its start (`_take_up`, `_carry_on`). The hub notices nothing: the attempt
is `running` for it all the time, and one it ended meanwhile is stopped like every other. A daemon that stops ends its
attempts itself, while its hub client still works (`stop`, `agent_runner.runplace.shutdown`), and brings a run whose
job had ended to its sealed result within `STOP_S`. One that takes longer is cut off and goes on in the next daemon as
well: before its end was kept with the VM and its job, afterwards (`TestRuns._keep_end`) from that end. A run that was
cut off after the hub's `go` but before its job ends `error` (`start_failed`, `CUT_OFF`), also when the next daemon
finds that the job it was to follow never began. One whose VM is gone before its end was kept ends `vm_lost` with the
output kept last. Without a record an attempt the hub still lists `running` is not taken up (`follow`; the hub does not
renew the lease of a running attempt on a repeated `accepted` either), so the hub's lease ends it `lost`. A started run
is never started again; a kept result is reported `ended` again and offered until taken (`resume`), so a lost answer or
acknowledgement never makes a command run twice. A report of `ended` the hub did not confirm (it was away) is sent again
before every offer of the result (`_offer`).
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.identity import ensure_private_dir
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import modelaccess, seal, stream
from agent_runner.runplace.source import STORED_SECONDS, Keys, _measure
from agent_runner.sessions.records import LocalSession
from agent_runner.workvm import lifetime, resultfiles

REPORT = "/v1/device/run-placements/report"
REPORT_SECONDS = 30.0
"""Seconds between two `alive` reports (the hub's lease is three of them, `agent_hub.runplace.store.ATTEMPT_LEASE`)."""
REPORT_TRIES = 10
"""Tries of one report `alive`, `refused` or `ended` to a hub that is away before the target treats the answer as
unknown (a transport retry of ADR-820 section 3, two seconds apart): `alive` only renews a lease, `refused` follows a
decision the target already made, and an unanswered `ended` is sent again before every offer of the result. The
reports that decide whether an attempt goes on, `accepted` and `started` (`UNTIL_ANSWERED`), are asked until the hub
answers, so the hub's lease decides when an attempt ends, never this count (rule E-76)."""
UNTIL_ANSWERED = frozenset({"accepted", "started"})
"""The reports asked again until the hub answers (`REPORT_TRIES`)."""
FEATURE = "run.placed"
LAST_SIGN_S = 2.0
"""How long a daemon that stops tries to renew the lease of a run it leaves to the next one (one try)."""
STOP_S = 3.0
"""How long a daemon that stops waits for its attempts (`Target.stop`): the lease's last renewal and the end of a run
whose job had ended. The rest of the shutdown hooks' time (`lifecycle.SUPERVISOR_STOP_S`, `supervisor.HOOK_SHARE`)
stays for the outbox."""
CUT_OFF = (
    "The device this test run was placed on restarted its runner while it set the run up, so there is no result of the"
    " command: request this run again."
)
"""The tail of a run the restart cut off between the hub's `go` and the start of its job."""


@dataclass(frozen=True)
class Kept:
    """A run's sealed result as this device keeps it (`runner.placed_result`) and offers it."""

    sealed: bytes
    sig: str
    outcome: str


@dataclass
class Target:
    """The placed side (module docstring). Production wiring: `agent_runner.runplace.wiring.target_for`."""

    device: str
    runs: Any
    """The daemon's `TestRuns` (its work VMs, its job helper, `conclude`)."""
    post: Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
    client: Any
    peer_keys: Callable[[str, str], Keys | None]
    """`peer_keys(device, org)`: the peer's keys from this runner's verified logs, an own device's only from the log of
    the run's organization `org` (`agent_runner.runplace.wiring`)."""
    kem: Any
    signing: Any
    scratch: Path
    log: Callable[[str], None]
    vault_context: Any = None
    connect: stream.Connect | None = None
    """Another way to open a phase's end (tests); the channel's own by default."""
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    """The wait between two asks for the model access of a run (`_model_access`)."""
    report_seconds: float = REPORT_SECONDS
    pause: float = 1.0
    """Seconds between two looks of a waiting step (a broken stream joined again, the cancel watch)."""
    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    stops: dict[str, str] = field(default_factory=dict)
    carried: set[str] = field(default_factory=set)
    """The attempts whose carry ended under this daemon and the hub still lists (`follow`): each is carried once."""
    kept: set[str] = field(default_factory=set)
    """The attempts whose sealed result this device keeps (`runner.placed_result`): never carried out again."""
    own: set[str] = field(default_factory=set)
    """The attempts whose sealed result this daemon kept itself until `resume` was over, also once it was taken: their
    own tasks offer them, so `resume` never does, however old the list it read is. Nobody asks for them afterwards."""
    before: set[str] = field(default_factory=set)
    """The attempts whose sealed result the daemon before this one kept (`resume`), also once it was taken: `kept` no
    longer names one the source took before `_take_up` looked."""
    resumed: asyncio.Future[None] | None = None
    taking: asyncio.Future[None] | None = None
    """The one task that takes up the runs of the daemon before this one (`_take_up`)."""
    sweeping: asyncio.Future[None] | None = None
    """The one task that removes the result files the daemon before this one left (`_sweep`)."""
    left: set[str] = field(default_factory=set)
    """The attempts this daemon stopped with a record of their job: their VM is the next daemon's."""
    stopped: bool = False
    """The daemon stops (`stop`): no attempt is taken up any more."""

    def __post_init__(self) -> None:
        self.runs.held.placed = self.works_on

    def works_on(self, placement: str) -> bool:
        """Whether the files and the result of the attempt are still a task's of this daemon, or the next daemon's
        (`runremains`)."""
        task = self.tasks.get(placement)
        return (task is not None and not task.done()) or placement in self.left

    # -- the reconcile pass --------------------------------------------------------------------------------------

    async def stop(self) -> None:
        """The daemon stops (module docstring): leave every attempt to the next one, or bring it to its result, within
        `STOP_S`. What is not done by then ends with the daemon's other tasks (`lifecycle`)."""
        self.stopped = True
        started = (*self.tasks.values(), self.taking, self.resumed, self.sweeping)
        going = {task for task in started if task and not task.done()}
        for task in going:
            task.cancel()
        if going and (late := (await asyncio.wait(going, timeout=STOP_S))[1]):
            self.log(f"runner.runplace stop_cut attempts={len(late)}")

    def follow(self, orders: Sequence[Mapping[str, Any]]) -> None:
        """Start a task for every attempt the hub newly lists, stop every one it no longer lists; the first pass of the
        daemon also offers the results it kept before a restart (`resume`) and takes up the runs whose job goes on
        (`_take_up`). An attempt listed `running` that this daemon does not carry has neither: it is never started
        again, and the hub's lease ends it `lost` (module docstring, step 3). An attempt this daemon carried to its end
        is never carried again while the hub still lists it (`carried`): a carry that failed after the hub's `go`, or a
        setup the lifetime cut after the start already counted, is left to the hub's lease, never taken up again with a
        new VM. A daemon that stops follows nothing any more."""
        if self.stopped:
            return
        if self.resumed is None:
            self.resumed = asyncio.ensure_future(self.resume())
        if self.taking is None:
            self.taking = asyncio.ensure_future(self._take_up(self.resumed))
        self.carried &= {str(order["placement_id"]) for order in orders}  # the hub no longer lists the others
        listed = {
            str(order["placement_id"]): order
            for order in orders
            if str(order["placement_id"]) not in self.kept
            and (order.get("state") != "running" or str(order["placement_id"]) in self.tasks)
        }
        for placement, task in list(self.tasks.items()):
            if task.done():
                self.tasks.pop(placement)
                self.carried.add(placement)
            elif placement not in listed:
                self.stops[placement] = "withdrawn"
        for placement, order in listed.items():
            if placement not in self.tasks and placement not in self.stops and placement not in self.carried:
                self.tasks[placement] = asyncio.ensure_future(self.carry(order))

    async def _take_up(self, resumed: asyncio.Future[None]) -> None:
        """Carry on the runs whose job outlived the restart (`TestRuns.placed_here`), once the kept results of the
        daemon before this one are known: each as soon as it is found (`placed_news`), never only after the other
        attempts or the device's own runs were judged (`placed_known`, `settled`): that may take longer than a lease.
        One the hub does not list any more is stopped by the next `follow`; of one whose sealed result is kept only the
        record is left, which goes."""
        await asyncio.wait({resumed})
        left: dict[str, Any] = {}
        known = False
        while not known:
            await self.runs.placed_news.wait()
            self.runs.placed_news.clear()
            known = self.runs.placed_known.is_set()
            found = dict(self.runs.placed_here)
            self.runs.placed_here.clear()
            self.runs.carrying |= found.keys()  # a repeated look (`TestRuns.reconcile`) never finds them again
            for placement, here in found.items():
                if placement in self.before:
                    left[placement] = here
                    continue
                self.runs.held.vms[placement] = here.vm.id  # no longer held as one of `placed_here`
                work = self._guarded(placement, here.task_id, self._carry_on(placement, here))
                self.tasks[placement] = asyncio.ensure_future(work)
        self.sweeping = asyncio.ensure_future(self._sweep())
        for placement, here in left.items():
            await self._forget(here.task_id, placement)

    async def _sweep(self) -> None:
        """Remove the result files of attempts this device neither keeps a result of nor carries, in a task of its own:
        no lease waits for the disk. Every attempt of the daemon before this one is known by then (`_take_up`), and a
        new one is in `tasks` before it writes a file."""

        def needed(placement: str) -> bool:
            return placement in self.tasks or placement in self.kept

        try:
            await bulkio.run(_sweep_parts, resultfiles.directory(self.scratch), needed)
        except OSError as error:  # files nobody asks for: the next start tries again
            self.log(f"runner.runplace files_left error={type(error).__name__}")

    # -- one attempt ---------------------------------------------------------------------------------------------

    async def _report(self, placement: str, event: str, **extra: Any) -> Mapping[str, Any]:
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415

        body = {"placement_id": placement, "event": event, **{k: v for k, v in extra.items() if v is not None}}
        tries = 0
        while event in UNTIL_ANSWERED or tries < REPORT_TRIES:  # the hub's answer decides, not this count
            if tries and placement in self.stops:
                # the hub's desired state no longer lists the attempt (`follow`): nothing started without a `go`, so
                # the target stops asking and frees its VM
                return {"state": "withdrawn", "go": False}
            tries += 1
            try:
                return await self.post(REPORT, body)
            except HubTransportError:
                await asyncio.sleep(2.0)
            except HubRefusal as refused:
                if refused.status == 429 or refused.status >= 500:
                    await asyncio.sleep(2.0)
                    continue
                if "run_key" in body and refused.code == "id_conflict":  # the attempt lives, bound to another key
                    return {"state": modelaccess.KEY_TAKEN, "go": False}
                return {"state": "gone", "go": False}
        return {"state": "unknown", "go": False}

    def _holder(self, order: Mapping[str, Any]) -> LocalSession:
        """The run's session as this device bills its VM (the hub's order names it; it does not run here)."""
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
            created_at=self.runs.store.now(),
            ready_at=None,
            ended_at=None,
        )

    async def carry(self, order: Mapping[str, Any]) -> None:
        await self._guarded(str(order["placement_id"]), str(order["task_id"]), self._carry(order))

    async def _guarded(self, placement: str, task_id: str, work: Awaitable[None]) -> None:
        """`work` of an attempt: its failure is logged and its record goes, but not when the daemon stops: a record that
        is still there is the next one's."""
        try:
            await work
        except Exception as error:
            self.log(f"runner.runplace target_failed placement_id={placement} error={type(error).__name__}")
        finally:
            self.stops.pop(placement, None)
        self.runs.held.release(placement)  # not reached when the daemon stops: the VM may be the next one's
        await self._forget(task_id, placement)

    async def _forget(self, task_id: str, placement: str) -> None:
        if self.runs.keep is not None:
            await self.runs.keep.forget(task_id, placement)

    async def _carry(self, order: Mapping[str, Any]) -> None:
        placement = str(order["placement_id"])
        try:  # the run VM's lifetime (ADR-1849) is this device's, which holds the VM: read once, before the VM
            policy = self.runs.workvms.run_lifetime()
        except lifetime.PolicyMissing:  # never a bound of the device's own (rule E-76): nothing ran, the hub goes on
            self.log(f"runner.runplace refused placement_id={placement} cause=decision_missing")
            await self._report(placement, "refused", reason="decision_missing")
            return
        await self._carry_with(order, policy)

    def _life(self, policy: lifetime.Policy | None, vm: Any) -> lifetime.Lifetime | None:
        """The VM's lifetime from its allocation on this device (`lifetime.lifetime_for`, as `TestRuns._run`)."""
        got = self.runs.clock()
        return lifetime.lifetime_for(policy, self.runs.workvms.allocated_at(vm.id), now=got, wall=self.runs.store.now())

    async def _carry_with(self, order: Mapping[str, Any], policy: lifetime.Policy | None) -> None:
        placement = str(order["placement_id"])
        holder = self._holder(order)
        begun = self.clock()
        # the lease is reported from the start, also while the VM starts (a cold start may take longer than a lease)
        alive = asyncio.ensure_future(self._alive(placement))
        try:
            vm = await self.runs.held.obtain(
                placement,
                self.runs.workvms,
                self.runs.store.now(),
                holder,
                cpus=int(order["cpus"]),
                hub_placed=True,
                volume_later=True,
            )
        except OperationFailed as refused:
            await _stop(alive)
            await self._report(placement, "refused", reason=_reason(refused.code))
            return
        except BaseException:
            await _stop(alive)
            raise
        life = self._life(policy, vm)
        deleted = False
        try:
            try:
                closed = await self._closed(vm, holder)
                ready_ms = int((self.clock() - begun) * 1000)
                async with self.runs.held.scratch_dir(self.runs.workvms.deps.scratch, holder.task_id) as scratch:
                    exported = scratch / "export.tar"
                    cut, ready = await self._before_job(vm, placement, order, exported, life, closed=closed)
                    if cut:  # the lifetime ended setup: the VM goes first, the hub hears of it after (ADR-1849)
                        deleted = True
                        await self.runs.workvms.delete(vm, reason="run_ended")
                        await self._report(placement, "refused", reason=lifetime.REASON)
                        return
                    if ready is None:
                        return
                    received, access = ready
                    kept = await self._run(
                        vm,
                        holder,
                        order,
                        received,
                        exported=exported,
                        ready_ms=ready_ms,
                        life=life,
                        access=access,
                        closed=closed,
                    )
                    deleted = True
            finally:
                await _stop(alive)
            await self._hand_on(placement, kept)
        finally:
            if not deleted and placement not in self.left:
                await self.runs.workvms.delete(vm, reason="run_ended")

    async def _closed(self, vm: Any, holder: LocalSession) -> str | None:
        """Open the task volume of the run's VM; what the run's tail says when it did not open: the VM, this device by
        its ID, as the session's device knows it, and whether to ask again (module docstring, step 1)."""
        from agent_runner.workvm.manager import VolumeFailed, volume_message  # noqa: PLC0415

        try:
            await self.runs.workvms.open_volume(vm, holder.task_id)
        except VolumeFailed as error:
            return volume_message(VolumeFailed(error.returncode, f"the test VM {vm.id} on the device {self.device}"))
        return None

    async def _carry_on(self, placement: str, here: Any) -> None:
        """Go on with an attempt whose job outlived the restart (`TestRuns.PlacedHere`): its whole output is mirrored
        again, then it ends like every other. With a record this daemon cannot read, or without a scratch directory, its
        VM goes, and the hub's lease ends the attempt. A daemon that stops before it follows the job leaves the attempt
        to the next one as it found it."""
        runs, vm, begun = self.runs, here.vm, here.begun
        attended = False  # from then on `_attend` decides what becomes of the VM
        try:
            async with runs.held.scratch_dir(runs.workvms.deps.scratch, here.task_id) as scratch:
                try:
                    order = dict(begun["order"])
                    run = self._run_of(order, begun["job"], str(begun["run_id"]))
                    active = self._active(order, run.run_id)
                    taken = runs._taken_up(run, begun, scratch)
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    self.log(f"runner.runplace record_unreadable placement_id={placement} error={type(error).__name__}")
                    return
                alive = asyncio.ensure_future(self._alive(placement, at_once=True))
                try:
                    attended = True
                    work = self._rest(vm, run, active, taken)
                    kept = await self._attend(vm, order, run, active, taken.outcome, life=taken.life, work=work)
                finally:
                    await _stop(alive)
        except asyncio.CancelledError:
            if not attended:
                self.left.add(placement)
            raise
        finally:
            if not attended and placement not in self.left:
                await runs.workvms.delete(vm, reason="run_ended")
        await self._hand_on(placement, kept)

    async def _rest(self, vm: Any, run: Any, active: Any, taken: Any) -> None:
        """The rest of a job taken up. One the VM does not know and that never gave an answer or output was cut off
        between its record and its start (`TestRuns._execute_job`): the command never began."""
        await self.runs._rest(vm, run, active, taken)
        outcome = taken.outcome
        unknown = outcome.reason == "vm_lost" and not outcome.silent
        if unknown and outcome.duration_ms == 0 and outcome.saved is None and outcome.ended is None:
            _cut_off(outcome)

    async def _hand_on(self, placement: str, kept: Kept | None) -> None:
        """Report the end of the run and offer its result (module docstring, step 5); None: none could be sealed."""
        self.runs.held.release(placement)  # its VM is over, the offer may take as long as the hub keeps it open
        if kept is None:
            await self._report(placement, "ended", outcome="error")
            await self._drop(placement)
            return
        ended = await self._report(placement, "ended", outcome=kept.outcome)
        await self._offer(placement, kept.sealed, kept.sig, outcome=kept.outcome, answer=ended)

    async def _before_job(
        self,
        vm: Any,
        placement: str,
        order: Mapping[str, Any],
        exported: Path,
        life: lifetime.Lifetime | None,
        *,
        closed: str | None = None,
    ) -> tuple[bool, tuple[Mapping[str, object], modelaccess.Access | str | None] | None]:
        """`accepted`, the workspace, the model access and `started` (module docstring, steps 1 to 3): `(False, (the
        opened order, its model access))` once the hub gave `go`, `(False, None)` when it did not. With the
        hub's lifetime (ADR-1849) the whole phase is setup and ends by `work_until`, as the session's own device ends
        its setup (`TestRuns._run`): a transfer that hangs or a hub that does not answer never keeps the VM beyond it -
        `(True, None)`, and the caller deletes the VM before it gives the attempt up `lifetime` (a report the hub
        records as a refusal, or answers as gone when the start already counted, which its lease then ends): no report
        to a hub that is away holds the VM. A run whose VM stays `closed` (`_closed`) takes neither the order nor
        the workspace (`_unread`) and asks for no model access: it needs none of them, and a transfer that is refused or
        breaks until its time is up would make the hub start the run on another device, where nobody would hear of the
        volume. The source's offer stays unpaired, and its next ask finds the run ended."""

        async def steps() -> tuple[Mapping[str, object], modelaccess.Access | str | None] | None:
            accepted = await self._report(placement, "accepted")
            if accepted.get("state") != "accepted":  # ended, refused, lost - or running under an earlier daemon
                return None
            received = await self._receive(order, exported) if closed is None else _unread(order)
            if received is None:
                await self._report(placement, "refused", reason="transfer_refused")
                return None
            try:
                asks = closed is None and bool(received.get("model"))
                access = await self._model_access(vm, placement) if asks else None
            except modelaccess.KeyTaken:  # given back before `started`, so the operation keeps its one start
                self.log(f"runner.runplace refused placement_id={placement} cause={modelaccess.KEY_TAKEN}")
                await self._report(placement, "refused", reason=modelaccess.KEY_TAKEN)
                return None
            started = await self._report(placement, "started", token=secrets.token_hex(16))
            if not started.get("go"):
                self.log(f"runner.runplace not_started placement_id={placement} state={started.get('state')}")
                return None
            return received, access

        if life is None:
            return False, await steps()
        done, found = await lifetime.bounded(steps(), life.work_until, self.runs.clock, self.runs.tick)
        if done:
            return False, found
        self.log(f"runner.runplace lifetime_reached placement_id={placement} phase=setup")
        return True, None

    async def _model_access(self, vm: Any, placement: str) -> modelaccess.Access | str:
        """The sealed grant of a run that asked for model access, or the sentence why there is none (`modelaccess`)."""

        async def report(run_key: str) -> Mapping[str, Any]:
            return await self._report(placement, "alive", run_key=run_key)

        shell = self.runs.workvms.deps.shell_for(vm)
        found = await modelaccess.obtain(placement, shell, report, clock=self.clock, sleep=self.sleep)
        state = "granted" if isinstance(found, modelaccess.Access) else "missing"
        self.log(f"runner.runplace model_access placement_id={placement} state={state}")
        return found

    def _fields(self, order: Mapping[str, Any]) -> dict[str, object]:
        return seal.placement_fields(
            placement_id=str(order["placement_id"]),
            operation_id=str(order["operation_id"]),
            session_id=str(order["session_id"]),
            source=str(order["source"]),
            target=self.device,
        )

    async def _alive(self, placement: str, *, at_once: bool = False) -> None:
        """Renew the attempt's lease; `at_once`: the restart used up part of it."""
        while True:
            if not at_once:
                await asyncio.sleep(self.report_seconds)
            at_once = False
            answer = await self._report(placement, "alive")
            if answer.get("state") in ("cancelled", "lost", "ended", "refused", "gone"):
                self.stops[placement] = str(answer.get("state"))

    async def _receive(self, order: Mapping[str, Any], exported: Path) -> dict[str, object] | None:
        """The order and the whole workspace over `workspace` (module docstring, step 2); None when it was refused.
        A broken stream is joined again while the attempt lives: the hub ends it once its transfer window passed (the
        lease report then stops it, `stops`), or the hub's run VM lifetime ends setup (`_before_job`), so no time of
        this device's own decides how long it waits (rule E-76)."""
        placement, source = str(order["placement_id"]), str(order["source"])
        fields = self._fields(order)
        keys = self.peer_keys(source, str(order.get("org_id") or ""))
        if keys is None:
            return None
        while placement not in self.stops:
            try:
                async with stream.opened(self.client, placement, "workspace", "target", connect=self.connect) as sock:
                    kind, body = await stream.receive(sock, stream.PAIR_SECONDS)
                    if kind != stream.ORDER:
                        raise stream.StreamBroken("record_invalid")
                    sealed, sig = stream.sealed_body(body)
                    try:
                        seal.verify_order(keys.sig, fields, sealed, sig)
                        opened = seal.open_order(self.kem, fields, sealed)
                    except CryptoError as refused:
                        await sock.send(stream.REFUSED + refused.code.encode())
                        self.log(f"runner.runplace order_refused placement_id={placement} code={refused.code}")
                        return None
                    if str(opened.get("task_id")) != str(order["task_id"]) or opened.get("cpus") != order["cpus"]:
                        # the source signed another task or size than the hub's order bills here: nothing runs
                        await sock.send(stream.REFUSED + b"order_mismatch")
                        self.log(f"runner.runplace order_refused placement_id={placement} code=order_mismatch")
                        return None
                    if not await self._parts(sock, opened, fields, exported):
                        return None
                    await sock.send(stream.STORED)
                    return opened
            except stream.StreamBroken as broken:
                self.log(f"runner.runplace receive_broken placement_id={placement} cause={broken}")
                await asyncio.sleep(self.pause)
        return None

    async def _parts(
        self, sock: stream.Socket, opened: Mapping[str, object], fields: Mapping[str, object], exported: Path
    ) -> bool:
        workspace = opened["workspace"]
        assert isinstance(workspace, dict)
        assembler = seal.Assembler(b64u_decode(opened["key"]), fields, workspace)
        with sealfile.open_write(exported) as sink:
            while True:
                kind, body = await stream.receive(sock, stream.PAIR_SECONDS)
                if kind == stream.DONE:
                    break
                if kind != stream.PART:
                    raise stream.StreamBroken("record_invalid")
                index, part = stream.part_body(body)
                try:
                    piece = assembler.add(index, part)
                except CryptoError as refused:
                    await sock.send(stream.REFUSED + refused.code.encode())
                    return False
                await bulkio.run(sink.write, piece)
        try:
            assembler.done()
        except CryptoError as refused:
            await sock.send(stream.REFUSED + refused.code.encode())
            return False
        return True

    async def _run(
        self,
        vm: Any,
        holder: LocalSession,
        order: Mapping[str, Any],
        opened: Mapping[str, object],
        *,
        exported: Path,
        ready_ms: int,
        life: lifetime.Lifetime | None = None,
        access: modelaccess.Access | str | None = None,
        closed: str | None = None,
    ) -> Kept | None:
        """The job as on the session's device (module docstring, step 4) and its sealed result (`_attend`). `closed`:
        why its VM can run none (`_closed`)."""
        from agent_runner.workvm.testrun import Files, Items, Outcome, Spool, _draft, new_run_id  # noqa: PLC0415

        placement = str(order["placement_id"])
        runs = self.runs
        job = {
            "kind": str(opened["kind"]),
            "command": str(opened["command"]),
            "cwd": str(opened["cwd"]),
            "cpus": int(str(opened["cpus"])),
            "timeout": int(str(opened["timeout_seconds"])),
            "started_at": runs.store.now().isoformat(),
        }
        run = self._run_of(order, job, new_run_id())
        run.ready_ms = ready_ms
        run.files = Files(ask=resultfiles.ask_of(_mapping(opened.get("files"))), scratch=exported.parent)
        run.draft = {
            **_draft((placement,), ready_ms, life, run.files),
            "order": dict(order),
            "job": job,
            "workvm_id": vm.id,
        }
        active = self._active(order, run.run_id)
        outcome = Outcome(spool=Spool(exported.parent / "output", runs.spool_keep))
        vault = list(opened["vault"]) if isinstance(opened["vault"], list) else []
        work: Awaitable[None]
        if closed is not None:
            work = _unopened(outcome, closed)
        else:
            work = runs._execute_job(
                vm,
                holder,
                run=run,
                active=active,
                exported=exported,
                outcome=outcome,
                vault=Items(self.vault_context, vault),
                life=life,
                relay=access.spec() if isinstance(access, modelaccess.Access) else access,
            )
        return await self._attend(vm, order, run, active, outcome, life=life, work=work)

    def _run_of(self, order: Mapping[str, Any], job: Mapping[str, Any], run_id: str) -> Any:
        """The run of an attempt as this device's `TestRuns` follows it; `job` is what its record keeps of it."""
        from agent_runner.workvm.manager import Identity  # noqa: PLC0415
        from agent_runner.workvm.testrun import Run  # noqa: PLC0415

        return Run(
            run_id=run_id,
            operation_id=str(order["operation_id"]),
            identity=Identity(
                str(order["org_id"]), str(order["wg_id"]), str(order["task_id"]), str(order["session_id"])
            ),
            kind=job["kind"],
            command=job["command"],
            cwd=job["cwd"],
            cpus=job["cpus"],
            timeout=job["timeout"],
            started_at=datetime.fromisoformat(job["started_at"]),
            ready_ms=0,
            attempt=str(order["placement_id"]),
        )

    def _active(self, order: Mapping[str, Any], run_id: str) -> Any:
        from agent_runner.workvm.testrun import Active  # noqa: PLC0415

        return Active(
            run_id=run_id,
            key=(str(order["placement_id"]),),
            session_id=str(order["session_id"]),
            task_id=str(order["task_id"]),
            org_id=str(order["org_id"]),
            result=asyncio.get_running_loop().create_future(),
        )

    async def _attend(
        self,
        vm: Any,
        order: Mapping[str, Any],
        run: Any,
        active: Any,
        outcome: Any,
        *,
        life: lifetime.Lifetime | None,
        work: Awaitable[None],
    ) -> Kept | None:
        """Follow the run's `work` to its end and settle the run. With the hub's lifetime (ADR-1849) this device ends
        setup and job by `work_until` and finalizes within its window, as the session's own device does
        (`TestRuns._run`): the deadline counts from the VM's allocation here, so the transfer of the workspace counts as
        setup. A daemon that stops while the job goes on leaves it to the next one (module docstring); one that stops
        later or earlier settles the run first, so the next one only offers its result, and leaves it as well when that
        is cut off."""
        try:
            return await self._to_result(vm, order, run, active, outcome, life=life, work=work)
        except asyncio.CancelledError:
            if run.begun is not None:
                self.left.add(str(order["placement_id"]))
            raise

    async def _to_result(
        self,
        vm: Any,
        order: Mapping[str, Any],
        run: Any,
        active: Any,
        outcome: Any,
        *,
        life: lifetime.Lifetime | None,
        work: Awaitable[None],
    ) -> Kept | None:
        """`_attend` up to the kept result."""
        from agent_runner.workvm.testrun import _to_end  # noqa: PLC0415

        placement = str(order["placement_id"])
        watch = asyncio.ensure_future(_watch(self.stops, placement, active, self.pause))
        try:
            if life is None:
                await work
            else:  # the host ends setup and job by `work_until`, whatever the guest does (ADR-1849)
                done, _ = await lifetime.bounded(work, life.work_until, self.runs.clock, self.runs.tick)
                if not done:
                    self.log(f"runner.runplace lifetime_reached placement_id={placement}")
                    if outcome.state is None:
                        outcome.end("timed_out", reason=lifetime.REASON)
                        outcome.unanswered = True  # the guest may be stuck: its timeline is not asked for
        except asyncio.CancelledError:
            if outcome.state is None and run.begun is not None:
                self.log(f"runner.runplace left_running placement_id={placement} workvm_id={vm.id}")
                await _to_end(asyncio.gather(self._last_sign(placement), self.runs._last_checkpoint(run, outcome)))
                raise
            if outcome.state is None and outcome.job_id is None:
                _cut_off(outcome)
            await _to_end(self._settle(vm, order, run, outcome, life))
            raise
        except BaseException:
            await _to_end(self.runs.conclude(vm, run, outcome, life))
            raise
        finally:
            watch.cancel()
        return await _to_end(self._settle(vm, order, run, outcome, life))

    async def _last_sign(self, placement: str) -> None:
        """Renew the lease once more, so all of it is there for the restart."""
        with contextlib.suppress(Exception):  # the hub may be away: what is left of the lease counts then
            await asyncio.wait_for(self.post(REPORT, {"placement_id": placement, "event": "alive"}), LAST_SIGN_S)

    async def _settle(
        self, vm: Any, order: Mapping[str, Any], run: Any, outcome: Any, life: lifetime.Lifetime | None
    ) -> Kept | None:
        """The run's result, its VM gone (`TestRuns.conclude`), sealed and kept with its files; then its record goes."""
        result = dict(await self.runs.conclude(vm, run, outcome, life))
        result.pop("run_id", None)
        self.log(f"runner.runplace ran placement_id={order['placement_id']} state={result['state']}")
        if run.files.ask is not None:
            await self._seal_files(order, run.files.archive, result)
        kept = await self._sealed(order, result)
        if kept is not None:
            await self._forget(str(order["task_id"]), str(order["placement_id"]))
        return kept

    async def _sealed(self, order: Mapping[str, Any], result: Mapping[str, Any]) -> Kept | None:
        """Seal the result to the source and keep it; None when the source's keys cannot be verified."""
        fields = self._fields(order)
        keys = self.peer_keys(str(order["source"]), str(order.get("org_id") or ""))
        if keys is None:
            self.log(f"runner.runplace source_unverified placement_id={order['placement_id']}")
            return None
        sealed = seal.seal_result(keys.kem, fields, result)
        kept = Kept(sealed, seal.sign_result(self.signing, fields, sealed), str(result["state"]))
        # kept before the hub hears of the end: a restart from here on offers it again and never runs anything
        await self._keep(order, kept.sealed, kept.sig, kept.outcome)
        return kept

    async def _seal_files(self, order: Mapping[str, Any], archive: Path, result: dict[str, Any]) -> None:
        """Seal the run's archive of result files for the source (module docstring); its key and descriptor go into
        the sealed result, nothing when there is no archive or it could not be kept (the source says so)."""
        placement = str(order["placement_id"])
        out = resultfiles.directory(self.scratch) / f"{placement}.{order['task_id']}.parts"
        try:
            result["files_transfer"] = await bulkio.run(_seal_parts, archive, out, self._fields(order))
        except (CryptoError, OSError) as error:
            self.log(f"runner.runplace files_failed placement_id={placement} error={type(error).__name__}")

    async def _send_files(self, sock: stream.Socket, placement: str) -> bool:
        """Offer the kept parts after the result; False for a run without result files. Parts this device cannot read
        end there: the source finds the archive not whole, drops it and keeps the result."""
        found = await bulkio.run(_parts_of, resultfiles.directory(self.scratch), placement)
        for path in found:
            index = 0
            while part := await self._part(path, index, placement):
                await sock.send(stream.part_record(index, part))
                index += 1
            await sock.send(stream.DONE)
        return bool(found)

    async def _part(self, path: Path, index: int, placement: str) -> bytes:
        """The sealed part `index` of the kept file, empty after the last one or when it cannot be read."""
        try:
            return await bulkio.run(_read_part, path, index)
        except OSError as error:
            self.log(f"runner.runplace files_failed placement_id={placement} error={type(error).__name__}")
            return b""

    async def _keep(self, order: Mapping[str, Any], sealed: bytes, sig: str, outcome: str) -> None:
        placement = str(order["placement_id"])
        self.kept.add(placement)
        if self.resumed is None or not self.resumed.done():
            self.own.add(placement)
        async with self.runs.store.db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.placed_result (placement_id, operation_id, session_id, source, sealed, sig,"
                " outcome, kept_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (placement_id) DO NOTHING",
                (
                    placement,
                    str(order["operation_id"]),
                    str(order["session_id"]),
                    str(order["source"]),
                    sealed,
                    sig,
                    outcome,
                    self.runs.store.now(),
                ),
            )

    async def _note_until(self, placement: str, keep_until: datetime) -> None:
        """Keep the hub's time with the result, for the next daemon. A store that does not answer never ends the offer:
        without the time the next one asks the hub for it (`resume`)."""
        try:
            await self._until(placement, keep_until)
        except Exception as error:
            self.log(f"runner.runplace time_unkept placement_id={placement} error={type(error).__name__}")

    async def _until(self, placement: str, keep_until: datetime) -> None:
        async with self.runs.store.db.connection() as conn:
            await conn.execute(
                "UPDATE runner.placed_result SET keep_until = %s WHERE placement_id = %s", (keep_until, placement)
            )

    async def _drop(self, placement: str) -> None:
        """Delete the kept result and its files. Its time is over first, before the disk is asked for anything: from
        then on it is never offered again, not after a restart either. A record a restart left of its run goes next:
        without the result it would look like a run to go on with (`_take_up`). While that record cannot be removed the
        result stays, and the next start tries again (`resume`)."""
        await self._until(placement, self.runs.store.now())
        if self.runs.keep is not None and not await self.runs.keep.retire(placement):
            self.log(f"runner.runplace record_left placement_id={placement}")
            self.kept.discard(placement)
            return
        async with self.runs.store.db.connection() as conn:
            await conn.execute("DELETE FROM runner.placed_result WHERE placement_id = %s", (placement,))
        await bulkio.run(_remove_parts, resultfiles.directory(self.scratch), placement)
        self.kept.discard(placement)

    async def resume(self) -> None:
        """After a start of the daemon: every kept result whose time the hub gave has not passed (or that the hub has
        not answered yet) is reported `ended` again (the report may have been lost) and offered until taken; one whose
        time passed is deleted (module docstring, step 5), beside the runs `_take_up` goes on with: their lease does not
        wait for that. While the kept results cannot be read it asks again: until they are known no run is taken up,
        since one whose result is kept would be settled a second time."""
        rows: list[Any] | None = None
        while rows is None:
            try:
                rows = await self._kept_results()
            except Exception as error:
                self.log(f"runner.runplace results_unread error={type(error).__name__}")
                await asyncio.sleep(self.pause)
        for placement, sealed, sig, outcome, passed in rows:
            if placement in self.own:  # a run of this daemon ended while they were read: its task offers it, or did
                continue
            self.kept.add(placement)
            self.before.add(placement)
            work = self._drop(placement) if passed else self._resumed(placement, bytes(sealed), sig, outcome)
            self.tasks[placement] = asyncio.ensure_future(work)
        self.own.clear()

    async def _kept_results(self) -> list[Any]:
        """The kept results of `resume`: placement, sealed result, signature, outcome, whether its time passed."""
        async with self.runs.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT placement_id::text, sealed, sig, outcome, coalesce(keep_until <= %s, false)"
                " FROM runner.placed_result ORDER BY kept_at",
                (self.runs.store.now(),),
            )
            return list(await cursor.fetchall())

    async def _resumed(self, placement: str, sealed: bytes, sig: str, outcome: str) -> None:
        ended = await self._report(placement, "ended", outcome=outcome)
        await self._offer(placement, sealed, sig, outcome=outcome, answer=ended)

    async def _offer(self, placement: str, sealed: bytes, sig: str, *, outcome: str, answer: Mapping[str, Any]) -> None:
        """Offer the sealed result over `result` until the source took it (module docstring, step 5); the kept copy
        goes once taken, once the time the hub keeps it open passed (`keep_until` of its answer to `ended`), or once the
        hub ended the attempt otherwise. While the hub has not answered `ended` (it was away), the report is sent again
        before each offer, so a hub that comes back learns the end, gives the time and the source its result."""
        keep_until: datetime | None = None
        while True:
            state = answer.get("state")
            if state in _GIVEN_UP:
                # the hub admits no result of an attempt it ended otherwise or no longer knows: no further offer
                self.log(f"runner.runplace result_dropped placement_id={placement} state={state}")
                await asyncio.shield(asyncio.ensure_future(self._drop(placement)))
                return
            if state == "ended" and keep_until is None:
                keep_until = _time(answer.get("keep_until"))
                if keep_until is not None:
                    await self._note_until(placement, keep_until)
            if keep_until is not None and self.runs.store.now() >= keep_until:
                break
            if state != "ended" or keep_until is None:
                if state == "ended":  # the hub's time is missing: no default of this device (ADR-820 section 4)
                    self.log(f"runner.runplace decision_missing keep_until placement_id={placement}")
                    await asyncio.sleep(self.pause)
                answer = await self._report(placement, "ended", outcome=outcome)
                continue
            try:
                async with stream.opened(self.client, placement, "result", "target", connect=self.connect) as sock:
                    await sock.send(stream.sealed_record(stream.RESULT, sealed, sig))
                    files = await self._send_files(sock, placement)
                    kind, _body = await stream.receive(sock, STORED_SECONDS if files else stream.PAIR_SECONDS)
                    if kind == stream.TAKEN:
                        await asyncio.shield(asyncio.ensure_future(self._drop(placement)))
                        return
            except stream.StreamBroken:
                await asyncio.sleep(self.pause)
        # the hub's time passed: the copy goes (a cancel of the daemon keeps it for the next start, `resume`)
        self.log(f"runner.runplace result_expired placement_id={placement}")
        await asyncio.shield(asyncio.ensure_future(self._drop(placement)))


def _mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _seal_parts(archive: Path, out: Path, fields: Mapping[str, object]) -> dict[str, object]:
    """Write the sealed parts of `archive` one after the other to `out`: every part but the last has the same size
    (`seal.PART_CT_BYTES`), so the file needs no index."""
    ensure_private_dir(out.parent)
    size, sha = _measure(archive)
    descriptor: dict[str, object] = {"bytes": size, "parts": -(-size // seal.PART_BYTES), "sha256": sha}
    key = seal.new_key()
    try:
        with sealfile.open_read(archive) as source, sealfile.open_write(out, None) as sink:
            index = 0
            while piece := source.read(seal.PART_BYTES):
                sink.write(seal.seal_part(key, fields, descriptor, index, piece))
                index += 1
    except BaseException:
        with contextlib.suppress(OSError):
            out.unlink()
        raise
    return {"key": b64u_encode(key), "archive": descriptor}


def _read_part(path: Path, index: int) -> bytes:
    with path.open("rb") as source:
        source.seek(index * seal.PART_CT_BYTES)
        return source.read(seal.PART_CT_BYTES)


def _parts_of(root: Path, placement: str) -> list[Path]:
    return sorted(root.glob(f"{placement}.*.parts"))


def _remove_parts(root: Path, placement: str) -> None:
    for path in _parts_of(root, placement):
        path.unlink(missing_ok=True)


def _sweep_parts(root: Path, needed: Callable[[str], bool]) -> None:
    """Remove the parts of every placement that is not `needed`, asked right before each removal."""
    for path in root.glob("*.parts"):
        if not needed(path.name.split(".")[0]):
            path.unlink(missing_ok=True)


async def _watch(stops: dict[str, str], placement: str, active: Any, pause: float) -> None:
    """Cancel the run's job once its attempt was withdrawn or ended (`Target.stops`); the job stops within a poll."""
    while active.cancel is None:
        if placement in stops:
            active.cancel = "cancelled"
            return
        await asyncio.sleep(pause)


def _cut_off(outcome: Any) -> None:
    """The run ends unstarted: a restart of this device came before its command (`CUT_OFF`)."""
    outcome.end("error", reason="start_failed")
    outcome.note, outcome.job_id = CUT_OFF, None


def _unread(order: Mapping[str, Any]) -> dict[str, object]:
    """What stands for the source's order in a run that ends before its command (`Target._closed`) and takes none:
    nothing of the source's, no command, no vault item and no result file (the source says of those it asked for that
    there are none). The result is sealed to the source's verified key alone (`Target._sealed`); without that key
    nobody reads it, and the run ends `error` at the hub."""
    return {"kind": "none", "command": "", "cwd": "/", "cpus": order["cpus"], "timeout_seconds": 0, "vault": []}


async def _unopened(outcome: Any, said: str) -> None:
    """The run ends unstarted: the task volume of its VM did not open (`Target._closed`)."""
    outcome.end("error", reason="start_failed")
    outcome.note = said


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


_GIVEN_UP = frozenset({"cancelled", "lost", "refused", "gone"})
"""States of an attempt whose result the hub admits no more (`agent_hub.runplace.stream.admitted`)."""


def _time(value: object) -> datetime | None:
    """A time of the hub's answer (`2026-12-19T12:00:00.000Z`); None when absent or malformed."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _reason(code: str) -> str:
    """A refusal's reason as the hub records it (`^[a-z][a-z0-9_]{0,63}$`)."""
    text = "".join(char if char.isalnum() or char == "_" else "_" for char in code.lower())[:64]
    return text if text and text[0].isalpha() else "refused"
