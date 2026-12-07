"""Daemon task `loop-watch` (HOT-40): names the code that keeps the daemon's event loop from running.

Every awaiting task of the daemon - and every transaction that holds the outbox lock - waits for its next turn in the
one event loop. When code blocks that loop (CPU work or a blocking call on the loop's thread), everything stands, and
the store's connections stay idle in their transactions. The task beats every `TICK_S`; a thread of its own checks
the beat and, when it is older than `STALL_S`, writes once per stall `runner.loop stalled seconds=<s> at=<frames>`
with the innermost frames of the loop's thread (file paths relative to the package or library, no home paths), and
`runner.loop resumed seconds=<s>` when the loop runs again.

A stall of more than one second is a bug (HOT-49: the host has no shortage of CPU or memory): when the beat is older
than `ALERT_S` - one tick plus one second the loop did not run - the thread writes once per stall
`runner.alert loop_stalled seconds=<s> at=<frames>` (08-monitoring.md section 5), also for a stall that ends before
`STALL_S`. Each such alert counts on the daemon's context (`stalls`, over every run of the task), exported as
`agent_runner_device_loop_stalls_total` for the alert `agent-runner-loop-stalls` (2026-12-04: 329 alerts within 25
minutes went unnoticed in the log).

The same thread watches the daemon's own memory (HOT-63: a client per guest call grew the process by 10 to 14 MB/s to
4 GB, and with it every `fork` and the stalls of the loop). Every `MEMORY_EVERY_S` it reads the process's peak resident
memory (`getrusage`, no `fork`, no event loop); when the peak grew by `MEMORY_GROWTH_BYTES` or more within
`MEMORY_WINDOW_S`, it writes once `runner.alert memory_growing rss_bytes=<peak> grown_bytes=<growth> seconds=<s>`, and
`runner.memory settled rss_bytes=<peak>` once the growth in the window is below half of it again. At the growth of
HOT-63 the alert comes within half a minute, gigabytes before the loop stalls; a steady daemon never grows that fast.
The peak only rises: growth below an earlier peak (after a collection gave memory back) is not seen. A failure of the
memory check never ends the stall watch."""

from __future__ import annotations

import asyncio
import contextlib
import resource
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable
from typing import Any, TextIO

TICK_S = 0.5
STALL_S = 2.0
ALERT_S = TICK_S + 1.0
CHECK_S = 0.25
FRAMES = 6
MEMORY_EVERY_S = 5.0
MEMORY_WINDOW_S = 30.0
MEMORY_GROWTH_BYTES = 256 * 1024 * 1024
ATTRIBUTE = "loop_stalls"
"""The context attribute that counts the daemon's `loop_stalled` alerts (`stalls`)."""


def _short(path: str) -> str:
    """A frame's file without the installation's directories."""
    for marker in ("/agent_runner/", "/site-packages/"):
        if marker in path:
            return path.rsplit(marker, 1)[1]
    return path.rsplit("/", 1)[-1]


def frames_of(thread_id: int) -> str:
    """The innermost frames of a thread, innermost first (`file:line function <- ...`); `-` when it is gone."""
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return "-"
    stack = traceback.extract_stack(frame)[-FRAMES:]
    return " <- ".join(f"{_short(item.filename)}:{item.lineno} {item.name}" for item in reversed(stack))


def peak_rss_bytes() -> int:
    """The process's peak resident memory; `ru_maxrss` counts bytes on macOS and KiB on Linux."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


class MemoryWatch:
    """The growth of the process's memory (module docstring)."""

    def __init__(
        self,
        line: Callable[..., None],
        clock: Callable[[], float],
        *,
        read: Callable[[], int] = peak_rss_bytes,
        every_s: float = MEMORY_EVERY_S,
        window_s: float = MEMORY_WINDOW_S,
        growth_bytes: int = MEMORY_GROWTH_BYTES,
    ) -> None:
        self.line = line
        self.clock = clock
        self.read = read
        self.every_s = every_s
        self.window_s = window_s
        self.growth_bytes = growth_bytes
        self.samples: deque[tuple[float, int]] = deque()
        self.due = clock()
        self.growing = False

    def check(self) -> None:
        now = self.clock()
        if now < self.due:
            return
        self.due = now + self.every_s
        peak = self.read()
        self.samples.append((now, peak))
        while self.samples[0][0] < now - self.window_s:
            self.samples.popleft()
        since, first = self.samples[0]
        grown = peak - first
        if grown >= self.growth_bytes and not self.growing:
            self.growing = True
            self.line(
                f"memory_growing rss_bytes={peak} grown_bytes={grown} seconds={now - since:.0f}", prefix="runner.alert"
            )
        elif grown < self.growth_bytes / 2 and self.growing:
            self.growing = False
            self.line(f"settled rss_bytes={peak}", prefix="runner.memory")


class LoopWatch:
    def __init__(
        self,
        log: TextIO,
        loop_thread: int,
        *,
        stall_s: float = STALL_S,
        alert_s: float = ALERT_S,
        check_s: float = CHECK_S,
        clock: Callable[[], float] = time.monotonic,
        on_stall: Callable[[], None] = lambda: None,
    ) -> None:
        self.log = log
        self.loop_thread = loop_thread
        self.stall_s = stall_s
        self.alert_s = alert_s
        self.check_s = check_s
        self.clock = clock
        self.beat = clock()
        self.stalled: float | None = None
        self.alerted: float | None = None
        self.on_stall = on_stall
        """Called once per `loop_stalled` alert (the daemon's count of stalls, `stalls`)."""
        self.memory = MemoryWatch(self.line, clock)
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._watch, name="loop-watch", daemon=True)

    def line(self, text: str, prefix: str = "runner.loop") -> None:
        self.log.write(f"{prefix} {text}\n")
        self.log.flush()

    def check(self) -> None:
        """One look at the beat (module docstring)."""
        age = self.clock() - self.beat
        if age > self.alert_s and self.alerted != self.beat:
            self.alerted = self.beat
            self.on_stall()
            self.line(f"loop_stalled seconds={age:.1f} at={frames_of(self.loop_thread)}", prefix="runner.alert")
        if age > self.stall_s and self.stalled is None:
            self.stalled = self.beat
            self.line(f"stalled seconds={age:.1f} at={frames_of(self.loop_thread)}")
        elif age <= self.stall_s and self.stalled is not None:
            self.line(f"resumed seconds={self.beat - self.stalled:.1f}")
            self.stalled = None

    def _watch(self) -> None:
        while not self.done.wait(self.check_s):
            self.check()
            self.check_memory()

    def check_memory(self) -> None:
        """The memory check (module docstring); its failure never ends the stall watch beside it (it tries again when
        its next sample is due)."""
        with contextlib.suppress(Exception):
            self.memory.check()


def stalls(context: Any, _dropped: int = 0) -> int:
    """The `loop_stalled` alerts of this daemon so far, over every run of the task; 0 before the first. Exported as
    `agent_runner_device_loop_stalls_total` (`metrics.counters`)."""
    return int(vars(context).get(ATTRIBUTE, 0))


def _count_stall(context: Any) -> None:
    """One more `loop_stalled` alert of the daemon (called by the watching thread; the loop's thread only reads it)."""
    setattr(context, ATTRIBUTE, stalls(context) + 1)


async def watch(context: Any, *, tick_s: float = TICK_S, **options: Any) -> None:
    """Beat until the daemon stops, with the watching thread beside it."""
    found = LoopWatch(context.log, threading.get_ident(), on_stall=lambda: _count_stall(context), **options)
    found.thread.start()
    try:
        while not context.stopping.is_set():
            found.beat = found.clock()
            await asyncio.sleep(tick_s)
    finally:
        found.done.set()
        found.thread.join()


async def run(context: Any) -> None:
    await watch(context)
