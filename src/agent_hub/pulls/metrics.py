"""The histogram `agent_hub_pulls_read_seconds` (ADR-1137 section 7): the duration of each read of the core pulls.

Every route of `agent_hub.pulls.routes` observes the time of its statement (with the right's check and the transaction
around it) under its label `route` (`summary`, `pulls`, `pull`, `changes`, and `ignores` for the caller's ignore list of
ADR-1035 amendment 1; `open_counts`, `open_list` and `overview` for the open pull request overview of ADR-1516,
`open_history` for its history, and `open_all` for the list of every open pull request of its section 10; `records`
and `findings` for the record routes of `agent_hub.records.routes`, switch `pull_records`). The
histogram lives in the hub process, like the counters of a Prometheus client: cumulative since the start, per bucket,
with `_sum` and `_count`. The job `storage.textfile` writes it into `agent_hub.prom` every minute
(`agent_hub.storage.textfile.render`), and the alert rule `agent-hub-pulls-read-slow` fires while the p95 of a route
stays above 100 ms. The counter `agent_hub_pulls_read_failures_total{code}` (`Failures`, ADR-1316 P5) counts the
reader's failed reads."""

from __future__ import annotations

import math
import threading
from collections.abc import Sequence

NAME = "agent_hub_pulls_read_seconds"
ROUTES = (
    "summary",
    "pulls",
    "pull",
    "changes",
    "ignores",
    "open_counts",
    "open_list",
    "overview",
    "open_history",
    "open_all",
    "records",
    "findings",
)
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)
"""Upper bounds in seconds; 0.1 is the bound of ADR-1137 section 7."""


class Histogram:
    """A cumulative histogram per route (module docstring); thread-safe."""

    def __init__(self, name: str = NAME, buckets: Sequence[float] = BUCKETS, routes: Sequence[str] = ROUTES) -> None:
        if list(buckets) != sorted(set(buckets)) or not buckets:
            raise ValueError("the buckets are distinct and ascending")
        self.name = name
        self.buckets = tuple(buckets)
        self.routes = tuple(routes)
        self._lock = threading.Lock()
        self._counts = {route: [0] * (len(self.buckets) + 1) for route in self.routes}
        self._sums = dict.fromkeys(self.routes, 0.0)

    def observe(self, route: str, seconds: float) -> None:
        """Count one read of `route` that took `seconds`."""
        if route not in self._counts:
            raise ValueError(f"unknown route {route!r}")
        slot = next((index for index, bound in enumerate(self.buckets) if seconds <= bound), len(self.buckets))
        with self._lock:
            self._counts[route][slot] += 1
            self._sums[route] += max(0.0, seconds)

    def lines(self) -> list[str]:
        """The histogram in the Prometheus text format: every route, also one without a read yet."""
        lines = [
            f"# HELP {self.name} Duration of a read of the core pull requests (ADR-1137), by route.",
            f"# TYPE {self.name} histogram",
        ]
        with self._lock:
            for route in self.routes:
                total = 0
                for bound, count in zip((*self.buckets, math.inf), self._counts[route], strict=True):
                    total += count
                    label = "+Inf" if bound == math.inf else repr(bound)
                    lines.append(f'{self.name}_bucket{{route="{route}",le="{label}"}} {total}')
                lines.append(f'{self.name}_sum{{route="{route}"}} {round(self._sums[route], 6)}')
                lines.append(f'{self.name}_count{{route="{route}"}} {total}')
        return lines


READ_SECONDS = Histogram()
"""The histogram of the hub process (module docstring)."""

FAILURES_NAME = "agent_hub_pulls_read_failures_total"
FAILURE_CODES = (
    "unauthorized",
    "forbidden",
    "not_found",
    "rate_limited",
    "unavailable",
    "timeout",
    "unreachable",
    "invalid_answer",
    "refused",
)
"""The codes of a failed read of the reader (`agent_hub.pulls.store.FAILURES`, the same closed list)."""


class Failures:
    """The counter `agent_hub_pulls_read_failures_total{code}` (ADR-1316 P5): every read of the hub's pull reader
    GitHub refused or that did not reach it, by the App client's code, counted when the reader records it
    (`agent_hub.pulls.reader`); cumulative since the start of the hub process, written by the job `storage.textfile`,
    and the alert rule `agent-hub-pulls-read-failing` fires while failures keep coming. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counts = dict.fromkeys(FAILURE_CODES, 0)

    def count(self, code: str) -> None:
        """Count one failed read; a code outside `FAILURE_CODES` counts as `invalid_answer`, as the reader records
        it."""
        with self._lock:
            self._counts[code if code in self._counts else "invalid_answer"] += 1

    def lines(self) -> list[str]:
        """The counter in the Prometheus text format: every code, also one without a failure yet."""
        with self._lock:
            counts = dict(self._counts)
        return [
            f"# HELP {FAILURES_NAME} Failed reads of the hub's pull reader (ADR-1316 P5), by code.",
            f"# TYPE {FAILURES_NAME} counter",
            *(f'{FAILURES_NAME}{{code="{code}"}} {counts[code]}' for code in FAILURE_CODES),
        ]


READ_FAILURES = Failures()
"""The counter of the hub process (`Failures`)."""
