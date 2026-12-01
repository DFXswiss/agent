"""The whole-repository walks of the GitHub operations in processes of their own (HOT-43).

Between about 14:50 and 15:30 UTC on 2026-12-01 the runner itself was slow, not the VMs: new agents needed 2 s, then
22 s, 130 s, 133 s and 551 s to `tools_ready` and finally timed out, operations stayed `pending`, `get_context` and
`list_operations` ran into time-outs - while large `github.merge_base` and `github.commit` operations ran, one with
944 files. Their walks read a repository archive or a workspace export member by member in Python (`tarfile`),
hashed every file and scanned every changed file for secrets. In threads of the daemon, as before, they held the
interpreter lock (GIL) the event loop needs after every socket operation, so with several at once the loop got its
turn only every few seconds; everything else of the daemon stood still. The owner's rule: overload is always a bug.

So no such walk runs in the daemon's process any more:

- **Worker processes** (`run`; `spawn`, as `contexts.offload` of HOT-40; `WORKERS` of them, started at the first use
  and anew after a worker died - that operation fails retryable `upstream_error`): reading and checking a workspace
  export (`snapshot.read_export`), rewriting a tarball (`checkout.repack_file`), listing a plain tar with blob SHAs
  (`checkout.listed`), taking wanted members of an archive into a blob store (`merge_base.take_file`), writing the
  import tar of a merge (`merge_base.write_import`) and the secret scan of a commit (`commit.secret_in`). The functions
  live in their modules; a worker gets paths and plain values and opens the files itself; a refusal comes back as the
  same exception (`tarsafe.UnsafeArchive`, `snapshot.SnapshotInvalid`).
- **Threads** for what is short per call but grows with the repository (digests of the workspace, tree listings,
  directory removals, the tree SHA of a merge, the encoding of a git tree): `asyncio.to_thread` at the call sites -
  never on the loop.

`tests/platform/runner/github/test_hot43_loop.py` holds the daemon's loop to it: a large merge base while a ping task
measures how late the loop answers.
"""

from __future__ import annotations

import asyncio
import functools
import multiprocessing
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any

from agent_runner.operations.extensions import OperationFailed

WORKERS = 4
WORKER_DIED = "A worker process of the runner ended during the operation."

_pool: ProcessPoolExecutor | None = None


def pool() -> ProcessPoolExecutor:
    global _pool  # noqa: PLW0603 - one pool per daemon process
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
    return _pool


def shutdown() -> None:
    """End the worker processes; the next walk starts them again."""
    global _pool
    found, _pool = _pool, None
    if found is not None:
        found.shutdown(wait=True, cancel_futures=True)


async def run[T](work: Callable[..., T], *args: Any, **keywords: Any) -> T:
    """`work(*args, **keywords)` in a worker process (module docstring); `work` is a function of a module."""
    global _pool  # noqa: PLW0603
    try:
        return await asyncio.get_running_loop().run_in_executor(pool(), functools.partial(work, *args, **keywords))
    except BrokenProcessPool:
        _pool = None
        raise OperationFailed("upstream_error", retryable=True, message=WORKER_DIED) from None
