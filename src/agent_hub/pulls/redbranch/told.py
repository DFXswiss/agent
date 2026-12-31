"""The repositories whose branches an event changed, for the job `pulls.red_branches` (ADR-4679).

Whoever writes a head, a check or a list of a listed branch says so here after its commit (`announce`), and the job
judges the branches of these repositories at once. The set lives in the hub process only and decides nothing: what it
loses with a restart, the job's own sweep judges all the same.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from uuid import UUID

from agent_hub.jobs import wake

JOB = "pulls.red_branches"
"""The job `announce` wakes."""


class Told:
    """The announced repositories (`hub.core_repo.id`); called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._repos: set[UUID] = set()

    def tell(self, repos: Iterable[UUID]) -> None:
        with self._lock:
            self._repos.update(repos)

    def take(self) -> set[UUID]:
        """Every announced repository; each is announced anew by its next change."""
        with self._lock:
            found, self._repos = self._repos, set()
            return found


TOLD = Told()
"""The set of the hub process."""


def announce(repos: Iterable[UUID]) -> None:
    """A listed branch of each of `repos` changed; without one nothing is woken."""
    found = set(repos)
    if found:
        TOLD.tell(found)
        wake(JOB)
