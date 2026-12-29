"""The verdicts that wait for a read of GitHub (ADR-4405): a review record that names another head than the hub keeps.

The head the hub keeps may lag behind GitHub's, so another head alone never refuses a record. The registration asks the
hub's reader for the pull request and is answered `503 unavailable` with `Retry-After` (`errors.busy`): nothing is
stored, no request waits for GitHub (ADR-1191), and the runner sends the same registration again. A read that began
after the verdict first came decides it: the head it names is the kept one then, and a verdict of another one is
`stale_head`.

`FIRST` keeps when each waiting verdict first came, by its operation and in the hub's own time, so no device's clock
decides; `ROWS` the rows of `hub.pull_record_pull` the reader reads first in its next pass
(`agent_hub.records.outside_read`). Both live in the memory of the one hub process: after a restart a verdict waits
anew, and the runner's own deadline bounds that.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from uuid import UUID

KEPT_MAX = 1000
"""The most entries of a `Times`; beyond it the oldest goes."""
KEPT_FOR = timedelta(minutes=30)
"""How long an entry of a `Times` stays: longer than a runner sends one registration again (10 minutes)."""


class Times:
    """The time something first came, by its ID, at most `limit` entries of the last `KEPT_FOR`."""

    def __init__(self, limit: int = KEPT_MAX) -> None:
        self.limit = limit
        self._lock = threading.Lock()
        self._first: dict[UUID, datetime] = {}

    def first(self, ident: UUID, now: datetime) -> datetime:
        """When `ident` first came: `now` for a new one."""
        with self._lock:
            for old in [key for key, at in self._first.items() if at < now - KEPT_FOR]:
                del self._first[old]
            if ident not in self._first and len(self._first) >= self.limit:
                del self._first[min(self._first, key=lambda key: self._first[key])]
            return self._first.setdefault(ident, now)

    def waiting(self) -> list[UUID]:
        """Every entry, the oldest first."""
        with self._lock:
            return sorted(self._first, key=lambda key: self._first[key])

    def drop(self, ident: UUID) -> None:
        with self._lock:
            self._first.pop(ident, None)


FIRST = Times()
"""When each waiting verdict first came, by its operation."""
ROWS = Times()
"""The rows of `hub.pull_record_pull` a waiting verdict asks the reader for."""
