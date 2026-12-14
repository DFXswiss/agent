"""HOT-49: taking a context checkpoint of a large workspace never stalls the daemon's event loop.

Production (2026-12-01): `runner.loop stalled seconds=2.2 at=guestlink/client.py:327 export_context <-
contexts/checkpoint.py:282 _export <- ...`, 83 times in 1500 log lines; every session request of the guests timed out
meanwhile. The export wrote every chunk of the guest's stream with a plain file write in the loop's thread, and such a
write waits for the disk now and then (see `loopprobe`). The test takes a checkpoint of 11 000 files and about 100 MB
on a disk whose writes wait 0.5 s at every 16 MiB, with a trivial coroutine beside it: that coroutine gets its turn
within `loopprobe.BOUND_S` (0.4 s). Before HOT-49 the export's writes stopped the loop for 0.5 s each.

Review 1 of #1042 at e1185065: a guest without workspace gets the trees of the session's repositories with the export
(up to 100 000 paths, a body of up to 48 MiB). Decoding the stored trees and encoding the body as JSON hold the
interpreter lock for their whole run (44 to 111 ms per encode near the bound, up to four exports at once); the second
test takes such a checkpoint and finds no decode or encode of the trees in the daemon's process and the loop answered
within the bound.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_runner.contexts import archive, checkpoint, gittree, offload
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.contexts.gittree import Base
from agent_runner.subagents import guest_features

from .. import loopprobe
from ..prompts.kit import run, setup
from ..reconcile.rig import Env, Rig
from .kit import CONVERSATION, TURN, CKit, ContextGuest, HubContexts, context_json, install_contexts, tar_bytes
from .kit import archive as make_archive
from .test_checkpoint import due_now, guest_changes, objects


@dataclass
class StreamingGuest(ContextGuest):
    """Streams the archive in pieces with a turn of the loop between them, as the guest client does; keeps only the size
    of a request body with trees (`sizes`), never parses it in the loop."""

    sizes: dict[str, int] = field(default_factory=dict)

    async def export_context(
        self,
        sid: str,
        write: Callable[[bytes], Any],
        *,
        workspace_max_bytes: int,
        transcript_max_bytes: int,
        exclude: Any = None,
        folder_key: str | None = None,
        body: bytes | None = None,
    ) -> None:
        self._call("export_context", (sid, workspace_max_bytes, transcript_max_bytes))
        if body is not None:
            self.sizes[sid] = len(body)
        await loopprobe.stream(self.archives[sid], write)


async def streaming_kit(env: Env) -> CKit:
    pk = await setup(env, guest=StreamingGuest())
    return CKit(pk=pk, contexts=install_contexts(env, pk.kit), store=HubContexts(env.hub).install())


def test_a_checkpoint_of_a_large_workspace_leaves_the_event_loop_responsive(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = loopprobe.workspace()
    size = sum(len(data) for data in files.values())
    data = make_archive(work=files, workspace_files=len(files), workspace_bytes=size)
    assert len(files) == 11_000
    assert len(data) > 100_000_000

    async def body(env: Env) -> None:
        ck = await streaming_kit(env)
        sid = await ck.pk.add_session(state="working")
        ck.guest.archives[sid] = data
        due = await due_now(ck, sid)
        # the archive check's worker processes start once per daemon, not per checkpoint: started before the probe
        warm = tmp_path / "warm.tar"
        warm.write_bytes(make_archive())
        await offload.inspect(warm, archive.limits_for(ck.contexts.transcript_bytes, ck.contexts.workspace_bytes))
        disk = loopprobe.SlowDisk(ck.contexts.scratch).install(monkeypatch)
        async with loopprobe.Probe() as probe:
            assert await Checkpointer(ck.contexts).take(due) == "taken"
        assert disk.waits >= 5  # the export crossed the disk's waits (about 100 MB at one wait per 16 MiB)
        assert probe.turns > 0
        assert probe.worst < loopprobe.BOUND_S, f"the event loop stood still for {probe.worst:.3f} s"
        [obj] = await objects(ck)
        assert obj.session_id == sid
        assert any(f"checkpoint_taken session_id={sid}" in line for line in ck.lines)
        assert not list(ck.contexts.scratch.iterdir())  # the scratch directory is gone

    run(rig, body)


REPOS = 4
PATHS_PER_REPO = checkpoint.TREE_FILES_MAX // REPOS
EXPORTS = checkpoint.EXPORTS_AT_ONCE
LIMITS: dict[str, int] = {"workspace_max_bytes": 1, "transcript_max_bytes": 1, "dirs_max": 1, "files_max": 1}


def large_tree(repo: int) -> dict[str, str]:
    """25 000 paths of about 400 characters each: four of them are 100 000 paths (`TREE_FILES_MAX`) and a body of
    about 44 MB, just below `TREE_REQUEST_BYTES`."""
    return {f"src/{'deeply/nested/' * 27}module_{repo}_{n:05}.py": f"{repo:02x}{n:038x}" for n in range(PATHS_PER_REPO)}


def test_checkpoints_with_trees_near_the_bounds_leave_the_event_loop_responsive(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1042 at e1185065: four checkpoints at once (`EXPORTS_AT_ONCE`) of sessions whose repositories hold
    100 000 paths with long names each. Their trees are decoded and their request bodies encoded in the worker
    processes (`offload.export_body`), each body once; the daemon's process decodes no tree and encodes no body, and a
    trivial coroutine beside the exports gets its turn within `loopprobe.BOUND_S`. Each single stop of the loop
    before (about 0.06 s decoding, 0.05 s encoding per export on a test machine) lies below that bound, which allows
    for a loaded test machine: what fails the old behaviour without timing is the decode and encode it did in the
    daemon's process (`in_daemon`)."""
    trees = {repo: large_tree(repo) for repo in range(REPOS)}
    in_daemon: list[str] = []
    real_decode, real_dumps = gittree.decode, json.dumps

    def decode(data: bytes) -> dict[str, str]:
        in_daemon.append("decode")
        return real_decode(data)

    def dumps(value: Any, *args: Any, **kwargs: Any) -> str:
        if isinstance(value, dict) and "trees" in value:
            in_daemon.append("dumps")
        return real_dumps(value, *args, **kwargs)

    async def body(env: Env) -> None:
        ck = await streaming_kit(env)
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        unsaved = {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": []}
        dues = []
        for n in range(1, EXPORTS + 1):
            sid = await ck.pk.add_session(n, state="idle")
            head = json.dumps(
                context_json(session_id=sid, workspace="none", workspace_files=0, unsaved=unsaved)
            ).encode()
            ck.guest.archives[sid] = tar_bytes([("context.json", head), ("transcript", None), (CONVERSATION, TURN)])
            async with ck.pk.env.pool.connection() as conn:
                for repo, files in trees.items():
                    found = Base(f"repos/example-org/repo-{repo}", f"example-org/repo-{repo}", "1" * 40, "main", files)
                    await gittree.record_checkout(conn, sid, found)
            dues.append(await due_now(ck, sid))
        # the worker processes start once per daemon, not per checkpoint: both started before the probe
        await asyncio.gather(*(offload.export_body([], **LIMITS) for _ in range(offload.WORKERS)))
        with monkeypatch.context() as patch:
            patch.setattr(gittree, "decode", decode)
            patch.setattr(json, "dumps", dumps)
            async with loopprobe.Probe() as probe:
                assert await Checkpointer(ck.contexts).take_all(dues) == ["taken"] * EXPORTS
        assert in_daemon == []  # no tree decoded, no body encoded in the daemon's process
        guest = ck.guest
        assert isinstance(guest, StreamingGuest)
        sizes = guest.sizes
        assert len(sizes) == EXPORTS
        assert all(40_000_000 < size <= checkpoint.TREE_REQUEST_BYTES for size in sizes.values()), sizes
        assert probe.turns > 0
        assert probe.worst < loopprobe.BOUND_S, f"the event loop stood still for {probe.worst:.3f} s"
        assert len(await objects(ck)) == EXPORTS

    run(rig, body)
