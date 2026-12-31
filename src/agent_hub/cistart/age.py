"""How old an admin's start past the review rule is (`age_ms` of `GET /v1/device/ci-starts`, ADR-4463 point 13).

The CI controller tells by the age whether the pull request left the head after the start was given, so an age that is
too low lets a check run without its Review 1. The hub's wall clock alone cannot say it: set back by any amount between
the start and the answer, it makes the start younger by as much, and mostly nothing in the stored time shows it.

The process that took the start therefore notes the moment by a clock no one sets back (`Taken`), which goes on while
the host is suspended where the system has such a one (`steady`), and the age is the larger of what the two clocks say.
Exactly one hub process serves a database (docs/platform/runbooks/hub-operation.md section 1), so that process answers
for every start given since it began.

It says no age, and the controller ends the start, for one it did not take - given before the hub started again - and
while the wall clock stands behind the start: that one was surely set back, and nobody knows what else happened then.
What remains is in ADR-4463, "Limits"."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from uuid import UUID

KEEP_S = 2 * 3600.0
"""How long a noted moment is kept, by the same clock: twice the hour a start stays open
(`agent_hub.cistart.store.OPEN_FOR_S`). One that a clock set back keeps open for longer has no age from then on."""


def steady() -> Callable[[], float]:
    """The clock the starts are noted by: the seconds since the host booted, its suspended time included
    (`CLOCK_BOOTTIME`, Linux), else the monotonic clock, which may stand still meanwhile."""
    boot: int | None = getattr(time, "CLOCK_BOOTTIME", None)
    if boot is None:
        return time.monotonic
    try:
        time.clock_gettime(boot)
    except OSError:
        return time.monotonic
    return partial(time.clock_gettime, boot)


@dataclass
class Taken:
    """When this hub process took each start somebody gave, by `clock`; in memory only. Only the age of one past the
    review rule is asked for."""

    clock: Callable[[], float] = field(default_factory=steady)
    _at: OrderedDict[UUID, float] = field(default_factory=OrderedDict)
    """The oldest first; the ordered kind, for a plain dictionary looks at every removed place again to find it."""
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def note(self, start: UUID, at: float) -> None:
        """The start was asked for at `at` (`clock`), before it was stored, so its age is never too low. Those older
        than `KEEP_S` go, each looked at once."""
        with self._lock:
            while self._at and at - self._at[next(iter(self._at))] >= KEEP_S:
                self._at.popitem(last=False)
            self._at[start] = at

    def age_ms(self, start: UUID, created: datetime, now: datetime) -> int | None:
        """The age of the start in whole milliseconds, rounded up: the larger of what the hub's wall clock (`created`,
        `now`) and `clock` say. None for a start this process did not take, and while the wall clock is behind it."""
        at = self._at.get(start)
        if at is None or now < created:
            return None
        by_wall = -(-(now - created) // timedelta(milliseconds=1))
        return max(by_wall, math.ceil((self.clock() - at) * 1000))


TAKEN = Taken()
"""The starts this hub process took (`agent_hub.cistart.store`)."""
