"""HOT-49: taking a context checkpoint of a large workspace never stalls the daemon's event loop.

Production (2026-12-01): `runner.loop stalled seconds=2.2 at=guestlink/client.py:327 export_context <-
contexts/checkpoint.py:282 _export <- ...`, 83 times in 1500 log lines; every session request of the guests timed out
meanwhile. The export wrote every chunk of the guest's stream with a plain file write in the loop's thread, and such a
write waits for the disk now and then (see `loopprobe`). The test takes a checkpoint of 11 000 files and about 100 MB
on a disk whose writes wait 0.5 s at every 16 MiB, with a trivial coroutine beside it: that coroutine gets its turn
within `loopprobe.BOUND_S` (0.4 s). Before HOT-49 the export's writes stopped the loop for 0.5 s each.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent_runner.contexts import archive, offload
from agent_runner.contexts.checkpoint import Checkpointer

from .. import loopprobe
from ..prompts.kit import run, setup
from ..reconcile.rig import Env, Rig
from .kit import CKit, ContextGuest, HubContexts, install_contexts
from .kit import archive as make_archive
from .test_checkpoint import due_now, objects


@dataclass
class StreamingGuest(ContextGuest):
    """Streams the archive in pieces with a turn of the loop between them, as the guest client does."""

    async def export_context(
        self,
        sid: str,
        write: Callable[[bytes], Any],
        *,
        workspace_max_bytes: int,
        transcript_max_bytes: int,
        folder_key: str | None = None,
        trees: list[dict[str, Any]] | None = None,
    ) -> None:
        self._call("export_context", (sid, workspace_max_bytes, transcript_max_bytes))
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
