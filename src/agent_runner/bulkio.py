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
that finds no idle thread gets a new one, so no step waits for a free place, idle threads are reused, and a thread
that had no step for `IDLE_S` ends (`GrowingPool`). The steps never occupy the default executor that short blocking
calls of session requests use (`asyncio.to_thread`). They are system calls, `zlib` and `hashlib` (which release the
interpreter lock), the archive walks of the work VM push and the whole-repository walks of the GitHub operations
(tarball rewrite, merge, import tar). The archive walks of a checkpoint run in worker processes (`contexts.offload`,
HOT-40).

Why the pool is not a `ThreadPoolExecutor` (2026-12-02): from the review of HOT-43 on the pool was one with a ceiling
of 2^20 threads. CPython's executor decides whether a thread is idle with a semaphore that a thread raises when it
finds the queue empty and a submit lowers. A busy thread that takes the next step straight from the queue never
raised it, so the submit of that step used the credit of another, still idle thread: the credit is lost for good and
the next submit starts a new thread although idle ones wait. With 8 threads that cost nothing; with a ceiling of 2^20
eight streams of small steps started 6000 threads in under three seconds (reproduced on Python 3.12), and the daemon
held 16 364 idle `bulk-io` threads two hours after its start until macOS refused every new thread of the process
(`kern.num_taskthreads`, 16 384): no `limactl` call, no subprocess, no work VM any more. `GrowingPool` counts its idle
threads exactly instead: a submit and the end of a thread's wait change the count under one lock, and a step is put
into the queue only for a thread that waits for it. The threads of the process are measured and alarmed
(`agent_runner.threads`).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import queue
import shutil
import tempfile
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from concurrent.futures import Executor, Future
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO

PIECE_BYTES = 1024 * 1024
"""Size of one write of a `FileSink` and of one read of `read_chunks`."""
IDLE_S = 30.0
"""A thread of the pool that had no step for this long ends; the next step that finds no idle thread starts one."""
PREFIX = "bulk-io"

_Item = tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any]]


class GrowingPool(Executor):
    """A thread pool without a ceiling that never lets a step wait for a thread and never keeps more threads than
    the steps of the last `idle_s` seconds needed at once (module docstring).

    `idle` is the number of threads that wait for a step less the steps queued for them; it changes only under
    `lock`. A submit hands the step to a waiting thread (`idle` > 0: the step goes into the queue, `idle` drops) or
    starts a new thread with the step. A thread that ended a step raises `idle` and waits; when its wait times out it
    takes the lock again and ends unless a step was queued for it meanwhile. A failure to start a thread
    (`RuntimeError: can't start new thread`) is raised to the caller of `submit`, never swallowed."""

    def __init__(self, prefix: str = PREFIX, idle_s: float = IDLE_S) -> None:
        self.prefix = prefix
        self.idle_s = idle_s
        self.lock = threading.Lock()
        self.queue: queue.SimpleQueue[_Item | None] = queue.SimpleQueue()
        self.idle = 0
        self.threads: set[threading.Thread] = set()
        self.closed = False
        self.numbers = itertools.count()

    def submit[T](self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> Future[T]:
        future: Future[T] = Future()
        item: _Item = (future, fn, args, kwargs)
        with self.lock:
            if self.closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if self.idle > 0:
                self.idle -= 1
                self.queue.put(item)
                return future
            thread = threading.Thread(
                target=self._work, args=(item,), name=f"{self.prefix}_{next(self.numbers)}", daemon=True
            )
            thread.start()
            self.threads.add(thread)
        return future

    def _work(self, item: _Item | None) -> None:
        while item is not None:
            _run(item)
            del item  # no reference to the finished step while waiting (its result, its arguments)
            item = self._next()
        with self.lock:
            self.threads.discard(threading.current_thread())

    def _next(self) -> _Item | None:
        """The next step of this thread, or None when it ends (idle too long, or the pool was shut down)."""
        with self.lock:
            if self.closed:
                return None
            self.idle += 1
        try:
            return self.queue.get(timeout=self.idle_s)
        except queue.Empty:
            with self.lock:
                try:  # a step handed to this thread after its wait timed out
                    return self.queue.get_nowait()
                except queue.Empty:
                    self.idle -= 1
                    return None

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self.lock:
            self.closed = True
            if cancel_futures:
                while True:
                    try:
                        found = self.queue.get_nowait()
                    except queue.Empty:
                        break
                    if found is not None:
                        found[0].cancel()
            threads = list(self.threads)
            for _ in threads:  # wakes every waiting thread; a busy one sees `closed` after its step
                self.queue.put(None)
        if wait:
            for thread in threads:
                thread.join()


def _run(item: _Item) -> None:
    future, fn, args, kwargs = item
    if not future.set_running_or_notify_cancel():
        return
    try:
        result = fn(*args, **kwargs)
    except BaseException as exc:
        future.set_exception(exc)
    else:
        future.set_result(result)


_pool: GrowingPool | None = None


def pool() -> GrowingPool:
    global _pool  # noqa: PLW0603 - one pool per daemon process
    if _pool is None:
        _pool = GrowingPool(PREFIX, IDLE_S)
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
