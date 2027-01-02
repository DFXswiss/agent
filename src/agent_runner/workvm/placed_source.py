"""The session's device of a work VM the hub placed on another device (ML-18, ADR-1774 V1 and V4, ADR-2020 D-2020-13).

The hub answers a work start `placed` (`POST /v1/device/work-start`, state `placed` with its placement): the VM runs on
the target the hub chose, and the session's calls use it like one of its own device (rule E-92). The record of the VM,
its jobs and the workspace stay here; only the calls go to the target, as the sealed records of
`agent_runner.workvm.remote` over the stream of `agent_runner.workvm.calls`. The device decides nothing (rule E-76): it
records what the hub answers, ends a placement when its own session gives the VM up, and ends its VM when the hub says
that the placement ended.

- **Start** (`take`): the first answer records the VM `starting` with its placement, its target, its ticket and a fresh
  call key, sealed with the storage key (`crypto.storage` purpose `work_call_key`). The ticket is polled on until the
  hub says the placement runs; only then the VM is `running` and a call reaches it, so no command runs before the start
  or twice. A placement refused or lost before its start is the hub's to place again: its next answer names another
  one, which replaces the first in the record under a key of its own. The start names its scope with every poll while
  the hub takes it, and before each poll and before it takes a placement whose VM does not run yet it is held to the
  hub's cap of that scope again (`WorkVms._central_start`): a cap that came meanwhile ends the start, its ticket and its
  unstarted placement (`abandon`).
- **Calls** (`shell`): one `PlacedShell` per VM, with the target's keys from this runner's own verified logs. A target
  whose runner restarted takes no call of the placement any more (`placed_target`), so no call runs there twice; a call
  that lost its stream asks the hub meanwhile, ends once the placement did, and ends its VM here (`lost`). The tool says
  once whether the command ran, did not run or may have run (`manager.CommandLost`). The target reads what a call
  carries, so vault items and SSH keys go only to a target that is an own device of the organization (`own_target`,
  rule E-62).
- **Stop** (`stop`): a VM that is not needed is not stopped, it ends with its placement (`WorkVms.retire`, ADR-5782). A
  stop ends only a start that failed or nobody waits for: the hub holds the placement `stopped`, and the target keeps
  the disk until the next round of the pass ends the placement. A call before that starts the VM again (`resume`) on
  that device or says why not, never on another one and never with a new disk. The record goes `running`, `stopping`,
  `stopped`, `starting`, each written before the hub is asked, so after a crash the pass tells the hub to stop what
  stands between two of them. A hub that knows no stop keeps no disk: the stop ends the VM, as every stop did before.
  A test run's or browser's VM is never stopped, as on this device.
- **Attempts** (`_act`): every resume is an attempt the hub names (`resumed_at`), kept in the record. A stop and a
  resume name the newest one this device knows; one that names an older attempt changes nothing at the hub, however
  late it arrives, and its answer names the newer one, with which it is asked once more. A resume without an answer
  may still arrive, so it is repeated until the hub answers and only then stopped (`unheard`). The stop of a VM the hub
  holds stopped names the attempt anew there, so a resume that arrives after it starts nothing: also when the target was
  offline for the repeated one, or when this daemon ended meanwhile and its `unheard` with it.
- **End** (`end`): every end of the VM - release, session, task - tells the hub (`CANCEL`), which has the
  target delete the VM. A hub that does not answer leaves the record `deleting`, and `settle` tells it again.
  A start given up before its VM had a record keeps that end in `runner.workvm_placement_end` instead (`_give_up`).
- **Pass** (`settle`, the daemon task `workvm_placed`): tells the hub again what it did not take. Then it reports every
  placement this device holds (`_report`), one call per device: the hub ends a running placement this device no longer
  knows, after a crash before its record was written or after the loss of its store, and answers how the others stand.
  Only a device that announces `work.placed` reports. Then it finds the placed VMs of the record again after a restart
  and ends a VM whose placement ended. It also ends the placement of a VM that is stopped (`_kept`), and of one that
  runs here and whose target reported it stopped, after a restart there (`_stopped_there`). It asks the hub by
  itself (the poll of the closed ticket) only about a placement the answer left out, or whose VM changed since the
  report (`_word`, ADR-1191).

A hub without the switch `work_vm_anywhere`, or before it, never answers `placed`, and nothing here runs."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, BinaryIO, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner import sealfile
from agent_runner.crypto import storage
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace.source import Keys
from agent_runner.sync.http import HubRefusal
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import calls, jobs, records, remote, work_cap
from agent_runner.workvm.jobs import Lost, ShellResult, WorkVmError
from agent_runner.workvm.manager import ASK_AGAIN_S, OWNED_SCOPES, QUEUE_POLL, Waiter, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.shell import EXIT_REFUSED

CANCEL = "/v1/device/work-placements/cancel"
"""The hub's route that ends a placement of this device and takes the list of those it holds
(`contracts/api/device-work-placements-cancel.request.json`)."""
FEATURE = "work.placed"
"""What a runner announces that takes part in the placed work VMs (`agent_hub.device.features.WORK_PLACED`)."""
PURPOSE = "work_call_key"
UNSTARTED = frozenset({"placed", "accepted"})
RUNNING = "running"
STOPPED = "stopped"
"""The hub's state of a placement whose VM is stopped and whose disk its target keeps (`PlacedSource.stop`)."""
ENDED = frozenset({"ended", "cancelled", "lost", "refused"})
"""The hub's states of a placement that holds no VM any more."""
CANCEL_REASONS = {name: name for name in ("released", "session_ended", "task_closed", "restart")}
"""The teardown reasons the hub's route knows by the same name; every other one is its `stopped`."""
NOT_KEPT = frozenset({400, 404})
"""The hub's refusals of a stop that leave no disk to keep: 400 of a hub that knows no stop (it takes the end alone) and
of a VM that never ran, 404 of a placement it does not hold for this device. Every other failure is no word."""
TEARDOWN = {"keep_expired": "idle", "session_ended": "session_ended", "task_closed": "task_closed"}
"""The teardown reason of a stopped VM whose placement the hub ended, by the hub's reason."""
RESUME_SECONDS = 180.0
"""How long a call waits for its stopped VM to run again: a boot, and a lease of the hub (90 s) of a target that fell
silent, after which the hub itself says that the VM is stopped.

It bounds the wait of this caller alone and decides nothing about the VM or where it runs (rule E-76). The hub's own end
of a resume (300 s) is longer on purpose and ends one nobody waits for. A caller that stops waiting tells the hub
`stop`, as one that is cancelled does, so no VM boots for nobody; the disk stays, and the next call resumes it again.
Without a bound a hub that gives no word would hold the call for ever."""
TRAVEL_SECONDS = 3600.0
"""The longest one call may take while its input or output moves on (`PlacedShell`): the largest workspace at a modest
rate, as `agent_hub.runplace.stream.STREAM_SECONDS` for the workspace of a placed run."""
START_ENDED = "The central VM request ended."


@dataclass(frozen=True)
class Party:
    """This device as the source of a placement's calls (`agent_runner.runplace.wiring.party_for`): its ID, its
    channel on the device socket, the verified keys of its peers and its signing key."""

    device: str
    client: Any
    peer_keys: Callable[[str, str], Keys | None]
    signing: Ed25519PrivateKey


class _Input:
    """A scratch file as the input of a call: read as its content, not as the sealed bytes on this device's disk
    (`sealfile`, ADR-776); `RemoteShell` opens its input once per attempt."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def open(self, _mode: str = "rb") -> BinaryIO:
        return sealfile.open_read(self.path)


class _Output:
    """A scratch file as the output of a call, sealed like every file of its directory. A sealed file is written from
    its start only, so the rewind of a repeated attempt (`RemoteShell`: `seek`, `truncate`) begins the file anew."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file = sealfile.open_write(path)

    def write(self, data: bytes) -> int:
        return self.file.write(data)

    def flush(self) -> None:
        self.file.flush()

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return 0

    def seek(self, _offset: int) -> int:
        self.file.close()
        self.file = sealfile.open_write(self.path)
        return 0

    def truncate(self) -> int:
        return 0

    def close(self) -> None:
        self.file.close()


class _Unconnected(Exception):
    """This device or the target cannot take part, or the store cannot say so; logged by `PlacedShell._connected`."""


class PlacedShell:
    """The `jobs.Shell` of a placed VM: `remote.RemoteShell`, opened with the first call, with the answers of
    `shell.VmShell` where no VM answers - `EXIT_TIMEOUT` after the call's time or while the target cannot be reached -,
    so every caller of `Deps.shell_for` reads both alike; such an answer names in `lost` what is known of the call.
    While a call has no stream it asks `ended` every `QUEUE_POLL` whether the hub ended the placement: nobody answers it
    then, so it ends at once. `spawn` starts a long-lived process over the same stream (`browser_live.spawn_process`
    takes it for the VM's own).

    **The time of a call** is that of the VM's own shell, where an input or output has no way to travel. So it counts
    from the last record that brought either of them further than any attempt before (`remote.Sent.moved`), at most
    `TRAVEL_SECONDS` in all: a workspace of some hundred MB reaches its VM over a slow line too, and a transfer that
    stands still, or only repeats what it had sent, ends the call after its time as before."""

    def __init__(
        self,
        connect: Callable[[], Awaitable[remote.RemoteShell]],
        log: Callable[[str], None],
        ended: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self.connect = connect
        self.log = log
        self.ended = ended
        self.remote: remote.RemoteShell | None = None
        self.lock = asyncio.Lock()

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        source = cast(Path, _Input(stdin)) if isinstance(stdin, Path) else stdin
        sink = _Output(out) if isinstance(out, Path) else None
        target = out if sink is None else cast(BinaryIO, sink)
        sent = remote.Sent()

        async def answered() -> ShellResult:
            shell = await self._connected()
            return await shell(argv, stdin=source, timeout=timeout, limit=limit, out=target, sent=sent)

        call, watch = asyncio.ensure_future(answered()), asyncio.ensure_future(self._hopeless(sent))
        both: set[asyncio.Future[Any]] = {call, watch}
        try:
            await _within(both, sent, timeout + remote.MARGIN)
            if not call.done():
                raise WorkVmError("workvm_unavailable")
            found = call.result()
            return found if sent.refused is None else dataclasses.replace(found, lost=Lost(sent.ran, False))
        except (
            _Unconnected,
            remote.LinkBroken,
            remote.CallFailed,
            TimeoutError,
            CryptoError,
            WorkVmError,
        ) as error:
            await _stopped(call)
            ended = watch.result() if watch.done() else await self._ended()
            if not isinstance(error, _Unconnected):  # logged with its own type
                self.log(f"error={type(error).__name__}")
            return ShellResult(EXIT_TIMEOUT, b"", False, Lost(sent.ran, ended))
        finally:
            try:
                await _stopped(call, watch)
            finally:  # only now nothing of the call writes to it any more
                if sink is not None:
                    sink.close()

    async def _hopeless(self, sent: remote.Sent) -> bool:
        """Returns once a call without a stream need not be tried any longer: True when its placement ended, False when
        the answer of its tool call is due (`jobs.ANSWER_BY`), so the session still hears what became of it."""
        while True:
            await asyncio.sleep(QUEUE_POLL if sent.linked else max(_left(), 0.0))
            if sent.linked:
                continue
            if await self._ended():
                return True
            if _left() <= 0 and not sent.linked:  # it may have got its stream while the hub was asked
                return False

    async def _ended(self) -> bool:
        """Whether the hub says that the placement ended; False without its word, and unasked once the answer of the
        tool call is due."""
        left = _left()
        if self.ended is None or left <= 0:
            return False
        try:
            async with asyncio.timeout(left):
                return await self.ended()
        except Exception as error:
            self.log(f"asked_error={type(error).__name__}")
            return False

    async def spawn(self, argv: Sequence[str]) -> remote.RemoteProcess:
        """A long-lived process in the VM (`remote.PROCESSES`); `remote.SpawnFailed` when it does not start, also while
        this device or the target cannot take part. The connection and the start share one `START_SECONDS`."""
        try:
            async with asyncio.timeout(remote.START_SECONDS):
                shell = await self._connected()
                return await shell.spawn(argv)
        except _Unconnected:
            raise remote.SpawnFailed("workvm_unavailable") from None
        except TimeoutError as error:
            self.log(f"error={type(error).__name__}")
            raise remote.SpawnFailed("workvm_unavailable") from None

    async def _connected(self) -> remote.RemoteShell:
        """The one shell of the placement's stream; `_Unconnected` for whatever failed, logged by its type alone."""
        async with self.lock:
            if self.remote is None:
                try:
                    self.remote = await self.connect()
                except Exception as error:
                    self.log(f"error={type(error).__name__}")
                    raise _Unconnected from None
            return self.remote

    async def close(self) -> None:
        if self.remote is not None:
            await self.remote.close()


def _left() -> float:
    """How long one step of a call without a stream may take: `QUEUE_POLL`, and not beyond the due answer of its tool
    call (`jobs.ANSWER_BY`)."""
    due = jobs.ANSWER_BY.get()
    return QUEUE_POLL if due is None else min(QUEUE_POLL, due - time.monotonic())


async def _within(tasks: set[asyncio.Future[Any]], sent: remote.Sent, seconds: float) -> None:
    """Returns once one of `tasks` is done; `TimeoutError` when `seconds` - the call's own time and the stream's margin
    - passed for all attempts together since the call began or last moved on (`PlacedShell`, "The time of a call")."""
    loop = asyncio.get_running_loop()
    began = loop.time()
    last = began + max(seconds, TRAVEL_SECONDS)
    while (left := min((sent.moved or began) + seconds, last) - loop.time()) > 0:
        done, _ = await asyncio.wait(tasks, timeout=left, return_when=asyncio.FIRST_COMPLETED)
        if done:
            return
    raise TimeoutError


async def _stopped(*tasks: asyncio.Future[Any]) -> None:
    """End the tasks of a call (`_end_all`) to the last one, also when the caller is cancelled meanwhile, however often:
    its cancellation is raised only then, so no call goes on without a caller."""
    ending = asyncio.ensure_future(_end_all(tasks))
    cancelled = False
    while not ending.done():
        try:
            await asyncio.shield(ending)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


async def _end_all(tasks: Sequence[asyncio.Future[Any]]) -> None:
    """Every task is cancelled before the first wait. A cancellation that comes while `RemoteShell` drops a broken
    stream is swallowed there with the end of the stream's reader, so it is given again until the task ended."""
    while going := [task for task in tasks if not task.done()]:
        for task in going:
            task.cancel()
        await asyncio.wait(going, timeout=QUEUE_POLL)
    for task in tasks:
        if not task.cancelled():
            task.exception()  # retrieved


def _ended() -> OperationFailed:
    return OperationFailed("workvm_unavailable", retryable=True, retry_after=ASK_AGAIN_S, message=START_ENDED)


@dataclass(frozen=True)
class Told:
    """What the hub answered to the report of a round about one placed VM (`PlacedSource._report`)."""

    vm: WorkVm
    """The record the report was made from."""
    state: str
    reason: str | None


@dataclass
class PlacedSource:
    """The placed work VMs of this device's sessions (module docstring); `Deps.placed` of the manager."""

    db: Any
    storage_key: Callable[[], bytes]
    post: Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
    party: Callable[[], Party | None]
    log: Callable[[str], None]
    shells: dict[str, PlacedShell] = field(default_factory=dict)
    known: set[str] = field(default_factory=set)
    """The placed VMs this daemon started or took up again: any other one is left over from before its restart."""
    announced: Callable[[], bool] = lambda: False
    """Whether this device announced `FEATURE` to the hub: only then it reports what it holds."""
    given_up: set[str] = field(default_factory=set)
    """The VMs whose end this daemon began while their row may still say that they run, because the store failed: the
    pass ends one of `OWNED_SCOPES` (`_over`), which nobody else would. Marked before the first look at the store that
    can fail, and dropped once the VM is held no more (`settle`) or a new VM takes its ID (`_record`)."""
    unheard: set[str] = field(default_factory=set)
    """The VMs with a resume the hub has not answered yet, which may still reach it (`_act`, `stop`)."""
    ask: Callable[[Mapping[str, Any]], Awaitable[Any]] | None = None
    """The hub's route of the work starts (`Deps.start_request`), for a call without a stream (`PlacedShell`)."""
    over: dict[str, str] = field(default_factory=dict)
    """How the hub said that a placement ended, by its ID, as a call of its VM (`lost`) or the pass (`_over`) heard it;
    `settle` drops the ones held no more."""
    told: dict[str, Told] = field(default_factory=dict)
    """The hub's word on the placements of this round of the pass, by their ID (`settle`, `_word`)."""
    names_scope: Callable[[], bool] = lambda: False
    """Whether the hub takes the scope of a work start (`work_cap.names_scope`): the poll of a placement's ticket names
    it then (`_standing`), as the polls of its start did, so the test VM of a `test.run` is asked about as one. A hub
    that refuses the field is asked that poll once more without it by the route itself
    (`service.HubLink.start_request`), so a rollback never turns the hub's word on a placement into none."""

    # -- calls -------------------------------------------------------------------------------------------------

    def shell(self, vm: WorkVm) -> PlacedShell:
        """The shell of the placed VM (one per VM, so its calls share the placement's stream)."""
        found = self.shells.get(vm.id)
        if found is None:

            def log(text: str) -> None:
                self.log(f"runner.workvm placed_call_failed workvm_id={vm.id} {text}")

            async def connect() -> remote.RemoteShell:
                made = await self._connect(vm)
                opener = made.opener

                def current() -> Any:
                    # a call that outlived a stop never repeats itself in the VM once that runs again
                    if self.shells.get(vm.id) is not found:
                        raise remote.LinkBroken("stopped")
                    return opener()

                made.opener = current
                return made

            async def ended() -> bool:
                state = await self._state(self.ask, vm)
                if state is not None:
                    self.over[str(vm.remote_placement)] = state
                return state is not None

            found = self.shells[vm.id] = PlacedShell(connect, log, ended)
        return found

    def own_target(self, vm: WorkVm) -> bool:
        """Whether this device's own verified logs prove that the VM's target is an own device of the VM's organization
        (`Keys.own`); a target they do not know, or that they know as a platform device, is none."""
        party = self.party()
        keys = None if party is None else party.peer_keys(str(vm.remote_target), vm.org_id)
        return keys is not None and keys.own

    async def lost(self, vms: WorkVms, vm: WorkVm) -> bool:
        """After a call that got no answer: whether the hub said that the VM's placement ended. The VM ends here then,
        now and not at the next pass, its running jobs `lost`, so every later call names the same end and the next
        command gets a new VM. A deletion that fails is the pass's to repeat."""
        state = self.over.get(str(vm.remote_placement))
        if state is None:
            return False
        row = await records.get(self.db, vm.id)
        if row is not None and row.state == RUNNING and row.remote_placement == vm.remote_placement:
            self._silent(vms, vm, state)
            await vms._step("placed_lost", f"workvm_id={vm.id}", vms.delete(vm, reason="failed", lost=True))
        return True

    async def _connect(self, vm: WorkVm) -> remote.RemoteShell:
        """The placement's `RemoteShell` with the recorded key; `WorkVmError` while this device or its target cannot
        take part (not enrolled, no verified key of the target, the VM's record gone)."""
        party = self.party()
        sealed = await records.remote_key(self.db, vm.id)
        target, placement = str(vm.remote_target), str(vm.remote_placement)
        keys = None if party is None else party.peer_keys(target, vm.org_id)
        if party is None or sealed is None or keys is None:
            raise WorkVmError("workvm_unavailable")
        key = storage.open_local(self.storage_key(), PURPOSE, storage.work_call_context(vm.id, placement), sealed)
        fields = calls.call_fields(
            placement_id=placement, session_id=vm.requested_by, source=party.device, target=target
        )
        opener = calls.source_opener(party.client, fields, key, target_kem=keys.kem, signing=party.signing)
        return remote.RemoteShell(opener, remote.RecordSeal(key, placement), refused=EXIT_REFUSED)

    # -- the start ---------------------------------------------------------------------------------------------

    async def take(
        self, vms: WorkVms, waiter: Waiter, answer: Mapping[str, Any], held: Callable[[], None] = lambda: None
    ) -> WorkVm | None:
        """The hub's answer `placed` to a poll of the start (module docstring, "Start"): the VM once it runs, None
        while its target starts it. A placement that ended, an answer in another form and a start whose VM was given up
        meanwhile end the start, retryable. `held` checks a placement whose VM does not run yet after it is recorded,
        so a refusal there ends exactly that placement (`WorkVms._abandon_placed`), also when its VM starts
        meanwhile."""
        placement, target, state = (answer.get(name) for name in ("placement_id", "device_id", "placement_state"))
        if state not in UNSTARTED and state != RUNNING:
            raise _ended()
        try:
            # the form of the IDs, as every call of the placement checks it
            calls.call_fields(
                placement_id=cast(str, placement),
                session_id=str(waiter.session_id),
                source=cast(str, target),
                target=cast(str, target),
            )
        except CryptoError:
            raise _ended() from None
        if waiter.placement != placement:
            await self._record(vms, waiter, str(placement), str(target))
        if state in UNSTARTED:
            held()
            current = await records.get(self.db, str(waiter.workvm_id))
            if current is None or current.state != "starting":
                raise _ended()  # its session or task ended meanwhile
            return None
        running = await records.update(
            self.db, str(waiter.workvm_id), expect=("starting",), state=RUNNING, last_used_at=vms.deps.now()
        )
        if running is None:
            raise _ended()
        waiter.boot_seconds = time.monotonic() - waiter.placed_since
        self.log(
            f"runner.workvm created workvm_id={running.id} slot=none cpus={running.cpus} scope={running.scope} pooled=0"
        )
        return running

    async def _record(self, vms: WorkVms, waiter: Waiter, placement: str, target: str) -> None:
        """Record the placement of the start under a fresh call key: the row of its VM, or the placement in place of
        the one the hub gave up."""
        assert waiter.build is not None
        first = waiter.placement is None
        row = waiter.build() if first else None
        workvm_id = str(waiter.workvm_id) if row is None else row.id
        context = storage.work_call_context(workvm_id, placement)
        sealed = storage.seal_local(self.storage_key(), PURPOSE, context, remote.new_key())
        waiter.placement, waiter.workvm_id = placement, workvm_id
        if row is None:
            replaced = await records.update(
                self.db,
                workvm_id,
                expect=("starting",),
                remote_placement=placement,
                remote_target=target,
                remote_key=sealed,
            )
            if replaced is None:
                raise _ended()
        else:
            waiter.placed_since = time.monotonic()
            placed = dataclasses.replace(
                row,
                lima_name=f"placed-{row.id}",
                slot=records.NO_SLOT,
                remote_placement=placement,
                remote_target=target,
                remote_ticket=waiter.ticket,
            )
            try:
                await records.insert(self.db, placed, remote_key=sealed)
            except RunnerError:
                raise OperationFailed(
                    "timeout", retryable=True, message="Another work VM of the scope started; try again."
                ) from None
            self.given_up.discard(placed.id)  # an earlier VM of the ID was given up, and its row is gone
            vms._allocate(placed.id, placed.scope)
        self.known.add(workvm_id)
        self.log(f"runner.workvm placed workvm_id={workvm_id} placement={placement} target={target}")

    async def moved_here(self, vms: WorkVms, waiter: Waiter) -> None:
        """The hub granted the start to this device after it gave its placement up: the record of the VM that never
        started goes with what the manager remembered of it, and the grant makes its own. An implicit start keeps its
        ID."""
        workvm_id = str(waiter.workvm_id)
        await records.forget_placed(self.db, workvm_id)
        self.known.discard(workvm_id)
        vms.allocated.pop(workvm_id, None)
        waiter.placement = waiter.workvm_id = None

    async def abandon(self, vms: WorkVms, waiter: Waiter) -> None:
        """The start ended without its VM (time-out, refusal, cancellation, a move): the placement ends, also one that
        started in this moment (`end_unowned`). When the store fails here, the pass ends it (`given_up`)."""
        workvm_id = str(waiter.workvm_id)
        self.given_up.add(workvm_id)
        async with vms.vm_lock(workvm_id):
            row = await records.get(self.db, workvm_id)
            if row is None or row.remote_placement != waiter.placement:
                await self._give_up(vms, str(waiter.placement), "stopped")  # its record was never written
                return
            if row.state == "starting":
                await vms._remove(row, reason="failed")
                vms.allocated.pop(row.id, None)
                return
        if row.state == RUNNING:
            await self.end_unowned(vms, row)  # it takes the lock itself

    async def end_unowned(self, vms: WorkVms, vm: WorkVm) -> None:
        """The start of the running VM ended before its caller had it. Only this start knew one of `OWNED_SCOPES`, so it
        ends here, unless its end began already; the pass ends it when this deletion fails (`given_up`). A session's
        or task's VM stays after an explicit request, for the next call or the idle end. Two ends of its own are
        elsewhere: an implicit start, the first call of a tool, ends the VM it leaves (`WorkVms._end_start`), and
        a volume that does not open ends the VM of every scope (`WorkVms.obtain`)."""
        if vm.scope not in OWNED_SCOPES:
            return
        self.given_up.add(vm.id)
        row = await records.get(self.db, vm.id)
        if row is not None and row.state == RUNNING:
            await vms.delete(row, reason="failed")

    # -- the end -----------------------------------------------------------------------------------------------

    async def end(self, vm: WorkVm, reason: str) -> bool:
        """The VM ends with the teardown `reason`: the hub ends its placement and the target deletes the VM. False
        while the hub did not take it (the record stays, `settle` tells it again)."""
        if not await self._cancel(str(vm.remote_placement), CANCEL_REASONS.get(reason, "stopped")):
            return False
        self.known.discard(vm.id)
        self.unheard.discard(vm.id)
        await self._hang_up(vm.id)
        return True

    async def _hang_up(self, workvm_id: str) -> None:
        """The calls and the stream of the VM end; its next call opens a stream of its own."""
        shell = self.shells.pop(workvm_id, None)
        if shell is not None:
            with contextlib.suppress(Exception):  # the stream of a placement that ended may be gone already
                await shell.close()

    # -- stop and resume ---------------------------------------------------------------------------------------

    async def _act(self, vm: WorkVm, action: str) -> tuple[Mapping[str, Any], bool]:
        """The hub's answer to `stop` or `resume`, which names the newest attempt this device knows, and whether the
        answer names a newer one (module docstring, "Attempts"), which the record keeps then."""
        row = await records.get(self.db, vm.id)
        known = None if row is None else row.remote_resumed_at
        attempt = {} if known is None else {"resumed_at": known}
        if action == "resume":
            self.unheard.add(vm.id)
        answer = await self.post(CANCEL, {"placement_id": str(vm.remote_placement), "action": action, **attempt})
        named = answer.get("resumed_at")
        newer = named is not None and named != known
        if newer:
            await records.update(self.db, vm.id, remote_resumed_at=named)
        if action == "resume":
            self.unheard.discard(vm.id)
        return answer, newer

    async def stop(self, vm: WorkVm, reason: str) -> str | None:
        """Have the hub stop the VM and keep its disk (module docstring, "Stop"; a repetition changes nothing):
        `STOPPED`, or the teardown reason with which the VM ends because no disk is kept (`reason` where the hub
        names none), or None while the hub gives no word."""
        await self._hang_up(vm.id)
        try:
            if vm.id in self.unheard:
                await self._act(vm, "resume")  # answered it is an older attempt, and a late one starts nothing
            answer, newer = await self._act(vm, "stop")
            if newer and answer.get("state") not in {STOPPED, *ENDED}:
                answer, _ = await self._act(vm, "stop")  # the first one named an older attempt and changed nothing
        except HubRefusal as error:
            self.log(f"runner.workvm placed_stop_refused workvm_id={vm.id} status={error.status}")
            return reason if error.status in NOT_KEPT else None
        except Exception as error:
            self.log(f"runner.workvm placed_stop_failed workvm_id={vm.id} error={type(error).__name__}")
            return None
        state = answer.get("state")
        if state in ENDED:
            return TEARDOWN.get(str(answer.get("reason")), reason)
        return STOPPED if state == STOPPED else None

    async def resume(self, vms: WorkVms, vm: WorkVm) -> str | None:
        """Start the stopped VM again from its disk on its target: None once it runs, else why it does not. The calls
        get a fresh key, so nothing of a call from before the stop is taken by the VM that runs again."""
        await self._hang_up(vm.id)
        placement = str(vm.remote_placement)
        context = storage.work_call_context(vm.id, placement)
        sealed = storage.seal_local(self.storage_key(), PURPOSE, context, remote.new_key())
        await records.update(self.db, vm.id, remote_key=sealed)
        try:
            answer, newer = await self._act(vm, "resume")
            if newer and answer.get("state") == STOPPED:
                answer, _ = await self._act(vm, "resume")  # the first one named an older attempt and changed nothing
        except Exception as error:
            return f"error_{type(error).__name__}"
        state, reason = answer.get("state"), answer.get("reason")
        until = time.monotonic() + RESUME_SECONDS
        while state in UNSTARTED:
            if time.monotonic() >= until:
                return "timeout"
            await vms.deps.sleep(QUEUE_POLL)
            state, reason = await self._standing(vms.deps.start_request, vm) or (state, reason)
        if state != RUNNING:
            return str(reason or state)
        self.known.add(vm.id)
        return None

    async def _give_up(self, vms: WorkVms, placement: str, reason: str) -> None:
        """End a placement that has no row of a VM. The end is kept before the hub is told and goes once the hub took
        it, so neither a silent hub nor a restart of this daemon loses it (`settle` tells it again). A store that does
        not keep it does not keep it from the hub."""
        try:
            await records.placement_end_add(self.db, placement, reason, vms.deps.now())
        finally:
            await self._tell_end(placement, reason)

    async def _tell_end(self, placement: str, reason: str) -> None:
        if await self._cancel(placement, reason):
            await records.placement_end_remove(self.db, placement)

    async def _cancel(self, placement: str, reason: str) -> bool:
        try:
            await self.post(CANCEL, {"placement_id": placement, "reason": reason})
        except HubRefusal as error:
            if error.status != 404:  # 404: the hub holds no such placement of this device, so there is no VM to end
                self.log(f"runner.workvm placed_end_failed placement={placement} status={error.status}")
                return False
        except Exception as error:  # the hub did not answer: told again by the next pass
            self.log(f"runner.workvm placed_end_failed placement={placement} error={type(error).__name__}")
            return False
        return True

    # -- the pass of the daemon ----------------------------------------------------------------------------------

    async def settle(self, vms: WorkVms) -> list[str]:
        """One round over the placed VMs (module docstring, "Pass"); returns the IDs of the VMs it ended. A VM whose
        lock is held is being worked on and waits for the next round."""
        ended: list[str] = []
        for placement, reason in await records.placement_ends(self.db):
            await vms._step("placed_pass", f"placement={placement}", self._tell_end(placement, reason))
        before = set(self.given_up)  # one given up from here on is not in the list yet
        listed = await records.placed(self.db)
        self.given_up -= before - {vm.id for vm in listed}
        held = {str(vm.remote_placement) for vm in listed}
        self.over = {placement: state for placement, state in self.over.items() if placement in held}
        self.told = await self._report(listed)
        for vm in listed:
            if not vms.vm_lock(vm.id).locked():
                await vms._step("placed_pass", f"workvm_id={vm.id}", self._settle_one(vms, vm, ended))
        self.told = {}
        return ended

    async def _report(self, listed: Sequence[WorkVm]) -> dict[str, Told]:
        """Report every placement this device holds, also none, so the hub ends a running one it no longer knows (module
        docstring, "Pass"). A VM that starts or whose end the hub has not taken yet is held as well: its own way ends
        it, with its reason. The hub decides what a missing placement means (rule E-76); a report that fails is
        followed by the next round's. Returns what the hub said of the `listed` VMs (`standing` of the answer; an older
        hub says nothing), each with the record it was said of."""
        if not self.announced():
            return {}
        rows = {str(vm.remote_placement): vm for vm in listed}
        try:
            answer = await self.post(CANCEL, {"held": list(rows)})
        except Exception as error:
            status = f" status={error.status}" if isinstance(error, HubRefusal) else ""
            self.log(f"runner.workvm placed_report_failed error={type(error).__name__}{status}")
            return {}
        for placement in answer.get("ended", ()):
            self.log(f"runner.workvm placed_orphan_ended placement={placement}")
        return {
            placement: Told(rows[placement], str(item.get("placement_state")), item.get("reason"))
            for item in answer.get("standing", ())
            if (placement := str(item.get("placement_id"))) in rows
        }

    async def _word(self, vms: WorkVms, vm: WorkVm) -> tuple[str, str | None] | None:
        """How the hub says the VM's placement stands, in the pass: what it answered to this round's report while the
        record is still the one reported - a VM stopped or resumed since has another word - else its own poll."""
        told = self.told.get(str(vm.remote_placement))
        if told is not None and (told.vm.state, told.vm.remote_resumed_at) == (vm.state, vm.remote_resumed_at):
            return told.state, told.reason
        return await self._standing(vms.deps.start_request, vm)

    async def _settle_one(self, vms: WorkVms, listed: WorkVm, ended: list[str]) -> None:
        """The turn of a listed VM, as it is now: an earlier VM of the round may have taken long. Without the listed
        placement it is left alone: the hub placed it again, or granted its start to this device, whose VM may have
        taken the ID (`moved_here`)."""
        vm = await records.get(self.db, listed.id)
        if vm is None or vm.state == "deleted" or vm.remote_placement != listed.remote_placement:
            return
        if vm.state == "deleting":
            if await self._again(vms, vm.id):
                ended.append(vm.id)
            return
        if vm.state in ("stopping", STOPPED) or vms._resumed(vm):
            if await self._kept(vms, vm.id):
                ended.append(vm.id)
            return
        if vm.state == "starting":
            if any(waiter.workvm_id == vm.id for waiter in vms.hub_calls.values()):
                return  # its start polls the hub now
            if any(start.vm.id == vm.id for start in vms.starting.values()):
                return  # an implicit start keeps the ID, also of a VM that starts here since the row was read
            reason: str | None = "failed" if vm.id in self.known else "restart"
        else:
            reason = await self._over(vms, vm)
        if reason is not None:
            if await vms.delete(vm, reason=reason, lost=str(vm.remote_placement) in self.over):
                ended.append(vm.id)
        elif await self._idle(vms, vm):
            ended.append(vm.id)

    async def _kept(self, vms: WorkVms, workvm_id: str) -> bool:
        """The turn of a VM that is stopped, or whose stop or resume was cut off: True when it ended. A stopped one ends
        with its placement, as the idle pass deletes one of this device (ADR-5782): no disk is kept there, whatever the
        hub's keep time says. It stays only while a call starts it again, unless the session it was made for ended.
        One whose stop or resume was cut off is told to stop first, which also ends a resume nobody waits for any more
        and answers how a placement ended; the next round ends it."""
        async with vms.vm_lock(workvm_id):
            current = await records.get(self.db, workvm_id)
            if current is None or not (current.state in ("stopping", STOPPED) or vms._resumed(current)):
                return False
            if current.state == STOPPED:
                if not await records.session_live(self.db, current.requested_by):
                    return await vms._remove(current, reason="session_ended")
                if vms.resuming[workvm_id] or workvm_id in vms.resumes.running:
                    return False  # a call waits for this lock to start it again
                return await vms._remove(current, reason="idle")
            if vms._resumed(current):
                self.unheard.add(current.id)  # the daemon ended within the resume: whether the hub has it is unknown
            await vms.keep_placed(current, reason="failed")
        return await vms.gone(workvm_id)

    async def _over(self, vms: WorkVms, vm: WorkVm) -> str | None:
        """Why a running placed VM ends now, None while it goes on."""
        if vm.id in self.given_up and vm.scope in OWNED_SCOPES:
            return "failed"  # its end began in this daemon, and the store failed before the row said so
        if vm.id not in self.known:
            if vm.scope in OWNED_SCOPES:
                # its test run or browser ended with the old daemon, whose run keeps its log first
                return "restart" if vms.runs_reconciled else None
            self.known.add(vm.id)
            self.log(f"runner.workvm placed_adopted workvm_id={vm.id} placement={vm.remote_placement}")
        if not await records.session_live(self.db, vm.requested_by):
            # the hub ends a placement with the session it was made for, and nothing here could keep its job: also not
            # the hold of an end for a move (`WorkVms.ending`), which never is the end of that session for a task VM
            return "session_ended"
        standing = await self._word(vms, vm)
        state = self._end_of(standing)
        if state is None:
            stopped = standing is not None and standing[0] == STOPPED
            return "failed" if stopped and await self._stopped_there(vm) else None
        self.over[str(vm.remote_placement)] = state
        self._silent(vms, vm, state)
        return "failed"

    async def _stopped_there(self, vm: WorkVm) -> bool:
        """Whether the hub's word `stopped` on the placement of the running VM still holds: its target had stopped the
        VM and restarted, and serves no call of before, so the VM ends with its placement (ADR-5782) and the next call
        gets a new one. Not when this device stopped it itself while the hub answered, resumed since or not."""
        current = await records.get(self.db, vm.id)
        return current is not None and (current.state, current.remote_resumed_at) == (RUNNING, vm.remote_resumed_at)

    def _silent(self, vms: WorkVms, vm: WorkVm, state: str) -> None:
        """The placement ended: nobody answers there, so the browser and the test run of the VM do not ask it either."""
        self.log(f"runner.workvm placed_lost workvm_id={vm.id} placement={vm.remote_placement} {state}")
        vms.alerted.add(vm.id)

    async def _state(self, send: Callable[[Mapping[str, Any]], Awaitable[Any]] | None, vm: WorkVm) -> str | None:
        """How the hub says the VM's placement ended; None while it runs, and while the hub gives no word."""
        return self._end_of(await self._standing(send, vm))

    @staticmethod
    def _end_of(standing: tuple[str, str | None] | None) -> str | None:
        """The end the hub's word names, None for every other word."""
        state, reason = standing or (None, None)
        return f"state={state} reason={reason}" if state in ENDED else None

    async def _standing(
        self, send: Callable[[Mapping[str, Any]], Awaitable[Any]] | None, vm: WorkVm
    ) -> tuple[str, str | None] | None:
        """The state of the VM's placement at the hub and its reason; None while the hub gives no word."""
        if send is None:
            return None
        poll = {
            "session_id": vm.requested_by,
            "ticket": vm.remote_ticket,
            "cpus": vm.cpus,
            "kind": "work",
            "action": "poll",
            **work_cap.start_scope(vm.scope, self.names_scope()),
        }
        try:
            answer = await send(poll)
        except OperationFailed:
            return None  # a refusal of the poll is no word on the placement
        if isinstance(answer, str) or answer.get("placement_id") != vm.remote_placement:
            return None
        return str(answer.get("placement_state")), answer.get("reason")

    async def _again(self, vms: WorkVms, workvm_id: str) -> bool:
        """End a VM again whose end the hub did not take, with the reason it was given up for."""
        async with vms.vm_lock(workvm_id):
            current = await records.get(self.db, workvm_id)
            if current is None or current.state != "deleting":
                return False
            reason = await records.delete_reason(self.db, workvm_id) or "failed"
            return await vms._remove(current, reason=reason)

    async def _idle(self, vms: WorkVms, vm: WorkVm) -> bool:
        """The idle end of a session's or task's VM, by the rule of this device's own (`WorkVms.idle_pass`): no call
        and no running job for `decisions.idle.workvm_s`. Its finished jobs are recorded in the same round. A job list
        that cannot be read counts as busy: the hub says whether the VM is lost, not a silent call."""
        if vm.scope in OWNED_SCOPES or vms.calls[vm.id]:
            return False
        if any(run.workvm_id == vm.id for run in vms.runs.values()):
            await vms._settle_runs(vm, ended=None)
        if vms.deps.now() - vms._last_use(vm) < timedelta(seconds=vms.deps.settings.idle_seconds):
            return False
        return await vms.retire(vm, reason="idle", unless_busy=True)
