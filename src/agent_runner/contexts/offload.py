"""The archive check of the context checkpoints in a process of its own (HOT-40).

`archive.inspect` walks an archive member by member in Python (`tarfile`): seconds of CPU for a workspace with tens of
thousands of files. Run in a thread of the daemon, as before, it held the interpreter lock (GIL) the daemon's event
loop needs after every socket operation; with four checkpoints at once (`checkpoint.EXPORTS_AT_ONCE`) the loop got
its turn only every few seconds. Every task stood still meanwhile - also a transaction that held the outbox lock
(measured: idle in its transaction for seconds while holding it; on the device 27 s), so every outbox writer of the
daemon waited behind it.

`inspect(path, limits)` therefore runs `archive.inspect` in a worker process (`spawn`: a fresh interpreter, no copy
of the daemon's threads or connections). The pool has `WORKERS` processes, is started at its first use and is
started anew after a worker died (`BrokenProcessPool`, the check of that archive fails and is retried by its
caller). Only the path of the scratch file and the limits go to the worker; it opens the file itself and returns the
checked `archive.Context` or raises `archive.ArchiveInvalid`.
"""

from __future__ import annotations

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

from agent_runner.contexts import archive

WORKERS = 2

_pool: ProcessPoolExecutor | None = None


def check_file(path: Path, limits: Any) -> archive.Context:
    """`archive.inspect` of a file (runs in the worker process)."""
    with path.open("rb") as source:
        return archive.inspect(source, limits)


def pool() -> ProcessPoolExecutor:
    global _pool  # noqa: PLW0603 - one pool per daemon process
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
    return _pool


def shutdown() -> None:
    """End the worker processes (the daemon's stop, `contexts/shutdown.py`); the next check starts them again."""
    global _pool
    found, _pool = _pool, None
    if found is not None:
        found.shutdown(wait=True, cancel_futures=True)


async def inspect(path: Path, limits: Any) -> archive.Context:
    """The checked context of the archive at `path`, from a worker process (module docstring)."""
    global _pool  # noqa: PLW0603
    try:
        return await asyncio.get_running_loop().run_in_executor(pool(), check_file, path, limits)
    except BrokenProcessPool:
        _pool = None
        raise
