"""What the passes of the job `measuring.night` saw and have not recorded yet (ADR-2852 point 2).

A record can fail, for example at a lock, and the window of its night can pass before the next one. So a pass keeps what
it saw in the process until it is written, and every pass writes what is kept before its own, the oldest night first
and each with the time it was seen at (`Seen.write`): to that write the window is ahead, as it was to the pass. While
one is not written, no later one is, so no night is closed or skipped before all that was seen of it counts.

- The passes between two ends of a window are one `Seen`. It holds of each repository when it left, so a later write
  gives the row the time the pass would have given it.
- What was kept is written again after a commit whose answer was lost. No closed night changes by that and every open
  one of the coming night stays as it was; only a gap of missed nights that is still being filled goes on, by the
  nights each call of `nights.keep` adds (`nights.PER_PASS`), which a later pass would have added.
- At most `KEPT` nights are kept; the log names what was seen of the oldest one when there are more.
- What is kept ends with the process: then a night has what its row says, so `nights.NO_PASS` or the reason recorded
  before, and a repository whose first passes were all lost begins with the night after.
"""

from __future__ import annotations

import logging
import weakref
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.measuring import nights, store

LOG = logging.getLogger("agent_hub.measuring")
KEPT = 31
"""The most nights whose passes wait to be written."""
Measured = Sequence[tuple[UUID, UUID]]


@dataclass
class Seen:
    """What the passes after the night `over` and before the end of the next one saw."""

    over: date
    passes: list[tuple[Measured, datetime]] = field(default_factory=list)
    """The measured repositories `(organization, repository)` of the first pass and of the newest one."""
    ever: dict[UUID, UUID] = field(default_factory=dict)
    """Every repository one of the passes found measured, with its organization."""
    waits: dict[UUID, str] = field(default_factory=dict)
    """Why the newest pass that found a reason started no run of the repository."""
    left: dict[UUID, datetime] = field(default_factory=dict)
    """When a pass first missed a repository of `ever` after the last one that found it; none of those still there."""

    def add(self, measured: Measured, waits: Sequence[tuple[UUID, str]], now: datetime) -> None:
        self.passes = [*self.passes[:1], (measured, now)]
        self.ever.update({repo_id: org_id for org_id, repo_id in measured})
        self.waits.update(waits)
        here = {repo_id for _org, repo_id in measured}
        self.left = {repo_id: self.left.get(repo_id, now) for repo_id in self.ever if repo_id not in here}

    def write(self, connection: store.Connection) -> None:
        """The first pass closes the nights before and misses who had left by then, every repository that was there
        gets its row, those that left since keep when, and the newest pass says who is there."""
        newest, now = self.passes[-1]
        ever = [(org_id, repo_id) for repo_id, org_id in self.ever.items()]
        first, at = self.passes[0]
        nights.keep(connection, first, self.over, at)
        if set(ever) != set(first):
            nights.keep(connection, ever, self.over, now)
        if self.left:
            nights.leave(connection, self.left, self.over)
            nights.keep(connection, newest, self.over, now)
        for repo_id, reason in self.waits.items():
            nights.note(connection, repo_id, self.over + timedelta(days=1), reason)


class Kept:
    """What is not written yet, by the last night whose window had passed."""

    def __init__(self) -> None:
        self._seen: dict[date, Seen] = {}

    def add(self, over: date, measured: Measured, waits: Sequence[tuple[UUID, str]], now: datetime) -> None:
        self._seen.setdefault(over, Seen(over)).add(measured, waits, now)
        while len(self._seen) > KEPT:
            lost = self._seen.pop(min(self._seen))
            repos = {str(repo_id): lost.waits.get(repo_id) for repo_id in lost.ever}
            LOG.error("measuring: what was seen after the night %s is dropped unrecorded: %s", lost.over, repos)

    def oldest_first(self) -> list[Seen]:
        return [self._seen[over] for over in sorted(self._seen)]

    def written(self, seen: Seen) -> None:
        del self._seen[seen.over]


_OF: weakref.WeakKeyDictionary[Any, Kept] = weakref.WeakKeyDictionary()


def kept(pool: Any) -> Kept:
    """What is kept for the database of this pool. The passes of a job never overlap, so nothing else writes it."""
    return _OF.setdefault(pool, Kept())
