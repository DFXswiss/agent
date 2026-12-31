"""The figures of the Git mirror, in the text format of Prometheus (`GET /metrics` on its own listener).

The label `repo` is the name of a covered repository, or `other` for a request that named another one, so a client
cannot make new series. `render` adds what is read at the scrape (`Reading`).
"""

from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

OTHER = "other"
FAMILIES = {
    "gitmirror_up": ("gauge", "The service runs."),
    "gitmirror_requests_total": ("counter", "Answered fetch requests."),
    "gitmirror_bytes_sent_total": ("counter", "Bytes of fetch answers sent."),
    "gitmirror_serve_seconds": ("summary", "Time to answer a served fetch request."),
    "gitmirror_sync_total": ("counter", "Fetches from the upstream."),
    "gitmirror_last_sync_timestamp_seconds": ("gauge", "End of the last successful full fetch."),
    "gitmirror_repo_age_seconds": ("gauge", "Time since the last successful full fetch."),
    "gitmirror_repo_disk_bytes": ("gauge", "Size of the repository on the disk."),
    "gitmirror_disk_free_bytes": ("gauge", "Free space of the data directory."),
    "gitmirror_maintenance_last_timestamp_seconds": ("gauge", "End of the last maintenance."),
    "gitmirror_tickets_refused_total": ("counter", "Refused tickets."),
    "gitmirror_serves_running": ("gauge", "Fetch requests being answered."),
}

Labels = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Reading:
    """What is known of one repository at the scrape."""

    repo: str
    last_sync: float | None
    last_maintenance: float | None


class Metrics:
    """The counters of the process, behind one lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._values: dict[tuple[str, Labels], float] = defaultdict(float)

    def value(self, name: str, **labels: str) -> float:
        """The value of one series (0 for one that was never written)."""
        with self._lock:
            return self._values.get((name, tuple(labels.items())), 0.0)

    def request(self, repo: str, result: str) -> None:
        self._add("gitmirror_requests_total", 1, repo=repo, result=result)

    def served(self, repo: str, sent: int, seconds: float) -> None:
        self._add("gitmirror_bytes_sent_total", sent, repo=repo)
        self._add("gitmirror_serve_seconds_sum", seconds, repo=repo)
        self._add("gitmirror_serve_seconds_count", 1, repo=repo)

    def running(self, change: int) -> None:
        self._add("gitmirror_serves_running", change)

    def refused(self, reason: str) -> None:
        self._add("gitmirror_tickets_refused_total", 1, reason=reason)

    def synced(self, repo: str, trigger: str, *, ok: bool) -> None:
        self._add("gitmirror_sync_total", 1, repo=repo, trigger=trigger, result="ok" if ok else "failed")

    def disk(self, repo: str, size: int) -> None:
        with self._lock:
            self._values["gitmirror_repo_disk_bytes", (("repo", repo),)] = size

    def _add(self, name: str, amount: float, **labels: str) -> None:
        with self._lock:
            self._values[name, tuple(labels.items())] += amount

    def render(self, readings: Sequence[Reading], free: int, now: float) -> str:
        """The whole answer of a scrape."""
        with self._lock:
            values = dict(self._values)
        values["gitmirror_up", ()] = 1
        values["gitmirror_disk_free_bytes", ()] = free
        values.setdefault(("gitmirror_serves_running", ()), 0)
        for reading in readings:
            labels = (("repo", reading.repo),)
            if reading.last_sync is not None:
                values["gitmirror_last_sync_timestamp_seconds", labels] = reading.last_sync
                values["gitmirror_repo_age_seconds", labels] = max(now - reading.last_sync, 0)
            if reading.last_maintenance is not None:
                values["gitmirror_maintenance_last_timestamp_seconds", labels] = reading.last_maintenance
        lines = []
        for family, (kind, text) in FAMILIES.items():
            names = (f"{family}_sum", f"{family}_count") if kind == "summary" else (family,)
            lines += [f"# HELP {family} {text}", f"# TYPE {family} {kind}"]
            lines += [
                f"{name}{_labelled(labels)} {value:.15g}"
                for (name, labels), value in sorted(values.items())
                if name in names
            ]
        return "\n".join(lines) + "\n"


def _labelled(labels: Labels) -> str:
    """The labels as text; every value is a covered name, `other` or a word of the code, so nothing needs escaping."""
    return "{" + ",".join(f'{key}="{value}"' for key, value in labels) + "}" if labels else ""
