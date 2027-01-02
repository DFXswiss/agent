"""How long a part of a push may hold the audit lock, and how many reports the next one may have for it (ADR-5802).

A part of a push keeps the audit lock from its first report to its commit, and every other writer of the hub waits as
long (`agent_hub.outbox.process`, rule 2). A fixed number of reports bounds the statements of a part, not their time:
each one is a round trip after which the thread waits for its turn in the process, so the sixteen reports that took
40 ms in an idle hub took 0.7 s beside one thread that computes and 1.9 s beside two. So a part is bounded by time, in
two ways:

- it ends before its next report once its reports have had the lock for `ITEMS_SECONDS`
  (`agent_hub.outbox.process.Handled.cut`);
- it begins with the number of reports that fits by the holds before it: one that held the lock longer than
  `HOLD_SECONDS` makes the next ones smaller in the same proportion, and one that used its number in well under that
  time lets the next ones hold one more. So a part checks no more than it will store, and one that cannot end early is
  bounded as well. The pushes of all devices share the figure, because they wait for the same process.

It decides how a push is divided, never what is stored: what a part leaves comes with the next one.
"""

from __future__ import annotations

import threading

HOLD_SECONDS = 0.25
"""The time a part may hold the audit lock, to its commit. A statement waits for the one that holds the lock, the next
device call waits for it in the process (`agent_hub.audit.turns.next_writer`): half of the 500 ms of a statement leaves
room for a hold that took longer than it should."""
ITEMS_SECONDS = 0.15
"""The time the reports of a part have of it; the rest is for the tasks it settles, its events and its commit."""
BEGIN = 4
"""The reports of a part before the process has measured one."""
ROOM = 0.8
"""The share of `HOLD_SECONDS` under which a full part lets the next one grow."""


class Pace:
    """The figure of the process (module docstring); safe for the threads that store pushes at the same time."""

    def __init__(self, most: int, *, seconds: float = HOLD_SECONDS, begin: int = BEGIN) -> None:
        self.most = most
        """The upper bound, however short the holds are (`agent_hub.outbox.process.REPORTS_MOST`)."""
        self.seconds = seconds
        self.items_seconds = ITEMS_SECONDS
        self._lock = threading.Lock()
        self._now = min(begin, most)

    def reports(self) -> int:
        """The most reports of the next part, at least one: a push always gets on."""
        with self._lock:
            return self._now

    def held(self, reports: int, seconds: float) -> None:
        """A part with so many reports held the lock for `seconds`, to its commit."""
        with self._lock:
            if seconds > self.seconds:
                self._now = max(1, min(self._now, int(reports * self.seconds / seconds)))
            elif reports >= self._now and seconds < self.seconds * ROOM:
                self._now = min(self.most, self._now + 1)
