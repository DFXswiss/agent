"""The size of the pieces a checkpoint is cut into (`archive.compress_chunks`), by how fast they reach the hub.

Every piece is a request with its own transaction on the hub, whatever its size, so large pieces cost the hub less. But
the transfer of a piece counts towards the 500 ms of its answer (ADR-1191 section 2, ADR-4525), so a large one must not
go over a slow link. `Pace` starts with pieces of `archive.PIECE_BYTES` and takes `archive.LARGE_PIECE_BYTES` once one
of them was answered fast enough. The fastest of the last answers counts: a wait inside the hub lengthens single ones,
a slow link lengthens all. When large pieces turn out slow, it stays with the small ones for `HOLD_SECONDS`.

A checkpoint keeps the pieces it was sealed with, also when the link changes before its upload."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from agent_runner.contexts import archive

FAST_SECONDS = 0.125
"""A small piece answered within this time came over a link of more than 20 Mbit/s: a large one may be tried."""
SLOW_SECONDS = 0.3
"""Large pieces of which none was answered within this time leave too little of the 500 ms for the hub's own work."""
SMALL_SEEN = 16
LARGE_SEEN = 4
"""The answers the fastest is taken from."""
HOLD_SECONDS = 3600.0


class Pace:
    """What the answers to the pieces sent so far say about the link; one per runner."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._small: deque[float] = deque(maxlen=SMALL_SEEN)
        self._large: deque[float] = deque(maxlen=LARGE_SEEN)
        self._held_until = 0.0

    def piece_bytes(self) -> int:
        """The size of the pieces of a checkpoint sealed now."""
        if self._small and min(self._small) <= FAST_SECONDS and self.clock() >= self._held_until:
            return archive.LARGE_PIECE_BYTES
        return archive.PIECE_BYTES

    def answered(self, size: int, seconds: float) -> None:
        """A piece of `size` sealed bytes was answered after `seconds`; the short last one of a checkpoint says
        nothing about a whole one."""
        if size >= archive.LARGE_PIECE_BYTES:
            self._large.append(seconds)
            if len(self._large) == LARGE_SEEN and min(self._large) > SLOW_SECONDS:
                self._held_until = self.clock() + HOLD_SECONDS
                self._small.clear()
                self._large.clear()
        elif size >= archive.PIECE_BYTES:
            self._small.append(seconds)
