"""The archive walks of the context checkpoints in a process of their own (HOT-40).

`archive.inspect` (the check of every checkpoint and restore) and `gitpart.reduce` / `gitpart.expand` (what git holds,
HOT-37) walk an archive member by member in Python (`tarfile`): seconds of CPU for a workspace with tens of thousands
of files. Run in a thread of the daemon, as before, they held the interpreter lock (GIL) the daemon's event loop needs
after every socket operation; with four checkpoints at once (`checkpoint.EXPORTS_AT_ONCE`) the loop got its turn only
every few seconds. Every task stood still meanwhile - also a transaction that held the outbox lock (reproduced: idle
in its transaction for 3.4 s while holding it; on the device 27 s), so every outbox writer of the daemon waited
behind it.

They run in worker processes now (`spawn`: a fresh interpreter, no copy of the daemon's threads or connections). The
pool has `WORKERS` processes, is started at its first use and anew after a worker died (`BrokenProcessPool`: that
walk fails and its caller retries it as any failed checkpoint or restore). The worker gets paths, limits and plain
values and opens the files itself. The blob store (`gitpart.Blobs`) is opened in the worker with the root, key and
limit of the daemon's store; its shared file lock (`in_use`) holds across processes, so the daemon's `evict` still
removes nothing while a worker reads or writes blobs. The archives are scratch files sealed with the task's key
(`sealfile`, ADR-776 section 2b); the worker gets the `Seal` of their directory with its arguments and binds it for the
walk.
"""

from __future__ import annotations

import asyncio
import functools
import multiprocessing
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

from agent_runner import sealfile
from agent_runner.contexts import archive, gitpart
from agent_runner.contexts.gittree import Base

WORKERS = 2

_pool: ProcessPoolExecutor | None = None


def _bind(path: Path, seal: sealfile.Seal | None) -> None:
    """Bind the scratch directory of `path` in this worker process to the seal the daemon bound it to (`sealfile`:
    the binding lives in a process's memory, so the worker gets it with its arguments, ADR-776 section 2b)."""
    if seal is not None:
        sealfile.bind(path.parent, seal)


def check_file(path: Path, limits: Any, seal: sealfile.Seal | None = None) -> archive.Context:
    """`archive.inspect` of a file (runs in the worker process)."""
    _bind(path, seal)
    try:
        with sealfile.open_read(path) as source:
            return archive.inspect(source, limits)
    finally:
        sealfile.unbind(path.parent)


def reduce_file(
    source: Path,
    target: Path,
    *,
    bases: Sequence[Base],
    root: Path,
    key: bytes,
    limit: int,
    limits: Any,
    seal: sealfile.Seal | None = None,
    exclude: Mapping[str, Any] | None = None,
) -> gitpart.Reduction:
    """`gitpart.reduce` with the daemon's blob store (runs in the worker process)."""
    _bind(source, seal)
    try:
        return gitpart.reduce(source, target, bases, gitpart.Blobs(root, key, limit), limits, exclude=exclude)
    finally:
        sealfile.unbind(source.parent)


def expand_file(
    source: Path, target: Path, *, root: Path, key: bytes, limit: int, limits: Any, seal: sealfile.Seal | None = None
) -> gitpart.Expanded | None:
    """`gitpart.expand` with the daemon's blob store (runs in the worker process)."""
    _bind(source, seal)
    try:
        return gitpart.expand(source, target, gitpart.Blobs(root, key, limit), limits)
    finally:
        sealfile.unbind(source.parent)


def pool() -> ProcessPoolExecutor:
    global _pool  # noqa: PLW0603 - one pool per daemon process
    if _pool is None:
        _pool = ProcessPoolExecutor(max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"))
    return _pool


def shutdown() -> None:
    """End the worker processes (the daemon's stop, `contexts/shutdown.py`); the next walk starts them again."""
    global _pool
    found, _pool = _pool, None
    if found is not None:
        found.shutdown(wait=True, cancel_futures=True)


async def _run[T](work: Callable[..., T], *args: Any, **keywords: Any) -> T:
    global _pool  # noqa: PLW0603
    try:
        return await asyncio.get_running_loop().run_in_executor(pool(), functools.partial(work, *args, **keywords))
    except BrokenProcessPool:
        _pool = None
        raise


async def inspect(path: Path, limits: Any, *, seal: sealfile.Seal | None = None) -> archive.Context:
    """The checked context of the archive at `path` (module docstring); `seal` the seal of its directory."""
    return await _run(check_file, path, limits, seal)


async def reduce(
    source: Path,
    target: Path,
    bases: Sequence[Base],
    blobs: gitpart.Blobs,
    limits: Any,
    *,
    seal: sealfile.Seal | None = None,
    exclude: Mapping[str, Any] | None = None,
) -> gitpart.Reduction:
    """`gitpart.reduce` in a worker process (module docstring); `seal` the seal of the directory of both files;
    `exclude` the hub's rule for the archive of an older guest (ADR-072 addendum 2026-12-12)."""
    store = {"root": blobs.root, "key": blobs.key, "limit": blobs.limit}
    rule = None if exclude is None else dict(exclude)
    return await _run(reduce_file, source, target, bases=list(bases), limits=limits, seal=seal, exclude=rule, **store)


async def expand(
    source: Path, target: Path, blobs: gitpart.Blobs, limits: Any, *, seal: sealfile.Seal | None = None
) -> gitpart.Expanded | None:
    """`gitpart.expand` in a worker process (module docstring); `seal` the seal of the directory of both files."""
    return await _run(
        expand_file, source, target, root=blobs.root, key=blobs.key, limit=blobs.limit, limits=limits, seal=seal
    )
