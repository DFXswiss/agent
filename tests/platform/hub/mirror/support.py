"""What the tests of the lane jobs and the mirror process share (ADR-4716, `agent_hub.mirror`)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from agent_hub.jobs import Job
from agent_hub.mirror import LANE_JOBS
from agent_hub.mirror.duty import CHANNEL, MIRROR, Duty
from agent_hub.mirror.lane import Lane
from agent_hub.mirror.link import Link
from tests.platform.hub.conftest import HubDatabase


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
def as_the_mirror(context: Any, database: HubDatabase, kind: str) -> Iterator[list[str]]:
    """What runs inside announces as in the mirror process; afterwards the list holds its messages of `kind`, as
    PostgreSQL delivered them. They are heard on a connection that does nothing else, up to a last one sent here."""
    link, said = Link(context, MIRROR), list[str]()
    with database.connect(database.writer_role, autocommit=True) as listener:
        listener.execute(f"LISTEN {CHANNEL}")
        link.attach()
        try:
            yield said
        finally:
            link.detach()
        assert link.send("end")
        for message in listener.notifies(timeout=10):
            found = json.loads(message.payload)["k"]
            if found == "end":
                return
            if found == kind:
                said.append(message.payload)
        raise AssertionError("the last message did not come")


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
