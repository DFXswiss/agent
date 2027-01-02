"""When a repository is fetched and maintained.

- **Fetches**: at the start, at once on the hub's signal, and every `RECONCILE_SECONDS` for every covered repository,
  which only catches a lost signal. `WORKERS` threads take the waiting repositories, signalled ones first; the
  requests for one repository coalesce, and one that arrives during its fetch leads to another fetch afterwards.
- **Maintenance**: one repository at a time, once after each `MAINTENANCE_HOUR` (UTC) and once after its first full
  fetch; one that was due while the service was down follows after the start. After a failure the repository is tried
  again after `RETRY_SECONDS`.
- One repository is never fetched and maintained at the same time (`_busy`).
- The git data of sessions (`sessions`) is packed after the maintenance of its repository, and its size is taken at the
  start and with every reconciliation.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from agent_gitmirror.sessions import Sessions
from agent_gitmirror.store import Store

WORKERS = 4
SIGNAL = "signal"
LOOK_SECONDS = 30.0
"""How often the maintenance looks for a repository that is due."""
RETRY_SECONDS = 3600.0
STOP_SECONDS = 5.0


def due(last: float | None, now: float, hour: int) -> bool:
    """Whether the maintenance that ended at `last` is older than the newest full `hour` (UTC) before `now`."""
    if last is None:
        return True
    moment = datetime.fromtimestamp(now, UTC)
    newest = moment.replace(hour=hour, minute=0, second=0, microsecond=0)
    if newest > moment:
        newest -= timedelta(days=1)
    return last < newest.timestamp()


class Scheduler:
    """The threads that keep the repositories of `store` in step (module docstring); `after` runs with every
    reconciliation."""

    def __init__(self, store: Store, after: Callable[[], None] = lambda: None, *, look: float = LOOK_SECONDS) -> None:
        self.store = store
        self.sessions = Sessions(store)
        self.repos = store.settings.repos
        self.after = after
        self.look = look
        self._changed = threading.Condition()
        self._stop = threading.Event()
        self._waiting: dict[str, str] = {}
        """The repositories to fetch, in the order of their requests, each with its trigger."""
        self._busy: set[str] = set()
        self._tried: dict[str, float] = {}
        names = [(self._work, f"gitmirror-sync-{index}") for index in range(WORKERS)]
        names += [(self._reconcile, "gitmirror-reconcile"), (self._maintain, "gitmirror-maintain")]
        self._threads = [threading.Thread(target=target, name=name, daemon=True) for target, name in names]

    def start(self) -> None:
        for repo in self.repos:
            self.request(repo, "start")
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        """Take no further work and wait for the threads, at most `STOP_SECONDS`: one that still waits for the App's
        key ends with the process. The caller ends their children first (`Git.stop`)."""
        self._stop.set()
        with self._changed:
            self._changed.notify_all()
        deadline = time.monotonic() + STOP_SECONDS
        for thread in self._threads:
            thread.join(max(deadline - time.monotonic(), 0))

    def request(self, repo: str, trigger: str) -> None:
        """Have `repo` fetched; a signal takes the place of another trigger that still waits."""
        with self._changed:
            if trigger == SIGNAL:
                self._waiting[repo] = trigger
            else:
                self._waiting.setdefault(repo, trigger)
            self._changed.notify_all()

    def _take(self) -> tuple[str, str] | None:
        """The next repository to fetch, claimed; None at the stop."""
        with self._changed:
            while not self._stop.is_set():
                free = [repo for repo in self._waiting if repo not in self._busy]
                if free:
                    repo = min(free, key=lambda name: self._waiting[name] != SIGNAL)
                    self._busy.add(repo)
                    return repo, self._waiting.pop(repo)
                self._changed.wait()
        return None

    def _claim(self, repo: str) -> bool:
        """Wait until nothing runs for `repo` and claim it; False at the stop."""
        with self._changed:
            while not self._stop.is_set():
                if repo not in self._busy:
                    self._busy.add(repo)
                    return True
                self._changed.wait()
        return False

    def _release(self, repo: str) -> None:
        with self._changed:
            self._busy.discard(repo)
            self._changed.notify_all()

    def _work(self) -> None:
        while (taken := self._take()) is not None:
            repo, trigger = taken
            try:
                self.store.sync(repo, trigger)
            finally:
                self._release(repo)
            if trigger != SIGNAL:
                self.store.measure(repo)

    def _reconcile(self) -> None:
        self.sessions.measure()
        while not self._stop.wait(self.store.settings.reconcile_seconds):
            for repo in self.repos:
                self.request(repo, "reconcile")
            self.after()
            self.sessions.measure()

    def _maintain(self) -> None:
        while not self._stop.wait(self.look):
            for repo in self.repos:
                if self._due(repo) and self._claim(repo):
                    self._tried[repo] = time.monotonic()
                    try:
                        self.store.maintain(repo)
                        self.sessions.pack(repo)
                    finally:
                        self._release(repo)

    def _due(self, repo: str) -> bool:
        tried = self._tried.get(repo)
        rested = tried is None or time.monotonic() - tried >= RETRY_SECONDS
        last = self.store.last_maintenance(repo)
        hour = self.store.settings.maintenance_hour
        return rested and self.store.ready(repo) and due(last, self.store.clock(), hour)
