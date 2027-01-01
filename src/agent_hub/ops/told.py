"""The events of the operations page: what each was about and when it came (KONZEPT E-105, ADR-4753).

A wake of a job names only the job (`agent_hub.jobs.wake`). Whoever wakes a job of this page for a change does it here
(`tell`), so `agent_hub.ops.watch` can tell the event of one change from that of another. An event that names no item
may be about anything: that of a release, which comes from another process (`agent_hub.stream.bus.wake_job`), and that
of a whole evaluation of the alert rules. Any other wake is no event: a job that asks for its own next pass.

An event is noted in one step before its wake, with the time of this process's clock that is never set back. So a pass
that begins in between knows the whole event, and the one the wake then begins knows nothing of it any more.

It is memory of this process, bounded by the devices and the sources there are, and holds no more than their IDs. This
module imports nothing of the page, so every area may use it."""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping

from agent_hub.jobs import wake

ANYTHING = ""
"""What an event is about that names no item."""
_LOCK = threading.Lock()
_EVENTS: dict[str, dict[str, float]] = {}


def clock() -> float:
    """The seconds the events and the passes are timed by."""
    return time.monotonic()


def tell(job: str, *names: object) -> None:
    """Wake `job` after the commit of a change of these items: each the ID of a device or a source, or a kind that has
    one item; without a name it may be about any."""
    with _LOCK:
        events, now = _EVENTS.setdefault(job, {}), clock()
        for name in map(str, names) if names else (ANYTHING,):
            events.setdefault(name, now)
    wake(job)


def take(job: str) -> tuple[Mapping[str, float], float]:
    """What the events of `job` since the last call were about, each name with the time of its first one, and the time
    of this call. Both are taken in one step, so every event that is not in the answer came at that time or later."""
    with _LOCK:
        return _EVENTS.pop(job, {}), clock()
