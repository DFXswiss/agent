"""HOT-40: the archive walks of a checkpoint (check, strip and expansion) never run in the daemon's process.

`archive.inspect` walks an archive member by member in Python. In a thread of the daemon (before HOT-40) it held the
interpreter lock the event loop needs: with archives of tens of thousands of files the loop got its turn only every
few seconds, and a transaction that held the outbox lock stood idle in its transaction meanwhile (reproduced: up to
3.4 s; on the device 27 s). The check runs in a worker process now (`contexts.offload`).

The tests make `archive.inspect` fail in the daemon's process; the worker process (`spawn`) has its own, untouched
module. A checkpoint is taken all the same - before HOT-40 it failed (`checkpoint_error`).
"""

from __future__ import annotations

import asyncio
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import pytest

from agent_runner.contexts import archive, gitpart, offload, shutdown
from agent_runner.contexts.checkpoint import Checkpointer

from ..prompts.kit import run
from ..reconcile.rig import Rig
from .kit import archive as make_archive
from .test_checkpoint import due_now, objects, prepared
from .test_gitpart import LIMITS, REFERENCE, blobs, files_of, legacy, tree, workspace, write


def in_this_process(*_args: Any, **_kwargs: Any) -> archive.Context:
    raise AssertionError("an archive was checked in the daemon's process")


def test_a_checkpoint_checks_its_archive_outside_the_daemon_process(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Any) -> None:
        many = {f"src/f{n}.txt": b"x" for n in range(2000)}
        ck, sid = await prepared(env, data=make_archive(work=many))
        monkeypatch.setattr(archive, "inspect", in_this_process)
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
        [obj] = await objects(ck)
        assert obj.session_id == sid
        assert not any("checkpoint_error" in line for line in ck.lines)

    run(rig, body)


def test_the_strip_and_the_expansion_run_outside_the_daemon_process(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`gitpart.strip` (ADR-072 addendum 2026-12-12) and `gitpart.expand` of a checkpoint sealed before (HOT-37) walk
    the archive like the check: in the worker process, with the daemon's blob store (its shared lock holds across
    processes)."""
    source = write(tmp_path, "full.tar", workspace())
    stripped, full = tmp_path / "stripped.tar", tmp_path / "full-again.tar"
    store = blobs(tmp_path)
    sealed = legacy(tmp_path, store, workspace())
    monkeypatch.setattr(gitpart, "strip", in_this_process)
    monkeypatch.setattr(gitpart, "expand", in_this_process)

    async def walk() -> tuple[Any, Any]:
        measured = await offload.strip(source, stripped, [REFERENCE], tree(), LIMITS)
        expanded = await offload.expand(sealed, full, store, LIMITS)
        return measured, expanded

    measured, expanded = asyncio.run(walk())
    assert (measured.workspace_files, measured.unsaved) == (len(workspace()), gitpart.Unsaved())
    assert files_of(stripped) == {}
    assert expanded is not None
    assert [found.dir for found in expanded.bases] == [REFERENCE.dir]
    assert files_of(full) == {f"work/{path}": data for path, data in workspace().items()}


def test_a_refused_archive_is_refused_from_the_worker(tmp_path: Any) -> None:
    broken = tmp_path / "broken.tar"
    broken.write_bytes(b"not a tar archive" * 100)
    limits = archive.limits_for(1024 * 1024, 1024 * 1024)

    async def check() -> None:
        await offload.inspect(broken, limits)

    with pytest.raises(archive.ArchiveInvalid):
        asyncio.run(check())


def test_a_broken_worker_pool_is_started_anew(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    class Broken:
        def submit(self, *_args: Any, **_kwargs: Any) -> Any:
            raise BrokenProcessPool("a worker died")

    monkeypatch.setattr(offload, "_pool", Broken())

    async def check() -> None:
        await offload.inspect(tmp_path / "x.tar", archive.limits_for(1, 1))

    with pytest.raises(BrokenProcessPool):
        asyncio.run(check())
    assert offload._pool is None
    assert offload.pool() is offload.pool()  # a new pool, kept
    asyncio.run(shutdown.stop_workers(None))  # the daemon's stop ends the workers
    assert offload._pool is None
    assert [hook.name for hook in shutdown.HOOKS] == ["archive-workers"]
