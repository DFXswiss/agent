"""Bulk file work of the daemon off its event loop (HOT-49).

A context checkpoint and a work VM push stream archives of 100 MB and more (tens of thousands of files) between a
guest socket, scratch files and the cache. Written with plain `file.write` in the loop's thread, every chunk of such a
stream was a blocking system call: a buffered write of 8 KiB that waits for the disk took 0.2 to 0.3 s on a quiet
development machine, and on the device under the writeback of several exports at once seconds
(`runner.loop stalled ... at=guestlink/client.py export_context`). Every session request of the daemon waited
meanwhile.

The file work runs in a thread pool of its own instead:

- `FileSink` gathers the chunks of a stream in memory and writes them in pieces of `PIECE_BYTES`, at most one write
  of a sink at a time (the stream waits for it, so memory stays bounded at about two pieces per sink); opening and
  closing the file run in the pool as well;
- `read_chunks` reads a file in pieces in the pool;
- `scratch_dir` makes a scratch directory and removes it with its content (archives of 100 MB and more) in the pool;
- `run` runs any other blocking file step (sealing, archive checks, removing a scratch directory) there.

The pool grows with the load (review of HOT-43, the owner's rule "Warten auf Platz ist immer ein Fehler"): a step
that finds no idle thread gets a new one, so no step waits for a free place, and idle threads are reused. `GROWTH` is
the interpreter's ceiling of the executor, not a number of places anybody waits for (under review: the daemon's
threads grew without bound on 2026-12-02). The steps never occupy the
default executor that short blocking calls of session requests use (`asyncio.to_thread`). They are system calls,
`zlib` and `hashlib` (which release the interpreter lock), the archive walks of the work VM push and the whole-
repository walks of the GitHub operations (tarball rewrite, merge, import tar). The archive walks of a checkpoint run
in worker processes (`contexts.offload`, HOT-40).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import shutil
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO

GROWTH = 1 << 20
"""The executor's ceiling: far above any number of steps at once, so a new step always gets a thread."""
PIECE_BYTES = 1024 * 1024
"""Size of one write of a `FileSink` and of one read of `read_chunks`."""

_pool: ThreadPoolExecutor | None = None


def pool() -> ThreadPoolExecutor:
    global _pool  # noqa: PLW0603 - one pool per daemon process
    if _pool is None:
        _pool = ThreadPoolExecutor(max_workers=GROWTH, thread_name_prefix="bulk-io")
    return _pool


def shutdown() -> None:
    """End the pool's threads after their running steps (the daemon's stop); the next step starts the pool anew."""
    global _pool
    found, _pool = _pool, None
    if found is not None:
        found.shutdown(wait=True, cancel_futures=True)


async def run[T](work: Callable[..., T], *args: Any, **keywords: Any) -> T:
    """`work(*args, **keywords)` in the pool."""
    return await asyncio.get_running_loop().run_in_executor(pool(), functools.partial(work, *args, **keywords))


def _open_write(path: Path) -> BinaryIO:
    return path.open("wb")


class FileSink:
    """A file written from a stream in the loop: `async with FileSink(path) as sink: await sink.write(chunk)`.

    The file is complete once the block ends without an exception; after an exception it is closed with what was
    written so far (the caller removes it)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.file: BinaryIO | None = None
        self.buffer = bytearray()

    async def __aenter__(self) -> FileSink:
        self.file = await run(_open_write, self.path)
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        file, self.file = self.file, None
        assert file is not None
        try:
            if kind is None:
                await self.flush(file)
        finally:
            await run(file.close)

    async def write(self, data: bytes) -> None:
        """Take a chunk; a full piece is written in the pool before the next chunk is taken."""
        self.buffer += data
        if len(self.buffer) >= PIECE_BYTES:
            assert self.file is not None
            await self.flush(self.file)

    async def flush(self, file: BinaryIO) -> None:
        piece, self.buffer = bytes(self.buffer), bytearray()
        if piece:
            await run(file.write, piece)


def _open_read(path: Path) -> BinaryIO:
    return path.open("rb")


async def read_chunks(path: Path, size: int = PIECE_BYTES) -> AsyncGenerator[bytes]:
    """The content of `path` in pieces of at most `size` bytes, each read in the pool."""
    source = await run(_open_read, path)
    try:
        while chunk := await run(source.read, size):
            yield chunk
    finally:
        await run(source.close)


@contextlib.asynccontextmanager
async def scratch_dir(parent: Path) -> AsyncIterator[Path]:
    """A new private directory below `parent`, removed with its content afterwards (both in the pool)."""
    path = Path(await run(tempfile.mkdtemp, dir=parent))
    try:
        yield path
    finally:
        await run(shutil.rmtree, path, ignore_errors=True)
