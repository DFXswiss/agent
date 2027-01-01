"""What the events of the operations page were about (KONZEPT E-105, ADR-4753).

A wake of a job names only the job (`agent_hub.jobs.wake`). Whoever wakes a job of this page for a change of certain
items says here which ones, right before the wake, so `agent_hub.ops.watch` can tell the event of one change from that
of another. A wake nobody described may be about anything: that of a release, which comes from another process
(`agent_hub.stream.bus.wake_job`), and that of a whole evaluation of the alert rules.

It is memory of this process, bounded by the devices and the sources there are, and holds no more than their IDs. This
module imports nothing of the page, so every area may use it."""

from __future__ import annotations

import threading

_LOCK = threading.Lock()
_NAMES: dict[str, set[str]] = {}
_CALLS: dict[str, int] = {}


def about(job: str, *names: object) -> None:
    """The wake of `job` that follows is about these items: each the ID of a device or a source, or a kind that has one
    item."""
    with _LOCK:
        _NAMES.setdefault(job, set()).update(str(name) for name in names)
        _CALLS[job] = _CALLS.get(job, 0) + 1


def take(job: str) -> tuple[frozenset[str], int]:
    """What the events of `job` were about since the last call, and how many wakes were described in this process."""
    with _LOCK:
        return frozenset(_NAMES.pop(job, ())), _CALLS.get(job, 0)
