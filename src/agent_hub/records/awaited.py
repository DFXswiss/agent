"""When each verdict that waits for an observation of the hub first came (ADR-4405): a review record that names another
head than the hub keeps.

The head the hub keeps may lag behind GitHub's, so another head alone never refuses a record. The registration is
answered `503 unavailable` with `Retry-After` (`errors.busy`): nothing is stored, no request waits for GitHub
(ADR-1191), nothing is read because of it (KONZEPT E-93), and the runner sends the same registration again. A read the
hub's background synchronizer began on its own schedule after the verdict first came decides it, or the bounded wait
ends (`agent_hub.operations.review_records`).

`FIRST` keeps when each waiting verdict first came, by its operation and in the hub's own time, so no device's clock
decides. It lives in the memory of the one hub process: after a restart a verdict waits anew, and the runner's own
deadline bounds that.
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


FIRST = Times()
"""When each waiting verdict first came, by its operation."""
