"""Whether the queue of the access decisions moves (`agent_hub.models.pending`, #4724; 08-monitoring.md section 3).

The age of the oldest open row does not tell: a device that reports on an access again opens its rows again with a new
time, so a queue that closes nothing for many minutes still shows young rows. What tells is that rows are due and none
is closed. A drain counts each row it closes (`Progress.closed`), and the textfile asks once a minute how many rows are
due (`lines`): the queue stands still from the first such look that finds due rows until a row is closed or none is due.
A row that waits for its next try after a failure is not due. The counts live in the memory of the process, as those of
`agent_hub.scheduler.delivery`: a hub that starts begins to look anew.

The alert rule `agent-hub-access-queue-still` fires on `agent_hub_access_pending_still_seconds`.
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

import psycopg

DUE_SQL = (
    "SELECT count(*), min(requested_at) FROM hub.access_pending"
    " WHERE decided_at IS NULL AND trigger <> 'child' AND (retry_at IS NULL OR retry_at <= %s)"
)
"""The rows a drain would take now and the time of the oldest, among the open rows alone (`access_pending_open`)."""


class Progress:
    """The rows this hub process closed and since when it closes none of the due ones. One with a `source` counts none
    itself: it follows the closed rows of the other, so a second observer keeps its own time of the last look."""

    def __init__(self, source: Progress | None = None) -> None:
        self._lock = threading.Lock()
        self._source = source
        self._closed = 0
        self._seen = 0
        self._since: datetime | None = None

    def closed(self) -> None:
        """A drain closed one row."""
        with self._lock:
            self._closed += 1

    def count(self) -> int:
        """The rows closed so far."""
        if self._source is not None:
            return self._source.count()
        with self._lock:
            return self._closed

    def still(self, due: int, now: datetime) -> float:
        """The seconds the queue has stood still at `now`, with `due` rows due."""
        closed = self.count()
        with self._lock:
            moved, self._seen = closed != self._seen, closed
            if not due:
                self._since = None
            elif moved or self._since is None:
                self._since = now
            return 0.0 if self._since is None else (now - self._since).total_seconds()


PROGRESS = Progress()
"""The progress the drains and the textfile share."""


def lines(connection: psycopg.Connection[Any], progress: Progress, now: datetime) -> list[str]:
    """The three series of the hub's textfile."""
    row = connection.execute(DUE_SQL, (now,)).fetchone()
    assert row is not None  # one row always
    due, oldest = int(row[0]), row[1]
    age = 0.0 if oldest is None else max(0.0, (now - oldest).total_seconds())
    return [
        "# HELP agent_hub_access_pending_due Access decisions a drain would take now.",
        "# TYPE agent_hub_access_pending_due gauge",
        f"agent_hub_access_pending_due {due}",
        "# HELP agent_hub_access_pending_oldest_seconds Time since the newest request of the oldest of them.",
        "# TYPE agent_hub_access_pending_oldest_seconds gauge",
        f"agent_hub_access_pending_oldest_seconds {round(age, 3)}",
        "# HELP agent_hub_access_pending_still_seconds How long decisions have been due while none was closed.",
        "# TYPE agent_hub_access_pending_still_seconds gauge",
        f"agent_hub_access_pending_still_seconds {round(progress.still(due, now), 3)}",
    ]
