"""The pull requests an event named, for the job `pulls.ready` (ADR-2939).

A delivery of GitHub or a review record that changed a pull request says so here after its commit (`announce`, from
`handoff.enqueue`), and wakes the job `pulls.ready` (`agent_hub.pulls.ready`), which builds the facts of these pull
requests before every other due one (`agent_hub.automerge.hubfacts.build_told`).
The set lives in the hub process only and decides nothing: what is due is read from the database, a key lost with a
restart or dropped at the bound only loses its place in front, and the job's own interval builds it all the same.

Each key carries the number of its newest announcement, so a build takes back only what it knew of (`served`): a pull
request that changes again while it is built stays announced and is built once more.
Every function takes one lock and is called on any thread.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable
from uuid import UUID

from agent_hub.jobs import wake

JOB = "pulls.ready"
"""The job `announce` wakes."""
KEYS_MAX = 4096
"""The most pull requests kept (`tests/platform/fixed_limits.json`), the oldest announcement dropped first."""
Key = tuple[UUID, int]
"""A pull request: `hub.core_repo.id` and its number."""


class Told:
    """The announced pull requests (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: OrderedDict[Key, int] = OrderedDict()
        self._last = 0

    @property
    def last(self) -> int:
        """The number of the newest announcement, 0 before the first."""
        return self._last

    def tell(self, keys: Iterable[Key]) -> None:
        with self._lock:
            for key in keys:
                self._last += 1
                self._keys[key] = self._last
                self._keys.move_to_end(key)
                if len(self._keys) > KEYS_MAX:
                    self._keys.popitem(last=False)

    def known(self) -> dict[Key, int]:
        """Every announced pull request with the number of its newest announcement."""
        with self._lock:
            return dict(self._keys)

    def served(self, key: Key, number: int) -> None:
        """Forget the announcement `number` of `key`; a newer one stays."""
        with self._lock:
            if self._keys.get(key) == number:
                del self._keys[key]

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()


TOLD = Told()
"""The set of the hub process."""


def announce(keys: Iterable[Key]) -> None:
    """The pull requests `keys` changed: keep them and begin the next pass of `JOB` now; without `keys` only the pass
    begins (a push to a base, which changed every open pull request of it). After the commit of the change."""
    TOLD.tell(keys)
    wake(JOB)
