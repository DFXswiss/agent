"""What the hub's existing read of an installation's repositories answered, kept for the comparison (ADR-2032 S5a).

The hub already asks GitHub every 300 seconds which repositories its installation reaches (`GET
/installation/repositories`, ADR-1778): the reader App's `github_access.InstalledRepositories` and the provider of the
one App of DFX Agent (`dfx_app.provider.DfxAppProvider.installed_repositories`). Each complete answer is handed here
(`observe`) with the App and the installation it was read for, the repositories by GitHub's ID and full name, and its
time; the job `ghinstall.pass` takes the answers it has not compared yet (`take`) and compares each with the mirror
(`agent_hub.ghinstall.compare`). No request is added: the comparison uses the answers the scope reads anyway.

In memory only, no statement: the newest answer per App and installation, at most `MAX_KEYS` installations (the
oldest goes first), each at most `github_access.MAX_INSTALLED` repositories as the read itself is bounded. Nothing is
kept while the switch `github_mirror_refs` is off (`switch`, set by the job's pass). `observe` never raises: a failure
is counted (`failures`) and the read goes on as before.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

LOG = logging.getLogger("agent_hub.ghinstall")
MAX_KEYS = 16
"""Installations whose newest answer is kept; a hub reads with one or two (the reader App and the provider)."""
FULL_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}")


@dataclass(frozen=True)
class Observation:
    """One complete answer of the installation's read: its App, installation, repositories `(id, full name)` sorted by
    ID, whether the read reached its bound (`capped`: the set may hold more) and when it answered."""

    app_id: int
    installation_id: int
    repositories: tuple[tuple[int, str], ...]
    capped: bool
    at: datetime


class Observed:
    """The answers not compared yet (module docstring)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._pending: dict[tuple[int, int], Observation] = {}
        self.on = False
        self.failures = 0

    def switch(self, on: bool) -> None:
        """The switch `github_mirror_refs` at the job's pass; off drops what was kept."""
        with self._lock:
            self.on = on
            if not on:
                self._pending.clear()

    def observe(
        self, app_id: object, installation_id: object, found: Iterable[tuple[object, object]], bound: int
    ) -> None:
        """Keep one complete answer of the read (module docstring); `bound` is the most repositories the read takes."""
        try:
            if not self.on:
                return
            pairs: dict[int, str] = {}
            for repo_id, name in found:
                full_name = name.lower() if isinstance(name, str) else ""
                if isinstance(repo_id, int) and not isinstance(repo_id, bool) and repo_id > 0:
                    if FULL_NAME_RE.fullmatch(full_name):
                        pairs[repo_id] = full_name
            if not isinstance(app_id, int) or not isinstance(installation_id, int):
                return
            seen = Observation(
                app_id,
                installation_id,
                tuple(sorted(pairs.items())),
                len(pairs) >= bound,
                datetime.fromtimestamp(self._clock(), UTC),
            )
            with self._lock:
                key = (app_id, installation_id)
                self._pending.pop(key, None)
                self._pending[key] = seen
                while len(self._pending) > MAX_KEYS:
                    self._pending.pop(next(iter(self._pending)))
        except Exception as error:  # the read goes on as before; the failure is counted and logged
            self.failures += 1
            LOG.warning("ghinstall.observe failed (%s)", type(error).__name__)

    def take(self) -> list[Observation]:
        """The answers not compared yet, oldest first; they are no longer kept."""
        with self._lock:
            found = list(self._pending.values())
            self._pending.clear()
        return found

    def put_back(self, seen: Observation) -> None:
        """Keep an answer again that a pass could not compare, unless a newer answer of its installation came."""
        with self._lock:
            if self.on:
                self._pending.setdefault((seen.app_id, seen.installation_id), seen)


OBSERVED = Observed()
"""The one store of the hub process."""
