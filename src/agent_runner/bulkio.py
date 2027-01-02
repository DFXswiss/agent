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
(`kern.num_taskthreads`, 16 384): no `limactl` call, no subprocess, no work VM any more. `GrowingPool` hands every
step to one waiting thread of its own choice instead, under one lock: never a thread more while one waits, and the
thread that waited the shortest gets the step (last in, first out), so after a burst a trickle of single steps keeps
one thread busy and the others reach `IDLE_S` and end (review 1 of this change: with one shared queue a trickle kept
a burst's threads alive). The threads of the process are measured and alarmed (`agent_runner.threads`).

**Transfers never lengthen a pass of the loop** (`turn`, 2026-12-26). The loop runs everything that is ready in one
pass, so with 30 transfers at once each pass did the work of 30, and a step of a session - a journal record takes
about ten passes, the records of a VM one after the other - waited that long each time. In a load test with 128
sessions and 30 tasks of 1 ms of work per pass a pass took 75 ms, and the journals took 7 records a second of the 27
that came. So the pieces of all transfers share `PASS_BYTES` in every pass, first come, first served: a
transfer waits for its own turn, everything else waits for that much bulk data at most, however many transfers run.
Pieces that go out are cut to `TURN_BYTES`, the size in which streams come in: with pieces of 1 MiB out and 64 KiB in,
one turn each, the files going into the guests left those coming out of them nearly nothing. What comes in arrives in
pieces as small as the sender's socket buffer (8 KiB on macOS), so a `FileSink` takes a turn for `TURN_BYTES` at once
and uses it up piece by piece, also in later passes: `PASS_BYTES` bounds what a pass grants, and so what all transfers
move over time, not the bytes of each single pass.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import shutil
import tempfile
import threading
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterable, AsyncIterator, Callable
from concurrent.futures import Executor, Future
from pathlib import Path
from types import TracebackType
from typing import Any, BinaryIO
from weakref import WeakKeyDictionary

from agent_runner import sealfile

PIECE_BYTES = 1024 * 1024
"""Size of one write of a `FileSink` and of one read of `read_chunks`."""
IDLE_S = 30.0
"""A thread of the pool that had no step for this long ends; the next step that finds no idle thread starts one."""
PREFIX = "bulk-io"
TURN_BYTES = 64 * 1024
"""Largest piece one turn hands on (`in_turn`): what one read of a stream brings (`httpcore`)."""
PASS_BYTES = 8 * TURN_BYTES
"""Bulk data of all transfers together the event loop takes in one pass at most (`turn`); a single piece larger than
that goes in a pass of its own."""
PIECE_COST = 8 * 1024
"""What a piece counts at least: a small one costs the loop its steps as well."""

_Item = tuple[Future[Any], Callable[..., Any], tuple[Any, ...], dict[str, Any]]


class _Waiter:
    """One waiting thread of a `GrowingPool`: the step handed to it (None until then) and its wake-up."""

    __slots__ = ("item", "woken")

    def __init__(self) -> None:
        self.item: _Item | None = None
        self.woken = threading.Event()


class GrowingPool(Executor):
    """A thread pool without a ceiling that never lets a step wait for a thread and ends a thread that had no step
    for `idle_s` (module docstring).

    Under `lock`: a submit takes the thread that waits the shortest (`waiting` is a stack) and hands it the step, or
    starts a new thread with the step when none waits (handed in a `_Waiter` as well, never as the thread's argument
    itself, which the thread keeps for its whole life). A thread that ended a step puts itself on the stack and waits
    for its own wake-up; when its wait times out it takes the lock and ends unless a step was handed to it meanwhile.
    The threads at the bottom of the stack are the ones a smaller load no longer reaches. A step handed to a thread
    that has not started it yet is in `handed` (`shutdown(cancel_futures=True)` cancels it). A failure to start a
    thread (`RuntimeError: can't start new thread`) is raised to the caller of `submit`, never swallowed. The lock is
    re-entrant: a test can hold it to place a submit or a shutdown between a thread's wake-up and its next step."""

    def __init__(self, prefix: str = PREFIX, idle_s: float = IDLE_S) -> None:
        self.prefix = prefix
        self.idle_s = idle_s
        self.lock = threading.RLock()
        self.waiting: list[_Waiter] = []
        self.handed: set[_Waiter] = set()
        self.threads: set[threading.Thread] = set()
        self.closed = False
        self.numbers = itertools.count()

    @property
    def idle(self) -> int:
        """The threads that wait for a step."""
        return len(self.waiting)

    def submit[T](self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> Future[T]:
        future: Future[T] = Future()
        item: _Item = (future, fn, args, kwargs)
        with self.lock:
            if self.closed:
                raise RuntimeError("cannot schedule new futures after shutdown")
            if self.waiting:
                waiter = self.waiting.pop()
                waiter.item = item
                self.handed.add(waiter)
                waiter.woken.set()
                return future
            first = _Waiter()
            first.item = item
            thread = threading.Thread(
                target=self._work, args=(first,), name=f"{self.prefix}_{next(self.numbers)}", daemon=True
            )
            thread.start()
            self.threads.add(thread)
        return future

    def _work(self, first: _Waiter) -> None:
        # the thread's arguments keep `first` for its whole life, so the step is taken out of it (review 2 of this
        # change: a step passed as the argument itself stayed referenced - its arguments, its result - while idle)
        item, first.item = first.item, None
        while item is not None:
            _run(item)
            del item  # no reference to the finished step while waiting (its result, its arguments)
            item = self._next()
        with self.lock:
            self.threads.discard(threading.current_thread())

    def _next(self) -> _Item | None:
        """The next step of this thread, or None when it ends (idle too long, or the pool was shut down)."""
        waiter = _Waiter()
        with self.lock:
            if self.closed:
                return None
            self.waiting.append(waiter)
        waiter.woken.wait(self.idle_s)
        with self.lock:
            # a step handed after the wait timed out still counts; without one the thread leaves the stack and ends
            self.handed.discard(waiter)
            if waiter.item is None and waiter in self.waiting:
                self.waiting.remove(waiter)
            return waiter.item

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self.lock:
            self.closed = True
            if cancel_futures:
                for waiter in self.handed:
                    assert waiter.item is not None
                    waiter.item[0].cancel()
            for waiter in self.waiting:  # wakes every waiting thread; a busy one sees `closed` after its step
                waiter.woken.set()
            self.waiting.clear()
            threads = list(self.threads)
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
        del item, future  # the traceback of `exc` holds this frame: no cycle that keeps the call's bytes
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


class _Turns:
    """The places of one event loop (`turn`)."""

    def __init__(self) -> None:
        self.waiting: deque[tuple[asyncio.Future[None], int]] = deque()
        self.taken = 0
        self.scheduled = False

    def schedule(self, loop: asyncio.AbstractEventLoop) -> None:
        if not self.scheduled:
            self.scheduled = True
            loop.call_soon(self.next_pass, loop)

    def fits(self, cost: int) -> bool:
        return self.taken == 0 or self.taken + cost <= PASS_BYTES

    def next_pass(self, loop: asyncio.AbstractEventLoop) -> None:
        self.scheduled, self.taken = False, 0
        while self.waiting:
            waiter, cost = self.waiting[0]
            if not waiter.done():  # else cancelled while it waited
                if not self.fits(cost):
                    break
                waiter.set_result(None)
                self.taken += cost
            self.waiting.popleft()
        if self.taken:
            self.schedule(loop)


_turns: WeakKeyDictionary[asyncio.AbstractEventLoop, _Turns] = WeakKeyDictionary()


async def turn(size: int) -> None:
    """Wait until the event loop takes one more piece of a transfer, of `size` bytes, in this pass (module
    docstring)."""
    cost = max(size, PIECE_COST)
    loop = asyncio.get_running_loop()
    turns = _turns.get(loop)
    if turns is None:
        turns = _turns[loop] = _Turns()
    if turns.waiting or not turns.fits(cost):
        waiter: asyncio.Future[None] = loop.create_future()
        turns.waiting.append((waiter, cost))
        await waiter
        return
    turns.taken += cost
    turns.schedule(loop)


async def in_turn(data: AsyncIterable[bytes]) -> AsyncGenerator[bytes]:
    """The content of `data` in pieces of at most `TURN_BYTES`, each handed on in its `turn`."""
    async for piece in data:
        for start in range(0, len(piece), TURN_BYTES):
            part = piece[start : start + TURN_BYTES]
            await turn(len(part))
            yield part


def _open_write(path: Path) -> BinaryIO:
    return sealfile.open_write(path)  # sealed below a task's scratch directory (`sealfile`, ADR-776 section 2b)


class FileSink:
    """A file written from a stream in the loop: `async with FileSink(path) as sink: await sink.write(chunk)`.

    The file is complete once the block ends without an exception; after an exception it is closed with what was
    written so far (the caller removes it). `path` may also be a file the caller opened already (for example with
    `O_EXCL | O_NOFOLLOW`, so nothing is opened by name): the sink writes through it and leaves it open to its
    caller."""

    def __init__(self, path: Path | BinaryIO) -> None:
        self.path = path
        self.file: BinaryIO | None = None
        self.buffer = bytearray()
        self.allowed = 0  # bytes of its last turn not used up yet

    async def __aenter__(self) -> FileSink:
        self.file = await run(_open_write, self.path) if isinstance(self.path, Path) else self.path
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
            if isinstance(self.path, Path):  # a file of the caller stays open
                await run(file.close)

    async def write(self, data: bytes) -> None:
        """Take a chunk within a `turn`; a full piece is written in the pool before the next chunk is taken."""
        cost = max(len(data), PIECE_COST)
        if self.allowed < cost:
            size = max(cost, TURN_BYTES)
            await turn(size)
            self.allowed += size
        self.allowed -= cost
        self.buffer += data
        if len(self.buffer) >= PIECE_BYTES:
            assert self.file is not None
            await self.flush(self.file)

    async def flush(self, file: BinaryIO) -> None:
        piece, self.buffer = bytes(self.buffer), bytearray()
        if piece:
            await run(file.write, piece)


def _open_read(path: Path) -> BinaryIO:
    return sealfile.open_read(path)


async def read_chunks(path: Path, size: int = PIECE_BYTES) -> AsyncGenerator[bytes]:
    """The content of `path` in pieces of at most `size` bytes, each read in the pool."""
    source = await run(_open_read, path)
    try:
        while chunk := await run(source.read, size):
            yield chunk
    finally:
        await run(source.close)


def make_scratch(parent: Path, task_id: str | None, prefix: str | None = None) -> Path:
    """A new private directory below `parent` whose files are sealed with the task's key (`sealfile.bind`; None: a
    scratch of no task, plain files). File work: call it in the pool."""
    seal = None if task_id is None else sealfile.task_seal(task_id)
    path = Path(tempfile.mkdtemp(dir=parent, prefix=prefix))
    if seal is not None:
        sealfile.bind(path, seal)
    return path


def remove_scratch(path: Path) -> None:
    """Remove a directory of `make_scratch` with its content and forget its seal. File work: in the pool."""
    try:
        shutil.rmtree(path, ignore_errors=True)
    finally:
        sealfile.unbind(path)


@contextlib.asynccontextmanager
async def scratch_dir(parent: Path, task_id: str | None, prefix: str | None = None) -> AsyncIterator[Path]:
    """A new private directory below `parent`, removed with its content afterwards (both in the pool); the files
    below it are sealed with the key of the task `task_id` (`make_scratch`, ADR-776 section 2b)."""
    path = await run(make_scratch, parent, task_id, prefix)
    try:
        yield path
    finally:
        await run(remove_scratch, path)
