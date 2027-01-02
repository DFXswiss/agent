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
import json
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import pytest

from agent_guest import contexts as guest_contexts
from agent_runner.contexts import archive, gitpart, gittree, offload, shutdown
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.crypto.encoding import b64u_encode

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
        packed = {directory: gittree.encode(files) for directory, files in tree().items()}  # decoded in the worker
        measured = await offload.strip(source, stripped, [REFERENCE], packed, LIMITS)
        expanded = await offload.expand(sealed, full, store, LIMITS)
        return measured, expanded

    measured, expanded = asyncio.run(walk())
    assert (measured.workspace_files, measured.unsaved) == (len(workspace()), gitpart.Unsaved())
    assert files_of(stripped) == {}
    assert expanded is not None
    assert [found.dir for found in expanded.bases] == [REFERENCE.dir]
    assert files_of(full) == {f"work/{path}": data for path, data in workspace().items()}


def test_the_export_body_is_built_once_in_the_worker_or_not_above_the_limits() -> None:
    """Review 1 of #1042 at e1185065: the export request's body with the trees is decoded and encoded in the worker
    process, as the bytes the runner sends; above the guest's limits of directories or paths there is none."""
    files = {"a.py": "1" * 40, "b.py": "2" * 40}
    packed = [("repos/o/a", gittree.encode(files), "sha1"), ("repos/o/b", gittree.encode({"c.py": "3" * 40}), "sha1")]
    limits: dict[str, Any] = {"workspace_max_bytes": 5, "transcript_max_bytes": 7}

    async def build(
        dirs_max: int, files_max: int, executable: dict[str, bytes] | None = None, *, bits: bool = False
    ) -> bytes | None:
        return await offload.export_body(
            packed, **limits, dirs_max=dirs_max, files_max=files_max, executable=executable, bits=bits
        )

    modes = gittree.encode_executable({"b.py"})
    assert modes is not None
    named = asyncio.run(build(2, 3, {"repos/o/a": modes}))  # the other directory's modes are not known
    assert named is not None
    assert [tree.get("executable") for tree in json.loads(named)["trees"]] == [["b.py"], None]
    compact = asyncio.run(build(2, 3, {"repos/o/a": modes}, bits=True))
    assert compact is not None
    assert [tree.get("executable_bits") for tree in json.loads(compact)["trees"]] == ["Ag", None]  # the second path
    assert not any("executable" in tree for tree in json.loads(compact)["trees"])
    body = asyncio.run(build(2, 3))
    assert body is not None
    assert json.loads(body) == {
        **limits,
        "trees": [
            {"dir": "repos/o/a", "files": files, "format": "sha1"},
            {"dir": "repos/o/b", "files": {"c.py": "3" * 40}, "format": "sha1"},
        ],
    }
    assert b" " not in body  # compact, as the guest's limit counts it
    assert asyncio.run(build(1, 3)) is None  # more directories than the guest takes
    assert asyncio.run(build(2, 2)) is None  # more paths than the guest takes


def test_the_mode_bits_are_read_by_the_guest_as_the_runner_wrote_them() -> None:
    """Both sides order the paths by code point, whatever order they came in, and across a byte's end."""
    paths = ["z", "a/b", "a-b", "a.b", "Z", "\u00e9", "\U0001f600", "b", "c", "\ufb00"]
    cases: list[set[str]] = [set(), {"a-b", "\ufb00"}, {"\U0001f600"}, set(paths)]
    for executable in cases:
        text = b64u_encode(gittree.mode_bits(paths, executable))
        assert guest_contexts.executable_of(text, reversed(paths)) == executable


def test_a_tree_is_recorded_although_a_worker_died(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commit is at GitHub already: nobody makes it again for a worker process that is gone."""

    class Broken:
        def submit(self, *_args: Any, **_kwargs: Any) -> Any:
            raise BrokenProcessPool("a worker died")

    monkeypatch.setattr(offload, "_pool", Broken())
    files, executable = asyncio.run(offload.pack_tree({"b": "2" * 40, "a": "1" * 40}, {"b"}))
    assert gittree.decode(files) == {"a": "1" * 40, "b": "2" * 40}
    assert executable == gittree.encode_executable({"b"})
    asyncio.run(shutdown.stop_workers(None))


def test_a_tip_read_decoded_gives_its_tree_packed_all_the_same() -> None:
    files = {"a.py": "1" * 40}
    base = gittree.Base("repos/o/a", "o/a", "1" * 40, "main", files)
    assert gittree.decode(gittree.Tip(base).packed) == files
    packed = gittree._base("repos/o/a", "o/a", "1" * 40, "main", gittree.encode(files), decoded=False)
    assert (packed.files, gittree.Tip(base, packed).packed) == ({}, gittree.encode(files))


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
