"""The SSH agent connection of a work VM job, runner side (ADR-101 decision 2, ADR-904 decision 9, stage S1d;
13-work-vm.md section 5, 05-runner.md section 12.3d).

A `workvm_exec` with `ssh_keys` gets its keys opened on this device (`agent_runner.vaultuse.ssh.open_keys`) and an agent
socket in the VM whose requests this module answers. Before the job starts, `SshAgents.open` runs `workvm-job agent
<job>` over the slot's `limactl shell` as a long-lived process (`Link.spawn`), waits up to `READY_SECONDS` for its frame
`(0, "ready")` and then serves its frames (`Forwarding.serve`): each frame is `channel` (4 bytes), `length` (4 bytes,
big-endian) and the payload; a non-empty frame of a channel is one agent message of a client of the socket, answered
by that channel's `ssh.Agent` with one frame; an empty one is the client's end. The answers of the helper are untrusted
(the VM belongs to the session): a frame beyond `ssh.MAX_MESSAGE`, of channel 0 after the ready frame, or a first frame
other than the ready frame ends the forwarding (`broken`).

**Bounded from inside the VM.** At most `MAX_CHANNELS` connections of a job are open at once and at most
`MAX_PER_VM` forwardings run in one VM; a further connection is closed at once without asking the hub, a further
forwarding is refused before the hub is asked (`SshAgents.room`). **The hub decides each use** (rule E-76): each
answer of the hub for the tool `ssh` says how long it stays valid (`valid_seconds`, `ssh.Key.valid_seconds`; without it
the key is dropped, `decision_missing`). Before any message of a connection - a new one or an open one - is answered
after that time, the device asks the hub again for each key (`Link.allowed`, audited by the hub as `vault.use`); within
it, no message asks the hub, so a flood of connections asks it at most once per key in that time. A refusal of the hub
(`rights_denied`, `not_found`) drops that key for good - a revocation, the end of the release, another writer or a
missing confirmation takes effect at the first message after the validity, also on a connection that stays open; when
no key is left the forwarding ends (`refused`). An answer that now says `session_vm_only` (the owner switched the
release to a confirmation per session) drops the key like a refusal unless the job runs in a work VM of scope
`session` of its session (`Forwarding.own_vm`). A hub that cannot be reached serves that connection no key (it is
closed) and keeps the keys; until the hub's `Retry-After` of a `429` or `5xx` has passed - without one, the transport
backoff of the sync client (`agent_runner.sync.backoff.Backoff`, 1 s doubling to 30 s) - every new connection and every
message of an open connection that would ask the hub is closed without asking it, so a loop in the VM cannot drive the
hub while it fails.

**The end, on every path.** The forwarding ends when the helper's stream ends - `ended` when the job reached its end
(the relay stops by itself; asked from the VM, `Link.job_over`), `stopped` when it did not or the VM no longer answers
(the VM went, its channel broke) -, when the job does not start (`stop("not_started")`), when the runner stops
(`stop_all`, `stopped`), when every key was refused (`refused`) or when the helper breaks its protocol (`broken`).
Each end kills the process, drops every private key from memory and writes one audit row `vault.ssh` per key through
the outbox (`Link.audit`: the job, the item's scope, the count of the owner's host entries, the job's connections, the
key's signatures and refusals and the result - never the key, a host or a command) and one log line
`runner.workvm ssh_agent_ended`.

A VM on another device gets a relay only when that device is an own device of the organization, never on a platform
device (`manager.WorkVms.credentials_allowed`, rule E-62). That is asked again whenever the hub is (`Link.may_use`), so
the forwarding ends (`refused`) once the device is no proven own one any more. The relay is a `remote.RemoteProcess`
then: the keys and every decision stay here, only the helper's frames travel, sealed; a stream that breaks ends the
forwarding like a channel to the VM that breaks (`stopped` while the job runs). The device that holds the VM ends the seal, so while the
relay is open it can ask this module for signatures like the VM's root and read the agent's messages; it never sees a
key, and the hub's decision on each use, the hosts of a key and the end of the relay bound it like the VM's root
(ADR-101, "Residual, stated plainly").
"""

from __future__ import annotations

import asyncio
import contextlib
import struct
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner.sync.backoff import Backoff
from agent_runner.vaultuse import ssh
from agent_runner.workvm import jobs
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.records import WorkVm

READY = b"ready"
READY_SECONDS = 10.0
"""How long the relay may take to answer its ready frame (a VM under load answers in well under a second)."""
STOP_WAIT = 5.0
"""How long `stop` waits for the serving task after it killed the process."""
REFUSED_CODES = frozenset(
    {"rights_denied", "not_found", "params_invalid", ssh.SESSION_VM_CODE, ssh.DECISION_MISSING_CODE}
)
"""The codes of a refusal of the hub (`item.ask`) or of an answer the device cannot carry out: the key is dropped. Any
other code (the hub not reached) only closes that connection."""
MAX_CHANNELS = 64
"""The agent connections of one job open at once (a concurrency bound, reason rate); a further one is closed at once,
without asking the hub, until one of them ends."""
MAX_PER_VM = 8
"""The forwardings running at once in one VM (a bound of the device's own relay processes); a further job with SSH keys
is refused before the hub is asked (`manager.SSH_FULL`)."""
FULL = "workvm_ssh_full"
"""The code of `SshAgents.open` beyond `MAX_PER_VM`."""
RESULTS = {"ended": "ok", "stopped": "failed", "not_started": "failed", "refused": "denied", "broken": "failed"}
"""The audit row's result of each end (contracts/audit/vault.ssh.json)."""


class Broken(Exception):
    """The helper answered outside its protocol."""


@dataclass
class Link:
    """How a forwarding reaches the VM, the hub and the audit (injected; production in `service.py`)."""

    spawn: Callable[[WorkVm, Sequence[str]], Awaitable[Any]]
    """Start a long-lived process in the VM (an `asyncio.subprocess.Process` with stdin and stdout pipes)."""
    allowed: Callable[..., Awaitable[str | None]] = ssh.still_allowed
    """The hub's decision on a key for a session at a new connection (context, session, key, `own_vm`: the job runs in
    a work VM of scope `session` of that session): None or the code."""
    audit: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None
    """Writes one audit row through the outbox; None: none (before enrollment)."""
    log: Callable[[str], None] = field(default_factory=lambda: _no_log)
    job_over: Callable[[WorkVm, str], Awaitable[bool]] | None = None
    """Whether the job reached its end (VM, job); False also for a VM that no longer answers. None: not known, the end
    of the relay's stream counts as the job's end."""
    may_use: Callable[[WorkVm], bool] = lambda vm: vm.remote_placement is None
    """Whether the device that runs the VM may use an SSH key (`manager.WorkVms.credentials_allowed`, rule E-62); by
    default only this device may."""
    clock: Callable[[], float] = time.monotonic
    backoff: Callable[[], Backoff] = Backoff
    """The transport backoff of a forwarding while the hub cannot be reached (`agent_runner.sync.backoff`)."""


def _no_log(_line: str) -> None:
    return None


async def read_frame(stream: Any) -> tuple[int, bytes] | None:
    """The next frame of the helper, None at the end of its stream; `Broken` beyond the bound."""
    try:
        head = await stream.readexactly(8)
    except asyncio.IncompleteReadError:
        return None
    channel, size = struct.unpack(">II", head)
    if size > ssh.MAX_MESSAGE:
        raise Broken
    try:
        payload = await stream.readexactly(size)
    except asyncio.IncompleteReadError:
        return None
    return channel, payload


def frame(channel: int, payload: bytes) -> bytes:
    return struct.pack(">II", channel, len(payload)) + payload


class Forwarding:
    """The agent connection of one job (module docstring)."""

    def __init__(
        self,
        link: Link,
        *,
        context: Any,
        vm: WorkVm,
        session: Any,
        job_id: str,
        keys: Sequence[ssh.Key],
        process: Any,
    ) -> None:
        self.link = link
        self.context = context
        self.vm = vm
        self.session = session
        self.job_id = job_id
        self.keys = list(keys)
        self.process = process
        self.agents: dict[int, ssh.Agent] = {}
        self.connections = 0
        self.valid_until: float | None = None
        """Until when the hub's last decision on the keys holds (`Link.clock`); None: ask at the next message."""
        self.hold_until: float | None = None
        """After the hub could not be reached: until when no message asks it again (its `Retry-After`, else the
        transport backoff); None: no hold."""
        self.backoff = link.backoff()
        self.own_vm = vm.scope == "session" and vm.session_id == session.id
        """The job runs in a work VM of scope `session` of its session (the hub's `session_vm_only`)."""
        self.result: str | None = None
        self.task: asyncio.Task[None] | None = None
        self.done = asyncio.Event()

    async def ready(self, timeout: float) -> bool:
        """The relay's first frame is `(0, "ready")` within `timeout`."""
        try:
            first = await asyncio.wait_for(read_frame(self.process.stdout), timeout)
        except (TimeoutError, Broken, ConnectionResetError):  # the last: the stream to another device broke (`remote`)
            return False
        return first == (0, READY)

    async def serve(self) -> None:
        """Answer the helper's frames until its stream ends or the forwarding stops (module docstring)."""
        try:
            while self.result is None:
                found = await read_frame(self.process.stdout)
                if found is None:
                    break
                channel, payload = found
                if channel == 0:
                    raise Broken
                await self._frame(channel, payload)
        except Broken:
            self.result = self.result or "broken"
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            await self._end(self.result or await self._stream_end())

    async def _stream_end(self) -> str:
        """Why the relay's stream ended by itself: `ended` when the job reached its end, `stopped` when it did not or
        the VM no longer answers (the VM went, its channel broke)."""
        if self.link.job_over is None:
            return "ended"
        try:
            over = await self.link.job_over(self.vm, self.job_id)
        except Exception:  # a VM that cannot be asked counts as gone
            over = False
        return "ended" if over else "stopped"

    async def _frame(self, channel: int, payload: bytes) -> None:
        if not payload:
            self.agents.pop(channel, None)
            return
        agent = self.agents.get(channel)
        if agent is None:
            agent = await self._connect(channel)
            if agent is None:
                return
        elif not await self._decided(channel):  # an open connection: the hub's decision may have run out
            self.agents.pop(channel, None)
            return
        await self._send(channel, agent.answer(payload))

    async def _connect(self, channel: int) -> ssh.Agent | None:
        """A new connection: closed at once beyond `MAX_CHANNELS` open ones; else served while the hub's decision is
        valid (`_decided`); None when it serves no key (the connection is closed)."""
        if len(self.agents) >= MAX_CHANNELS:
            await self._send(channel, b"")
            return None
        self.connections += 1
        if not await self._decided(channel):
            return None
        agent = ssh.Agent(self.keys)
        self.agents[channel] = agent
        return agent

    async def _decided(self, channel: int) -> bool:
        """Whether a message of the connection may be answered: the hub's last decision on the keys is still valid
        (`valid_seconds` of its answers), or the hub decides each key again now - a refusal drops the key, no key left
        ends the forwarding (`refused`), a hub out of reach closes the connection (False) and holds every further
        question until `hold_until` (its `Retry-After`, else the transport backoff): within the hold a message is
        refused without asking the hub. Before the hub is asked again, a VM whose device may no longer use a key
        (`Link.may_use`) ends the forwarding like a refusal of every key."""
        now = self.link.clock()
        if self.valid_until is not None and now < self.valid_until:
            return True
        if self.hold_until is not None and now < self.hold_until:
            await self._send(channel, b"")
            return False
        if not self.link.may_use(self.vm):
            for key in self.keys:
                if key.private is not None:
                    key.refused += 1
                    key.forget()
            self.result = "refused"
            return False
        unreachable = False
        for key in [key for key in self.keys if key.private is not None]:
            code = await self.link.allowed(self.context, self.session.id, key, own_vm=self.own_vm)
            if code in REFUSED_CODES:
                key.refused += 1
                key.forget()
            elif code is not None:
                unreachable = True
        usable = [key for key in self.keys if key.private is not None]
        if not usable:
            self.result = "refused"
            return False
        if unreachable:
            self.valid_until = None
            waits = [key.retry_after for key in usable if key.retry_after is not None]
            self.hold_until = now + (max(waits) if waits else self.backoff.next())
            await self._send(channel, b"")
            return False
        self.hold_until = None
        self.backoff.reset()
        self.valid_until = now + min(key.valid_seconds for key in usable)
        return True

    async def _send(self, channel: int, payload: bytes) -> None:
        self.process.stdin.write(frame(channel, payload))
        await self.process.stdin.drain()

    def _kill(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            self.process.kill()

    async def stop(self, result: str) -> None:
        """End the forwarding with `result` (`stopped`, `not_started`) and wait for its end (module docstring)."""
        if self.result is None:
            self.result = result
        self._kill()
        if self.task is None:
            await self._end(self.result)
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.done.wait(), STOP_WAIT)

    async def _end(self, result: str) -> None:
        if self.done.is_set():
            return
        self.done.set()
        self._kill()
        for key in self.keys:  # before the wait: a cancellation there leaves no key either
            key.forget()
        self.agents.clear()
        with contextlib.suppress(Exception):
            await self.process.wait()
        signatures = sum(key.signatures for key in self.keys)
        self.link.log(
            f"runner.workvm ssh_agent_ended workvm_id={self.vm.id} job_id={self.job_id} keys={len(self.keys)}"
            f" connections={self.connections} signatures={signatures} result={result}"
        )
        if self.link.audit is None:
            return
        for key in self.keys:
            await self.link.audit(self._row(key, result))

    def _row(self, key: ssh.Key, result: str) -> dict[str, Any]:
        return {
            "action": "vault.ssh",
            "result": RESULTS[result],
            "task_id": self.session.task_id,
            "session_id": self.session.id,
            "target_kind": "vault_item",
            "target_id": key.item_id,
            "detail": {
                "job_id": self.job_id,
                "scope": key.scope,
                "hosts": key.host_count,
                "connections": self.connections,
                "signatures": key.signatures,
                "refused": key.refused,
                "result": result,
            },
        }


class SshAgents:
    """The forwardings of this device's jobs (module docstring)."""

    def __init__(self, link: Link) -> None:
        self.link = link
        self.running: dict[str, Forwarding] = {}
        self.opening: Counter[str] = Counter()
        """The forwardings of each VM on their way to `running` (counted by `room`)."""

    def room(self, vm: WorkVm) -> bool:
        """Whether one more forwarding may run in the VM (`MAX_PER_VM`, those on their way included)."""
        running = sum(1 for forwarding in self.running.values() if forwarding.vm.id == vm.id)
        return running + self.opening[vm.id] < MAX_PER_VM

    async def open(self, *, context: Any, vm: WorkVm, session: Any, job_id: str, keys: Sequence[ssh.Key]) -> Forwarding:
        """The relay of the job started and ready, served in the background; `WorkVmError` `FULL` beyond `MAX_PER_VM`,
        `workvm_unavailable` when the relay does not answer - then nothing runs and every key is dropped."""
        if not self.room(vm):
            for key in keys:
                key.forget()
            raise WorkVmError(FULL)
        self.opening[vm.id] += 1
        try:
            forwarding = await self._start(context=context, vm=vm, session=session, job_id=job_id, keys=keys)
        finally:
            self.opening[vm.id] -= 1
        self.running[job_id] = forwarding
        forwarding.task = jobs.outliving(self._serve(forwarding))
        self.link.log(
            f"runner.workvm ssh_agent_started workvm_id={vm.id} job_id={job_id} keys={len(keys)}"
            f" hosts={sum(key.host_count for key in keys)}"
        )
        return forwarding

    async def _start(
        self, *, context: Any, vm: WorkVm, session: Any, job_id: str, keys: Sequence[ssh.Key]
    ) -> Forwarding:
        """The relay process started and ready (`open`); `WorkVmError` `workvm_unavailable` otherwise. A start that is
        cancelled or fails in another way drops the keys and ends the relay all the same, and raises on."""
        try:
            process = await self.link.spawn(vm, jobs.agent_argv(job_id))
        except BaseException as error:
            for key in keys:
                key.forget()
            if isinstance(error, (OSError, WorkVmError)):
                raise WorkVmError("workvm_unavailable") from None
            raise
        forwarding = Forwarding(
            self.link, context=context, vm=vm, session=session, job_id=job_id, keys=keys, process=process
        )
        try:
            ready = await forwarding.ready(READY_SECONDS)
        except BaseException:
            await forwarding.stop("not_started")
            raise
        if not ready:
            await forwarding.stop("broken")
            raise WorkVmError("workvm_unavailable")
        return forwarding

    async def _serve(self, forwarding: Forwarding) -> None:
        try:
            await forwarding.serve()
        finally:
            self.running.pop(forwarding.job_id, None)

    async def stop_all(self) -> None:
        """The runner stops: every forwarding ends (`stopped`)."""
        for forwarding in list(self.running.values()):
            await forwarding.stop("stopped")
