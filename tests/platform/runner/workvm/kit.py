"""Test kit of the work VM manager: fake Lima, fake job helper, fake guest (docs/platform/spec/13-work-vm.md)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import math
import re
import tarfile
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, BinaryIO

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner import sealfile
from agent_runner.ci.area import FETCH_SCRIPT
from agent_runner.ci.build import COPY_SCRIPT
from agent_runner.metrics import workvm as workvm_metrics
from agent_runner.operations.extensions import PrecheckRequest
from agent_runner.sessions.records import LocalSession
from agent_runner.store.pool import open_pool
from agent_runner.vm import diskfit
from agent_runner.vm.lima import Asked, Instance, LimaError, LimaNotFound, end_starts
from agent_runner.workvm import browser_helper, jobs, records, sync, unsaved
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import OWNED_SCOPES, Deps, GuestGrant, GuestState, Look, Settings, WorkVms
from agent_runner.workvm.records import WorkVm

TASK = "0193000a-0000-7000-8000-0000000000a1"
TASK_B = "0193000a-0000-7000-8000-0000000000b1"
SESSION = "0193000a-0000-7000-8000-0000000000a2"
CHILD = "0193000a-0000-7000-8000-0000000000a3"
ORG = "0193000a-0000-7000-8000-0000000000a4"
WG = "0193000a-0000-7000-8000-0000000000a5"
OWNER = "0193000a-0000-7000-8000-0000000000a6"
VM_ID = "vm-0000000a"
START = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
VM_LINE = re.compile(r"runner\.workvm (created|resumed|stopped|deleted) workvm_id=(\S+)")
"""The runner's log lines of what happened to a work VM (`World.vm_changes`)."""


async def operation(
    vms: WorkVms,
    kind: str,
    params: dict[str, Any],
    result: dict[str, Any] | None,
    *,
    state: str = "succeeded",
    task_id: str = TASK,
    at: str = "2026-12-04T10:00:00Z",
) -> None:
    """One `runner.operation` row of the task's session (created and updated at `at`)."""
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, type, state, params, result, created_at,"
            " updated_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)",
            (
                SESSION,
                task_id,
                WG,
                kind,
                state,
                json.dumps(params),
                None if result is None else json.dumps(result),
                at,
                at,
            ),
        )


async def bundled(vms: WorkVms, repo: str, head: str, **changes: Any) -> None:
    """A `github.bundle` of `repo` at `head` by the task (its result names `head_sha`; ADR-655)."""
    await operation(vms, "github.bundle", {"repo": repo, "ref": head}, {"repo": repo, "head_sha": head}, **changes)


def review_body(declared: str) -> str:
    """A review comment whose machine block names `declared` (the rest of the comment does not matter here)."""
    return f'x\n<!-- A38-REVIEW:v1 -->\n```json\n{{"head": "{declared}"}}\n```\n<!-- /A38-REVIEW:v1 -->\n'


async def reviewed(
    vms: WorkVms,
    repo: str,
    head: str,
    *,
    run: str = "first",
    declared: str | None = None,
    flag: bool = True,
    **changes: Any,
) -> None:
    """A `github.comment` (with `a38_review` unless `flag` is false) whose result names `run` on the pull request head
    `head` and whose machine block names `declared` (default `head`; ADR-655)."""
    params: dict[str, Any] = {"repo": repo, "number": 7, "body": review_body(declared or head)}
    if flag:
        params["a38_review"] = True
    await operation(vms, "github.comment", params, {"comment_id": 1, "a38": {"run": run, "head": head}}, **changes)


def session(
    session_id: str = SESSION,
    *,
    task_id: str = TASK,
    owner: str | None = OWNER,
    vm_id: str = VM_ID,
    parent_id: str | None = None,
) -> LocalSession:
    return LocalSession(
        id=session_id,
        task_id=task_id,
        org_id=ORG,
        wg_id=WG,
        vm_id=vm_id,
        parent_id=parent_id,
        depth=0 if parent_id is None else 1,
        state="working",
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=owner,
        created_at=START,
        ready_at=START,
        ended_at=None,
    )


async def guest(vms: WorkVms) -> None:
    """The session's VM and its golden, so a call of a tool finds a running guest."""
    async with vms.deps.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, state)"
            " VALUES ('g-test', 'golden-test', '2.1.330', '0.25.0', 'sha256:x', 'ready')"
        )
        await conn.execute(
            "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib)"
            " VALUES (%s, 'wp-t-vm', 'g-test', 'running', 'x', 2, 4096)",
            (VM_ID,),
        )


def request(vms: WorkVms, params: dict[str, Any]) -> PrecheckRequest:
    """The pre-check request of a `test.run` of the task with `params`."""
    op: Any = SimpleNamespace(id="0193000a-0000-7000-8000-0000000000f1", task_id=TASK, type="test.run")
    settings: Any = None  # the pre-check reads no workgroup setting
    return PrecheckRequest(
        context=SimpleNamespace(pool=vms.deps.db), operation=op, session=session(), settings=settings, params=params
    )


def before_the_last_look(vms: WorkVms, event: Callable[[], Coroutine[Any, Any, None]]) -> Callable[[], None]:
    """`event` happens once in a deletion that stays away from a VM in use (`WorkVms._delete`): under the VM's lock,
    once its jobs were asked and right before the last look at its use; the answer undoes the wrapping."""
    used_since, looks = vms._used_since, 0

    async def watched(vm: WorkVm, look: Look) -> bool:
        nonlocal looks
        looks += 1
        if looks == 2:
            await event()
        return await used_since(vm, look)

    def undo() -> None:
        assert looks >= 2  # the event happened
        vms._used_since = used_since  # type: ignore[method-assign]

    vms._used_since = watched  # type: ignore[method-assign]
    return undo


class FakeLima:
    """In-memory `Lima` of one slot; `fail` names operations that raise `LimaError`."""

    def __init__(self, world: World, slot: int) -> None:
        self.world = world
        self.slot = slot
        self.prefix = "wp-t-"

    def name(self, suffix: str) -> str:
        return self.prefix + suffix

    def _check(self, operation: str) -> None:
        self.world.calls.append((operation, self.slot))
        if operation in self.world.fail:
            raise LimaError("lima_failed", operation, returncode=1, detail=self.world.lima_stderr)

    def clone(self, source: str, name: str, *, sets: Sequence[str] = ()) -> None:
        self._check("clone")
        base_gib = self.world.bases.get(source)
        disk = next((int(item[len('.disk="') : -len('GiB"')]) for item in sets if item.startswith(".disk=")), None)
        if base_gib is not None and disk is not None and disk < base_gib:
            # as Lima 2.x: a clone's disk may grow, never shrink (2026-12-15, class M5)
            detail = f'level=fatal msg="shrinking the disk ({base_gib}GiB --> {disk}GiB) is not supported"'
            raise LimaError("lima_failed", "clone", returncode=1, detail=detail)
        self.world.sets[name] = list(sets)
        self.world.slot_of[name] = self.slot
        self.world.instances[name] = "Stopped"

    def start(self, name: str, *, asked: Asked | None = None, **_: Any) -> None:
        self._check("start")
        if asked is not None and asked.over():  # as `Lima.start`
            raise LimaError("lima_cut_off", "start")
        if name not in self.world.instances:  # as `Lima._require`: also an instance out of sight (`unmount`)
            raise LimaNotFound("start")
        self.world.instances[name] = "Running"

    def stop(self, name: str) -> None:
        self._check("stop")
        self.world.instances[name] = "Stopped"

    def halt(self, name: str) -> None:
        end_starts(name.__eq__)
        self._check("halt")
        if name not in self.world.instances:
            raise LimaNotFound("stop")
        self.world.instances[name] = "Stopped"

    def delete(self, name: str, *, missing_ok: bool = True) -> bool:
        end_starts(name.__eq__)
        self._check("delete")
        existed = self.world.instances.pop(name, None) is not None
        if self.world.on_delete is not None:
            self.world.on_delete(self.world, name)
        return existed

    def get(self, name: str) -> Instance | None:
        if name in self.world.get_fails:
            raise LimaError("lima_failed", "list", returncode=1, detail=self.world.lima_stderr)
        if name in self.world.bases:  # a clone base: stopped, with its disk (never in a listing of the work VMs)
            disk = self.world.bases[name] * 1024**3
            return Instance(name=name, status="Stopped", dir="/x", cpus=4, memory_bytes=0, disk_bytes=disk, raw={})
        status = self.world.instances.get(name)
        if status is None:
            return None
        return Instance(name=name, status=status, dir="/x", cpus=4, memory_bytes=0, disk_bytes=0, raw={})

    def list(self) -> list[Instance]:
        """The instances of this slot's Lima home (an instance a test added directly is in every slot)."""
        if self.world.on_list is not None:
            self.world.on_list(self.world)
        if self.slot in self.world.fail_list:
            raise LimaError("lima_failed", "list", returncode=1, detail=self.world.lima_stderr)
        return [
            instance
            for name in list(self.world.instances)
            if self.world.slot_of.get(name, self.slot) == self.slot and (instance := self.get(name)) is not None
        ]


@dataclass
class Job:
    command: str
    output: bytes = b""
    state: str = "running"
    exit_code: int | None = None


PROC_TEXT = (
    b"==> /proc/stat <==\ncpu  300 0 100 1500 100 0 0 0 0 0\ncpu0 150 0 50 750 50 0 0 0 0 0\n"
    b"cpu1 150 0 50 750 50 0 0 0 0 0\n\n"
    b"==> /proc/pressure/cpu <==\nsome avg10=6.00 avg60=1.00 avg300=0.10 total=99\n\n"
    b"==> /proc/loadavg <==\n1.75 1.00 0.50 2/100 42\n"
)
"""A work VM's `/proc` files of the CPU probe of the monitoring (`cpu.WORKVM_ARGV`, trimmed), as one `tail -n +1`
prints them."""
JPEG = b"\xff\xd8\xff\xe0fake-jpeg"
PAGE_URL = "https://example.test/"
OLD_PICTURE = {"width": 960, "height": 600, "jpeg": base64.b64encode(JPEG).decode()}
"""The picture of the page a helper of a work image built before 2026-12-12 added to every answer (`image`)."""


def browser_answer(**changes: Any) -> dict[str, Any]:
    """A valid `workvm-browser call` answer (section 13.3, text only) with `changes`."""
    answer: dict[str, Any] = {
        "ok": True,
        "error": None,
        "notice": None,
        "url": PAGE_URL,
        "title": "Example",
        "tab": 0,
        "tabs": [{"index": 0, "url": PAGE_URL, "title": "Example", "active": True}],
        "snapshot": '- heading "Example" [ref=e1]',
        "masked": False,
        "result": None,
        "file": None,
    }
    answer.update(changes)
    return answer


BrowserScript = dict[str, Any] | ShellResult | Callable[[dict[str, Any]], dict[str, Any] | ShellResult]


class FakeBrowser:
    """`workvm-browser` of every fake VM: `call` answers from `script` (else `browser_answer()`), `selftest` from
    `probes` (else ok); a VM in `World.dead` answers nothing; the upload copy (`/bin/sh -c ...`) is recorded."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.script: list[BrowserScript] = []
        self.probes: list[ShellResult] = []
        self.uploads: list[tuple[str, dict[str, bytes]]] = []
        self.upload_result = ShellResult(0, b"", False)
        self.codeload: dict[str, bytes] = {}
        """What GitHub's archive host answers a CI VM that downloads a head itself (`area.FETCH_SCRIPT`), by link; a
        link not here fails like `curl -f` on an error status."""
        self.fetched: list[tuple[str, str, list[str]]] = []
        """Each download a VM made itself: its VM, the link (from stdin) and the script's arguments."""

    async def __call__(self, vm: WorkVm, argv: Sequence[str], *, stdin: bytes | Path | None) -> ShellResult:
        if vm.id in self.world.dead:
            return ShellResult(255, b"", False)
        if argv[2] == "/bin/sh" and argv[4] == FETCH_SCRIPT:
            return self._fetch(vm, argv, stdin)
        if argv[2] == "/bin/sh":
            assert isinstance(stdin, Path)
            # the runner's scratch files are sealed (`sealfile`): the double reads them as the shell's stdin does
            with sealfile.open_read(stdin) as source, tarfile.open(fileobj=source) as archive:
                files = {}
                for member in archive.getmembers():
                    reader = archive.extractfile(member)
                    assert reader is not None
                    files[member.name] = reader.read()
            self.uploads.append((argv[-1], files))
            return self.upload_result
        command = argv[3]
        self.world.shell_calls.append((vm.id, "browser." + command))
        if command == "selftest":
            return self.probes.pop(0) if self.probes else ShellResult(0, b'{"ok": true}\n', False)
        assert command == "call"
        assert isinstance(stdin, bytes)
        request = json.loads(stdin)
        self.requests.append((vm.id, request))
        step: BrowserScript = self.script.pop(0) if self.script else browser_answer()
        if callable(step):
            step = step(request)
        if isinstance(step, ShellResult):
            return step
        return ShellResult(0, json.dumps(step).encode() + b"\n", False)

    def _fetch(self, vm: WorkVm, argv: Sequence[str], stdin: bytes | Path | None) -> ShellResult:
        """A CI VM downloads a head itself (`area.FETCH_SCRIPT`) and unpacks it into `argv[6]`."""
        assert isinstance(stdin, bytes)  # the link on stdin, never in an argument
        url = stdin.decode("ascii").rstrip("\n")
        self.fetched.append((vm.id, url, list(argv[5:])))
        if url not in self.codeload:
            return ShellResult(22, b"", False)
        with tarfile.open(fileobj=io.BytesIO(self.codeload[url])) as archive:
            files = {}
            for member in archive.getmembers():
                reader = archive.extractfile(member)
                assert reader is not None
                files[member.name] = reader.read()
        self.uploads.append((argv[6], files))
        return self.upload_result


GUEST_DISK_TEXT = (
    b"a1b2c3d4e5f60718 4096 2621440 1310720 1048576 655360 600000 /\n"
    b"0f0e0d0c0b0a0908 4096 9175040 8912896 8388608 2293760 2293000 /workspace\n"
)
"""`stat -f -c '%i %S %b %f %a %c %d %n' / /workspace` of a work VM: a 10 GiB root with 5 GiB free (4 GiB available to
the workload) and a 35 GiB task volume of its own with 34 GiB free (32 GiB available)."""


class FakeHelper:
    """`workvm-job` of every fake VM (one job table for the whole world)."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.jobs: dict[str, Job] = {}
        self.applied: list[tuple[str, bytes]] = []
        self.pack: bytes = b""
        self.relay_key = X25519PrivateKey.generate()

    async def __call__(  # noqa: PLR0911, PLR0912, PLR0915 - one branch per helper command
        self,
        vm: WorkVm,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        if list(argv[:5]) == ["sudo", "-n", "/bin/sh", "-c", COPY_SCRIPT]:
            return await self._copy(vm, argv, limit, out)
        if list(argv[:3]) in (["sudo", "-n", browser_helper.HELPER], ["sudo", "-n", "/bin/sh"]):
            return await self.world.browser(vm, argv, stdin=stdin)
        if tuple(argv) == workvm_metrics.PROBE_ARGV:  # the CPU probe (CPU-HEALTH) with the file systems (DISK-SERIES)
            proc = self.world.proc_answer
            return ShellResult(proc.returncode, self.world.disk_text + proc.stdout, proc.truncated)
        if list(argv) == jobs.link_argv():  # the guest's one sign-in, then the helper's list (ML-06)
            self.world.shell_calls.append((vm.id, "guestlink.link"))
            assert isinstance(stdin, bytes)
            self.world.guest_codes.append((vm.id, stdin))
            answered = self.world.helper_fail.get("guestlink.link", ShellResult(0, b"[]\n", False))
            if answered.returncode == 0 and vm.id not in self.world.unsigned:  # it signed in before the helper answered
                self.world.enrolled.add(vm.id)
            return answered
        if list(argv) == unsaved.first_argv():
            return self.world.first_look
        if list(argv) == unsaved.outside_argv():
            return self.world.outside
        if "sha256sum" in argv:
            self.world.left_asked.append([part for part in argv if part.startswith("/workspace/")])
            return self.world.left
        assert list(argv[:3]) == ["sudo", "-n", jobs.HELPER]
        command, args = argv[3], list(argv[4:])
        self.world.shell_calls.append((vm.id, command))
        if self.world.on_shell is not None:
            self.world.on_shell(self.world)
        if command in self.world.helper_fail:
            return self.world.helper_fail[command]
        if command == "version":  # the helper of the runner's own sources (ADR-904 stage S1c asks it)
            return ShellResult(0, f"{jobs.HELPER_VERSION}\n".encode(), False)
        if command == "list":
            listed = [
                {
                    "job_id": job_id,
                    "command": job.command,
                    "state": job.state,
                    "exit_code": job.exit_code,
                    "started_at": 1700000000000 + index,
                    "duration_ms": 5,
                }
                for index, (job_id, job) in enumerate(self.jobs.items())
            ]
            return ShellResult(0, json.dumps(listed).encode(), False)
        if command == "start":
            assert isinstance(stdin, bytes)
            spec = json.loads(stdin)
            job = Job(command=spec["command"])
            self.world.started.append(spec | {"cwd": args[1], "timeout": args[2]})
            script = self.world.scripts.get(spec["command"])
            if script is not None:
                job.output, job.state, job.exit_code = script
            self.jobs[args[0]] = job
            return ShellResult(0, b"", False)
        if command == "wait":
            job_id, offset, size = args[0], int(args[1]), int(args[2])
            found = self.jobs.get(job_id)
            if found is None:
                return ShellResult(0, b'{"error": "not_found"}\n', False)
            start = max(0, len(found.output) - size) if offset < 0 else offset
            body = found.output[start : start + size]
            header = {
                "state": found.state,
                "exit_code": found.exit_code,
                "output_bytes": len(found.output),
                "output_start": start,
                "body_bytes": len(body),
                "duration_ms": 7,
            }
            return ShellResult(0, json.dumps(header).encode() + b"\n" + body, False)
        if command == "relaykey":  # the key of the VM for a run's model access (ADR-2970)
            public = self.relay_key.public_key().public_bytes_raw()
            return ShellResult(0, base64.urlsafe_b64encode(public).rstrip(b"=") + b"\n", False)
        if command == "crypt":  # the task volume (ADR-776 section 4): idempotent in the VM
            assert isinstance(stdin, bytes)
            assert len(stdin) == 64
            self.world.volumes.append((vm.id, int(args[0]), stdin))
            return ShellResult(0, b'{"state": "open"}\n', False)
        if command == "kill":
            job = self.jobs[args[0]]
            job.state, job.exit_code = "killed", 143
            return ShellResult(0, b"{}", False)
        if command == "disk":
            return ShellResult(0, json.dumps(self.world.disk_record).encode() + b"\n", False)
        if command == "memory":
            answer = self.world.timelines.get(args[0], self.world.timelines.get("*", {"error": "not_found"}))
            return ShellResult(0, json.dumps(answer).encode() + b"\n", False)
        if command == "apply":
            assert isinstance(stdin, Path)
            self.applied.append((args[0], sealfile.read_bytes(stdin)))
            return ShellResult(0, b'{"files": 1, "bytes": 1, "deleted": 0}', False)
        assert command in ("pack", "packfile")
        assert out is not None
        packed = self.pack
        if command == "packfile":
            self.world.packed.append(args[0])
            self.world.packed_as.append(args[1])
            answer = self.world.packfile
            packed = pack_tar({args[1]: b"\x89PNG"}) if answer is None else answer
        if isinstance(out, Path):
            sealfile.write_bytes(out, packed)
        else:  # the target of a placed work VM opens the file itself (`remote.RemoteServer`)
            out.write(packed)
        return ShellResult(0, b"", False)

    async def _copy(self, vm: WorkVm, argv: Sequence[str], limit: int, out: Path | BinaryIO | None) -> ShellResult:
        """`cat` of a build's image archive (`World.built`) into the open file `out` (as `bulkio.FileSink` writes
        through it), at most `limit` bytes."""
        assert out is not None
        assert not isinstance(out, Path)  # the area never lets the shell open the archive by its name
        self.world.shell_calls.append((vm.id, "copy " + argv[-1]))
        if self.world.on_copy is not None:
            await self.world.on_copy()
        found = self.world.built
        if isinstance(found, ShellResult):
            return found
        if found is None:
            return ShellResult(1, b"", False)
        out.write(found[:limit])
        return ShellResult(0, b"", len(found) > limit)


def export_tar(
    files: Mapping[str, bytes],
    known: Sequence[str] | None = None,
    also_omit: Sequence[str] = (),
    executable: set[str] | None = None,
) -> bytes:
    """A guest export (`files/export`): the manifest first, then the files; with `known` (FIX-02) the files whose key
    is listed - and those of `also_omit`, a guest that leaves out a file the caller needs - are only in the manifest.
    With `executable` (a guest from HOT-62) every file names its `mode`."""
    digests = {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}
    entries: list[dict[str, Any]] = [{"path": p, "size": len(files[p]), "sha256": digests[p]} for p in sorted(files)]
    if executable is not None:
        for entry in entries:
            entry["mode"] = "100755" if entry["path"] in executable else "100644"
    keys = set(known or ())
    omitted = sorted(path for path, digest in digests.items() if sync.known_key(path, digest) in keys)
    if known is not None:
        omitted = sorted({*omitted, *(path for path in also_omit if path in files)})
    listing: dict[str, Any] = {"files": entries, "skipped": []}
    if known is not None:
        listing["omitted"] = omitted
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        manifest = json.dumps(listing, separators=(",", ":"), sort_keys=True).encode()
        info = tarfile.TarInfo(sync.EXPORT_MANIFEST)
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
        for path, data in sorted(files.items()):
            if path in omitted:
                continue
            info = tarfile.TarInfo(path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def pack_tar(
    files: Mapping[str, bytes], excluded: Sequence[str] = (), executable: Sequence[str] | None = None
) -> bytes:
    """A `workvm-job pack` answer: the pack manifest first, then the files. With `executable` (a helper from HOT-62)
    it names the files whose owner may execute them."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        listing = {"files": sorted(files), "excluded": list(excluded)}
        if executable is not None:
            listing["executable"] = sorted(executable)
        manifest = json.dumps(listing).encode()
        info = tarfile.TarInfo(sync.PACK_MANIFEST)
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
        for path, data in sorted(files.items()):
            info = tarfile.TarInfo(path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeGuest:
    def __init__(self, world: World) -> None:
        self.world = world

    async def __aenter__(self) -> FakeGuest:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def export_files(
        self,
        session_id: str,
        directory: str,
        write: Callable[[bytes], Awaitable[object]],
        *,
        known: Sequence[str] | None = None,
        paths: Sequence[str] | None = None,
        head: int | None = None,
        exclude: Mapping[str, Any] | None = None,
    ) -> str:
        if paths is not None:  # the files of a resource declaration (ADR-390): recorded apart from the mirrors
            self.world.reads.append((directory, list(paths)))
            self.world.heads.append(head)
            if self.world.read_error is not None:
                raise self.world.read_error
            if head is not None and self.world.old_guest is not None:
                raise self.world.old_guest  # a guest before `head` refuses the field
            listed = {path: data[:head] for path, data in self.world.workspace.items() if path in paths}
            await write(export_tar(listed))
            return "sha"
        self.world.exports.append(directory)
        self.world.known.append(None if known is None else len(known))
        self.world.excludes.append(exclude)
        if self.world.export_error is not None:
            raise self.world.export_error
        if (known is not None or exclude is not None) and self.world.old_guest is not None:
            raise self.world.old_guest  # a guest without `known` or `exclude` refuses the field
        files = (
            self.world.workspace
            if directory == "."
            else {
                path[len(directory) + 1 :]: data
                for path, data in self.world.workspace.items()
                if path.startswith(directory + "/")
            }
        )
        modes = self.world.executable
        if modes is not None and directory != ".":
            modes = {path[len(directory) + 1 :] for path in modes if path.startswith(directory + "/")}
        transferred = export_tar(files, known, self.world.also_omit, modes)
        self.world.transferred.append(len(transferred))
        await write(transferred)
        return "sha"

    async def import_files(
        self, session_id: str, directory: str, data: Any, *, replace: bool, size: int
    ) -> dict[str, int]:
        if self.world.import_error is not None:
            raise self.world.import_error
        chunks = [chunk async for chunk in data]
        self.world.imports.append((directory, b"".join(chunks), replace))
        return {"files": 0, "bytes": 0}


@dataclass
class World:
    dsn: str
    tmp: Path
    instances: dict[str, str] = field(default_factory=dict)
    sets: dict[str, list[str]] = field(default_factory=dict)
    bases: dict[str, int] = field(default_factory=dict)
    """Clone bases Lima knows by name, with their disk in GiB (`FakeLima.get`); a smaller clone fails as in Lima."""
    known_bases: dict[str, int] = field(default_factory=dict)
    """The disk of the base of each image as the runner books it before the clone (`Deps.base_disk_gib`; else 0)."""
    get_fails: set[str] = field(default_factory=set)
    """Instance names whose lookup by name raises `LimaError` (`FakeLima.get`)."""
    slot_of: dict[str, int] = field(default_factory=dict)
    """The slot whose Lima home holds a cloned instance."""
    calls: list[tuple[str, int]] = field(default_factory=list)
    fail: set[str] = field(default_factory=set)
    fail_list: set[int] = field(default_factory=set)
    """Slots whose `list` raises `LimaError`."""
    lima_stderr: str = ""
    """Lima's stderr tail of a failing operation (`LimaError.detail`)."""
    shell_calls: list[tuple[str, str]] = field(default_factory=list)
    helper_fail: dict[str, ShellResult] = field(default_factory=dict)
    guest_codes: list[tuple[str, bytes]] = field(default_factory=list)
    """The stdin of every `workvm-guestlink link` (ML-06): VM and the hub's code with its address."""
    enrolled: set[str] = field(default_factory=set)
    """The VMs whose guest signed in with a code (a `workvm-guestlink link` that answered): the hub's enrolled links."""
    unsigned: set[str] = field(default_factory=set)
    """The VMs whose guest cannot reach the hub: their `workvm-guestlink link` answers like `list` but signs in no
    link, so the hub never names an enrolled link of them."""
    volumes: list[tuple[str, int, bytes]] = field(default_factory=list)
    """The openings of each VM's task volume: VM, size and key (`workvm-job crypt`)."""
    started: list[dict[str, Any]] = field(default_factory=list)
    scripts: dict[str, tuple[bytes, str, int | None]] = field(default_factory=dict)
    workspace: dict[str, bytes] = field(default_factory=dict)
    exports: list[str] = field(default_factory=list)
    known: list[int | None] = field(default_factory=list)
    """Per export: how many known keys it named (None: none, a full export)."""
    transferred: list[int] = field(default_factory=list)
    """Per answered export: the bytes of the archive the guest sent."""
    old_guest: Exception | None = None
    """The refusal of an export that names `known` (a guest without FIX-02) or `exclude` (without
    `CHECKPOINT-EXCLUDE`)."""
    excludes: list[Mapping[str, Any] | None] = field(default_factory=list)
    """Per full export: the hub's rule it named (`exclude`, an export into the hub's storage; None: none)."""
    also_omit: list[str] = field(default_factory=list)
    """Paths an export with `known` leaves out although the caller needs them."""
    executable: set[str] | None = None
    """The workspace files whose owner may execute them; None: the guest names no modes (before HOT-62)."""
    imports: list[tuple[str, bytes, bool]] = field(default_factory=list)
    reads: list[tuple[str, list[str]]] = field(default_factory=list)
    """Exports of listed paths (`files/export {dir, paths}`): the resource declarations of a command (ADR-390)."""
    read_error: Exception | None = None
    """The refusal of such an export."""
    heads: list[int | None] = field(default_factory=list)
    """Per such export: the `head` it asked for (None: whole files)."""
    export_error: Exception | None = None
    import_error: Exception | None = None
    logs: list[str] = field(default_factory=list)
    events: list[tuple[Any, str, dict[str, Any]]] = field(default_factory=list)
    emit_error: Exception | None = None
    now: datetime = START
    boundary: bool = True
    volume: bool = True
    """The volume of the slot homes hangs at its mount point: `Deps.volume_look` (a fresh look) and, unless
    `cached_volume` is set, `Deps.volume_ok`."""
    cached_volume: bool | None = None
    """`Deps.volume_ok` answers this when set: the cached answer of an earlier look (`service.VolumeCheck`)."""
    volume_looks: int = 0
    """The fresh looks taken (`Deps.volume_look`)."""
    remounts: bool = False
    """A fresh look that finds the volume away mounts it back (`volume.keep_in_place`): `mount` and "in place"."""
    away_at: float = -math.inf
    """When a fresh look last found the volume away, also one that mounted it back (`Deps.volume_away_at`)."""
    look_error: Exception | None = None
    """A fresh look raises this when set (`Deps.volume_look`)."""
    on_list: Callable[[World], None] | None = None
    """Called before every Lima listing (`FakeLima.list`)."""
    on_look: Callable[[World], None] | None = None
    """Called before every fresh look (`Deps.volume_look`)."""
    on_delete: Callable[[World, str], None] | None = None
    """Called with the instance's name after every Lima deletion (`FakeLima.delete`)."""
    on_shell: Callable[[World], None] | None = None
    """Called before every `workvm-job` call of a VM (`FakeHelper`)."""
    hidden: dict[str, str] = field(default_factory=dict)
    """The instances out of sight while the volume is unmounted (`unmount`)."""
    holds: bool | None = None
    """`Deps.boundary_holds` (None: not given, `boundary` decides for the running VMs too)."""
    free_mib: int = 1_000_000
    real_free_mib: int | None = None
    """`Deps.real_free_memory_mib` (the room without settling VMs); None: the deps carry none."""
    image: str | None = "wp-t-wimg-1"
    image_tag: str | None = None
    """`Deps.image_tag`: the runner's own source tag (None: the image is not compared, HOT-60)."""
    settings: Settings = field(
        default_factory=lambda: Settings(
            slots=2,
            max_cpus=8,
            idle_seconds=600,
            queue_seconds=10,
            ssh_port_base=47200,
            test_mode=True,
        )
    )
    disk_free_gib: int | None = None
    """The measured free space of the device's VM storage (`Deps.disk_measured`, #1855) while no work VM and no pool
    entry is there; a start fits while it holds the start's charge beside the reserve and the VMs being started
    (ADR-2928). None: not measured (no disk figure, the hub's judgement stands)."""
    disk_written_gib: int = 0
    """What each started work VM and ready pool entry wrote: less free space until it is deleted."""
    sleeps: list[float] = field(default_factory=list)
    on_sleep: Callable[[World], None] | None = None
    exhausted: set[str] = field(default_factory=set)
    """Organizations whose credit is used up (`Deps.exhausted`)."""
    warm: bool | None = True
    """`Deps.warm_pool`: the hub's `warm_pool` of the device state (ADR-1824); on by default, so a test that sets a
    `pool_size` keeps its pool; a test of the switch sets it (False: only on demand, None: no device state yet)."""
    unreadable: bool = False
    """`Deps.warm_pool_unreadable`: the device state names a value that is no boolean."""
    dead: set[str] = field(default_factory=set)
    """Work VMs that answer no shell call (a killed VM)."""
    packed: list[str] = field(default_factory=list)
    """VM paths `workvm-job packfile` brought out of a VM."""
    packed_as: list[str] = field(default_factory=list)
    """The names it gave them in its pack."""
    timelines: dict[str, Any] = field(default_factory=dict)
    """`workvm-job memory ID` answers per job, `*` for every job (JOB-TIMELINE); else `not_found`."""
    disk_record: dict[str, Any] = field(default_factory=lambda: {"error": "not_found"})
    """What `workvm-job disk ID` answers for every job (JOB-DISK)."""
    proc_answer: ShellResult = field(default_factory=lambda: ShellResult(0, PROC_TEXT, False))
    """What the CPU probe (`cpu.WORKVM_ARGV`) prints in every fake VM (CPU-HEALTH)."""
    disk_text: bytes = GUEST_DISK_TEXT
    """What the counters of the guest's file systems (`guestdisk.ARGV`, before the CPU files in the same call) print in
    every fake VM: a root file system and a task volume of its own (DISK-SERIES)."""
    reported: list[dict[str, Any]] | None = None
    """The `job_memory` items handed to `Deps.report_memory`; None: no reporter (the default of `Deps`)."""
    outside: ShellResult = field(default_factory=lambda: ShellResult(1, b"", False))
    """What the look for files the task wrote outside `/workspace` answers (`unsaved.outside_argv`); by default it
    fails, so every stopped VM counts as holding unsaved work and stays."""
    first_look: ShellResult = field(default_factory=lambda: ShellResult(0, b"", False))
    """What the look for running jobs and `.git` directories answers (`unsaved.first_argv`)."""
    left: ShellResult = field(default_factory=lambda: ShellResult(0, b"", False))
    """What the listing of mirrored files the pack left out answers (`unsaved.left_argv`)."""
    left_asked: list[list[str]] = field(default_factory=list)
    """The paths of each such listing."""
    checkpointed: bool = True
    """`Deps.checkpointed`: the newest checkpoint of the asked sessions is complete."""
    checkpoint_asked: list[list[str]] = field(default_factory=list)
    """The sessions of each such question."""
    packfile: bytes | None = None
    """The pack `workvm-job packfile` answers (None: the one requested file, as the real helper packs it)."""
    built: bytes | ShellResult | None = None
    """What the copy of a build's image archive out of its VM finds (`ci.build.COPY_SCRIPT`, ADR-865): the archive's
    bytes, written to the caller's file up to its limit (the rest cut, as the real shell does); a `ShellResult`; None:
    no archive (`cat` fails)."""
    on_copy: Callable[[], Awaitable[None]] | None = None
    """Awaited before that copy answers (a copy that is still running)."""
    helper: FakeHelper = field(init=False)

    def vm_changes(self) -> list[tuple[str, int, str | None]]:
        """What happened to the work VMs, from the runner's log lines - no event names it (ADR-3022): `(state, cores,
        reason)` with the states `created` (also a stopped VM that started again), `stopped` and `deleted`. The VMs of
        an owned scope (a run, a browser, a login, a CI job) are left out."""
        cores: dict[str, int] = {}
        found: list[tuple[str, int, str | None]] = []
        for line in self.logs:
            match = VM_LINE.match(line)
            if match is None:
                continue
            what, vm_id = match.group(1), match.group(2)
            fields = dict(part.split("=", 1) for part in line.split() if "=" in part)
            if "scope" in fields and fields["scope"] not in OWNED_SCOPES:
                cores[vm_id] = int(fields["cpus"])  # `created`, and `deleted` also of a start that never came up
            if vm_id in cores:
                found.append(("created" if what == "resumed" else what, cores[vm_id], fields.get("reason")))
        return found

    def vm_states(self) -> list[tuple[str, str | None]]:
        """`vm_changes` without the cores."""
        return [(state, reason) for state, _cores, reason in self.vm_changes()]

    @property
    def report_memory(self) -> Any:
        reported = self.reported
        if reported is None:
            return None

        async def report(body: dict[str, Any]) -> None:
            reported.append(body)

        return report

    browser: FakeBrowser = field(init=False)

    def __post_init__(self) -> None:
        self.helper = FakeHelper(self)
        self.browser = FakeBrowser(self)

    def guest(self) -> FakeGuest:
        return FakeGuest(self)

    def unmount(self, *, remounts: bool = True) -> None:
        """The volume of the slot homes goes away after a look said "in place" (the cached answer still says so): Lima
        lists none of the instances and a job list fails; with `remounts` the next fresh look mounts it back."""
        self.hidden.update(self.instances)
        self.instances.clear()
        self.helper_fail["list"] = ShellResult(255, b"", False)
        self.volume, self.cached_volume, self.remounts = False, True, remounts

    def mount(self) -> None:
        """The volume hangs at its mount point again: every instance is back and the job lists answer."""
        self.instances.update(self.hidden)
        self.hidden.clear()
        self.helper_fail.pop("list", None)
        self.volume, self.cached_volume = True, None

    def remounted_by_something_else(self, *, at_list: bool = True) -> None:
        """Something else than the runner (macOS after an update, runbook `work-vms.md`) unmounts the volume of the slot
        homes - just before the next Lima listing (`at_list`), else now - and mounts the same volume back just before
        the next fresh look: the listing and the job lists asked meanwhile lack everything, the look finds the volume in
        place and records no away time, and nothing at the mount point tells the volume before from the volume after
        (the same APFS volume keeps its device and its root inode)."""

        def unmounted(world: World) -> None:
            world.on_list = None
            world.hidden.update(world.instances)
            world.instances.clear()
            world.helper_fail["list"] = ShellResult(255, b"", False)

        def mounted_back(world: World) -> None:
            world.on_look = None
            world.mount()

        if at_list:
            self.on_list = unmounted
        else:
            unmounted(self)
        self.on_look = mounted_back

    def unmounted_again(self, *, at_list: bool = True, remounts: bool = False) -> None:
        """After `remounted_by_something_else`: once the look mounted the volume back and said "in place", something
        else unmounts it again - just before the next Lima listing (`at_list`, the second listing), else just before the
        next `workvm-job` call (the job list asked again fails); with `remounts` the next fresh look mounts it back
        (and records the away time)."""
        mounted_back = self.on_look
        assert mounted_back is not None

        def unmounted(world: World) -> None:
            world.on_list = world.on_shell = None
            world.unmount(remounts=remounts)

        def look(world: World) -> None:
            mounted_back(world)
            if at_list:
                world.on_list = unmounted
            else:
                world.on_shell = unmounted

        self.on_look = look

    def run[T](self, body: Callable[[WorkVms], Coroutine[Any, Any, T]]) -> T:
        async def main() -> T:
            db = await open_pool(self.dsn)
            try:
                if self.image is not None:
                    async with db.connection() as conn:
                        await conn.execute(
                            "INSERT INTO runner.workvm_image (name, state, built_at) VALUES (%s, 'ready', %s)"
                            " ON CONFLICT DO NOTHING",
                            (self.image, START),
                        )
                return await body(WorkVms(self.deps(db)))
            finally:
                await db.close()

        return asyncio.run(main())

    def deps(self, db: Any) -> Deps:
        world = self

        async def base_for(slot: int, image: str) -> str:
            return image

        async def boundary_ok() -> bool:
            return world.boundary

        async def base_disk_gib(image: str) -> int:
            return world.known_bases.get(image, 0)

        async def boundary_holds() -> bool:
            return bool(world.holds)

        async def volume_ok() -> bool:
            return world.volume if world.cached_volume is None else world.cached_volume

        async def volume_look() -> bool:
            world.volume_looks += 1
            if world.on_look is not None:
                world.on_look(world)
            if world.look_error is not None:
                raise world.look_error
            if not world.volume:
                world.away_at = time.monotonic()
                if world.remounts:
                    world.mount()
            return world.volume

        async def free_memory_mib() -> int:
            return world.free_mib

        async def real_free_memory_mib() -> int:
            assert world.real_free_mib is not None
            return world.real_free_mib

        async def sleep(seconds: float) -> None:
            world.sleeps.append(seconds)
            world.now += timedelta(seconds=seconds)
            if world.on_sleep is not None:
                world.on_sleep(world)

        def shell_for(vm: WorkVm) -> Any:
            async def call(argv: Sequence[str], **kwargs: Any) -> ShellResult:
                return await world.helper(vm, argv, **kwargs)

            return call

        async def emit(identity: Any, kind: str, body: Mapping[str, Any]) -> None:
            if world.emit_error is not None:
                raise world.emit_error
            world.events.append((identity, kind, dict(body)))

        async def disk_measured(pool_gib: int) -> diskfit.Figures | None:
            if world.disk_free_gib is None:
                return None
            gib = 1024**3
            disks = [
                diskfit.Disk(int(row["disk_gib"]) * gib, None, work_volume=True) for row in await records.disks(db)
            ]
            # each pool entry with the disk its clone really got, as `service.disk_measured_of` measures it
            disks += [
                diskfit.Disk((pool_gib if entry.disk_gib is None else entry.disk_gib) * gib, None, work_volume=True)
                for entry in await records.pool(db)
            ]
            starting = [(await records.disk_starting(db, pool_gib), False)]
            states = [row["state"] for row in await records.disks(db)] + [
                entry.state for entry in await records.pool(db)
            ]
            written = world.disk_written_gib * sum(state != "starting" for state in states)
            return diskfit.figures((world.disk_free_gib - written) * gib, None, disks, None, starting)

        # the hub's guest link routes (ML-06): the hub gives no link, ends nothing and names no state; a test that
        # names the switch replaces them (`Deps.guest_links` is off by default, so these are not called otherwise)
        async def guest_link(_vm: WorkVm) -> GuestGrant | None:
            return None

        async def guest_end(_vm: WorkVm) -> None:
            return None

        async def guest_states() -> dict[str, GuestState]:
            return {}

        async def checkpointed(session_ids: Sequence[str], _since: datetime | None) -> bool:
            world.checkpoint_asked.append(list(session_ids))
            return world.checkpointed

        return Deps(
            checkpointed=checkpointed,
            guest_link=guest_link,
            guest_end=guest_end,
            guest_states=guest_states,
            disk_measured=disk_measured,
            start_request=None,
            emit=emit,
            db=db,
            settings=self.settings,
            now=lambda: world.now,
            lima_for=lambda slot: FakeLima(world, slot),  # type: ignore[arg-type,return-value]
            shell_for=shell_for,
            base_for=base_for,
            boundary_ok=boundary_ok,
            boundary_holds=None if self.holds is None else boundary_holds,
            volume_ok=volume_ok,
            volume_look=volume_look,
            volume_away_at=lambda: world.away_at,
            free_memory_mib=free_memory_mib,
            real_free_memory_mib=None if world.real_free_mib is None else real_free_memory_mib,
            log=self.logs.append,
            sleep=sleep,
            scratch=self.tmp,
            exhausted=lambda org_id: org_id in world.exhausted,
            report_memory=world.report_memory,
            image_tag=world.image_tag,
            base_disk_gib=base_disk_gib,
            warm_pool=lambda: world.warm,
            warm_pool_unreadable=lambda: world.unreadable,
        )
