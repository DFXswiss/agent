"""The session's side of a placed `test.run` (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776 section 5).

The device decides nothing about the placement (rule E-76): it asks the hub with a work start of kind `run` and
follows the answer. One path for every placement, also one on this device itself:

1. **Ask** (`_ask`): `POST /v1/device/work-start` with a fresh ticket, the cores, the kind `run`, the operation and
   the command's resource declaration (`declared`: the hub places the run only on a class whose table holds it), every
   `QUEUE_POLL` seconds, or sooner when the hub names it (`manager.poll_after`). `unplaced` waits (the hub names why,
   and the session hears it, `wait_said`);
   `impossible` ends the run with the hub's message; `placed` names the attempt and its target. A cancel of the
   run (its session ended, its task closed, the credit ran out) is told to the hub
   (`POST /v1/device/run-placements/cancel`) and ends the run `cancelled`. This and every other early end on this side
   sends one close of the ticket (`_leave`), also when the source knows no attempt: the hub may have placed the run
   since its last answer. A run whose attempt the hub answers as lost, cancelled or expired (`result_expired`) ends
   without a close: the hub closed that ticket itself.
2. **Transfer** (`_transfer`), once the target accepted the attempt (it holds the VM) and while it waits for it: the
   order and the exported workspace are sealed to the target's certified device key, which this runner reads from its
   own verified logs - never from the hub - and stream over `workspace` in the role `source` (on this daemon's device
   socket, `agent_runner.runplace.stream`): the order, every part in order, `D`; the target answers `S` once it holds
   the whole workspace and checked it. A broken stream is begun again from the order while the attempt waits for it;
   nothing ran. The hub, not this device, decides how long an attempt may wait for its workspace and how often a run is
   tried (`agent_hub.runplace.store.TRANSFER_WINDOW`, `RUN_ATTEMPTS`, rule E-76). While it streams, the source keeps
   asking for its ticket every `poll` seconds (`_keep_ticket`): the ticket's grant books the target until the start, and
   a grant that lapses tells the hub the source is gone (`agent_hub.runplace.store.source_gone`).
3. **Follow**: the attempt `running` means the target started the command once (`agent_hub.runplace.store`); the run
   waits for `ended`. An attempt that ends before its start (`refused`, `lost`) is placed again by the hub, and the
   next answer names the new attempt; one `lost` after its start ends the run `error` with `vm_lost` - it never runs
   twice. A hub that refuses the ask or answers a closed ticket, as one that places no runs any more (its switch went
   off), says nothing about the attempt: the run fails retryable while its command cannot have started, and ends
   `vm_lost` as well once the target may hold the whole workspace (`_Follow.begun`). So does one whose started attempt
   the hub's switch ended when the hub places runs again by the next ask (`SWITCHED_OFF`); every other cancellation
   ends the run `cancelled`.
4. **Result** (`_result`): over `result` in the role `source`; the result's signature is checked against the target's
   key from the verified logs and it is opened with this device's own key, then `T` lets the target drop its copy. A
   result the hub answers `result_expired` (older than it keeps it open) ends the run `result_lost`; every other wait
   follows the hub's states (its lease ends a silent target's attempt `lost`). The run's result files (ADR-2488)
   follow the result on the same stream; they never decide the run's state: a device that cannot write them drops them,
   and a result whose files did not arrive before the hub closed it, the run was stopped or an ask was refused is
   taken without them (`_Follow.held`).

A restart of the daemon ends none of this where the caller kept the ticket (`Source.run`, PR 3021): the next daemon asks
for the same ticket and goes on from the attempt's state.

The export is read from the run's scratch directory (sealed with the task's key, `bulkio.scratch_dir`); nothing of it
reaches the hub but sealed parts in flight. No credential leaves this device: vault items named by the run are opened
by the target through the platform's own per-task release (`agent_runner.vaultuse.vm`), as on this device. The ticket
names their IDs, so the hub places such a run on own devices of the organization only and answers its target for
exactly these items while the attempt runs (`agent_hub.vault.store`, "Use").
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from agent_runner import bulkio, sealfile
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import seal, stream
from agent_runner.workvm import resultfiles
from agent_runner.workvm.manager import ASK_AGAIN_S, QUEUE_POLL, poll_after  # as every ticket of the work VM queue

FOLLOW_POLL = 5.0
"""Seconds between two asks while the run is placed elsewhere and runs."""
STORED_SECONDS = 120.0
"""How long the source waits for the target's `S` after its last part (one try of this device's own stream; the
next poll begins it again while the hub keeps the attempt waiting)."""
RESULT_EXPIRED = "result_expired"
"""The hub's reason of an ended attempt whose result is no longer open (`agent_hub.runplace.store.REASON_EXPIRED`)."""
WORK_START = "/v1/device/work-start"
CANCEL = "/v1/device/run-placements/cancel"
LIVE = frozenset({"placed", "accepted", "running"})
"""The states of an attempt that goes on (`agent_hub.runplace.store.LIVE`)."""
GONE = "The exported workspace of this test run is no longer on its device; its command did not start."
CARRIED = "Another start of this test run carries it; it does not run twice."
STARTED = (
    "The command of this test run had started before the platform's runner lost it, and it never runs twice: request"
    " this run again."
)
"""The sentence of a start whose operation had an attempt that started and ended under a ticket this device lost."""
VM_LOST = "vm_lost"
"""The reason of a run whose attempt was lost after its command started, or when it may have started."""
MAY_HAVE_RUN = (
    "The command of this test run may have started before the run was lost, and it never runs twice: request this run"
    " again."
)
"""The output of a run lost that way, which has none of its target."""
PENDING = "pending"
"""The hub's reason of a run it has not judged yet (`agent_hub.capacity.starts.PENDING`): no wait for room."""
UNPLACED = {
    "turn": "an older start goes first",
    "busy": "no device that has the disk for it has the memory and the cores free now",
    "disk": "no device of the workgroup has the disk for it now",
    "refused": "the only devices that could take it refused it or lost it a short while ago",
    "ineligible": (
        "no device of the workgroup may take it now - its size, vault items or model access, or the devices' keys or"
        " versions"
    ),
}
"""What each reason of the hub's answer `unplaced` means for the session; an unknown one is named as it is."""
SWITCHED_OFF = "switched_off"
"""The hub's reason of an attempt its switch `placed_test_runs` ended (`agent_hub.runplace.jobs.REASON`)."""


class Unanswered(OperationFailed):
    """The hub answers this ticket no more and says nothing about its attempt: it refused the ask, or closed the
    ticket."""


class Unstarted(OperationFailed):
    """The run failed on a word that no attempt of its ticket started its command (`Source.unstarted`)."""


def new_ticket() -> str:
    """A fresh ticket of a run at the hub (`Source.run`)."""
    return secrets.token_hex(8)


def start_of(
    session_id: str, operation_id: str, ticket: str, cpus: int, declared: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The start of a run as every request of its ticket names it at the hub (`WORK_START`), without its `action`."""
    return {
        "session_id": session_id,
        "ticket": ticket,
        "cpus": cpus,
        "kind": "run",
        "operation_id": operation_id,
        "declared": None if declared is None else dict(declared),
    }


@dataclass(frozen=True)
class Keys:
    """A device's keys from this runner's verified logs (X25519 and Ed25519 public keys): the platform log, or the
    organization's membership log for an own device."""

    kem: bytes
    sig: bytes
    own: bool = False
    """Whether that membership log proves an own device of the organization; False counts as a platform device, which
    never gets a credential (rule E-62, `agent_runner.workvm.manager.WorkVms.credentials_allowed`)."""


@dataclass
class Order:
    """What the source asks to run: the run's parameters as the order carries them (`seal.check_order` without the
    key and the descriptor, which the transfer adds)."""

    session_id: str
    task_id: str
    operation_id: str
    cpus: int
    kind: str
    command: str
    cwd: str
    timeout_seconds: int
    digest: str
    vault: list[Any] = field(default_factory=list)
    """The vault items of the run (`[{item, name, as}]`). The ticket names their IDs in clear as well, never a value:
    the hub places the run by them and lets its target open exactly these."""
    org_id: str = ""
    """The run's organization: an own device's keys come only from its membership log (`peer_keys`)."""
    declared: Mapping[str, Any] | None = None
    """The command's resource declaration for the hub (`{cpus, memory_mib, disk_gib}`), None without one; it is no
    part of the sealed order."""
    files: dict[str, object] | None = None
    """The result files the run hands over (`resultfiles.Ask.wire`, ADR-2488); None: none."""
    files_to: Path | None = None
    """Where the source writes the run's archive of them; no part of the sealed order."""
    model: Mapping[str, Any] | None = None
    """The model access the run asks for (`{models, max_tokens}`, ADR-2970), in clear with the ticket: the hub checks it
    and binds it to the operation. The sealed order says only that there is one."""


def why_unplaced(reason: object, order: Order) -> str:
    """The sentence of a run the hub has not placed: its `reason` and what the run needs. What its command does not
    declare the hub adds by the size (`agent_hub.capacity.starts`); this device names no figure for it (rule E-76)."""
    needs = [f"{order.cpus} core{'' if order.cpus == 1 else 's'}"]
    declared, open_ = order.declared or {}, []
    if declared.get("memory_mib"):
        needs.append(f"{declared['memory_mib'] / 1024:.1f} GiB of memory")
    else:
        open_.append("memory")
    if declared.get("disk_gib"):
        needs.append(f"{declared['disk_gib']} GiB of disk")
    else:
        open_.append("disk")
    if open_:
        needs.append(f"the {' and '.join(open_)} the platform gives a test VM of that size")
    why = UNPLACED.get(str(reason), f"the hub names the reason {reason}")
    return f"Waiting for a device that takes the test run: {why}. The run needs {', '.join(needs)}."


def _nobody_told(_operation_id: str, _said: str | None, _end: float) -> None:
    return None


async def _nobody_joined(_now: bool) -> None:
    return None


@dataclass
class Source:
    """The session's side (module docstring). Production wiring: `agent_runner.runplace.wiring.source_for`."""

    device: str
    post: Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
    client: Any
    """The daemon's channel on its device socket (`agent_runner.runplace.stream.Channel`)."""
    peer_keys: Callable[[str, str], Keys | None]
    """`peer_keys(device, org)`: the peer's keys from this runner's verified logs, an own device's only from the log of
    the run's organization `org` (`agent_runner.runplace.wiring`)."""
    kem: Any
    """This device's X25519 private key."""
    signing: Any
    """This device's Ed25519 private key."""
    log: Callable[[str], None]
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    connect: stream.Connect | None = None
    """Another way to open a phase's end (tests); the channel's own by default."""
    queue_seconds: float = 900.0
    poll: float = QUEUE_POLL
    follow_poll: float = FOLLOW_POLL
    placed: Callable[[str, str], Awaitable[None]] | None = None
    """Called with the run ID and the attempt once the hub placed it (the run's row keeps it for a restart)."""
    runs: Callable[[bool], Awaitable[None]] = _nobody_joined
    """Told with every answer that names the attempt whether its command runs on the target now, as the hub says."""
    wait_said: Callable[[str, str | None, float], None] = _nobody_told
    """Told why the operation's run waits for a device (`why_unplaced`) after each such answer, and None once it waits
    no more (`agent_runner.workvm.manager.Deps.wait_said`)."""
    wall: Callable[[], float] = time.time
    keep_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    """The real wait between two asks that keep the ticket while the workspace streams (`_keep_ticket`)."""
    unstarted: bool = False
    """Of a `run` that raised: its command is proven never to have started. The whole list of proofs, everything else is
    none:

    - the newest attempt never got the last record of the workspace, without which no target starts, and the hub never
      called it `running` or `ended` (`_Follow.begun`); the ones before it never started, or the hub had not placed the
      run again;
    - the hub ended the ticket itself (`impossible`), which it does only without an attempt that started;
    - the target joined the stream for a workspace that is gone here, so it still waited for it (`GONE`).

    An operation another start carries (`duplicate`) is none, nor is a wait that ran out after the workspace was sent:
    the hub may answer `unplaced` while it cannot look at the attempt."""

    async def run(
        self,
        run_id: str,
        order: Order,
        exported: Path,
        *,
        stopped: Callable[[], str | None],
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
        ticket: str | None = None,
        goes_on: bool = False,
        begun: bool = False,
    ) -> dict[str, Any]:
        """The run's result as the target sealed it (`state`, `exit_code`, `duration_ms`, `summary`, `log`, `tail`,
        `reason`, `ready_ms`, `resources`), or `OperationFailed` when it could not be placed. `record` stores a target's
        result durably on this device; only after it returned does the target learn that its copy may go (`T`), so a
        restart or a lost answer between the two loses nothing - the target offers it again. A run that ended without
        a target's result (cancelled, lost, its transfer or its result lost) is returned unrecorded. A run whose result
        only waited for its files (`_Follow.held`) ends with that result instead of any such end and of an
        `OperationFailed`; a cancel of the daemon and every other error go on to the caller.

        `ticket` is the run's ticket at the hub (`new_ticket`; None: a fresh one). With `goes_on` the caller kept it
        over a restart: a cancel of the daemon then ends neither the attempt nor the ticket, and the next daemon calls
        this again with the same ticket, which the hub answers with the same attempt. `begun`: the hub named an attempt
        of this ticket before that restart, so its command may have started."""
        body = {
            **start_of(order.session_id, order.operation_id, ticket or new_ticket(), order.cpus, order.declared),
            **({} if order.model is None else {"model": dict(order.model)}),
            **({"vault": list({str(entry["item"]): None for entry in order.vault})} if order.vault else {}),
        }
        follow, self.unstarted = _Follow(begun=begun), False
        try:
            ended = await self._placed_run(run_id, order, exported, body, follow, stopped=stopped, record=record)
        except BaseException as error:
            if goes_on and isinstance(error, asyncio.CancelledError):
                raise
            # whatever ends the run here (a refusal of the hub, an empty export, a broken transfer, a cancel of the
            # daemon) ends its live attempt and its ticket as well, so no target keeps a VM for a run nobody follows
            await self._leave(body, follow, "operation_ended")
            if follow.held is None and follow.begun and isinstance(error, Unanswered):
                self.log(f"runner.runplace unanswered run_id={run_id}")
                return _lost()  # as an attempt the hub answers `lost`: a retry would run the command a second time
            if follow.held is None or not isinstance(error, OperationFailed):
                self.unstarted = isinstance(error, Unstarted) or not follow.begun
                raise
            ended = follow.held
        finally:
            self.wait_said(order.operation_id, None, self.wall())
        if follow.held is None:
            return ended
        # the command had ended and only its files were on their way: its result stands, however the wait for them ended
        self.log(f"runner.runplace files_lost run_id={run_id}")
        if record is not None:
            await record(follow.held)
        return follow.held

    async def _placed_run(
        self,
        run_id: str,
        order: Order,
        exported: Path,
        body: Mapping[str, Any],
        follow: _Follow,
        *,
        stopped: Callable[[], str | None],
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None,
    ) -> dict[str, Any]:
        """The loop of `run`: ask, follow the attempt, wait while unplaced. The device's own queue bound
        (`queue_seconds`, the runner's `WORKVM_QUEUE_SECONDS`) counts only a wait without any attempt, from the end of
        the last one: how long an attempt may take before its start the hub decides (rule E-76)."""
        deadline = self.clock() + self.queue_seconds
        while True:
            reason = stopped()
            if reason is not None:
                await self._leave(body, follow, reason)
                return _ended("cancelled", reason)
            follow.asked = True
            answer = await self._ask(body)
            if answer is None:
                continue
            state = str(answer.get("state"))
            if state == "placed":
                self.wait_said(order.operation_id, None, self.wall())
                follow.attempt = answer
                done = await self._step(run_id, order, exported, answer, body=body, follow=follow, record=record)
                if done is not None:
                    follow.attempt = None  # the run ended with its attempt: nothing is left to end
                    return done
                deadline = self.clock() + self.queue_seconds  # a wait without an attempt counts from here
                continue
            if state == "unplaced":
                if answer.get("rollout") is True:  # a rollout holds the device closed: the wait counts from its end
                    deadline = self.clock() + self.queue_seconds
                left, said = deadline - self.clock(), why_unplaced(answer.get("reason"), order)
                if left <= 0:  # `run` closes the ticket, as for every end before the result
                    raise OperationFailed(
                        "timeout",
                        retryable=True,
                        retry_after=ASK_AGAIN_S,  # the operation ends at the time the session read (`wait_said`)
                        message=f"No device could take the test run in time ({answer.get('reason')}). {said}",
                    )
                if answer.get("reason") != PENDING:
                    self.wait_said(order.operation_id, said, self.wall() + left)
                await self.sleep(poll_after(answer, self.poll))
                continue
            raise Unanswered("upstream_error", retryable=True, message="The run's start was closed.")

    async def _step(
        self,
        run_id: str,
        order: Order,
        exported: Path,
        answer: Mapping[str, Any],
        *,
        body: Mapping[str, Any],
        follow: _Follow,
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None,
    ) -> dict[str, Any] | None:
        """One answer `placed`: transfer, wait, or take the result; a result ends the run. The hub decides every wait
        (rule E-76): an attempt whose workspace does not arrive in its window or whose target goes silent ends `lost`
        and the run is placed again or ends (`vm_lost`), and a result older than the hub keeps it open is answered
        `result_expired` (`result_lost`) - never a second execution."""
        placement, target = str(answer["placement_id"]), str(answer["device_id"])
        state = str(answer["placement_state"])
        if answer.get("duplicate"):
            follow.begun = True  # under the other start's ticket
            raise OperationFailed("upstream_error", message=CARRIED if state in LIVE else STARTED)
        if placement not in follow.known:
            if follow.known:  # the hub places a run again only after an attempt that never started
                follow.begun = False
            follow.known.add(placement)
            if self.placed is not None:
                await self.placed(run_id, placement)
        follow.begun = follow.begun or state in ("running", "ended")
        await self.runs(state == "running")
        if state == "accepted":
            # the hub says the attempt waits for its workspace: offered on every such answer, also after a target's
            # `S` - a target that restarted and lost it asks again (its daemon carries an attempt once,
            # `agent_runner.runplace.target`), and one that is starting leaves the offer unpaired (`PAIR_SECONDS`); no
            # time of this device decides it, and nothing runs without the hub's one `go`
            keeper = asyncio.ensure_future(self._keep_ticket(body))
            try:
                await self._transfer(order, exported, placement, target, follow=follow)
            finally:
                keeper.cancel()
                await asyncio.gather(keeper, return_exceptions=True)
            final = None if keeper.cancelled() or keeper.exception() is not None else keeper.result()
            if final is not None:  # the hub ended the ticket meanwhile: its own answer ends the run
                raise _impossible(final)
            await self.sleep(self.poll)
            return None
        if state == "ended":
            result = await self._result(order, placement, target, record, follow=follow)
            if result is None and answer.get("reason") == RESULT_EXPIRED:
                if follow.held is None:
                    self.log(f"runner.runplace result_lost placement_id={placement}")
                return _ended("error", "result_lost")
            return result
        if state == "lost" or (state == "cancelled" and answer.get("reason") == SWITCHED_OFF):
            # switched off: nobody cancelled this run, and the hub places runs again meanwhile
            self.log(f"runner.runplace lost placement_id={placement} device_id={target}")
            return _lost()
        if state == "cancelled":  # after its start: an attempt cancelled before it is answered as a closed ticket
            return _ended("cancelled", "cancelled")
        await self.sleep(self.follow_poll if state == "running" else self.poll)
        return None

    async def _ask(self, body: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """The hub's answer to one ask; None after a wait of `poll` when the hub is away or busy: the caller sees
        whether the run was stopped meanwhile before it asks again."""
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415

        try:
            answer = await self.post(WORK_START, {**body, "action": "poll"})
        except HubTransportError:
            await self.sleep(self.poll)
            return None
        except HubRefusal as refused:
            if refused.status == 429 or refused.status >= 500:
                await self.sleep(self.poll)
                return None
            raise Unanswered(
                "workvm_unavailable", retryable=True, retry_after=60, message="Central VM admission unavailable."
            ) from refused
        if answer.get("state") == "impossible":
            raise _impossible(answer)
        return answer

    async def _keep_ticket(self, body: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """Ask for the ticket every `poll` seconds while the workspace streams: the hub renews the grant of the live
        attempt with each ask, so the target stays booked with the run's VM (occupancy, bookings, one open grant per
        device) as long as this source holds the run, and a grant that lapses tells the hub that the source is gone
        (`agent_hub.runplace.store.source_gone`). Every answer is left to the next ask of
        `_placed_run` but the hub's end of the ticket (`impossible`), which is returned: its message ends the run."""
        while True:
            await self.keep_sleep(self.poll)
            try:
                answer = await self.post(WORK_START, {**body, "action": "poll"})
            except Exception as error:  # the next ask decides; a lapsed ticket ends only an attempt that never ran
                self.log(f"runner.runplace keep_failed error={type(error).__name__}")
                continue
            if answer.get("state") == "impossible":
                return answer

    async def _leave(self, body: Mapping[str, Any], follow: _Follow, reason: str) -> None:
        """End what the hub may still hold for a run that ends early: the attempt this source knows, with its reason,
        and the ticket. The hub may have placed the run after its last answer (`agent_hub.capacity.later`), so only the
        close reaches an attempt this source never heard of. An attempt of another start (`duplicate`) is that start's
        to end; a run that never asked has nothing at the hub.

        Both requests are one task of the run (`_Follow.ending`), and the run ends only after it: a cancel of the daemon
        meanwhile goes on after that task, and the `_leave` it leads to waits for the same one. The daemon's stop bounds
        the wait: it cancels the task as well (`agent_runner.lifecycle`). Each request is one try. After a crash, a
        failed close, a close that overtakes the ticket's first ask or a hub client the stop already closed
        (`agent_runner.sync.shutdown`), the hub's lease of the ticket and `source_gone` end what is left. The session
        reads no wait any more while they go (`wait_said`)."""
        self.wait_said(str(body["operation_id"]), None, self.wall())
        if follow.ending is None:
            if not follow.asked:
                return
            follow.ending = asyncio.ensure_future(self._ends(body, follow.attempt, reason))
        cancelled = False
        while not follow.ending.done():
            try:
                await asyncio.wait({follow.ending})
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError
        follow.ending.result()

    async def _ends(self, body: Mapping[str, Any], attempt: Mapping[str, Any] | None, reason: str) -> None:
        """The requests of `_leave`."""
        if attempt is not None and not attempt.get("duplicate"):
            await self._cancel(attempt, reason)
        await self._close(body)

    async def _close(self, body: Mapping[str, Any]) -> None:
        """Close the run's ticket, in one try (`_leave`)."""
        try:
            await self.post(WORK_START, {**body, "action": "close"})
        except Exception as error:
            self.log(f"runner.runplace close_failed error={type(error).__name__}")

    async def _cancel(self, attempt: Mapping[str, Any], reason: str) -> None:
        wire = reason if reason in ("session_ended", "task_closed", "credit_exhausted") else "operation_ended"
        try:
            await self.post(CANCEL, {"placement_id": str(attempt["placement_id"]), "reason": wire})
        except Exception as error:
            self.log(f"runner.runplace cancel_failed error={type(error).__name__}")

    def _fields(self, order: Order, placement: str, target: str) -> dict[str, object]:
        return seal.placement_fields(
            placement_id=placement,
            operation_id=order.operation_id,
            session_id=order.session_id,
            source=self.device,
            target=target,
        )

    async def _transfer(self, order: Order, exported: Path, placement: str, target: str, *, follow: _Follow) -> bool:
        """Stream the sealed order and workspace to the target (module docstring, step 2); True once it answered `S`.
        Without the last record `D` the target never starts, so the command may have started only from there on."""
        keys = self.peer_keys(target, order.org_id)
        if keys is None:  # the hub's lease or transfer window ends the attempt; this device decides nothing
            self.log(f"runner.runplace target_unverified placement_id={placement} device_id={target}")
            return False
        try:
            size, sha = await bulkio.run(_measure, exported)
        except FileNotFoundError:  # a run taken up after a restart whose workspace this device could not keep
            await self._gone(placement)
            return False
        if size == 0:
            raise OperationFailed("upstream_error", retryable=True, message="The exported workspace is empty.")
        parts = -(-size // seal.PART_BYTES)
        workspace: dict[str, object] = {"bytes": size, "parts": parts, "sha256": sha}
        key = seal.new_key()
        fields = self._fields(order, placement, target)
        sealed = seal.seal_order(
            keys.kem,
            fields,
            {
                "command": order.command,
                "cpus": order.cpus,
                "cwd": order.cwd,
                "digest": order.digest,
                "key": b64u_encode(key),
                "kind": order.kind,
                "task_id": order.task_id,
                "timeout_seconds": order.timeout_seconds,
                "vault": list(order.vault),
                "workspace": workspace,
                **({} if order.files is None else {"files": order.files}),
                **({} if order.model is None else {"model": True}),
            },
        )
        sig = seal.sign_order(self.signing, fields, sealed)
        started = self.clock()
        try:
            async with stream.opened(self.client, placement, "workspace", "source", connect=self.connect) as socket:
                await socket.send(stream.sealed_record(stream.ORDER, sealed, sig))
                with sealfile.open_read(exported) as source:
                    for index in range(parts):
                        piece = await bulkio.run(source.read, seal.PART_BYTES)
                        part = seal.seal_part(key, fields, workspace, index, piece)
                        await socket.send(stream.part_record(index, part))
                follow.begun = True
                await socket.send(stream.DONE)
                kind, _body = await stream.receive(socket, STORED_SECONDS)
        except stream.StreamBroken as broken:
            self.log(f"runner.runplace transfer_broken placement_id={placement} cause={broken}")
            return False
        if kind != stream.STORED:
            # the peer's reason is not logged: a log line carries only what this device knows (no peer text)
            seen = "refused" if kind == stream.REFUSED else "other"
            self.log(f"runner.runplace transfer_refused placement_id={placement} record={seen}")
            return False
        self.log(
            f"runner.runplace transferred placement_id={placement} device_id={target} bytes={size}"
            f" ms={int((self.clock() - started) * 1000)}"
        )
        return True

    async def _gone(self, placement: str) -> None:
        """The workspace is gone and the attempt has not started: `GONE` once the target joins the stream, because it
        still waits for the workspace. One that does not join may hold it already and be about to start, so its attempt
        goes on: the next answer of the hub tells."""
        try:
            async with stream.opened(self.client, placement, "workspace", "source", connect=self.connect):
                pass
        except stream.StreamBroken as broken:
            self.log(f"runner.runplace workspace_gone placement_id={placement} cause={broken}")
            return
        raise Unstarted("upstream_error", retryable=True, message=GONE)

    async def _result(
        self,
        order: Order,
        placement: str,
        target: str,
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None,
        *,
        follow: _Follow,
    ) -> dict[str, Any] | None:
        """Take the result over `result` (module docstring, step 4); None when the stream broke before the result was
        recorded (asked again). `T` goes to the target only after `record` stored the result here; a stream that breaks
        after `record` (the `T` not sent, a socket that ended at a restart of the hub) still answers the recorded
        result, so the run ends with it once and `record` never runs a second time for the same run (Review 2 of #1776
        on 56ee392). The target keeps its sealed copy until the hub's `keep_until` and then drops it."""
        keys = self.peer_keys(target, order.org_id)
        if keys is None:
            return _ended("error", "vm_lost")
        fields = self._fields(order, placement, target)
        recorded: Mapping[str, Any] | None = None
        try:
            async with stream.opened(self.client, placement, "result", "source", connect=self.connect) as socket:
                kind, body = await stream.receive(socket, stream.PAIR_SECONDS)
                if kind != stream.RESULT:
                    raise stream.StreamBroken("record_invalid")
                sealed, sig = stream.sealed_body(body)
                try:
                    seal.verify_result(keys.sig, fields, sealed, sig)
                    result = seal.open_result(self.kem, fields, sealed)
                except CryptoError as refused:
                    self.log(f"runner.runplace result_refused placement_id={placement} code={refused.code}")
                    return _ended("error", "vm_lost")
                transfer = result.pop("files_transfer", None)
                if transfer is not None and order.files is not None and order.files_to is not None:
                    follow.held = dict(result)
                    await self._files(socket, transfer, fields, order)
                follow.held = None  # this delivery ends the run, also one without the files an earlier one had named
                if record is not None:
                    await record(result)
                recorded = result
                await socket.send(stream.TAKEN)
        except stream.StreamBroken as broken:
            if recorded is not None:
                self.log(f"runner.runplace result_untaken placement_id={placement} cause={broken}")
                return dict(recorded)
            self.log(f"runner.runplace result_broken placement_id={placement} cause={broken}")
            await self.sleep(self.poll)
            return None
        return dict(result)

    async def _files(self, socket: stream.Socket, transfer: object, fields: Mapping[str, object], order: Order) -> None:
        """Take the archive of the run's result files after its result (ADR-2488) and write it to `files_to`.

        One that does not open, is not whole or cannot be written here (a full disk) is dropped and the result still
        counts (the caller finds no archive and says so); its parts are read to the end, so the target gets its `T`.
        `StreamBroken` begins the phase again, without the parts that came before it. An archive larger than what the
        run may hand over is not read at all: the target's word never fills this disk."""
        out, ask = order.files_to, resultfiles.ask_of(order.files)
        assert out is not None
        assert ask is not None
        refused: str | None = None  # the failure's name, never the failure: its traceback holds this frame with the key
        assembler: seal.Assembler | None = None
        sink: BinaryIO | None = None
        try:
            key, archive = seal.check_transfer(transfer)
            if int(str(archive["bytes"])) > resultfiles.archive_bytes(ask):
                self.log(f"runner.runplace files_refused placement_id={fields['placement_id']} error=size_exceeded")
                return
            assembler = seal.Assembler(key, fields, archive)
            sink = sealfile.open_write(out)
        except (CryptoError, OSError) as error:
            refused = type(error).__name__
        try:
            while True:
                kind, body = await stream.receive(socket, stream.PAIR_SECONDS)
                if kind == stream.DONE:
                    break
                if kind != stream.PART:
                    raise stream.StreamBroken("record_invalid")
                if refused is None and assembler is not None and sink is not None:
                    try:
                        await bulkio.run(sink.write, assembler.add(*stream.part_body(body)))
                    except (CryptoError, OSError) as error:
                        refused = type(error).__name__
        except stream.StreamBroken:
            with contextlib.suppress(OSError):  # a later delivery may bring no archive: no part of this one stays
                await bulkio.run(out.unlink)
            raise
        finally:
            if sink is not None:
                try:
                    sink.close()
                except OSError as error:
                    refused = type(error).__name__
        if refused is None and assembler is not None:
            with contextlib.suppress(CryptoError):
                assembler.done()
                return
        cause = refused or CryptoError.__name__
        self.log(f"runner.runplace files_refused placement_id={fields['placement_id']} error={cause}")
        with contextlib.suppress(OSError):
            await bulkio.run(out.unlink)


@dataclass
class _Follow:
    """What the source knows of the attempts of one run."""

    known: set[str] = field(default_factory=set)
    asked: bool = False
    """The hub may hold a ticket of the run: true from its first ask."""
    ending: asyncio.Future[None] | None = None
    """The one task that ends the run's attempt and ticket at the hub (`Source._leave`), from the first early end."""
    attempt: Mapping[str, Any] | None = None
    """The newest attempt the hub answered while the run goes on (`run` ends it on any failure)."""
    begun: bool = False
    """The command of the newest attempt may have started: the target may hold the whole workspace, or the hub said
    so. Never false while it is unknown."""
    held: dict[str, Any] | None = None
    """The checked result whose files are still on their way (ADR-2488); `run` ends with it when they never come."""


def _measure(path: Path) -> tuple[int, str]:
    """The plain size and the b64u SHA-256 of a sealed scratch file, read once in parts."""
    hasher = hashlib.sha256()
    size = 0
    with sealfile.open_read(path) as source:
        while True:
            piece = source.read(seal.PART_BYTES)
            if not piece:
                break
            size += len(piece)
            hasher.update(piece)
    return size, b64u_encode(hasher.digest())


def _impossible(answer: Mapping[str, Any]) -> Unstarted:
    """The run's failure for the hub's end of its ticket (`impossible`), with the hub's message: retryable after a
    wait the hub bounded (`wait`), not for a size no device can ever hold. A model access the hub refuses (`model`,
    ADR-2970) is a fault of the parameters."""
    if answer.get("reason") == "model":
        return Unstarted("params_invalid", message=str(answer.get("message") or "The model access was refused."))
    waited = answer.get("reason") == "wait"
    return Unstarted(
        "workvm_unavailable",
        retryable=waited,
        retry_after=ASK_AGAIN_S if waited else None,
        message=str(answer.get("message") or "No device can ever hold this VM size.")[:400],
    )


def _lost() -> dict[str, Any]:
    """The end of a run whose command started, or may have, on a device it is lost on: it never runs twice."""
    return {**_ended("error", VM_LOST), "tail": MAY_HAVE_RUN}


def _ended(state: str, reason: str) -> dict[str, Any]:
    """A result of a run that ended without a result of its target (cancelled before, or lost after the start)."""
    return {
        "state": state,
        "exit_code": None,
        "duration_ms": 0,
        "ready_ms": 0,
        "summary": None,
        "log": None,
        "tail": "",
        "reason": reason,
    }
