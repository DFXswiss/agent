"""The in-process dirty queue of the pull reader (ADR-1137 section 3, "Reads are coalesced").

The webhook routing (`post_delivery`) and the reconciliation put what must be read from GitHub into this queue; the
pull reader takes what is due, reads it and says when it is done. The queue lives in the hub process only (no device,
no table): what it loses on a restart or refuses when full, the reconciliation reads within 60 seconds.

Keys (`Key`): a whole repository (`Key.repo`: its count of open issues, a full reconciliation), one pull request
(`Key.pull`) or one listed branch (`Key.branch`: its head and CI). Every enqueue names a reason of `REASONS`.

Rules:

- **Coalescing**: one entry per key. A key enqueued again while it waits gains the reason and keeps the earlier due
  time; two deliveries of one change cost one read.
- **At most one read per `min_interval` seconds per key** (3 s): a key read at `t` is due again at `t + min_interval` at
  the earliest.
- **Dirty during a read**: a key enqueued while it is being read (between `take` and `done`) is not read twice at once;
  it is marked dirty and enqueued again with those reasons when `done` is called, due at the earliest time those
  enqueues asked for (their delays are kept, counted from each enqueue), and never before `min_interval` after the
  read began. So the reader may enqueue a retry of the key it reads (the merge state's next try) before or after its
  `done`: both keep the delay.
- **Not read after all**: a key another reader reads at that moment is given back with `defer` and comes with the next
  `take`; no interval holds it, since this reader asked nothing.
- **Delay**: `enqueue(..., delay=s)` makes the key due after `s` seconds (the merge state's retries after 2, 4, 8, 16
  and 30 seconds); an earlier enqueue of the same key wins.
- **Bounded**: at most `bound` waiting keys; a new key beyond it is refused (`enqueue` answers False) and counted in
  `stats()["dropped"]`. A known key is always coalesced.
- **Thread-safe**: every method takes one lock; `wait` blocks a reader thread until a key is due or the timeout ends.

`QUEUE` is the one queue of the hub process that the webhook routing and the reader share. The reconciliation has a
queue of its own where it runs beside the reader (`agent_hub.pulls.reconciler`, ADR-4716). Nobody takes from the `QUEUE`
of the mirror process, so a job that may run there asks for a repository with `read_repository`, which tells the hub.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

KeyKind = Literal["repo", "pull", "branch"]
REASONS = frozenset(
    {
        "pull_request",  # a delivery of `pull_request`: the fields its payload lacks
        "review",  # `pull_request_review`, `pull_request_review_comment`
        "comment",  # `issue_comment` of a pull request
        "check",  # `check_run`, `check_suite`, `status` of a head
        "push",  # `push` to a listed branch or to a head branch
        "base_moved",  # a push moved the base: the merge state is read again (`mergeable_stale`)
        "mergeable",  # GitHub answered UNKNOWN: the merge state is read again later
        "issues",  # `issues`: the count of open issues
        "reconcile",  # the reconciliation found a difference
        "outdated",  # an answer may be older than a known result: the head is read again later (`Reader._ask_again`)
    }
)
DEFAULT_BOUND = 10_000
DEFAULT_MIN_INTERVAL = 3.0


@dataclass(frozen=True, order=True)
class Key:
    """What is read: a repository (`hub.core_repo.id`), one pull request of it or one of its branches."""

    kind: KeyKind
    repo_id: UUID
    number: int = 0
    branch: str = ""

    def __post_init__(self) -> None:
        if self.kind == "pull":
            if self.number <= 0 or self.branch:
                raise ValueError("a pull request key names a positive number and no branch")
        elif self.kind == "branch":
            if not self.branch or self.number:
                raise ValueError("a branch key names a branch and no number")
        elif self.kind == "repo":
            if self.number or self.branch:
                raise ValueError("a repository key names neither a number nor a branch")
        else:
            raise ValueError("a key is of kind repo, pull or branch")

    @classmethod
    def repo(cls, repo_id: UUID) -> Key:
        return cls("repo", repo_id)

    @classmethod
    def pull(cls, repo_id: UUID, number: int) -> Key:
        return cls("pull", repo_id, number=number)

    @classmethod
    def branch_of(cls, repo_id: UUID, branch: str) -> Key:
        return cls("branch", repo_id, branch=branch)


@dataclass(frozen=True)
class Item:
    """A key handed to the reader with every reason it collected; the reader calls `DirtyQueue.done(key)` after it."""

    key: Key
    reasons: frozenset[str]
    needed: float = field(default=0.0, compare=False)
    """The time of the queue's clock from which on a read of the key answers every reason (`DirtyQueue.age`): the
    newest enqueue, and for the reason `mergeable` the end of its delay, which gives GitHub time to compute."""


@dataclass
class _Entry:
    due: float
    seq: int
    reasons: set[str] = field(default_factory=set)
    needed: float = 0.0


@dataclass
class _Dirty:
    """What arrived for a key while it was read: the reasons, the earliest due time they asked for and the latest."""

    reasons: set[str] = field(default_factory=set)
    due: float = math.inf
    needed: float = 0.0


class DirtyQueue:
    """The dirty queue (module docstring)."""

    def __init__(
        self,
        *,
        bound: int = DEFAULT_BOUND,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if bound < 1 or min_interval < 0:
            raise ValueError("the bound is positive and the interval not negative")
        self.bound = bound
        self.min_interval = min_interval
        self._clock = clock
        self._lock = threading.Lock()
        self._ready = threading.Condition(self._lock)
        self._waiting: dict[Key, _Entry] = {}
        self._reading: dict[Key, _Dirty] = {}
        self._last_read: dict[Key, float] = {}
        self._seq = 0
        self._dropped = 0

    def _add(self, key: Key, reasons: set[str], due: float, needed: float) -> bool:
        """Add or coalesce under the lock."""
        last = self._last_read.get(key)
        if last is not None:
            due = max(due, last + self.min_interval)
        entry = self._waiting.get(key)
        if entry is not None:
            entry.reasons |= reasons
            entry.due = min(entry.due, due)
            entry.needed = max(entry.needed, needed)
        elif len(self._waiting) >= self.bound:
            self._dropped += 1
            return False
        else:
            self._seq += 1
            self._waiting[key] = _Entry(due, self._seq, set(reasons), needed)
        self._ready.notify_all()
        return True

    def enqueue(self, key: Key, reason: str, *, delay: float = 0.0) -> bool:
        """Mark `key` to be read for `reason` (after `delay` seconds); False when the queue is full.

        While `key` is being read, the reason and the delay are kept with its dirty mark and applied by `done`
        (module docstring): a retry the reader enqueues for its own key before `done` keeps its delay."""
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}")
        if delay < 0:
            raise ValueError("the delay is not negative")
        with self._lock:
            now = self._clock()
            due = now + delay
            needed = due if reason == "mergeable" else now
            reading = self._reading.get(key)
            if reading is not None:
                reading.reasons.add(reason)
                reading.due = min(reading.due, due)
                reading.needed = max(reading.needed, needed)
                return True
            return self._add(key, {reason}, due, needed)

    def age(self, item: Item) -> float:
        """The seconds since the time from which on a read of `item` answers its reasons (`Item.needed`); negative
        while a reason asked for a later one."""
        return self._clock() - item.needed

    def take(self, limit: int = 100) -> list[Item]:
        """Up to `limit` due keys, earliest first; each is being read until `done` is called for it."""
        if limit < 1:
            raise ValueError("the limit is positive")
        with self._lock:
            now = self._clock()
            for key in [key for key, at in self._last_read.items() if at + self.min_interval <= now]:
                del self._last_read[key]
            due = sorted((entry.due, entry.seq, key) for key, entry in self._waiting.items() if entry.due <= now)
            items: list[Item] = []
            for _, _, key in due[:limit]:
                entry = self._waiting.pop(key)
                self._reading[key] = _Dirty()
                self._last_read[key] = now
                items.append(Item(key, frozenset(entry.reasons), entry.needed))
            return items

    def done(self, key: Key) -> bool:
        """The read of `key` ended; True when it was marked dirty meanwhile and waits again."""
        with self._lock:
            arrived = self._reading.pop(key, None)
            if arrived is None:
                raise KeyError("the key is not being read")
            if not arrived.reasons:
                return False
            return self._add(key, arrived.reasons, arrived.due, arrived.needed)

    def defer(self, item: Item) -> bool:
        """The taken `item` was not read, since another reader reads its key now: it waits again with every reason it
        had and got meanwhile, due at once, so the next `take` hands it out; what a read must answer (`Item.needed`)
        stays. False when the queue is full."""
        with self._lock:
            arrived = self._reading.pop(item.key, None)
            if arrived is None:
                raise KeyError("the key is not being read")
            self._last_read.pop(item.key, None)
            needed = max(item.needed, arrived.needed)
            return self._add(item.key, set(item.reasons) | arrived.reasons, self._clock(), needed)

    def holds(self, keys: Iterable[Key]) -> bool:
        """Whether every one of `keys` waits here or is being read: a read of each is still to come."""
        with self._lock:
            return all(key in self._waiting or key in self._reading for key in keys)

    def next_due(self) -> float | None:
        """Seconds until the earliest waiting key is due (0 when one is due now); None when nothing waits."""
        with self._lock:
            if not self._waiting:
                return None
            return max(0.0, min(entry.due for entry in self._waiting.values()) - self._clock())

    def wait(self, timeout: float) -> bool:
        """Block until a waiting key is due or `timeout` seconds passed; True when one is due."""
        end = self._clock() + timeout
        with self._lock:
            while True:
                now = self._clock()
                due = [entry.due for entry in self._waiting.values()]
                if due and min(due) <= now:
                    return True
                left = end - now
                if left <= 0:
                    return False
                self._ready.wait(min(left, min(due) - now) if due else left)

    def stats(self) -> dict[str, int]:
        """The counts: `waiting`, `reading` and `dropped` (refused because the queue was full)."""
        with self._lock:
            return {"waiting": len(self._waiting), "reading": len(self._reading), "dropped": self._dropped}


QUEUE = DirtyQueue()
"""The one dirty queue of the hub process (module docstring)."""
_RELAY: list[Callable[[UUID], bool] | None] = [None]


def relay(to: Callable[[UUID], bool] | None) -> None:
    """In a process whose `QUEUE` nobody takes from - the mirror process (`agent_hub.mirror.link`, ADR-4716) -
    `read_repository` asks the hub instead; None: this process's own queue."""
    _RELAY[0] = to


def read_repository(repo_id: UUID) -> bool:
    """Let the hub's reader read the repository once more as a whole, from whichever process; False when the queue is
    full or the hub could not be told."""
    to = _RELAY[0]
    return QUEUE.enqueue(Key.repo(repo_id), "reconcile") if to is None else to(repo_id)
