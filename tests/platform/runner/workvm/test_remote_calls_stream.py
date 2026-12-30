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
import gc
import json
from collections import deque
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any, BinaryIO, cast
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
from tests.platform.forward_loop import forward
from tests.platform.forward_loop import run as run_forward
from tests.platform.runner.workvm.test_remote_processes import AGENT, DEAF, ECHO, FLOOD, STREAM, Program, drive, until
from tests.platform.runner.workvm.test_remote_shell import JOBS, SimVm, ran_once, sealed_scratch, tar_of, work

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
        self.delay = 0.0
        """How long a frame of the hub travels to this device; the frames keep their order (`offer_data`)."""
        self.coming: deque[dict[str, Any]] = deque()

    @property
    def keys(self) -> Keys:
        return Keys(kem=self.kem.public_key().public_bytes_raw(), sig=self.signing.public_key().public_bytes_raw())

    async def _send(self, text: str) -> None:
        """A frame of this device's runner to the hub."""
        assert len(text.encode()) <= MAX_FRAME_BYTES
        self.hub.frames.append(json.loads(text))
        frame = json.loads(text)
        await self.hub.channels.frame(self, frame, admit=self.hub.admit, audit=self.hub.audit, calls=True)

    def drop_refusals(self, start: str) -> None:
        """None waits: the frames are on their way at once."""

    def offer_data(self, text: str, lane: object = None) -> bool:
        """A frame of the hub to this device's socket, read by its runner in order."""
        assert len(text.encode()) <= MAX_FRAME_BYTES
        self.coming.append(json.loads(text))
        loop = asyncio.get_running_loop()
        if self.delay:
            loop.call_later(self.delay, self._arrive)
        else:
            loop.call_soon(self._arrive)
        return True

    def _arrive(self) -> None:
        self.channel.deliver(self.coming.popleft())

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
        self.targets = 0
        """The checks of the target's end: at its opening and, while the stream is open, by the hub's timer."""
        self.running = True
        self.phase = hub_stream.CALLS
        self.source = Device(self, A)
        self.target = self.source if same else Device(self, B)

    async def admit(self, device: UUID, placement: UUID, phase: str, role: str) -> bool:
        expected = self.source if role == "source" else self.target
        self.targets += role == "target"
        if (phase, device, str(placement)) != (self.phase, expected.device_id, PLACEMENT) or not self.running:
            return False
        if role == "source" and self.target.calls is not None:  # the hint `work.call` to the target, after the check
            self.hints += 1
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
        kept = sealed_scratch(scratch / "kept")
        self.target.calls.add(self.fields(), org=ORG, shell=vm, scratch=kept, spawn=spawn)
        return self.shell(remote.new_key(), idle=idle)

    def shell(self, key: bytes, *, idle: float | None = None) -> remote.RemoteShell:
        """A source's shell of the placement whose streams hand the target `key`."""
        opener = calls.source_opener(
            self.source.channel, self.fields(), key, target_kem=self.target.keys.kem, signing=self.source.signing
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


def test_the_end_of_a_placement_the_target_does_not_hold_changes_nothing(tmp_path: Path) -> None:
    """`Calls.remove` of a placement the target never held leaves the one it holds alone; the end of that one drops its
    kept answers, and a repeated end finds nothing."""

    async def scene() -> None:
        hub = Hub()
        shell = hub.placed(SimVm(tmp_path / "vm"), tmp_path)
        held = hub.target.calls
        assert held is not None
        await held.remove(SESSION)  # an ID no placement has
        version = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        server = held.server(PLACEMENT)
        assert server is not None
        assert len(server.kept) == 1
        await held.remove(PLACEMENT)
        assert server.kept == {}
        await held.remove(PLACEMENT)
        assert held.placed == {}
        await shell.close()
        await asyncio.sleep(0.05)

    asyncio.run(scene())


def test_the_end_of_a_placement_ends_what_still_runs_in_its_vm(tmp_path: Path) -> None:
    """`Calls.remove` alone: a call that hangs, a process that runs and one whose start hangs are over when it
    returns."""

    async def scene() -> None:
        hub = Hub()
        deaf = Program(DEAF)
        hung: list[str] = []

        async def hang(name: str) -> Any:
            hung.append(name)
            try:
                await asyncio.Event().wait()
            finally:
                hung.remove(name)

        async def call(_argv: Any, **_options: Any) -> Any:
            await hang("call")

        async def spawn(argv: Any) -> Any:
            return await (deaf(argv) if list(argv) == AGENT else hang("start"))

        shell = hub.placed(cast(SimVm, call), tmp_path, spawn=spawn)
        relay = await shell.spawn(AGENT)
        waiting = [
            asyncio.ensure_future(shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)),
            asyncio.ensure_future(shell.spawn(STREAM)),
        ]
        await until(lambda: sorted(hung) == ["call", "start"])
        held = hub.target.calls
        assert held is not None
        server = held.server(PLACEMENT)
        assert server is not None
        assert (len(server.running), server.processes) == (1, 2)
        await held.remove(PLACEMENT)
        assert (hung, server.running, server.processes) == ([], {}, 0)
        assert await asyncio.wait_for(relay.wait(), 10.0) == remote.LOST
        await until(lambda: deaf.processes[0].returncode is not None)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        await shell.close()

    asyncio.run(scene())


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
def test_relays_that_overlap_each_run_their_whole_time_on_one_stream(tmp_path: Path, same: bool) -> None:
    """The longest release of a key (ADR-101) is 8 hours. A relay that starts 15 hours after the stream and one that
    starts at hour 21, while the first still runs, both answer after their 8 hours on that one stream, beside a
    screencast; the hub's own timer checks the placement every hour and ends the stream once it no longer runs."""
    assert MAX_VM_MINUTES == 8 * 60

    async def scene() -> None:
        hub = Hub(same=same)
        shell = hub.placed(SimVm(tmp_path / "vm"), tmp_path, spawn=Program(ECHO))

        async def hours(count: int) -> None:
            for _ in range(count):
                await forward(hub_stream.STREAM_SECONDS)

        screencast = await shell.spawn(STREAM)
        [opened] = hub.channels.transfers.values()
        await hours(15)
        first = await shell.spawn(AGENT)
        await hours(6)
        second = await shell.spawn(AGENT)
        await hours(2)
        assert await asyncio.wait_for(drive(first, b"first"), 10.0) == (b"firsttotal 5", 3)
        await hours(6)
        assert await asyncio.wait_for(drive(second, b"second"), 10.0) == (b"secondtotal 6", 3)
        assert list(hub.channels.transfers.values()) == [opened]
        assert (hub.hints, hub.targets) == (1, 1 + 29)  # the target's opening, then one check an hour
        assert screencast.returncode is None
        hub.running = False
        await hours(1)
        assert await asyncio.wait_for(screencast.wait(), 10.0) == remote.LOST
        assert hub.channels.transfers == {}
        assert [detail.get("reason") for _, detail in hub.audited] == [None, "expired"]
        assert hub.target.calls is not None
        server = hub.target.calls.server(PLACEMENT)
        assert server is not None
        await until(lambda: server.processes == 0)
        await shell.close()

    run_forward(scene())


@pytest.mark.parametrize("first", ["source", "target"])
@pytest.mark.parametrize("phase", ["workspace", "result", hub_stream.CALLS])
def test_ends_that_open_a_phase_again_at_once_take_no_late_frame(phase: str, first: str) -> None:
    """Both ends leave and open the phase again at once, five times, while the hub's frames for each device are still on
    their way (40 ms to the source, 5 ms to the target): the end of the transfer before, a fragment nobody read and
    credit. Each new transfer pairs and carries its own record first."""

    async def scene() -> Hub:
        hub = Hub()
        hub.phase = phase
        hub.source.delay, hub.target.delay = 0.04, 0.005
        both = asyncio.Barrier(2)

        key = (UUID(PLACEMENT), phase)

        async def end(device: Device, role: str) -> None:
            for number in range(5):
                async with device.channel.connect(PLACEMENT, phase, role) as socket:
                    await socket.send(b"round %d" % number)
                    assert await asyncio.wait_for(socket.recv(), 10.0) == b"round %d" % number
                    opened = hub.channels.transfers[key]
                    await both.wait()
                    with contextlib.suppress(stream.StreamBroken):
                        await socket.send(b"late")
                    while role != first and hub.channels.transfers.get(key) is opened:
                        await asyncio.sleep(0)  # until the other end left; the hub's `run.closed` is then on its way

        await asyncio.wait_for(asyncio.gather(end(hub.source, "source"), end(hub.target, "target")), 30.0)
        await asyncio.sleep(0.1)
        return hub

    hub = asyncio.run(scene())
    assert [detail.get("reason") for _, detail in hub.audited] == [None, f"{first}_left"] * 5
    assert hub.channels.transfers == {}


def test_a_screencast_that_starts_again_at_once_is_read_without_a_break(tmp_path: Path) -> None:
    """A screencast that is read ends with its stream, and the next one starts at once while output and credit of the
    old stream are still on their way (40 ms to the source, 5 ms to the target): the new end grants its window once, so
    the hub ends no transfer with `flow`, and several windows of the new screencast arrive."""

    async def scene() -> Hub:
        hub = Hub()
        hub.source.delay, hub.target.delay = 0.04, 0.005
        shell = hub.placed(SimVm(tmp_path / "vm"), tmp_path, spawn=Program(FLOOD))
        for _ in range(5):
            screencast = await shell.spawn(STREAM)
            size = 4 * remote.WINDOW_BYTES
            assert await asyncio.wait_for(screencast.stdout.readexactly(size), 20.0) == bytes(size)
            await shell.close()
            assert screencast.returncode == remote.LOST
        await asyncio.sleep(0.1)
        return hub

    hub = asyncio.run(scene())
    assert [detail.get("reason") for _, detail in hub.audited] == [None, "source_left"] * 5
    assert hub.hints == 5


def test_a_call_that_times_out_beside_an_upload_leaves_a_stream_that_opens_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call gets no answer in time while another one uploads and waits for credit (50 ms to the target): the source
    leaves the stream and opens the next one at once. The upload's old sender stops with its end, so both calls are
    repeated there without waiting for a limit of the stream, and each reached the VM once."""
    monkeypatch.setattr(remote, "MARGIN", 0.2)
    big = {"big.bin": (0o640, bytes(8 << 20))}

    async def scene() -> tuple[Hub, SimVm]:
        hub = Hub()
        hub.target.delay = 0.05
        vm = SimVm(tmp_path / "vm")
        asked, going = asyncio.Event(), asyncio.Event()

        async def held(argv: Any, **options: Any) -> Any:
            if argv[3] == "version":
                monkeypatch.setattr(remote, "MARGIN", 30.0)  # the first attempt already waits with the short one
                asked.set()
                await going.wait()
            return await vm(argv, **options)

        shell = hub.placed(cast(SimVm, held), tmp_path)
        version = asyncio.ensure_future(shell(jobs.version_argv(), stdin=None, timeout=0.1, limit=64))
        await asyncio.wait_for(asked.wait(), 10.0)
        upload = asyncio.ensure_future(
            shell(["sudo", "-n", jobs.HELPER, "apply", "."], stdin=tar_of(big), timeout=60.0, limit=64)
        )
        await until(lambda: hub.hints == 2)
        going.set()
        answers = await asyncio.wait_for(asyncio.gather(version, upload), 20.0)
        assert jobs.helper_version(answers[0]) == jobs.HELPER_VERSION
        assert answers[1].returncode == 0
        await shell.close()
        await asyncio.sleep(0.1)
        return hub, vm

    hub, vm = asyncio.run(scene())
    assert [detail.get("reason") for _, detail in hub.audited] == [None, "source_left"] * 2
    assert sorted(call[3] for call in vm.calls) == ["apply", "version"]
    assert (vm.root / "big.bin").read_bytes() == big["big.bin"][1]


def test_an_answer_that_travels_longer_than_the_call_may_run_keeps_the_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `pack` whose output needs longer to the source (200 ms each window) than the call's timeout and `MARGIN`: the
    time counts from its last record, so the stream stays, and the relay beside it runs on."""
    monkeypatch.setattr(remote, "MARGIN", 0.9)
    output = bytes(range(256)) * (32 << 10)

    async def pack(_argv: Any, *, out: BinaryIO, **_options: Any) -> jobs.ShellResult:
        out.write(output)
        return jobs.ShellResult(0, b"", False)

    async def scene() -> None:
        hub = Hub()
        hub.source.delay = 0.2
        shell = hub.placed(cast(SimVm, pack), tmp_path, spawn=Program(ECHO))
        relay = await shell.spawn(AGENT)
        loop = asyncio.get_running_loop()
        began = loop.time()
        argv = ["sudo", "-n", jobs.HELPER, "pack", "."]
        answer = await shell(argv, stdin=None, timeout=0.1, limit=len(output))
        assert loop.time() - began > 0.1 + remote.MARGIN
        assert (answer.returncode, answer.stdout == output, answer.truncated) == (0, True, False)
        assert await asyncio.wait_for(drive(relay, b"on"), 10.0) == (b"ontotal 2", 3)
        assert hub.hints == 1
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize("broken", [False, True], ids=["stream-goes-on", "stream-ends"])
def test_a_call_cancelled_within_a_record_breaks_no_stream(tmp_path: Path, broken: bool) -> None:
    """An upload is cancelled after the first fragment of a record, while the second waits for credit: the record is
    still sent whole, so the relay runs on and the next call is answered on the same stream. When the stream ends
    instead, the rest of the record waits for nothing, its failure is no unhandled error, and the next call opens the
    stream again."""

    async def scene() -> None:
        unhandled: list[dict[str, Any]] = []
        asyncio.get_running_loop().set_exception_handler(lambda _loop, context: unhandled.append(context))
        hub = Hub()
        hub.target.delay = 0.05
        shell = hub.placed(SimVm(tmp_path / "vm"), tmp_path, spawn=Program(ECHO))
        relay = await shell.spawn(AGENT)
        end = hub.source.channel.ends[(PLACEMENT, hub_stream.CALLS, "source")]
        uploads: list[asyncio.Future[Any]] = []
        cut = asyncio.Event()

        async def watched(text: str) -> None:
            frame = json.loads(text)
            if frame["type"] == "run.data" and frame["more"] and end.credit == 0:
                cut.set()
                uploads[0].cancel()
            await hub.source._send(text)

        hub.source.channel.attach(watched)
        argv = ["sudo", "-n", jobs.HELPER, "apply", "."]
        uploads.append(asyncio.ensure_future(shell(argv, stdin=bytes(8 << 20), timeout=60.0, limit=64)))
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(uploads[0], 10.0)
        assert cut.is_set()
        if broken:
            await hub.source.socket_ended()
        version = await asyncio.wait_for(shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64), 5.0)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        assert hub.hints == (2 if broken else 1)
        if broken:
            assert await asyncio.wait_for(relay.wait(), 10.0) == remote.LOST
        else:
            assert await asyncio.wait_for(drive(relay, b"on"), 10.0) == (b"ontotal 2", 3)
        await shell.close()
        gc.collect()
        await asyncio.sleep(0.1)
        assert unhandled == []

    asyncio.run(scene())


def test_calls_given_up_within_their_input_leave_nothing_at_the_target(tmp_path: Path) -> None:
    """Uploads cancelled halfway, and one whose input cannot be read, beside a relay that keeps the stream open: the
    target drops the partial input and waits for no more of it, no command runs, and the relay runs on. A call that is
    cancelled after all of it was sent tells the target nothing."""

    async def scene() -> None:
        hub = Hub()
        hub.target.delay = 0.01
        vm = SimVm(tmp_path / "vm")
        kept = tmp_path / "kept"
        shell = hub.placed(vm, tmp_path, spawn=Program(ECHO))
        relay = await shell.spawn(AGENT)

        def collecting() -> int:
            names = [getattr(task.get_coro(), "__name__", "") for task in asyncio.all_tasks()]
            return names.count("_answered")

        argv = ["sudo", "-n", jobs.HELPER, "apply", "."]
        for _ in range(5):
            upload = asyncio.ensure_future(shell(argv, stdin=bytes(8 << 20), timeout=60.0, limit=64))
            await until(lambda: any(path.stat().st_size for path in kept.glob("*/in")))
            assert collecting() == 1
            upload.cancel()
            with pytest.raises(asyncio.CancelledError):
                await upload
            await until(lambda: collecting() == 0)
            assert list(kept.iterdir()) == []
        with pytest.raises(FileNotFoundError):
            await shell(argv, stdin=tmp_path / "absent", timeout=60.0, limit=64)
        await asyncio.sleep(0.1)  # its opening and its end have reached the target
        await until(lambda: collecting() == 0)
        assert (list(kept.iterdir()), vm.calls, shell._given_up) == ([], [], set())
        hub.source.delay = 0.1  # the answer is on its way when the call is cancelled
        whole = asyncio.ensure_future(shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64))
        await until(lambda: len(vm.calls) == 1)
        whole.cancel()
        with pytest.raises(asyncio.CancelledError):
            await whole
        assert not shell._given_up
        assert await asyncio.wait_for(drive(relay, b"on"), 10.0) == (b"ontotal 2", 3)
        assert hub.hints == 1
        await shell.close()

    asyncio.run(scene())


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


def test_a_source_with_a_new_key_is_refused_for_good(tmp_path: Path) -> None:
    """The target took the placement's call key with its first stream and takes only that key again: every stream that
    brings another one, signed by the right source, ends at once with `key_changed`, also each repetition of its call,
    and the VM sees none of them. The server and what it ran stay, and the first key is served as before."""
    logs: list[str] = []

    async def scene() -> tuple[SimVm, Hub, remote.RemoteServer, remote.RemoteServer | None]:
        hub = Hub()
        vm = SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path)
        held = hub.target.calls
        assert held is not None
        held.log = logs.append
        await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        await shell.close()
        await asyncio.sleep(0.05)
        first = held.server(PLACEMENT)
        assert first is not None
        changed = hub.shell(remote.new_key())
        with pytest.raises(remote.LinkBroken):
            await changed(jobs.version_argv(), stdin=None, timeout=5.0, limit=64)
        await changed.close()
        await asyncio.sleep(0.05)
        again = hub.shell(first.seal.key)
        version = await again(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        await again.close()
        await asyncio.sleep(0.05)
        return vm, hub, first, held.server(PLACEMENT)

    vm, hub, first, last = asyncio.run(scene())
    assert last is first
    assert first.executions == 2
    assert [call[3] for call in vm.calls] == ["version", "version"]
    refused = logs.count(f"runner.workvm calls_ended placement={PLACEMENT} reason=key_changed")
    assert refused > 0
    assert refused == hub.hints - 2  # each stream of the new key, none of the two with the first one
    assert hub.channels.transfers == {}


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
    `BUSY_TRIES` times; any other refusal breaks at once. That is longer than the stream of another VM stays open
    without a call, so a place that comes free is found within one attempt."""
    assert calls.BUSY_TRIES * calls.BUSY_SECONDS > remote.IDLE_SECONDS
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


def test_a_target_the_hub_refuses_busy_joins_while_its_source_still_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The places of the target's socket are taken at the hint: the target opens its end again, so the source's one
    stream is paired and its call answered, without a second stream after the 60 s of `unpaired`."""
    monkeypatch.setattr(calls, "BUSY_SECONDS", 0.01)
    refusals = calls.JOIN_TRIES - 1  # the target's last try finds a place

    async def scene() -> tuple[Hub, SimVm, int]:
        hub, vm, refused = Hub(), SimVm(tmp_path / "vm"), 0
        shell = hub.placed(vm, tmp_path)
        assert hub.target.calls is not None

        @contextlib.asynccontextmanager
        async def connect(placement: str, phase: str, role: str) -> AsyncIterator[stream.Socket]:
            nonlocal refused
            if refused < refusals:
                refused += 1
                raise stream.StreamBroken("busy")
            async with hub.target.channel.connect(placement, phase, role) as end:
                yield end

        hub.target.calls.connect = connect
        call = shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        version = await asyncio.wait_for(call, 10.0)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        await shell.close()
        await asyncio.sleep(0.05)
        return hub, vm, refused

    hub, vm, refused = asyncio.run(scene())
    assert refused == refusals
    assert hub.hints == 1
    assert [call[3] for call in vm.calls] == ["version"]


def test_a_newer_hint_ends_the_join_the_hub_still_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The source left and opened a new stream while the target's end is refused `busy`: that end gives up and the
    target joins once for the new hint, not once more after it for a source that is gone."""
    monkeypatch.setattr(calls, "BUSY_SECONDS", 0.0)
    logs: list[str] = []

    async def scene() -> int:
        hub, asked = Hub(), 0
        hub.placed(SimVm(tmp_path / "vm"), tmp_path)
        held = hub.target.calls
        assert held is not None

        @contextlib.asynccontextmanager
        async def connect(_placement: str, _phase: str, _role: str) -> AsyncIterator[stream.Socket]:
            nonlocal asked
            asked += 1
            if asked == 1:
                held.join(PLACEMENT)
            if asked:
                raise stream.StreamBroken("busy" if asked == 1 else "not_found")
            yield cast(Any, None)

        held.connect, held.log = connect, logs.append
        assert held.join(PLACEMENT) is not None
        await asyncio.sleep(0.2)
        task = held.placed[PLACEMENT].task
        assert task is not None
        assert task.done()
        return asked

    assert asyncio.run(scene()) == 2
    ended = f"runner.workvm calls_ended placement={PLACEMENT} reason="
    assert logs == [f"{ended}busy", f"{ended}not_found"]


@pytest.mark.parametrize(("reason", "tries"), [("busy", calls.JOIN_TRIES), ("not_found", 1)])
def test_a_target_gives_up_a_join_after_the_time_its_source_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str, tries: int
) -> None:
    """`busy` to the end: the target stops with the source's `PAIR_SECONDS`; any other refusal ends the join at once."""
    assert calls.JOIN_TRIES * calls.BUSY_SECONDS == stream.PAIR_SECONDS
    monkeypatch.setattr(calls, "BUSY_SECONDS", 0.0)
    logs: list[str] = []

    async def scene() -> int:
        hub, asked = Hub(), 0
        hub.placed(SimVm(tmp_path / "vm"), tmp_path)
        held = hub.target.calls
        assert held is not None

        @contextlib.asynccontextmanager
        async def connect(_placement: str, _phase: str, _role: str) -> AsyncIterator[stream.Socket]:
            nonlocal asked
            asked += 1
            if asked:
                raise stream.StreamBroken(reason)
            yield cast(Any, None)

        held.connect, held.log = connect, logs.append
        joining = held.join(PLACEMENT)
        assert joining is not None
        await asyncio.wait_for(joining, 10.0)
        return asked

    assert asyncio.run(scene()) == tries
    assert logs == [f"runner.workvm calls_ended placement={PLACEMENT} reason={reason}"]
