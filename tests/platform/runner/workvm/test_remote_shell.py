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
an open file). All three give the same answers, byte for byte, and every command ran exactly once in its VM.

The stream between the two devices is the in-memory stand-in of the phase `calls` of #1776's stream (`Hub`): it hands
whole records on and records what it saw, which is ciphertext only.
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

from agent_runner.crypto.errors import CryptoError
from agent_runner.workvm import browser_helper, jobs, remote
from agent_runner.workvm.jobs import ShellResult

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
        data = stdin.read_bytes() if isinstance(stdin, Path) else stdin
        code, body = await self._run(list(argv), data)
        truncated = len(body) > limit
        body = body[:limit]
        if isinstance(out, Path):
            out.write_bytes(body)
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
            return 0, b"7\n"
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


class End:
    """One end of an in-memory stream: whole records each way, `ConnectionError` once the stream broke."""

    def __init__(self, hub: Hub, inbox: asyncio.Queue[bytes | None], outbox: asyncio.Queue[bytes | None], role: str):
        self.hub, self.inbox, self.outbox, self.role = hub, inbox, outbox, role
        self.broken = False

    async def send(self, message: bytes | str) -> None:
        assert isinstance(message, bytes)
        if self.broken:
            raise ConnectionError("broken")
        self.hub.seen.append(message)
        if self.role == "target":
            self.hub.answers += 1
            if self.hub.answers == self.hub.break_at:
                self.hub.break_stream()
                raise ConnectionError("broken")
        await self.outbox.put(message)

    async def recv(self) -> bytes | str:
        message = await self.inbox.get()
        if message is None:
            raise ConnectionError("broken")
        return message


class Hub:
    """The stand-in of the hub's stream (the phase `calls` of #1776): pairs the source's end with the target's
    `RemoteServer`, hands whole records on, records every record it handed (`seen`) and breaks the stream once at the
    `break_at`th record of the target (an answer lost on its way)."""

    def __init__(self, server: remote.RemoteServer, *, break_at: int | None = None) -> None:
        self.server = server
        self.break_at = break_at
        self.answers = 0
        self.seen: list[bytes] = []
        self.streams = 0
        self._ends: list[End] = []

    def break_stream(self) -> None:
        for end in self._ends:
            end.broken = True
            end.inbox.put_nowait(None)

    @contextlib.asynccontextmanager
    async def opener(self) -> AsyncIterator[remote.Link]:
        to_target: asyncio.Queue[bytes | None] = asyncio.Queue()
        to_source: asyncio.Queue[bytes | None] = asyncio.Queue()
        source = End(self, to_source, to_target, "source")
        target = End(self, to_target, to_source, "target")
        self._ends = [source, target]
        self.streams += 1
        serving = asyncio.ensure_future(self.server.serve(target))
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


def placed(vm: SimVm, scratch: Path, *, break_at: int | None = None) -> tuple[remote.RemoteShell, Hub]:
    keys = seal()
    server = remote.RemoteServer(vm, keys, scratch=scratch / "kept")
    hub = Hub(server, break_at=break_at)
    return remote.RemoteShell(hub.opener, keys), hub


def ran_once(vm: SimVm) -> None:
    """Each job started once and each workspace-changing command ran once in the VM."""
    assert vm.started == Counter(dict.fromkeys(JOBS, 1))
    assert (vm.root / "log").read_text() == "ran-one\n"
    assert sum(1 for call in vm.calls if call[3] == "apply") == 1
    assert sum(1 for call in vm.calls if call[3] == "kill") == 1


def test_the_work_goes_on_alike_on_one_device_and_on_two(tmp_path: Path) -> None:
    """The acceptance: the same answers, the same workspace byte for byte with its modes and uncommitted files, the same
    outputs and exit codes, through the VM's own shell, with the placed VM on the session's own device and with the VM
    on another device whose stream broke while an answer was on its way; every command ran once."""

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
            ran_once(vm)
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
    """The stream breaks at every possible answer record in turn: whatever was lost, each job starts once, the
    workspace's log holds one line and the answers equal those of the VM's own shell."""

    async def scene() -> None:
        reference = await work(SimVm(tmp_path / "reference"), tmp_path)
        for break_at in (1, 2, 3, 4, 8, 12):
            vm = SimVm(tmp_path / f"vm-{break_at}")
            shell, _hub = placed(vm, tmp_path / f"device-{break_at}", break_at=break_at)
            assert await work(shell, tmp_path) == reference
            await shell.close()
            ran_once(vm)

    asyncio.run(scene())


def test_a_call_outside_the_list_never_reaches_the_vm(tmp_path: Path) -> None:
    """A call of another shape is refused by the source already and, sent anyway, by the target (`call_refused`);
    the VM sees neither."""

    async def scene() -> None:
        vm = SimVm(tmp_path / "vm")
        shell, hub = placed(vm, tmp_path)
        refused = await shell(["bash", "-c", "id"], stdin=None, timeout=5.0, limit=100)
        assert refused == ShellResult(125, b"", False)
        keys = hub.server.seal
        async with hub.opener() as link:
            for argv in (["sudo", "-n", "/bin/sh", "-c", "id"], ["sudo", "-n", jobs.HELPER, "apply", "../etc"]):
                call = "0" * 31 + str(len(argv) % 10)
                header = {"call": call, "kind": "apply", "argv": argv, "timeout": 5.0, "limit": 10, "input": False}
                await link.send(keys.seal("source", remote.record(remote.OPEN, header)))
                message = await link.recv()
                assert isinstance(message, bytes)
                kind, answer, _ = remote.parse_record(keys.open("target", message))
                assert (kind, answer["error"]) == (remote.REFUSED, "call_refused")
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
        async with hub.opener() as link:
            for call in ("1" * 32, "2" * 32, "1" * 32):
                header = {"call": call, "kind": "version", "argv": argv, "timeout": 5.0, "limit": 64, "input": False}
                await link.send(keys.seal("source", remote.record(remote.OPEN, header)))
                while True:
                    message = await link.recv()
                    assert isinstance(message, bytes)
                    kind, answer, _ = remote.parse_record(keys.open("target", message))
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
        assert jobs.helper_version(version) == 7
        assert time.monotonic() - begun < 1.5
        assert not waiting.done()
        assert jobs.parse_wait(await waiting, job_id=JOBS[0], command="sleep 2", limit=4096).state == "exited"
        await shell.close()

    asyncio.run(scene())
