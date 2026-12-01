"""Daemon task `loop-watch` (HOT-40): names the code that keeps the daemon's event loop from running.

Every awaiting task of the daemon - and every transaction that holds the outbox lock - waits for its next turn in the
one event loop. When code blocks that loop (CPU work or a blocking call on the loop's thread), everything stands, and
the store's connections stay idle in their transactions. The task beats every `TICK_S`; a thread of its own checks
the beat and, when it is older than `STALL_S`, writes once per stall `runner.loop stalled seconds=<s> at=<frames>`
with the innermost frames of the loop's thread (file paths relative to the package or library, no home paths), and
`runner.loop resumed seconds=<s>` when the loop runs again.

A stall of more than one second is a bug (HOT-49: the host has no shortage of CPU or memory): when the beat is older
than `ALERT_S` - one tick plus one second the loop did not run - the thread writes once per stall
`runner.alert loop_stalled seconds=<s> at=<frames>` (08-monitoring.md section 5, runner alerts outside the
textfile), also for a stall that ends before `STALL_S`.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any, TextIO

TICK_S = 0.5
STALL_S = 2.0
ALERT_S = TICK_S + 1.0
CHECK_S = 0.25
FRAMES = 6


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


async def watch(context: Any, *, tick_s: float = TICK_S, **options: Any) -> None:
    """Beat until the daemon stops, with the watching thread beside it."""
    found = LoopWatch(context.log, threading.get_ident(), **options)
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
