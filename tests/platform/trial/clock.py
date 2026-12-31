"""The virtual clock of a trial: the hub, the stand-in of GitHub and the actors read it, only the driver moves it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

START = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
"""The start of every trial, so that one seed gives one schedule."""
MONOTONIC_START = 1_000_000.0


class VirtualClock:
    """A thread-safe clock with the interface of the hub's test clock (a call answers the time, `advance` moves it)."""

    def __init__(self, start: datetime = START) -> None:
        self._start = start
        self._now = start
        self._lock = threading.Lock()
        self.moved: Callable[[datetime], None] | None = None
        """Told each new time: the database of a trial answers it as `now()` (`process.DATABASE_CLOCK`)."""

    def __call__(self) -> datetime:
        with self._lock:
            return self._now

    def _tell(self, before: datetime) -> datetime:
        now = self()
        if self.moved is not None and now != before:
            self.moved(now)
        return now

    @property
    def now(self) -> datetime:
        return self()

    def advance(self, seconds: float) -> datetime:
        if seconds < 0:
            raise ValueError("the clock never goes back")
        with self._lock:
            before = self._now
            self._now += timedelta(seconds=seconds)
        return self._tell(before)

    def move_to(self, elapsed: float) -> None:
        """Set the clock to `elapsed` seconds after its start; an earlier time leaves it."""
        with self._lock:
            before = self._now
            self._now = max(before, self._start + timedelta(seconds=elapsed))
        self._tell(before)

    def elapsed(self) -> float:
        """The seconds since the start."""
        return (self() - self._start).total_seconds()

    def monotonic(self) -> float:
        """What `time.monotonic` answers inside the trial."""
        return MONOTONIC_START + self.elapsed()

    def epoch(self) -> float:
        """The time as seconds of the epoch (the GitHub App provider's clock)."""
        return self().timestamp()
