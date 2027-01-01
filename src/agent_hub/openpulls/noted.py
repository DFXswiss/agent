"""What the job `openpulls.step` has to decide next (ADR-1517 section 12, rule E-105).

**Notes.** An event names the pull request or the task it changed, after its commit: a delivery or a review record
(`agent_hub.pulls.told.announce`, also the close and the merge), facts that were kept
(`agent_hub.automerge.hubfacts`), a stored next step that changed (`agent_hub.coordinator.nextstore`), the end of a turn
or of an operation (`agent_hub.openpulls.signals`). The notes are those of the coordinator's step
(`agent_hub.coordinator.noted.Noted`), in an instance of their own: one entry in memory, no statement and no wait for
whoever notes. The first note after a pass wakes the job `SETTLE_S` later, every further one joins that pass.

**Deadlines.** A decision that leaves a pull request alone for a known time says until when (`store.Step.due`): the rest
after a turn, a wait of the session, an hour after a wake. `DUE` keeps that time per pull request and wakes the job for
the earliest one (`Deadlines.arm`), so the next decision follows the time itself and no pass.

Both live in the hub process only. A restart loses them: the first pass of `openpulls.sweep`, within seconds of the
start, decides every open pull request and sets the deadlines again. What is dropped at the bound waits for that pass as
well.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import UUID

from agent_hub.coordinator.noted import NOTES_MAX, SETTLE_S, Key, Noted
from agent_hub.jobs import wake

JOB = "openpulls.step"
"""The job a note or a deadline wakes (`agent_hub.openpulls.jobs.step_noted`)."""
AGAIN = timedelta(seconds=1)
"""The soonest next decision of a pull request by its deadline: also of one whose task another writer held."""

NOTED = Noted()
"""The notes of the hub process."""


def note_pulls(keys: Iterable[Key]) -> None:
    """Something of these pull requests changed."""
    first = False
    for key in keys:  # every one is noted, also after the first that asks for the wake
        first = NOTED.pull(key) or first
    if first:
        wake(JOB, after=SETTLE_S)


def note_task(task_id: UUID) -> None:
    """A turn or an operation of the task ended: its open pull requests are due."""
    if NOTED.task(task_id):
        wake(JOB, after=SETTLE_S)


class Deadlines:
    """When each pull request is due without an event (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at: dict[Key, datetime] = {}
        self._parked: set[Key] = set()
        self._alarm: datetime | None = None
        """When the wake asked for comes, None without one."""

    def put(self, key: Key, at: datetime | None, now: datetime, *, parked: bool = False) -> None:
        """`key` is due at `at`, `AGAIN` after `now` at the soonest; None: it has no deadline any more. `parked`: the
        job waits for the facts of its newest change, whose build notes it, and the sweep leaves it to the job. One
        parked already keeps its time, so changes in a row never hold its decision back for longer."""
        with self._lock:
            if parked and key in self._parked:
                return
            self._at.pop(key, None)
            self._parked.discard(key)
            if at is None or len(self._at) >= NOTES_MAX:
                return
            self._at[key] = max(at, now + AGAIN)
            if parked:
                self._parked.add(key)

    def ripe(self, now: datetime) -> dict[Key, bool]:
        """The pull requests whose time has come, which are forgotten, each with whether it was parked (`put`)."""
        with self._lock:
            found = {key: key in self._parked for key, at in self._at.items() if at <= now}
            for key in found:
                del self._at[key]
                self._parked.discard(key)
        return found

    def parked(self) -> frozenset[Key]:
        """The pull requests that wait for their facts (`put`)."""
        with self._lock:
            return frozenset(self._parked)

    def arm(self, now: datetime) -> None:
        """Wake the job at the earliest deadline, unless the wake asked for before comes no later."""
        with self._lock:
            if self._alarm is not None and self._alarm <= now:
                self._alarm = None  # its wake has come
            first = min(self._at.values(), default=None)
            if first is None or (self._alarm is not None and self._alarm <= first):
                return
            if wake(JOB, after=max(0.0, (first - now).total_seconds())):
                self._alarm = first

    def clear(self) -> None:
        with self._lock:
            self._at.clear()
            self._parked.clear()
            self._alarm = None


DUE = Deadlines()
"""The deadlines of the hub process."""
