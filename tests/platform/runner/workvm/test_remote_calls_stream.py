"""The calls of a placed work VM over the device sockets (ML-18 of docs/platform/runner-host-inventory.md, "Stream";
`agent_runner.workvm.calls`, the phase `calls` of `agent_runner.runplace.stream` and `agent_hub.runplace.stream`).

Each device is the runner's own `Channel`, attached as `agent_runner.sync.ws` attaches it; between them stands the hub's
own `agent_hub.runplace.stream.Channels`, which pairs the ends, counts the credit and hands every frame of one device's
socket to the other's (`Device` is the socket as the hub sees it). Its admission answers like
`agent_hub.workplace.stream.admitted` and, for a source's end, hints the target (`work.call`), which joins its end
(`Calls.join`).

The work is that of `test_remote_shell.py` (the manager's calls with its own argv builders and parsers): through the
VM's own shell, and through the placed path with the VM on another device and on the session's own device. The answers,
the workspace with its modes and uncommitted files, and the calls that reached each VM are the same, every command ran
once - also when the source's socket ends while a `wait` is open and when the stream closed idle between two calls.
Every frame stays under the socket's frame bound with fragments of at most 40 KiB, and nothing of a command, a file or
an output passes the hub in the clear.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_hub.runplace import stream as hub_stream
from agent_hub.stream.ws import MAX_FRAME_BYTES
from agent_hub.vault.store import MAX_VM_MINUTES
from agent_runner.crypto.errors import CryptoError
from agent_runner.runplace import stream
from agent_runner.runplace.source import Keys
from agent_runner.workvm import calls, jobs, remote
from tests.platform.runner.workvm.test_remote_processes import AGENT, ECHO, FLOOD, STREAM, Program, drive, until
from tests.platform.runner.workvm.test_remote_shell import JOBS, SimVm, ran_once, tar_of, work

PLACEMENT = "0193002d-0000-7000-8000-0000000000d1"
SESSION = "0193002d-0000-7000-8000-0000000000c1"
A = "0193002d-0000-7000-8000-0000000000a1"
B = "0193002d-0000-7000-8000-0000000000b1"
ORG = "0193002d-0000-7000-8000-0000000000e1"


class Device:
    """One device: its runner's `Channel` and its socket as the hub sees it (`hub_stream.Sink`)."""

    def __init__(self, hub: Hub, device_id: str) -> None:
        self.hub = hub
        self.device_id = UUID(device_id)
        self.close_code: int | None = None
        self.channel = stream.Channel()
        self.channel.attach(self._send)
        self.kem = X25519PrivateKey.generate()
        self.signing = Ed25519PrivateKey.generate()
        self.calls: calls.Calls | None = None

    @property
    def keys(self) -> Keys:
        return Keys(kem=self.kem.public_key().public_bytes_raw(), sig=self.signing.public_key().public_bytes_raw())

    async def _send(self, text: str) -> None:
        """A frame of this device's runner to the hub."""
        assert len(text.encode()) <= MAX_FRAME_BYTES
        self.hub.frames.append(json.loads(text))
        frame = json.loads(text)
        await self.hub.channels.frame(self, frame, admit=self.hub.admit, audit=self.hub.audit, calls=True)

    def offer_data(self, text: str) -> bool:
        """A frame of the hub to this device's socket, read by its runner in order."""
        assert len(text.encode()) <= MAX_FRAME_BYTES
        asyncio.get_running_loop().call_soon(self.channel.deliver, json.loads(text))
        return True

    async def socket_ended(self) -> None:
        """The device socket ends: the runner's ends break, the hub closes every transfer it has an end in, and the
        daemon's next socket attaches the channel again."""
        self.channel.detach()
        await self.hub.channels.left(self, audit=self.hub.audit)
        self.channel.attach(self._send)


class Hub:
    """The hub's `Channels` with an admission of the placement's recorded source and target, which hints the target."""

    def __init__(self, *, same: bool = False) -> None:
        self.channels = hub_stream.Channels()
        self.frames: list[dict[str, Any]] = []
        self.audited: list[tuple[str, Mapping[str, Any]]] = []
        self.hints = 0
        self.source = Device(self, A)
        self.target = self.source if same else Device(self, B)

    async def admit(self, device: UUID, placement: UUID, phase: str, role: str) -> bool:
        expected = self.source if role == "source" else self.target
        if phase != hub_stream.CALLS or device != expected.device_id or str(placement) != PLACEMENT:
            return False
        if role == "source":  # the hint `work.call` to the target, after the check
            self.hints += 1
            assert self.target.calls is not None
            asyncio.get_running_loop().call_soon(self.target.calls.join, str(placement))
        return True

    async def audit(self, action: str, device: UUID, placement: UUID, detail: Mapping[str, Any]) -> None:
        self.audited.append((action, dict(detail)))

    def fields(self) -> dict[str, object]:
        return calls.call_fields(
            placement_id=PLACEMENT,
            session_id=SESSION,
            source=str(self.source.device_id),
            target=str(self.target.device_id),
        )

    def placed(
        self, vm: SimVm, scratch: Path, *, idle: float | None = None, spawn: remote.Spawn | None = None
    ) -> remote.RemoteShell:
        """The placement on both ends: the target serves `vm`, the source's shell reaches it over the stream."""
        source = self.source

        def peer(device: str, org: str) -> Keys | None:
            return source.keys if (device, org) == (str(source.device_id), ORG) else None

        self.target.calls = calls.Calls(self.target.channel, kem=self.target.kem, peer_keys=peer)
        self.target.calls.add(self.fields(), org=ORG, shell=vm, scratch=scratch / "kept", spawn=spawn)
        key = remote.new_key()
        opener = calls.source_opener(
            source.channel, self.fields(), key, target_kem=self.target.keys.kem, signing=source.signing
        )
        return remote.RemoteShell(opener, remote.RecordSeal(key, PLACEMENT), idle=idle)

    def data(self) -> list[dict[str, Any]]:
        return [frame for frame in self.frames if frame["type"] == "run.data"]


def _raw(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _plain(hub: Hub) -> bytes:
    return b"".join(_raw(frame["data"]) for frame in hub.data())


@pytest.mark.parametrize("same", [False, True], ids=["two-devices", "one-device"])
def test_the_work_over_the_device_sockets_equals_the_vms_own_shell(tmp_path: Path, same: bool) -> None:
    """The acceptance of the stream: the work through the device sockets gives the answers, the workspace and the calls
    of the VM's own shell, each command once; one stream carried it; every frame stays under the socket's bound with
    fragments of at most 40 KiB; the hub saw no command, file or output in the clear."""

    async def scene() -> tuple[dict[str, Any], dict[str, Any], Hub]:
        local_vm = SimVm(tmp_path / "local")
        local = await work(local_vm, tmp_path)
        hub = Hub(same=same)
        vm = SimVm(tmp_path / "placed")
        shell = hub.placed(vm, tmp_path / "target")
        placed = await work(shell, tmp_path)
        await shell.close()
        await asyncio.sleep(0.05)
        ran_once(vm, local_vm)
        return local, placed, hub

    local, placed, hub = asyncio.run(scene())
    assert placed == local
    assert hub.hints == 1
    assert [action for action, _ in hub.audited] == ["run_stream.connect", "run_stream.close"]
    assert all(detail["phase"] == "calls" for _, detail in hub.audited)
    assert hub.channels.transfers == {}
    assert all(len(_raw(frame["data"])) <= hub_stream.FRAGMENT_BYTES for frame in hub.data())
    seen = _plain(hub)
    for clear in (b"bin/run.sh", b"hello", b"not committed yet", b"out-one", b"sleep 30", jobs.HELPER.encode()):
        assert clear not in seen


def test_a_workspace_larger_than_a_fragment_arrives_byte_for_byte(tmp_path: Path) -> None:
    """A push of 256 KiB: its records of 64 KiB travel as fragments of at most 40 KiB (`more` while one goes on) against
    the receiver's credit, and the VM holds the file byte for byte, applied once."""
    big = {"big.bin": (0o640, bytes(range(256)) * 1024)}

    async def scene() -> tuple[Hub, SimVm, int]:
        hub = Hub()
        vm = SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path)
        pushed = await shell(["sudo", "-n", jobs.HELPER, "apply", "."], stdin=tar_of(big), timeout=60.0, limit=64)
        await shell.close()
        return hub, vm, pushed.returncode

    hub, vm, code = asyncio.run(scene())
    assert code == 0
    assert (vm.root / "big.bin").read_bytes() == big["big.bin"][1]
    assert (vm.root / "big.bin").stat().st_mode & 0o777 == 0o640
    assert [call[3] for call in vm.calls] == ["apply"]
    assert any(frame["more"] for frame in hub.data())
    assert all(len(_raw(frame["data"])) <= hub_stream.FRAGMENT_BYTES for frame in hub.data())


def test_the_stream_closes_when_idle_and_the_next_call_opens_it_again(tmp_path: Path) -> None:
    """No call open for `idle`: the source leaves, the target's end follows, the hub holds no transfer. The next call
    opens a new stream with the same key, the target serves it with the same server (what it ran stays known)."""

    async def scene() -> tuple[Hub, SimVm, remote.RemoteServer | None, remote.RemoteServer | None]:
        hub = Hub()
        vm = SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path, idle=0.05)
        version = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        assert hub.target.calls is not None
        first = hub.target.calls.server(PLACEMENT)
        await asyncio.sleep(0.3)
        assert hub.channels.transfers == {}
        version = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        second = hub.target.calls.server(PLACEMENT)
        await shell.close()
        await asyncio.sleep(0.05)
        return hub, vm, first, second

    hub, vm, first, second = asyncio.run(scene())
    assert first is not None
    assert first is second
    assert first.executions == 2
    assert [call[3] for call in vm.calls] == ["version", "version"]
    assert hub.hints == 2
    assert [action for action, _ in hub.audited] == ["run_stream.connect", "run_stream.close"] * 2


def test_a_socket_that_ends_while_a_wait_is_open_runs_no_command_twice(tmp_path: Path) -> None:
    """The source's device socket ends while a `wait` is open: the wait is repeated under its ID on a new stream, which
    the target joins again once its old end left; the job's start and wait reached the VM once each."""

    async def scene() -> tuple[jobs.JobView, SimVm, Hub]:
        hub = Hub()
        vm = SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path)
        spec = jobs.start_input("sleep 1; echo done", [], None)
        await shell(jobs.start_argv(JOBS[0], "/workspace", None), stdin=spec, timeout=30.0, limit=4096)
        waiting = asyncio.ensure_future(
            shell(jobs.wait_argv(JOBS[0], None, 4096, 10), stdin=None, timeout=40.0, limit=8192)
        )
        await asyncio.sleep(0.2)
        await hub.source.socket_ended()
        answer = await asyncio.wait_for(waiting, 15.0)
        await shell.close()
        await asyncio.sleep(0.05)
        return jobs.parse_wait(answer, job_id=JOBS[0], command="sleep 1; echo done", limit=4096), vm, hub

    view, vm, hub = asyncio.run(scene())
    assert (view.state, view.exit_code, view.output) == ("exited", 0, "done\n")
    assert [call[3] for call in vm.calls] == ["start", "wait"]
    assert vm.started[JOBS[0]] == 1
    assert hub.hints == 2


@pytest.mark.parametrize("same", [False, True], ids=["two-devices", "one-device"])
def test_a_long_lived_process_runs_over_the_device_sockets(tmp_path: Path, same: bool) -> None:
    """A screencast nobody reads and the relay of a job on one stream, as on one device: the relay's bytes go both ways
    and a call is answered while the screencast's window is full; every record of a process is one fragment. The
    source's socket ends: both are lost, the target ends their processes, and none is started again."""
    data = bytes(range(256)) * 1200

    async def scene() -> None:
        hub = Hub(same=same)
        flood, echo = Program(FLOOD), Program(ECHO)

        async def spawn(argv: Any) -> Any:
            return await (flood if list(argv) == STREAM else echo)(argv)

        shell = hub.placed(SimVm(tmp_path / "vm"), tmp_path, spawn=spawn)
        screencast = await shell.spawn(STREAM)
        await until(lambda: screencast._room == 0)
        relay = await shell.spawn(AGENT)
        assert await asyncio.wait_for(drive(relay, data), 20.0) == (data + b"total %d" % len(data), 3)
        version = await asyncio.wait_for(shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64), 5.0)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        assert not any(frame["more"] for frame in hub.data())
        lost = await shell.spawn(AGENT)
        await hub.source.socket_ended()
        ended = await asyncio.wait_for(asyncio.gather(screencast.wait(), lost.wait()), 10.0)
        assert list(ended) == [remote.LOST] * 2
        assert hub.target.calls is not None
        server = hub.target.calls.server(PLACEMENT)
        assert server is not None
        await until(lambda: server.processes == 0)
        assert (len(flood.argvs), len(echo.argvs), hub.hints) == (1, 2, 1)
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize("same", [False, True], ids=["two-devices", "one-device"])
def test_a_relay_that_starts_late_has_the_longest_release_of_a_key_left(tmp_path: Path, same: bool) -> None:
    """The hub counts `CALLS_SECONDS` from the pairing: on an old stream a relay starts on a new one, whose place the
    old one gave back, and has at least the longest release of a key (ADR-101) before the hub ends it."""
    assert hub_stream.CALLS_SECONDS - remote.RENEW_SECONDS >= MAX_VM_MINUTES * 60

    async def scene() -> None:
        hub = Hub(same=same)
        shell = hub.placed(SimVm(tmp_path / "vm"), tmp_path, spawn=Program(ECHO))
        now = [0.0]
        shell.clock = lambda: now[0]
        screencast = await shell.spawn(STREAM)
        [old] = hub.channels.transfers.values()
        now[0] = remote.RENEW_SECONDS
        relay = await asyncio.wait_for(shell.spawn(AGENT), 10.0)
        [new] = hub.channels.transfers.values()
        assert new is not old
        assert (screencast.returncode, hub.hints) == (remote.LOST, 2)
        assert await asyncio.wait_for(drive(relay, b"late"), 10.0) == (b"latetotal 4", 3)
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize("same", [False, True], ids=["two-devices", "one-device"])
def test_a_wait_open_during_the_renewal_survives_it(tmp_path: Path, same: bool) -> None:
    """A relay that starts late replaces the old stream while a `wait` is open there: the wait is repeated under its ID
    on the new stream and answered; the job's start and its wait reached the VM once each, and the relay runs on."""

    async def scene() -> tuple[jobs.JobView, SimVm, Hub]:
        hub = Hub(same=same)
        vm = SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path, spawn=Program(ECHO))
        now = [0.0]
        shell.clock = lambda: now[0]
        spec = jobs.start_input("sleep 2; echo done", [], None)
        await shell(jobs.start_argv(JOBS[0], "/workspace", None), stdin=spec, timeout=30.0, limit=4096)
        waiting = asyncio.ensure_future(
            shell(jobs.wait_argv(JOBS[0], None, 4096, 10), stdin=None, timeout=40.0, limit=8192)
        )
        await until(lambda: len(vm.calls) == 2)
        now[0] = remote.RENEW_SECONDS
        relay = await asyncio.wait_for(shell.spawn(AGENT), 10.0)
        assert not waiting.done()
        answer = await asyncio.wait_for(waiting, 15.0)
        assert await asyncio.wait_for(drive(relay, b"late"), 10.0) == (b"latetotal 4", 3)
        await shell.close()
        return jobs.parse_wait(answer, job_id=JOBS[0], command="sleep 2; echo done", limit=4096), vm, hub

    view, vm, hub = asyncio.run(scene())
    assert (view.state, view.exit_code, view.output) == ("exited", 0, "done\n")
    assert [call[3] for call in vm.calls] == ["start", "wait"]
    assert vm.started[JOBS[0]] == 1
    assert hub.hints == 2


def test_a_key_the_source_did_not_sign_reaches_no_vm(tmp_path: Path) -> None:
    """The target reads the source's keys from its own verified logs: a key record signed by another device ends the
    stream before any call, and the source's call fails after its attempts; the VM sees nothing."""

    async def scene() -> SimVm:
        hub = Hub()
        vm = SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path)
        assert hub.target.calls is not None
        stranger = Device(hub, "0193002d-0000-7000-8000-0000000000f1")
        hub.target.calls.peer_keys = lambda _device, _org: stranger.keys
        with pytest.raises(remote.LinkBroken):
            await shell(jobs.version_argv(), stdin=None, timeout=5.0, limit=64)
        await shell.close()
        return vm

    assert asyncio.run(scene()).calls == []


def test_the_call_key_opens_only_for_its_placement_and_target() -> None:
    target, other = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    signer = Ed25519PrivateKey.generate()
    fields = calls.call_fields(placement_id=PLACEMENT, session_id=SESSION, source=A, target=B)
    key = remote.new_key()
    sealed = calls.seal_key(target.public_key().public_bytes_raw(), fields, key)
    sig = calls.sign_key(signer, fields, sealed)
    calls.verify_key(signer.public_key().public_bytes_raw(), fields, sealed, sig)
    assert calls.open_key(target, fields, sealed) == key
    moved = {**fields, "placement_id": "0193002d-0000-7000-8000-0000000000d2"}
    for opener, placement in ((other, fields), (target, moved)):
        with pytest.raises(CryptoError):
            calls.open_key(opener, placement, sealed)
    with pytest.raises(CryptoError):
        calls.verify_key(Ed25519PrivateKey.generate().public_key().public_bytes_raw(), fields, sealed, sig)
    with pytest.raises(CryptoError):
        calls.verify_key(signer.public_key().public_bytes_raw(), moved, sealed, sig)


def test_an_end_the_hub_refuses_busy_is_opened_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A socket whose places are taken refuses `busy`: the source opens its end again after `BUSY_SECONDS`, at most
    `BUSY_TRIES` times; any other refusal breaks at once."""
    monkeypatch.setattr(calls, "BUSY_SECONDS", 0.0)
    signer = Ed25519PrivateKey.generate()
    kem = X25519PrivateKey.generate().public_key().public_bytes_raw()
    fields = calls.call_fields(placement_id=PLACEMENT, session_id=SESSION, source=A, target=B)

    def connector(refusals: list[str]) -> tuple[stream.Connect, list[bytes | str]]:
        sent: list[bytes | str] = []

        class End:
            async def send(self, message: bytes | str) -> None:
                sent.append(message)

            async def recv(self) -> bytes | str:
                await asyncio.sleep(10)
                return b""

        @contextlib.asynccontextmanager
        async def connect(placement: str, phase: str, role: str) -> AsyncIterator[stream.Socket]:
            assert (placement, phase, role) == (PLACEMENT, "calls", "source")
            if refusals:
                raise stream.StreamBroken(refusals.pop(0))
            yield End()

        return connect, sent

    async def opened(refusals: list[str]) -> list[bytes | str]:
        connect, sent = connector(refusals)
        opener = calls.source_opener(None, fields, remote.new_key(), target_kem=kem, signing=signer, connect=connect)
        async with opener():
            pass
        return sent

    sent = asyncio.run(opened(["busy"] * (calls.BUSY_TRIES - 1)))
    assert len(sent) == 1
    assert isinstance(sent[0], bytes)
    assert sent[0][:1] == calls.KEY
    for refusals in (["busy"] * calls.BUSY_TRIES, ["not_found"]):
        with pytest.raises(stream.StreamBroken):
            asyncio.run(opened(list(refusals)))
