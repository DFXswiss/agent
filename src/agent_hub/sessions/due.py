"""What the job `sessions.end_finished` has to look at next (`agent_hub.sessions.finished`, KONZEPT E-105).

Every event that can be the last open thing of a subagent notes here which subagents may be finished now, and when they
fall due: at once, or `DELIVERY_BOUND` after an event that keeps them for that time itself (the table in
`agent_hub.sessions.finished`, "The events"). A note names a subagent itself (`SESSION`), the subagents of a session
(`CHILDREN`) or those on a device (`DEVICE`). It decides nothing: the pass that takes it judges each by the rows.

A note made again keeps the later of its two times. That loses no subagent, because every event noted with a bound under
a key keeps each subagent of that key until the bound by a condition of its own, so none of them was finished before the
later time. That is why a session and its subagents are two keys: an operation that ended keeps its own session alone,
and only an instruction that succeeded keeps the subagents of its session. So however often the operations of a parent
end, they never push on the note of its subagents.

The notes live in the memory of this hub process only. One that a restart lost, that another process had while two of
them overlap in a rollout, or that was dropped at `NOTES_MAX`, costs the time until the walk of the job reaches the
subagent. That notes were dropped is remembered (`Due.dropped`) until the walk read every resting subagent after the
last of them was due (`Due.settled`), so what it finds until then is not taken for an event that was never announced.
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Final
from uuid import UUID

FREED_SIGNAL = "subagent.freed"
"""The signal (after the commit) that something that kept the subagent `session_id` is over; with `bound` 1 it keeps it
for `DELIVERY_BOUND` more. Emitted where the hub stores that end, also for a session that is no subagent: nothing is
read for it."""
SESSION, CHILDREN, DEVICE = "session", "children", "device"
NOTES_MAX = 4096
"""The most notes kept (`tests/platform/fixed_limits.json`), the one that falls due first dropped first."""
FIRST = UUID(int=0)
Key = tuple[str, UUID]


class Due:
    """The notes, each with the time it falls due and the last subagent of it a pass already judged (module
    docstring); on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._notes: Final[dict[Key, tuple[datetime, UUID]]] = {}
        self._dropped: datetime | None = None

    def note(self, key: Key, at: datetime) -> None:
        """The subagents of `key` are to be judged at `at`, from the first one on."""
        with self._lock:
            held = self._notes.get(key)
            self._notes[key] = (at if held is None else max(at, held[0]), FIRST)
            if len(self._notes) > NOTES_MAX:
                del self._notes[min(self._notes, key=lambda each: self._notes[each][0])]
                # the note made now falls due no earlier than the dropped one, and not before this moment
                self._dropped = at if self._dropped is None else max(at, self._dropped)

    def dropped(self) -> bool:
        """Whether notes were dropped at `NOTES_MAX` whose subagents the walk may not have read since."""
        with self._lock:
            return self._dropped is not None

    def settled(self, began: datetime) -> None:
        """The walk read every resting subagent since `began`: notes dropped and due before that are made good."""
        with self._lock:
            if self._dropped is not None and self._dropped <= began:
                self._dropped = None

    def take(self, now: datetime) -> tuple[Key, UUID] | None:
        """The note that is due the longest, which is forgotten; None while none is due."""
        with self._lock:
            key = min(self._notes, key=lambda each: self._notes[each][0], default=None)
            if key is None or self._notes[key][0] > now:
                return None
            return key, self._notes.pop(key)[1]

    def back(self, key: Key, at: datetime, after: UUID = FIRST) -> None:
        """Note again what a pass took and did not finish, from behind `after` on; a note made since stays."""
        with self._lock:
            self._notes.setdefault(key, (at, after))

    def holds(self, *keys: Key) -> bool:
        """Whether one of `keys` is noted."""
        with self._lock:
            return any(key in self._notes for key in keys)

    def wait(self, now: datetime) -> float | None:
        """The seconds until the next note falls due, 0 for one that is; None without a note."""
        with self._lock:
            times = [at for at, _after in self._notes.values()]
        return max((min(times) - now).total_seconds(), 0.0) if times else None


DUE = Due()
"""The notes of the hub process."""
