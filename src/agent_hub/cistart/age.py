"""How old an admin's start past the review rule is (`age_ms` of `GET /v1/device/ci-starts`, ADR-4463 point 13).

The CI controller tells by the age whether the pull request left the head after the start was given, so an age that is
too low lets a check run without its Review 1. The hub's wall clock alone cannot say it: set back by any amount between
the start and the answer, it makes the start younger by as much, and nothing in the stored time shows it.

The process that took the start therefore notes the moment by its monotonic clock, which no one sets back (`Taken`), and
the age is the larger of what the two clocks say. Exactly one hub process serves a database
(docs/platform/runbooks/hub-operation.md section 1), so that process answers for every start given since it began. Of
any other start - one given before the hub started again - it knows no age and says none, and the controller ends it.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

KEEP_S = 2 * 3600.0
"""How long a noted moment is kept, by the monotonic clock: twice the hour a start stays open
(`agent_hub.cistart.store.OPEN_FOR_S`). One that a clock set back keeps open for longer has no age from then on."""


@dataclass
class Taken:
    """When this hub process took each start somebody gave, by its monotonic clock; in memory only. Only the age of one
    past the review rule is asked for."""

    monotonic: Callable[[], float] = time.monotonic
    _at: dict[UUID, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def note(self, start: UUID, at: float) -> None:
        """The start was asked for at `at` (`monotonic`), before it was stored, so its age is never too low. Those older
        than `KEEP_S` go."""
        with self._lock:
            self._at = {known: noted for known, noted in self._at.items() if at - noted < KEEP_S}
            self._at[start] = at

    def age_ms(self, start: UUID, created: datetime, now: datetime) -> int | None:
        """The age of the start in whole milliseconds, rounded up: the larger of what the hub's wall clock (`created`,
        `now`) and its monotonic clock say, so neither one set back nor one that stood still makes it younger. None for
        a start this process did not take."""
        at = self._at.get(start)
        if at is None:
            return None
        by_wall = -(-(now - created) // timedelta(milliseconds=1))
        return max(by_wall, math.ceil((self.monotonic() - at) * 1000))


TAKEN = Taken()
"""The starts this hub process took (`agent_hub.cistart.store`)."""
