"""What the tests of the lane jobs and the mirror process share (ADR-4716, `agent_hub.mirror`)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from agent_hub.jobs import Job
from agent_hub.mirror import LANE_JOBS
from agent_hub.mirror.duty import Duty
from agent_hub.mirror.lane import Lane


def until(true: Callable[[], object], seconds: float = 30.0) -> float:
    """Wait until `true` answers so; the seconds it took. Fails the test after `seconds`."""
    began = time.monotonic()
    while not true():
        assert time.monotonic() - began < seconds, "what the test waits for did not happen"
        time.sleep(0.005)
    return time.monotonic() - began


class Runs:
    """The passes of every lane job by the process that ran them, in their order."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    def lanes(self, process: str, interval: float = 0.02) -> list[Lane]:
        """A lane per job of `LANE_JOBS` whose pass only notes that it ran in `process`."""

        def noting(name: str) -> Callable[[Any], None]:
            return lambda _context: self.seen.append((process, name))

        return [Lane(Job(name, interval, noting(name)), None) for name in LANE_JOBS]

    def of(self, process: str) -> set[str]:
        """The jobs `process` ran so far."""
        return {name for ran, name in list(self.seen) if ran == process}

    def since(self, position: int) -> set[str]:
        """The processes that ran a pass after the first `position` passes."""
        return {ran for ran, _name in self.seen[position:]}


@contextmanager
def started(*duties: Duty) -> Iterator[None]:
    """The duties started in their order and stopped at the end."""
    try:
        for duty in duties:
            duty.start()
        yield
    finally:
        for duty in duties:
            duty.stop(5)
