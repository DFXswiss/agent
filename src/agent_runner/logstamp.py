"""Time stamps of the daemon log (HOT-42, 05-runner.md section 1.1).

The daemon writes its fact lines (`runner.<area> <fact> key=value ...`) to its standard error, which the LaunchDaemon
keeps as `runner.err.log`. `Stamped` puts the wall-clock time in front of every line, as the first `key=value` field:

    ts=2026-12-01T11:25:03.127Z runner.subagents query_failed tool=get_operation error=PoolTimeout

The value is RFC 3339 in UTC with milliseconds, so a line can be placed in time and parsed like its other fields (one
`ts=` per line, also for a line written in several parts). Only lines of the daemon are stamped; what the interpreter
itself writes to the stream (a traceback of a crash) is left as it is.
"""

from __future__ import annotations

import re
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
