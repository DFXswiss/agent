"""Test kit of HOT-49: a disk whose writes wait now and then, a guest stream as the guest client delivers it, and a
probe that measures how long the event loop does not run.

The production stall (`runner.loop stalled seconds=2.2 at=guestlink/client.py export_context`) was a file write in
the event loop's thread that waited for the disk: on a quiet development machine single buffered writes of 8 KiB took
0.2 to 0.3 s, on the device under the writeback of several exports at once seconds. `SlowDisk` makes that wait
deterministic: every write to a file below its root that crosses a multiple of `every` bytes waits `wait_s`
(`time.sleep`, as a write that waits for the disk: the thread blocks, the interpreter lock is free). Code that writes
such a file in the loop's thread stops the loop for `wait_s`; code that writes it in a worker thread does not. It also
notes the threads that open a file below its root or write to one (`threads`), so a test can tell where the file work
ran without a time.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import inspect
import io
import random
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

MIB = 1024 * 1024
BOUND_S = 0.4
"""How long the loop may stand still: a concurrent trivial coroutine is answered within this bound. It lies below the
`SlowDisk` wait (0.5 s), so a single write in the loop's thread still exceeds it, and far enough above the scheduling
delays of a loaded test machine (0.226 s measured with 12 xdist workers beside the export's worker threads)."""
PROBE_S = 0.005


class SlowFile:
    """A file opened for writing below the `SlowDisk` root (see the module docstring)."""

    def __init__(self, inner: Any, disk: SlowDisk) -> None:
        self.inner = inner
        self.disk = disk
        self.written = 0

    def write(self, data: Any) -> int:
        self.disk.threads.add(threading.get_ident())
        before, self.written = self.written, self.written + len(data)
        if self.written // self.disk.every > before // self.disk.every:
            self.disk.waits += 1
            time.sleep(self.disk.wait_s)
        return int(self.inner.write(data))

    def __enter__(self) -> SlowFile:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class SlowDisk:
    """Patches `open` (the builtin and `io.open`, which `Path.open` uses) for files below `root` opened for writing."""

    def __init__(self, root: Path, *, every: int = 16 * MIB, wait_s: float = 0.5) -> None:
        self.root = root.resolve()
        self.every = every
        self.wait_s = wait_s
        self.waits = 0
        self.threads: set[int] = set()
        """The threads that opened a file below `root`, for reading or writing, or wrote to one."""

    def install(self, monkeypatch: pytest.MonkeyPatch) -> SlowDisk:
        original: Callable[..., Any] = io.open

        def opened(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            found = original(file, mode, *args, **kwargs)
            below = isinstance(file, str | Path) and Path(file).resolve().is_relative_to(self.root)
            if below:
                self.threads.add(threading.get_ident())
            return SlowFile(found, self) if below and ("w" in mode or "a" in mode) else found

        monkeypatch.setattr(builtins, "open", opened)
        monkeypatch.setattr(io, "open", opened)
        return self


async def stream(data: bytes, write: Callable[[bytes], object], size: int = 65536) -> None:
    """Hand `data` to `write` in pieces as the guest client does (it returns to the loop between pieces, as the
    socket reads of `httpx` do); a `write` that returns nothing (a plain file write) is not awaited."""
    for start in range(0, len(data), size):
        written = write(data[start : start + size])
        if inspect.isawaitable(written):
            await written
        await asyncio.sleep(0)


class Probe:
    """A trivial coroutine beside the work: the longest time between two of its turns (`worst`)."""

    def __init__(self) -> None:
        self.worst = 0.0
        self.turns = 0
        self.task: asyncio.Task[None] | None = None

    async def _beat(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(PROBE_S)
            now = time.monotonic()
            self.worst = max(self.worst, now - last - PROBE_S)
            self.turns += 1
            last = now

    async def __aenter__(self) -> Probe:
        self.task = asyncio.ensure_future(self._beat())
        await asyncio.sleep(0)
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        assert self.task is not None
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


def workspace(files: int = 11_000, size: int = 9_100, seed: int = 49) -> dict[str, bytes]:
    """`files` files of `size` bytes (about 100 MB for the defaults) in a tree of 100 directories, generated."""
    rng = random.Random(seed)
    return {f"src/d{index % 100}/f{index}.txt": rng.randbytes(size) for index in range(files)}
