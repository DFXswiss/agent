"""The pull requests an event named, for the job `pulls.ready` (ADR-2939).

A delivery of GitHub or a review record that changed a pull request says so here after its commit (`announce`, from
`handoff.enqueue`), and wakes the job `pulls.ready` (`agent_hub.pulls.ready`), which builds the facts of these pull
requests before every other due one (`agent_hub.automerge.hubfacts.build_told`).
The set lives in the hub process only and decides nothing: what is due is read from the database, a key lost with a
restart or dropped at the bound only loses its place in front, and the job's own interval builds it all the same.

Each key carries the number of its newest announcement, so a build takes back only what it knew of (`served`): a pull
request that changes again while it is built stays announced and is built once more.

An event is not the only sign that facts are missing: a build may fail, or keep facts whose draft hold did not read,
and nothing changes afterwards (DFXswiss/agent#2924 on 2026-12-26: five refused Ready in six minutes).
Such a pull request is asked for (`ask`, `again`): it is due although nothing changed since its last build.

- `ask` is for somebody who needs the facts now (a session's Ready, a recorded Ready that waits), at most once per
  `ASK_GAP_S`.
- `again` is the hub's own next try, after the waits of `AGAIN_S` and no more until an event names the pull request.

Every function takes one lock and is called on any thread.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from uuid import UUID

from agent_hub.jobs import wake

JOB = "pulls.ready"
"""The job `announce` wakes."""
KEYS_MAX = 4096
"""The most pull requests kept (`tests/platform/fixed_limits.json`), the oldest announcement dropped first."""
ASK_GAP_S = 5.0
"""The shortest time between two builds `ask` makes due for one pull request."""
AGAIN_S = (0.0, 4.0, 15.0, 60.0)
"""The waits before the hub's own next builds of a pull request whose facts stay missing (`again`), one after the
other; after the last one its facts wait for their ordinary rebuild or an event."""
_monotonic = time.monotonic
"""The clock of `ASK_GAP_S` and `AGAIN_S` (a test replaces it)."""
Key = tuple[UUID, int]
"""A pull request: `hub.core_repo.id` and its number."""


def _put[T](kept: OrderedDict[Key, T], key: Key, value: T) -> None:
    """Keep `value` as the newest entry of `kept`, at most `KEYS_MAX` of them."""
    kept[key] = value
    kept.move_to_end(key)
    if len(kept) > KEYS_MAX:
        kept.popitem(last=False)


class Told:
    """The announced pull requests (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._keys: OrderedDict[Key, int] = OrderedDict()
        self._asked: OrderedDict[Key, tuple[float, int]] = OrderedDict()
        """The pull requests asked for: from when on their build is due, and the number of the asking."""
        self._asked_at: OrderedDict[Key, float] = OrderedDict()
        self._agains: OrderedDict[Key, int] = OrderedDict()
        self._last = 0

    @property
    def last(self) -> int:
        """The number of the newest announcement, 0 before the first."""
        return self._last

    def tell(self, keys: Iterable[Key]) -> None:
        with self._lock:
            for key in keys:
                self._last += 1
                _put(self._keys, key, self._last)
                self._agains.pop(key, None)  # something changed: the tries begin anew

    def ask(self, key: Key) -> bool:
        """`key` is due now, whatever its last build says; False within `ASK_GAP_S` of the last asking."""
        now = _monotonic()
        with self._lock:
            if now - self._asked_at.get(key, float("-inf")) < ASK_GAP_S:
                return False
            _put(self._asked_at, key, now)
            self._last += 1
            _put(self._asked, key, (now, self._last))
            return True

    def again(self, key: Key) -> bool:
        """`key` is due once more after the next wait of `AGAIN_S`; False when it is asked for already or every wait was
        used since its last event."""
        with self._lock:
            used = self._agains.get(key, 0)
            if key in self._asked or used >= len(AGAIN_S):
                return False
            _put(self._agains, key, used + 1)
            self._last += 1
            _put(self._asked, key, (_monotonic() + AGAIN_S[used], self._last))
            return True

    def asked(self) -> dict[Key, int]:
        """Every pull request whose asked build is due now, with the number of its asking."""
        now = _monotonic()
        with self._lock:
            return {key: number for key, (due, number) in self._asked.items() if due <= now}

    def known(self) -> dict[Key, int]:
        """Every announced pull request and every one of `asked`, with its newest number."""
        found = self.asked()
        with self._lock:
            return {**found, **{key: max(number, found.get(key, 0)) for key, number in self._keys.items()}}

    def served(self, key: Key, number: int) -> None:
        """Forget what named `key` up to `number`; anything newer stays."""
        with self._lock:
            if self._keys.get(key, number + 1) <= number:
                del self._keys[key]
            if key in self._asked and self._asked[key][1] <= number:
                del self._asked[key]

    def clear(self) -> None:
        with self._lock:
            for kept in (self._keys, self._asked, self._asked_at, self._agains):
                kept.clear()


TOLD = Told()
"""The set of the hub process."""


def announce(keys: Iterable[Key]) -> None:
    """The pull requests `keys` changed: keep them and begin the next pass of `JOB` now; without `keys` only the pass
    begins (a push to a base, which changed every open pull request of it). After the commit of the change."""
    TOLD.tell(keys)
    wake(JOB)


def ask(key: Key) -> None:
    """Somebody needs the facts of `key` now and they are missing: build them at once (`Told.ask`)."""
    if TOLD.ask(key):
        wake(JOB)


def again(key: Key) -> None:
    """The facts of `key` are still missing after a build: build them once more (`Told.again`)."""
    if TOLD.again(key):
        wake(JOB)
