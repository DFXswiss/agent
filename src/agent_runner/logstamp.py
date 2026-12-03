"""Time stamps of the daemon log (HOT-42, 05-runner.md section 1.1).

The daemon writes its fact lines (`runner.<area> <fact> key=value ...`) to its standard error, which the LaunchDaemon
keeps as `runner.err.log`. `Stamped` puts the wall-clock time in front of every line, as the first `key=value` field:

    ts=2026-12-01T11:25:03.127Z runner.subagents query_failed tool=get_operation error=PoolTimeout

The value is RFC 3339 in UTC with milliseconds, so a line can be placed in time and parsed like its other fields (one
`ts=` per line, also for a line written in several parts). Only lines of the daemon are stamped; what the interpreter
itself writes to the stream (a traceback of a crash) is left as it is.

`Background` writes the daemon log in a thread of its own: every area writes and flushes its fact lines on the event
loop's thread, and a write to a stream whose disk or reader is slow held the whole daemon
(`runner.loop stalled at=logstamp.py:48`, 2026-12-03). `write` hands the text to the thread and returns at once;
`flush` asks for nothing (the thread flushes after every batch). At most `MAX_PENDING` texts wait; beyond, a text is
dropped and the next batch that ends a line reports them in a stamped line of its own,
`ts=... runner.log dropped count=<n>`. `close` writes what waits (within `CLOSE_S`) and
ends the thread; it runs when the daemon ends and from the exit watchdog before it ends the process
(`lifecycle.ExitWatchdog`). A text written after `close`, or while no writer thread runs (a daemon that cannot start
one more thread, HOT-61), is written directly, as before. What a process killed from outside (`SIGKILL`) had not
written yet is lost; before, at most the line being written.
"""

from __future__ import annotations

import contextlib
import queue
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TextIO

KEY = "ts"
_PIECES = re.compile(r"[^\n]*\n|[^\n]+")
"""The lines of a write, each with its newline; a last piece without one continues in the next write."""


def stamp(wall: float) -> str:
    """`ts=<RFC 3339 UTC with milliseconds> ` of a wall-clock time in seconds."""
    moment = datetime.fromtimestamp(wall, UTC)
    return f"{KEY}={moment.strftime('%Y-%m-%dT%H:%M:%S')}.{moment.microsecond // 1000:03d}Z "


class Stamped:
    """A text stream that stamps every line it passes on to `target` (module docstring)."""

    def __init__(self, target: TextIO, wall: Callable[[], float] = time.time) -> None:
        self.target = target
        self.wall = wall
        self.line_open = False
        """True while the last write ended inside a line (its stamp is written already)."""

    def write(self, text: str) -> int:
        parts: list[str] = []
        for piece in _PIECES.findall(text):
            if not self.line_open:
                parts.append(stamp(self.wall()))
            parts.append(piece)
            self.line_open = not piece.endswith("\n")
        self.target.write("".join(parts))
        return len(text)

    def flush(self) -> None:
        self.target.flush()


MAX_PENDING = 100_000
CLOSE_S = 2.0
"""How long `close` writes what waits: well inside the exit watchdog's grace (`lifecycle.EXIT_GRACE_S`)."""
_END = None


class Background:
    """A text stream that writes to `target` in a thread of its own (module docstring)."""

    def __init__(
        self,
        target: TextIO,
        *,
        max_pending: int = MAX_PENDING,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.target = target
        self.clock = clock
        self.wall = wall
        self.pending: queue.Queue[str | None] = queue.Queue(max_pending)
        self.dropped = 0
        self.closing = False
        self._lock = threading.Lock()
        """Orders `write` and `close`: a text is queued before the end or written directly, never behind the end."""
        self.thread: threading.Thread | None = threading.Thread(target=self._run, name="daemon-log", daemon=True)
        try:
            self.thread.start()
        except RuntimeError:  # no thread to be had (HOT-61): the old way
            self.thread = None

    def write(self, text: str) -> int:
        with self._lock:
            queued = self.thread is not None and not self.closing and self.thread.is_alive()
            if queued:
                try:
                    self.pending.put_nowait(text)
                except queue.Full:
                    self.dropped += 1
        if not queued:
            # no writer thread (any more): written here, never queued where nobody reads
            self.target.write(text)
            self.target.flush()
        return len(text)

    def flush(self) -> None:
        """Nothing to wait for: the thread flushes after every batch (module docstring)."""

    def _batch(self, first: str) -> tuple[str, bool]:
        """`first` and every text waiting behind it, with the count of the dropped ones; whether the end came."""
        parts, ended = [first], False
        while not ended:
            try:
                item = self.pending.get_nowait()
            except queue.Empty:
                break
            if item is _END:
                ended = True
            else:
                parts.append(item)
        text = "".join(parts)
        if text.endswith("\n"):  # never inside a line that is written in parts: the count waits for its end
            with self._lock:
                dropped, self.dropped = self.dropped, 0
            if dropped:
                text += f"{stamp(self.wall())}runner.log dropped count={dropped}\n"
        return text, ended

    def _run(self) -> None:
        ended = False
        while not ended:
            item = self.pending.get()
            if item is _END:
                return
            text, ended = self._batch(item)
            with contextlib.suppress(Exception):  # a stream that is gone or fails: the thread goes on
                self.target.write(text)
                self.target.flush()

    def close(self, timeout: float = CLOSE_S) -> None:
        """Write what waits and end the thread, both within `timeout` seconds; from now on every text is written
        directly. The exit watchdog calls it too, before it ends the process."""
        if self.thread is None:
            return
        deadline = self.clock() + timeout
        with self._lock:
            self.closing = True
        try:
            self.pending.put(_END, timeout=timeout)
        except queue.Full:
            return
        self.thread.join(max(0.0, deadline - self.clock()))
