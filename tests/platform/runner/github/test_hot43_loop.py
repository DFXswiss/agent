"""U-RUN-github HOT-43: no GitHub operation blocks the daemon's event loop.

Between about 14:50 and 15:30 UTC on 2026-12-01 the runner was slow, not the VMs: new agents needed up to 551 s to
`tools_ready`, operations stayed `pending`, `get_context` timed out - while large `github.merge_base` and
`github.commit` operations ran (one with 944 files). Their archive walks, export checks and secret scans ran in threads
of the daemon and held the interpreter lock the loop needs. They run in worker processes now (`github.workers`), and
what grows with the repository but stays in the daemon runs in threads.

- `test_the_walks_run_outside_the_daemon_process` breaks the building blocks of the walks in the daemon's process
  (`tarsafe.entries`, `tarsafe.repack`, `tarsafe.member_info`, the secret patterns); checkout, merge base, merge commit
  and a merge from the tarballs succeed all the same, because only the worker processes (`spawn`, untouched modules)
  use them. Red on the old state: the walks ran in the daemon and failed.
- `test_the_loop_answers_during_a_large_merge` measures how late the loop answers a ping every 20 ms while a merge
  base of a repository with several thousand files runs: always under one second.
"""

from __future__ import annotations

import asyncio
import copy
import io
import time
from collections.abc import AsyncIterable, Callable, Sequence
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent_guest import files
from agent_runner.github import checkout, commit, merge_base, shutdown, tarsafe, workers
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.operations.extensions import OperationFailed

from .conftest import REPO, seed
from .run10_kit import R10, STATUS, FilesGuest, run10
from .test_merge_base import advance, files_of, repo, root_of, world

FILES = 4000
CHANGED = 400
PING_S = 0.02
MAX_LATE_S = 1.0


def in_this_process(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("a repository walk ran in the daemon's process")


def test_the_walks_run_outside_the_daemon_process(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    tip = advance(github, "main", {"docs/new.md": "new\n"})

    async def body(r: R10) -> None:
        for name in ("entries", "repack", "member_info"):
            monkeypatch.setattr(tarsafe, name, in_this_process)
        monkeypatch.setattr(commit, "find_secret", in_this_process)
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        assert op.state == "succeeded", op.answer
        assert (root_of(r, sid) / "docs" / "new.md").read_text() == "new\n"
        (root_of(r, sid) / "README.md").write_text("own change\n")  # new content: scanned for secrets in a worker
        params = {"repo": REPO, "branch": "feature", "message": "Merge main into feature.", "merge": True}
        op = await r.run(sid, "github.commit", params)
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert files_of(github, op.result["commit_sha"])["docs/new.md"][1] == b"new\n"
        assert files_of(github, op.result["commit_sha"])["README.md"][1] == b"own change\n"
        assert repo(github).objects.commit(op.result["commit_sha"]).parents[1] == tip
        # without the workspace's contents: the tarballs, read and taken apart in a worker as well
        monkeypatch.setattr(merge_base, "MAX_BLOB_READS", 0)
        op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1, "discard": True})
        assert op.state == "succeeded", op.answer
        assert any("source=archive" in line for line in r.ok.lines)

    run10(store_dsn, github, tmp_path, body)


@dataclass
class OffLoopGuest(FilesGuest):
    """The run10 guest whose export and import run in a thread, as the real guest runs in its VM: the measured loop
    is the runner's alone."""

    async def export_files(
        self, sid: str, directory: str, write: Callable[[bytes], object], *, paths: Sequence[str] | None = None
    ) -> str:
        self._call("export_files", (sid, directory, paths))

        def exported() -> tuple[list[bytes], str]:
            found = files.export_tar(self.session(sid), directory, paths)
            return list(found.stream), found.digest

        try:
            chunks, digest = await asyncio.to_thread(exported)
        except files.FilesError as error:
            raise GuestRefused("files_export", STATUS[error.code], error.code) from None
        for chunk in chunks:
            write(chunk)
        return digest

    async def import_files(
        self,
        sid: str,
        directory: str,
        data: bytes | AsyncIterable[bytes],
        *,
        replace: bool = False,
        size: int | None = None,
    ) -> dict[str, Any]:
        self._call("import_files", (sid, directory, replace))
        body = io.BytesIO()
        if isinstance(data, bytes):
            body.write(data)
        else:
            async for chunk in data:
                body.write(chunk)
        body.seek(0)
        found: dict[str, Any] = await asyncio.to_thread(
            files.import_tar, self.session(sid), directory, body, replace=replace
        )
        return found


def large_world() -> dict[str, Any]:
    """`seed()` with `FILES` more files on `main` (and so on `feature`)."""
    data = copy.deepcopy(seed())
    first = data["repositories"][0]["branches"][0]["commits"][0]
    first["files"].update({f"pkg/d{n % 40}/m{n}.py": f"value = {n}\n" for n in range(FILES)})
    return data


def test_the_loop_answers_during_a_large_merge(
    store_dsn: str, start_github: Any, tmp_path: Path, record_property: Callable[[str, object], None]
) -> None:
    github = start_github(world=large_world())
    advance(github, "main", {f"pkg/d{n % 40}/m{n}.py": f"value = {n} + 1\n" for n in range(CHANGED)})
    guest = OffLoopGuest(root=tmp_path / "guest")

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "feature"})).state == "succeeded"
        late: list[float] = []
        stop = asyncio.Event()

        async def ping() -> None:
            while not stop.is_set():
                sent = time.monotonic()
                await asyncio.sleep(PING_S)
                late.append(time.monotonic() - sent - PING_S)

        pinger = asyncio.create_task(ping())
        try:
            op = await r.run(sid, "github.merge_base", {"repo": REPO, "number": 1})
        finally:
            stop.set()
            await pinger
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.result["files"] >= FILES
        assert (root_of(r, sid) / "pkg" / "d0" / "m0.py").read_text() == "value = 0 + 1\n"
        record_property("max_late_s", round(max(late), 3))
        record_property("pings", len(late))
        assert len(late) > 10, "the merge was too short to measure"
        assert max(late) < MAX_LATE_S, f"the loop answered a ping {max(late):.2f} s late during the merge"

    run10(store_dsn, github, tmp_path, body, guest=guest)


def test_a_dead_worker_fails_the_operation_retryable_and_the_pool_starts_anew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Broken:
        def submit(self, *_args: Any, **_kwargs: Any) -> Any:
            raise BrokenProcessPool("a worker died")

    monkeypatch.setattr(workers, "_pool", Broken())

    async def walk() -> None:
        await workers.run(len, "x")

    with pytest.raises(OperationFailed) as failed:
        asyncio.run(walk())
    assert (failed.value.code, failed.value.retryable) == ("upstream_error", True)
    assert workers._pool is None
    assert workers.pool() is workers.pool()  # a new pool, kept
    assert asyncio.run(workers.run(len, "abc")) == 3
    asyncio.run(shutdown.stop_workers(None))  # the daemon's stop ends the workers
    assert workers._pool is None
    asyncio.run(shutdown.stop_workers(None))  # nothing to end
    assert [hook.name for hook in shutdown.HOOKS] == ["github-workers"]


def test_a_refusal_comes_back_from_the_worker(tmp_path: Path) -> None:
    broken = tmp_path / "broken.tar.gz"
    broken.write_bytes(b"not a tarball" * 100)

    async def walk() -> None:
        await workers.run(checkout.repack_file, broken, tmp_path / "plain.tar")

    with pytest.raises(tarsafe.UnsafeArchive):
        asyncio.run(walk())
