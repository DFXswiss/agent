"""The session's side of a placed `test.run` (rule E-92, ADR-1774 gaps V2 and V3, ADR-1776 section 5).

The device decides nothing about the placement (rule E-76): it asks the hub with a work start of kind `run` and
follows the answer. One path for every placement, also one on this device itself:

1. **Ask** (`_ask`): `POST /v1/device/work-start` with a fresh ticket, the cores, the kind `run` and the operation,
   every `QUEUE_POLL` seconds. `unplaced` waits (the hub names why); `impossible` ends the run with the hub's message;
   `placed` names the attempt and its target. A cancel of the run (its session ended, its task closed, the credit ran
   out) is told to the hub (`POST /v1/device/run-placements/cancel`) and ends the run `cancelled`.
2. **Transfer** (`_transfer`), once the target accepted the attempt (it holds the VM) and while it waits for it: the
   order and the exported workspace are sealed to the target's certified device key, which this runner reads from its
   own verified platform log - never from the hub - and stream over `workspace` in the role `source`: the order, every
   part in order, `D`; the target answers `S` once it holds the whole workspace and checked it. A broken stream is begun
   again from the order while the attempt waits for it; nothing ran.
3. **Follow**: the attempt `running` means the target started the command once (`agent_hub.runplace.store`); the run
   waits for `ended`. An attempt that ends before its start (`refused`, `lost`) is placed again by the hub, and the
   next answer names the new attempt; one `lost` after its start ends the run `error` with `vm_lost` - it never runs
   twice.
4. **Result** (`_result`): over `result` in the role `source`; the result's signature is checked against the target's
   key from the verified platform log and it is opened with this device's own key, then `T` lets the target drop its
   copy.

The export is read from the run's scratch directory (sealed with the task's key, `bulkio.scratch_dir`); nothing of it
reaches the hub but sealed parts in flight. No credential leaves this device: vault items named by the run are opened
by the target through the platform's own per-task release (`agent_runner.vaultuse.vm`), as on this device.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner import bulkio, sealfile
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.operations.extensions import OperationFailed
from agent_runner.runplace import seal, stream

QUEUE_POLL = 2.0
"""Seconds between two asks of the same ticket (the hub's retry interval is 3 s)."""
FOLLOW_POLL = 5.0
"""Seconds between two asks while the run is placed elsewhere and runs."""
STORED_SECONDS = 120.0
"""How long the source waits for the target's `S` after its last part."""
TRANSFERS = 5
"""How often one attempt's transfer is begun again before the source lets the attempt's lease decide."""
RUN_MARGIN = 300.0
"""Seconds an attempt may stay `running` past the run's time limit before the source ends the run (`vm_lost`); the
target's own time limit and the hub's lease end it long before."""
RESULT_WAIT = 300.0
"""Seconds after the attempt ended within which the source must take the result, else `result_lost`."""
WORK_START = "/v1/device/work-start"
CANCEL = "/v1/device/run-placements/cancel"


@dataclass(frozen=True)
class Keys:
    """A device's certified keys from the verified platform log (X25519 and Ed25519 public keys)."""

    kem: bytes
    sig: bytes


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


@dataclass
class Source:
    """The session's side (module docstring). Production wiring: `agent_runner.runplace.wiring.source_for`."""

    device: str
    post: Callable[[str, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]
    client: Any
    """The device's signed hub client for the stream (`signer`, `origin`)."""
    peer_keys: Callable[[str], Keys | None]
    kem: Any
    """This device's X25519 private key."""
    signing: Any
    """This device's Ed25519 private key."""
    log: Callable[[str], None]
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    connect: stream.Connect = stream.websocket_connect
    queue_seconds: float = 900.0
    poll: float = QUEUE_POLL
    follow_poll: float = FOLLOW_POLL
    placed: Callable[[str, str], Awaitable[None]] | None = None
    """Called with the run ID and the attempt once the hub placed it (the run's row keeps it for a restart)."""

    async def run(
        self,
        run_id: str,
        order: Order,
        exported: Path,
        *,
        stopped: Callable[[], str | None],
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        """The run's result as the target sealed it (`state`, `exit_code`, `duration_ms`, `summary`, `log`, `tail`,
        `reason`, `ready_ms`, `resources`), or `OperationFailed` when it could not be placed. `record` stores a target's
        result durably on this device; only after it returned does the target learn that its copy may go (`T`), so a
        restart or a lost answer between the two loses nothing - the target offers it again. A run that ended without
        a target's result (cancelled, lost, its transfer or its result lost) is returned unrecorded."""
        ticket = secrets.token_hex(8)
        body = {
            "session_id": order.session_id,
            "ticket": ticket,
            "cpus": order.cpus,
            "kind": "run",
            "operation_id": order.operation_id,
        }
        follow = _Follow()
        deadline = self.clock() + self.queue_seconds
        attempt: Mapping[str, Any] | None = None
        while True:
            reason = stopped()
            if reason is not None:
                await self._cancel(attempt, reason)
                return _ended("cancelled", reason)
            answer = await self._ask(body)
            state = str(answer.get("state"))
            if state == "placed":
                attempt = answer
                done = await self._step(run_id, order, exported, answer, follow=follow, record=record)
                if done is not None:
                    return done
                continue
            if state == "unplaced":
                if self.clock() >= deadline:
                    await self._close(body)
                    raise OperationFailed(
                        "timeout",
                        retryable=True,
                        retry_after=60,
                        message=f"No device could take the test run in time ({answer.get('reason')}).",
                    )
                await self.sleep(self.poll)
                continue
            raise OperationFailed("upstream_error", retryable=True, message="The run's start was closed.")

    async def _step(  # noqa: PLR0911, PLR0912 - each state of the attempt answers apart
        self,
        run_id: str,
        order: Order,
        exported: Path,
        answer: Mapping[str, Any],
        *,
        follow: _Follow,
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None,
    ) -> dict[str, Any] | None:
        """One answer `placed`: transfer, wait, or take the result; a result ends the run. Every wait is bounded: a
        transfer begun `TRANSFERS` times without the target's `S` ends the run (`transfer_failed`, the attempt
        cancelled), an attempt that stays `running` `RUN_MARGIN` past the run's time limit ends it (`vm_lost`), and a
        result not taken within `RESULT_WAIT` after the attempt ended ends it (`result_lost`) - never a wait without an
        end, never a second execution."""
        placement, target = str(answer["placement_id"]), str(answer["device_id"])
        state = str(answer["placement_state"])
        if answer.get("duplicate"):
            raise OperationFailed(
                "upstream_error", message="Another start of this test run carries it; it does not run twice."
            )
        if placement not in follow.known:
            follow.known.add(placement)
            if self.placed is not None:
                await self.placed(run_id, placement)
        now = self.clock()
        if state == "accepted" and placement not in follow.transferred:
            if follow.tries.get(placement, 0) >= TRANSFERS:
                await self._cancel(answer, "operation_ended")
                return _ended("error", "transfer_failed")
            follow.tries[placement] = follow.tries.get(placement, 0) + 1
            if await self._transfer(order, exported, placement, target):
                follow.transferred.add(placement)
            await self.sleep(self.poll)
            return None
        if state == "running":
            since = follow.running.setdefault(placement, now)
            if now - since > order.timeout_seconds + RUN_MARGIN:
                await self._cancel(answer, "operation_ended")
                return _ended("error", "vm_lost")
        if state == "ended":
            since = follow.ended.setdefault(placement, now)
            result = await self._result(order, placement, target, record)
            if result is not None:
                return result
            if now - since > RESULT_WAIT:
                self.log(f"runner.runplace result_lost placement_id={placement}")
                return _ended("error", "result_lost")
            return None
        if state == "lost":
            self.log(f"runner.runplace lost placement_id={placement} device_id={target}")
            return _ended("error", "vm_lost")
        if state == "cancelled":
            return _ended("cancelled", "cancelled")
        await self.sleep(self.follow_poll if state == "running" else self.poll)
        return None

    async def _ask(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415

        while True:
            try:
                answer = await self.post(WORK_START, {**body, "action": "poll"})
            except HubTransportError:
                await self.sleep(self.poll)
                continue
            except HubRefusal as refused:
                if refused.status == 429 or refused.status >= 500:
                    await self.sleep(self.poll)
                    continue
                raise OperationFailed(
                    "workvm_unavailable", retryable=True, retry_after=60, message="Central VM admission unavailable."
                ) from refused
            if answer.get("state") == "impossible":
                waited = answer.get("reason") == "wait"
                raise OperationFailed(
                    "workvm_unavailable",
                    retryable=waited,
                    retry_after=60 if waited else None,
                    message=str(answer.get("message") or "No device can ever hold this VM size.")[:400],
                )
            return answer

    async def _close(self, body: Mapping[str, Any]) -> None:
        try:
            await self.post(WORK_START, {**body, "action": "close"})
        except Exception as error:
            self.log(f"runner.runplace close_failed error={type(error).__name__}")

    async def _cancel(self, attempt: Mapping[str, Any] | None, reason: str) -> None:
        if attempt is None:
            return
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

    async def _transfer(self, order: Order, exported: Path, placement: str, target: str) -> bool:
        """Stream the sealed order and workspace to the target (module docstring, step 2); True once it answered `S`."""
        keys = self.peer_keys(target)
        if keys is None:
            self.log(f"runner.runplace target_unverified placement_id={placement} device_id={target}")
            return False
        size, sha = await bulkio.run(_measure, exported)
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

    async def _result(
        self,
        order: Order,
        placement: str,
        target: str,
        record: Callable[[Mapping[str, Any]], Awaitable[None]] | None,
    ) -> dict[str, Any] | None:
        """Take the result over `result` (module docstring, step 4); None when the stream broke (asked again). `T` goes
        to the target only after `record` stored the result here."""
        keys = self.peer_keys(target)
        if keys is None:
            return _ended("error", "vm_lost")
        fields = self._fields(order, placement, target)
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
                if record is not None:
                    await record(result)
                await socket.send(stream.TAKEN)
        except stream.StreamBroken as broken:
            self.log(f"runner.runplace result_broken placement_id={placement} cause={broken}")
            await self.sleep(self.poll)
            return None
        return dict(result)


@dataclass
class _Follow:
    """What the source knows of the attempts of one run."""

    known: set[str] = field(default_factory=set)
    transferred: set[str] = field(default_factory=set)
    tries: dict[str, int] = field(default_factory=dict)
    running: dict[str, float] = field(default_factory=dict)
    ended: dict[str, float] = field(default_factory=dict)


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
