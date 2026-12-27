"""A work VM on another device than its session's: the work goes on as on the session's own device (ML-18 of
docs/platform/runner-host-inventory.md, second part; `agent_runner.workvm.remote`; the owner's acceptance of
2026-12-22: "a test that starts the VM on a device other than the session's and shows the work continues - same
workspace, outputs, exit codes, each command once; one device and two").

The same work runs three times, each in a fresh VM of its own (`SimVm`, the job helper's commands over a directory as
`/workspace`, with real `bash` jobs): through the VM's own shell on the session's device (today's path), through the
placed path with the VM on the session's own device (`RemoteShell` -> stream -> `RemoteServer` on the same device), and
with the VM on another device whose stream breaks in the middle of the work. The work is the manager's calls through
`shell(...)` built with the manager's own argv builders and parsers (`agent_runner.workvm.jobs`): the push of the
workspace (`HELPER apply`) with uncommitted files and their modes, two jobs with their outputs and exit codes, a job
killed while it runs, the job list, the helper's version and `workvm_sync` from the VM (`HELPER pack`, to a file and to
an open file). All three give the same answers, byte for byte, and every command ran exactly once in its VM: the calls
that reached each VM equal those of the VM's own shell, one by one.

The stream between the two devices is an in-memory stand-in of the abstract `remote.Link` (`Hub`; the transport
between real devices follows #1776): it hands whole records on, records what it saw, which is ciphertext, call IDs and
numbers only, and can break the stream at any record of either side or drop or replay one record.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import signal
import tarfile
import time
from collections import Counter
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from agent_runner import sealfile
from agent_runner.crypto.errors import CryptoError
from agent_runner.workvm import browser_helper, jobs, remote
from agent_runner.workvm.jobs import ShellResult

TASK = "0193002d-0000-7000-8000-0000000000b7"
"""The task of the placement, whose key seals the target's scratch files."""
JOBS = ("j-000000000001", "j-000000000002", "j-000000000003")
PUSHED = {
    "a.txt": (0o644, b"hello\n"),
    "bin/run.sh": (0o755, b'#!/bin/bash\necho "ran-$1" >> log\necho "out-$1"\nexit 3\n'),
    "notes/uncommitted.md": (0o600, b"not committed yet\n"),
}


def tar_of(files: dict[str, tuple[int, bytes]]) -> bytes:
    """A deterministic tar of `files` (name -> mode, content): the input of `HELPER apply` and the answer of `pack`."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name in sorted(files):
            mode, data = files[name]
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), mode, 0
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class SimVm:
    """The `jobs.Shell` of one work VM: the job helper's commands over `root` as `/workspace`, jobs run by `bash`.
    `started` counts each job ID's starts and `calls` every argv that reached the VM."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.calls: list[tuple[str, ...]] = []
        self.started: Counter[str] = Counter()
        self.jobs: dict[str, dict[str, Any]] = {}

    def _path(self, vm_path: str) -> Path:
        assert vm_path == "/workspace" or vm_path.startswith("/workspace/")
        return self.root / vm_path.removeprefix("/workspace").lstrip("/")

    async def __call__(
        self,
        argv: Any,
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        self.calls.append(tuple(argv))
        # by the path's seal, as the real shell (`bulkio.read_chunks`, `bulkio.FileSink`)
        data = sealfile.read_bytes(stdin) if isinstance(stdin, Path) else stdin
        code, body = await self._run(list(argv), data)
        truncated = len(body) > limit
        body = body[:limit]
        if isinstance(out, Path):
            sealfile.write_bytes(out, body)
            return ShellResult(code, b"", truncated)
        if out is not None:
            out.write(body)
            return ShellResult(code, b"", truncated)
        return ShellResult(code, body, truncated)

    async def _run(self, argv: list[str], data: bytes | None) -> tuple[int, bytes]:  # noqa: PLR0911 - one per command
        if argv[2] == browser_helper.HELPER:
            return 0, b'{"ok": true}\n'
        command, args = argv[3], argv[4:]
        if command == "version":
            return 0, b"%d\n" % jobs.HELPER_VERSION
        if command == "apply":
            assert data is not None
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                archive.extractall(self.root / args[0], filter="fully_trusted")
            return 0, b""
        if command == "pack":
            return 0, self._pack(self.root / args[0])
        if command == "start":
            return await self._start(args[0], args[1], data)
        if command == "wait":
            return await self._wait(args[0], int(args[1]), int(args[2]), float(args[3]))
        if command == "kill":
            process = self.jobs[args[0]]["process"]
            with contextlib.suppress(ProcessLookupError):
                process.send_signal(getattr(signal, f"SIG{args[1]}"))
            self.jobs[args[0]]["killed"] = True
            return 0, b""
        if command == "list":
            listed = [
                {
                    "job_id": job_id,
                    "command": job["command"],
                    "state": self._state(job),
                    "exit_code": self._exit(job),
                    "started_at": 0,
                    "duration_ms": 0,
                }
                for job_id, job in sorted(self.jobs.items())
            ]
            return 0, json.dumps(listed).encode()
        return 2, b""

    def _pack(self, directory: Path) -> bytes:
        files = {
            str(path.relative_to(directory)): (path.stat().st_mode & 0o777, path.read_bytes())
            for path in sorted(directory.rglob("*"))
            if path.is_file()
        }
        return tar_of(files)

    async def _start(self, job_id: str, cwd: str, data: bytes | None) -> tuple[int, bytes]:
        assert data is not None
        spec = json.loads(data)
        self.started[job_id] += 1
        script = spec["command"].replace("/workspace", str(self.root))
        process = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            script,
            cwd=self._path(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        job: dict[str, Any] = {"command": spec["command"], "process": process, "output": b"", "killed": False}
        job["reader"] = asyncio.ensure_future(self._collect(job))
        self.jobs[job_id] = job
        return 0, b""

    async def _collect(self, job: dict[str, Any]) -> None:
        process = job["process"]
        assert process.stdout is not None
        job["output"] = await process.stdout.read()
        await process.wait()

    def _state(self, job: dict[str, Any]) -> str:
        if not job["reader"].done():
            return "running"
        return "killed" if job["killed"] else "exited"

    def _exit(self, job: dict[str, Any]) -> int | None:
        if self._state(job) != "exited":
            return None
        return int(job["process"].returncode)

    async def _wait(self, job_id: str, offset: int, limit: int, wait: float) -> tuple[int, bytes]:
        job = self.jobs.get(job_id)
        if job is None:
            return 0, b'{"error": "not_found"}\n'
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(job["reader"]), wait)
        output = job["output"] if job["reader"].done() else b""
        start = max(len(output) - limit, 0) if offset < 0 else min(offset, len(output))
        body = output[start : start + limit]
        header = {
            "state": self._state(job),
            "exit_code": self._exit(job),
            "output_bytes": len(output),
            "output_start": start,
            "body_bytes": len(body),
            "duration_ms": 0,
        }
        return 0, json.dumps(header).encode() + b"\n" + body


Tamper = tuple[str, int, str]
"""`(role, n, what)`: the `n`th record `role` sends over the hub is dropped (`drop`) or handed on twice (`replay`)."""


class End:
    """One end of an in-memory stream: whole records each way, `ConnectionError` once the stream broke."""

    def __init__(self, hub: Hub, inbox: asyncio.Queue[bytes | None], outbox: asyncio.Queue[bytes | None], role: str):
        self.hub, self.inbox, self.outbox, self.role = hub, inbox, outbox, role
        self.broken = False
        self.ends: list[End] = []

    async def send(self, message: bytes | str) -> None:
        assert isinstance(message, bytes)
        if self.broken:
            raise ConnectionError("broken")
        self.hub.seen.append(message)
        self.hub.sent[self.role] += 1
        count = self.hub.sent[self.role]
        if count == self.hub.break_at.get(self.role):
            self.hub.break_stream(self.ends)
            raise ConnectionError("broken")
        if self.hub.tamper == (self.role, count, "drop"):
            return
        await self.outbox.put(message)
        if self.hub.tamper == (self.role, count, "replay"):
            await self.outbox.put(message)

    async def recv(self) -> bytes | str:
        message = await self.inbox.get()
        if message is None:
            raise ConnectionError("broken")
        return message


class Hub:
    """The stand-in of the stream between the devices (an in-memory `remote.Link`): pairs the source's end with the
    target's `RemoteServer`, hands whole records on, records every record it handed (`seen`) and counts the records of
    each side (`sent`). It breaks the stream once at the `break_at[role]`th record of that side (a record lost on its
    way, the sender sees the error), drops or replays one record (`tamper`), and ends the stream for both sides when the
    target stops serving it (as a real stream closes)."""

    def __init__(
        self,
        server: remote.RemoteServer,
        *,
        break_at: int | None = None,
        source_break_at: int | None = None,
        tamper: Tamper | None = None,
    ) -> None:
        self.server = server
        self.break_at = {
            role: value for role, value in (("target", break_at), ("source", source_break_at)) if value is not None
        }
        self.tamper = tamper
        self.sent: Counter[str] = Counter()
        self.seen: list[bytes] = []
        self.streams = 0

    @staticmethod
    def break_stream(ends: list[End]) -> None:
        for end in ends:
            if not end.broken:
                end.broken = True
                end.inbox.put_nowait(None)

    @contextlib.asynccontextmanager
    async def opener(self) -> AsyncIterator[remote.Link]:
        to_target: asyncio.Queue[bytes | None] = asyncio.Queue()
        to_source: asyncio.Queue[bytes | None] = asyncio.Queue()
        source = End(self, to_source, to_target, "source")
        target = End(self, to_target, to_source, "target")
        source.ends = target.ends = ends = [source, target]
        self.streams += 1
        serving = asyncio.ensure_future(self.server.serve(target))
        serving.add_done_callback(lambda _done: self.break_stream(ends))
        try:
            yield source
        finally:
            serving.cancel()
            with contextlib.suppress(BaseException):
                await serving


async def work(shell: jobs.Shell, scratch: Path) -> dict[str, Any]:
    """The manager's calls of one session's work through `shell(...)`, with its own argv builders and parsers."""
    found: dict[str, Any] = {}
    applied = await shell(["sudo", "-n", jobs.HELPER, "apply", "."], stdin=tar_of(PUSHED), timeout=60.0, limit=4096)
    found["apply"] = applied.returncode
    found["version"] = jobs.helper_version(await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64))
    commands = ("bash bin/run.sh one", "cat a.txt; echo to-stderr >&2; exit 0", "sleep 30")
    for job_id, command in zip(JOBS, commands, strict=True):
        spec = jobs.start_input(command, [], None)
        started = await shell(jobs.start_argv(job_id, "/workspace", None), stdin=spec, timeout=30.0, limit=4096)
        found[f"start {job_id}"] = started.returncode
    for job_id, command in zip(JOBS[:2], commands, strict=False):
        answer = await shell(jobs.wait_argv(job_id, None, 4096, 10), stdin=None, timeout=40.0, limit=8192)
        view = jobs.parse_wait(answer, job_id=job_id, command=command, limit=4096)
        found[f"wait {job_id}"] = (view.state, view.exit_code, view.output, view.output_bytes)
    await shell(jobs.kill_argv(JOBS[2], "TERM"), stdin=None, timeout=10.0, limit=4096)
    answer = await shell(jobs.wait_argv(JOBS[2], None, 4096, 5), stdin=None, timeout=35.0, limit=8192)
    killed = jobs.parse_wait(answer, job_id=JOBS[2], command=commands[2], limit=4096)
    found[f"wait {JOBS[2]}"] = (killed.state, killed.exit_code)
    listed = jobs.parse_list(await shell(jobs.list_argv(), stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT))
    found["list"] = [(item["job_id"], item["state"], item["exit_code"]) for item in listed]
    packed = scratch / "vm.tar"
    result = await shell(["sudo", "-n", jobs.HELPER, "pack", "."], stdin=None, timeout=60.0, limit=1 << 20, out=packed)
    found["pack"] = (result.returncode, result.truncated, packed.read_bytes())
    handle = io.BytesIO(b"kept-before|")
    handle.seek(0, io.SEEK_END)
    result = await shell(
        ["sudo", "-n", jobs.HELPER, "pack", "notes"], stdin=None, timeout=60.0, limit=1 << 20, out=handle
    )
    found["pack notes"] = (result.returncode, handle.getvalue())
    small = await shell(["sudo", "-n", jobs.HELPER, "pack", "."], stdin=None, timeout=60.0, limit=100)
    found["pack limited"] = (small.returncode, small.truncated, small.stdout)
    return found


def seal() -> remote.RecordSeal:
    return remote.RecordSeal(remote.new_key(), "0193002d-0000-7000-8000-0000000000d1")


def sealed_scratch(path: Path) -> Path:
    """The scratch directory of a placement at `path`, bound to its task as `bulkio.make_scratch` binds it."""
    path.mkdir(parents=True, exist_ok=True)
    sealfile.bind(path, sealfile.task_seal(TASK))
    return path


def placed(
    vm: SimVm,
    scratch: Path,
    *,
    break_at: int | None = None,
    source_break_at: int | None = None,
    tamper: Tamper | None = None,
) -> tuple[remote.RemoteShell, Hub]:
    keys = seal()
    server = remote.RemoteServer(vm, keys, scratch=sealed_scratch(scratch / "kept"))
    hub = Hub(server, break_at=break_at, source_break_at=source_break_at, tamper=tamper)
    return remote.RemoteShell(hub.opener, keys), hub


def ran_once(vm: SimVm, reference: SimVm) -> None:
    """Each command ran once in the VM: the calls that reached it are exactly those of the VM's own shell
    (`reference`), one by one and in order - every `apply`, `start`, `wait`, `kill`, `list`, `pack` and `version` once
    -, each job started once and the workspace's log holds one line."""
    assert vm.calls == reference.calls
    assert vm.started == Counter(dict.fromkeys(JOBS, 1))
    assert (vm.root / "log").read_text() == "ran-one\n"


async def counted(tmp_path: Path) -> tuple[dict[str, Any], SimVm, Counter[str]]:
    """The answers and the VM of the VM's own shell, and the records each side sends for the same work on an unbroken
    stream (the positions the tests break at)."""
    reference_vm = SimVm(tmp_path / "reference")
    reference = await work(reference_vm, tmp_path)
    vm = SimVm(tmp_path / "counted")
    shell, hub = placed(vm, tmp_path / "counted-device")
    assert await work(shell, tmp_path) == reference
    await shell.close()
    ran_once(vm, reference_vm)
    assert hub.streams == 1
    return reference, reference_vm, hub.sent


def test_the_work_goes_on_alike_on_one_device_and_on_two(tmp_path: Path) -> None:
    """The acceptance: the same answers, the same workspace byte for byte with its modes and uncommitted files, the same
    outputs and exit codes, through the VM's own shell, with the placed VM on the session's own device and with the VM
    on another device whose stream broke while an answer was on its way; every command ran once in each VM, the calls
    that reached each VM equal those of the VM's own shell."""

    async def scene() -> tuple[dict[str, Any], ...]:
        local_vm = SimVm(tmp_path / "local")
        local = await work(local_vm, tmp_path)
        same_vm = SimVm(tmp_path / "same")
        same_shell, same_hub = placed(same_vm, tmp_path / "same-device")
        same = await work(same_shell, tmp_path)
        await same_shell.close()
        other_vm = SimVm(tmp_path / "other")
        other_shell, other_hub = placed(other_vm, tmp_path / "other-device", break_at=5)
        other = await work(other_shell, tmp_path)
        await other_shell.close()
        for vm in (local_vm, same_vm, other_vm):
            ran_once(vm, local_vm)
        assert same_hub.streams == 1
        assert other_hub.streams == 2  # the broken stream was opened again and the call repeated under its ID
        return local, same, other

    local, same, other = asyncio.run(scene())
    assert local["wait j-000000000001"] == ("exited", 3, "out-one\n", 8)
    assert local["wait j-000000000002"] == ("exited", 0, "hello\nto-stderr\n", 16)
    assert local["wait j-000000000003"] == ("killed", None)
    assert local["pack limited"][1] is True
    assert local["pack notes"][1].startswith(b"kept-before|")
    with tarfile.open(fileobj=io.BytesIO(local["pack"][2])) as archive:
        modes = {member.name: member.mode for member in archive.getmembers()}
    assert modes["bin/run.sh"] == 0o755
    assert modes["notes/uncommitted.md"] == 0o600
    assert same == local
    assert other == local


def test_a_lost_answer_runs_no_command_twice(tmp_path: Path) -> None:
    """The stream breaks at every answer record of the target in turn: whatever was lost, the answers equal those of
    the VM's own shell and every command reached the VM once (`ran_once`)."""

    async def scene() -> int:
        reference, reference_vm, sent = await counted(tmp_path)
        for break_at in range(1, sent["target"] + 1):
            vm = SimVm(tmp_path / f"vm-{break_at}")
            shell, hub = placed(vm, tmp_path / f"device-{break_at}", break_at=break_at)
            assert await work(shell, tmp_path) == reference, break_at
            await shell.close()
            ran_once(vm, reference_vm)
            assert hub.streams == 2, break_at
        return sent["target"]

    assert asyncio.run(scene()) >= 20


def test_a_break_while_the_source_sends_runs_no_command_twice(tmp_path: Path) -> None:
    """The stream breaks at every record of the source in turn - each `call.open` and each `call.data` of an input (the
    workspace pushed with `apply`, the specs of the jobs): the call is repeated on a new stream, the answers equal those
    of the VM's own shell and every command reached the VM once."""

    async def scene() -> int:
        reference, reference_vm, sent = await counted(tmp_path)
        for break_at in range(1, sent["source"] + 1):
            vm = SimVm(tmp_path / f"vm-{break_at}")
            shell, hub = placed(vm, tmp_path / f"device-{break_at}", source_break_at=break_at)
            assert await work(shell, tmp_path) == reference, break_at
            await shell.close()
            ran_once(vm, reference_vm)
            assert hub.streams == 2, break_at
        return sent["source"]

    assert asyncio.run(scene()) >= 15


BIG = {"big.bin": (0o644, bytes(range(256)) * 1024)}
"""A workspace of 256 KiB: its push is a `call.open` and five `call.data` records."""


def test_a_dropped_or_replayed_record_counts_the_stream_as_broken(tmp_path: Path) -> None:
    """The hub stand-in drops or replays one record: a call.out of the target (the source sees a gap or a repeat) and a
    call.data of the source's input (the target sees it). Each time the stream counts as broken, the call is repeated
    on a new stream under its ID, and the VM gets the push once with the whole workspace and the version once."""

    async def one(name: str, tamper: Tamper) -> None:
        vm = SimVm(tmp_path / name)
        shell, hub = placed(vm, tmp_path / f"{name}-device", tamper=tamper)
        pushed = await shell(["sudo", "-n", jobs.HELPER, "apply", "."], stdin=tar_of(BIG), timeout=60.0, limit=64)
        version = jobs.helper_version(await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64))
        await shell.close()
        assert (pushed.returncode, version) == (0, jobs.HELPER_VERSION), name
        assert [call[3] for call in vm.calls] == ["apply", "version"], name
        assert (vm.root / "big.bin").read_bytes() == BIG["big.bin"][1], name
        assert hub.streams == 2, name

    async def scene() -> None:
        # the target's records: the `call.close` of the push (1), then the version's call.out (2) and `call.close` (3)
        await one("out-dropped", ("target", 2, "drop"))
        await one("out-replayed", ("target", 2, "replay"))
        # the source's records: the push's `call.open` (1) and its call.data records (2 to 6)
        await one("data-dropped", ("source", 3, "drop"))
        await one("data-replayed", ("source", 3, "replay"))
        await one("open-replayed", ("source", 1, "replay"))

    asyncio.run(scene())


def test_a_record_under_another_number_or_call_does_not_open(tmp_path: Path) -> None:
    """The call ID and the number are bound into the associated data: a record moved to another number or call by the
    hub that hands it on does not open."""
    keys = seal()
    header = {"call": "1" * 32, "kind": "version", "argv": jobs.version_argv(), "timeout": 5.0, "limit": 64}
    blob = remote.sealed(keys, "source", 0, remote.OPEN, {**header, "input": False})
    assert remote.opened(keys, "source", blob)[3] == 0
    renumbered = blob[:16] + (1).to_bytes(4, "big") + blob[20:]
    moved = bytes.fromhex("2" * 32) + blob[16:]
    for forged in (renumbered, moved):
        with pytest.raises(CryptoError):
            remote.opened(keys, "source", forged)
    with pytest.raises(CryptoError):
        remote.opened(keys, "target", blob)


def test_a_broken_send_fails_a_long_wait_at_once(tmp_path: Path) -> None:
    """A `wait` of up to 10 s is open when another call's send breaks the stream: the wait is failed at once and
    repeated on the new stream under its ID (the target answers it from the run it already began), long before its own
    timeout of 40 s and the margin; the job's wait reached the VM once."""

    async def scene() -> None:
        vm = SimVm(tmp_path / "vm")
        shell, hub = placed(vm, tmp_path)
        spec = jobs.start_input("sleep 2", [], None)
        await shell(jobs.start_argv(JOBS[0], "/workspace", None), stdin=spec, timeout=30.0, limit=4096)
        begun = time.monotonic()
        waiting = asyncio.ensure_future(
            shell(jobs.wait_argv(JOBS[0], None, 4096, 10), stdin=None, timeout=40.0, limit=8192)
        )
        await asyncio.sleep(0.2)
        hub.break_at["source"] = hub.sent["source"] + 1  # the next record of the source breaks the stream
        version = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        view = jobs.parse_wait(await asyncio.wait_for(waiting, 15.0), job_id=JOBS[0], command="sleep 2", limit=4096)
        assert view.state == "exited"
        assert time.monotonic() - begun < 10.0
        assert hub.streams == 2
        assert [call[3] for call in vm.calls] == ["start", "wait", "version"]
        await shell.close()

    asyncio.run(scene())


def test_a_call_outside_the_list_never_reaches_the_vm(tmp_path: Path) -> None:
    """A call of another shape is refused by the source already and, sent anyway, by the target (`call_refused`);
    the VM sees neither. Each forbidden call opens under its own ID: a stream opens a call once (`RemoteServer.serve`
    ends it at a repeated ID), so two calls under one ID would test the stream's end instead of the refusal."""
    forbidden = (["sudo", "-n", "/bin/sh", "-c", "id"], ["sudo", "-n", jobs.HELPER, "apply", "../etc"])

    async def scene() -> None:
        vm = SimVm(tmp_path / "vm")
        shell, hub = placed(vm, tmp_path)
        refused = await shell(["bash", "-c", "id"], stdin=None, timeout=5.0, limit=100)
        assert refused == ShellResult(125, b"", False)
        keys = hub.server.seal
        answered = []
        async with hub.opener() as link:
            for index, argv in enumerate(forbidden):
                call = f"{index + 1:032x}"
                header = {"call": call, "kind": "apply", "argv": argv, "timeout": 5.0, "limit": 10, "input": False}
                await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
                message = await link.recv()
                assert isinstance(message, bytes)
                kind, answer, _, number = remote.opened(keys, "target", message)
                assert (kind, answer["call"], answer["error"], number) == (remote.REFUSED, call, "call_refused", 0)
                assert vm.calls == []  # this call reached the VM neither
                answered.append(call)
        assert len(set(answered)) == len(forbidden)
        assert vm.calls == []
        await shell.close()

    asyncio.run(scene())


def test_the_hub_sees_ciphertext_only(tmp_path: Path) -> None:
    """Every record the hub handed on is sealed: no command, no file content, no output in the clear, and a record
    sealed for one direction does not open as the other."""

    async def scene() -> Hub:
        vm = SimVm(tmp_path / "vm")
        shell, hub = placed(vm, tmp_path)
        await work(shell, tmp_path)
        await shell.close()
        return hub

    hub = asyncio.run(scene())
    seen = b"".join(hub.seen)
    for clear in (b"bin/run.sh", b"hello", b"not committed yet", b"out-one", b"sleep 30", jobs.HELPER.encode()):
        assert clear not in seen
    with pytest.raises(CryptoError):
        hub.server.seal.open("target", hub.seen[0])


def test_a_call_id_whose_answer_was_given_up_is_never_run_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target keeps `KEPT_CALLS` answers; a repeated ID beyond them answers `call_expired` and the VM sees no
    second run."""
    monkeypatch.setattr(remote, "KEPT_CALLS", 1)

    async def scene() -> None:
        vm = SimVm(tmp_path / "vm")
        shell, hub = placed(vm, tmp_path)
        keys = hub.server.seal
        argv = jobs.version_argv()
        last: list[tuple[bytes, Any]] = []
        for call in ("1" * 32, "2" * 32, "1" * 32):
            async with hub.opener() as link:  # a call opens once per stream: each repetition comes on a new one
                header = {"call": call, "kind": "version", "argv": argv, "timeout": 5.0, "limit": 64, "input": False}
                await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
                while True:
                    message = await link.recv()
                    assert isinstance(message, bytes)
                    kind, answer, _, _number = remote.opened(keys, "target", message)
                    if kind in (remote.CLOSE, remote.REFUSED):
                        last.append((kind, answer.get("error")))
                        break
        assert last == [(remote.CLOSE, None), (remote.CLOSE, None), (remote.REFUSED, "call_expired")]
        assert [call[3] for call in vm.calls] == ["version", "version"]
        await shell.close()

    asyncio.run(scene())


def test_calls_run_side_by_side_over_one_stream(tmp_path: Path) -> None:
    """A `wait` of a few seconds holds no other call: a `version` sent after it is answered before it."""

    async def scene() -> None:
        vm = SimVm(tmp_path / "vm")
        shell, _hub = placed(vm, tmp_path)
        spec = jobs.start_input("sleep 2", [], None)
        await shell(jobs.start_argv(JOBS[0], "/workspace", None), stdin=spec, timeout=30.0, limit=4096)
        begun = time.monotonic()
        waiting = asyncio.ensure_future(
            shell(jobs.wait_argv(JOBS[0], None, 4096, 10), stdin=None, timeout=40.0, limit=8192)
        )
        await asyncio.sleep(0.1)
        version = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(version) == jobs.HELPER_VERSION
        assert time.monotonic() - begun < 1.5
        assert not waiting.done()
        assert jobs.parse_wait(await waiting, job_id=JOBS[0], command="sleep 2", limit=4096).state == "exited"
        await shell.close()

    asyncio.run(scene())
