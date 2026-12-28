"""HOT-49: a work VM push of a large workspace never stalls the daemon's event loop.

Production (2026-12-01): `runner.workvm push ... files=6127 bytes=110580617 export_ms=155836 apply_ms=51360`; other
pushes of about 11 300 files and 63 MB took 41 to 126 s. The export of the workspace went into the scratch file with a
plain file write in the loop's thread, as the export of a checkpoint (`contexts/test_loop_responsive.py`), and the
archive fed to the VM was read the same way. The test pushes a workspace of several pieces of the export's file sink on
a disk whose writes wait at every MiB (`loopprobe`), with a trivial coroutine beside it: that coroutine gets its turns,
and no file of the push is opened or written in the loop's thread. No duration is judged (ADR-3753).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from agent_runner import bulkio
from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import WorkVms
from agent_runner.workvm.records import WorkVm

from .. import loopprobe
from .kit import FakeHelper, World, export_tar, session


FILES = 600
"""Files of the workspace, 9 100 bytes each: more than five pieces of the export's file sink (`bulkio.PIECE_BYTES`)."""


class StreamingGuest:
    """The session's guest: the export of the whole workspace, streamed as the guest client delivers it."""

    def __init__(self, exported: bytes) -> None:
        self.exported = exported
        self.exports: list[Sequence[str] | None] = []

    async def __aenter__(self) -> StreamingGuest:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def export_files(
        self, session_id: str, directory: str, write: Callable[[bytes], Any], *, known: Sequence[str] | None = None
    ) -> str:
        self.exports.append(known)
        await loopprobe.stream(self.exported, write)
        return "sha"


class ApplyingHelper(FakeHelper):
    """`workvm-job apply` takes the archive without reading it in the loop's thread (the real VM reads it from the
    shell's stdin, which the runner feeds from the pool)."""

    def __init__(self, world: World) -> None:
        super().__init__(world)
        self.sizes: list[int] = []

    async def __call__(
        self,
        vm: WorkVm,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        if list(argv[3:4]) == ["apply"]:
            assert isinstance(stdin, Path)
            self.sizes.append((await bulkio.run(stdin.stat)).st_size)
            return ShellResult(0, b'{"files": 1, "bytes": 1, "deleted": 0}', False)
        return await super().__call__(vm, argv, stdin=stdin, timeout=timeout, limit=limit, out=out)


def test_a_push_of_a_large_workspace_leaves_the_event_loop_responsive(
    runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert migrate(runner_dsn).status == "applied"
    files = loopprobe.workspace(FILES)
    guest = StreamingGuest(export_tar(files))
    assert len(guest.exported) > 5 * bulkio.PIECE_BYTES
    world = World(dsn=runner_dsn, tmp=tmp_path / "scratch")
    world.tmp.mkdir()
    world.helper = helper = ApplyingHelper(world)

    async def guest_for(_env: Any, _local: Any) -> StreamingGuest:
        return guest

    monkeypatch.setattr(snapshot, "guest_for", guest_for)

    async def body(vms: WorkVms) -> dict[str, Any]:
        await vms.request(session(), {"cpus": 4})
        disk = loopprobe.SlowDisk(world.tmp, every=loopprobe.MIB, wait_s=0.02).install(monkeypatch)
        async with loopprobe.Probe() as probe:
            synced = await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"})
        assert disk.waits >= 5  # the export crossed the disk's waits (more than 5 MiB at one wait per MiB)
        assert probe.turns > 0  # the coroutine ran beside the push
        assert disk.threads  # the disk saw the push's files
        assert threading.get_ident() not in disk.threads, "a file of the push was handled in the loop's thread"
        return dict(synced)

    synced = world.run(body)
    assert (synced["files"], synced["deleted"]) == (FILES, 0)
    assert synced["bytes"] == sum(len(data) for data in files.values())
    assert guest.exports == [None]  # the first mirror: a full export
    [applied] = helper.sizes
    assert applied > synced["bytes"]  # the archive fed to the VM: every file with its tar header
    assert [line for line in world.logs if line.startswith("runner.workvm push ")]
    assert not list(world.tmp.iterdir())  # the scratch directory is gone
