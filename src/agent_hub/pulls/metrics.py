"""The histogram `agent_hub_pulls_read_seconds` (ADR-1137 section 7): the duration of each read of the core pulls.

Every route of `agent_hub.pulls.routes` observes the time of its statement (with the right's check and the transaction
around it) under its label `route` (`summary`, `pulls`, `pull`, `changes`, and `ignores` for the caller's ignore list of
ADR-1035 amendment 1; `open_counts`, `open_list` and `overview` for the open pull request overview of ADR-1516,
`open_history` for its history, `open_all` for the list of every open pull request of its section 10 and `states` for
the stored state of every open pull request (`agent_hub.pulls.states`); `records` and `findings` for the record
routes of `agent_hub.records.routes`, switch `pull_records`, and `repairs` for the open assignments of ignored entries
there, ADR-2778; `github` and `github_entries` for a GitHub owner's page, ADR-2895; `notes` for the notes of a pull
request, ADR-2925).
The histogram lives in the hub process, like the counters of a Prometheus client: cumulative since the start, per
bucket, with `_sum` and `_count`. The job `storage.textfile` writes it into `agent_hub.prom` every minute
(`agent_hub.storage.textfile.render`), and the alert rule `agent-hub-pulls-read-slow` fires while the p95 of a route
stays above the default maximum. The counter `agent_hub_pulls_read_failures_total{code}` (`Failures`, ADR-1316 P5)
counts the reader's failed reads."""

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
    "states",
    "records",
    "findings",
    "repairs",
    "github",
    "github_entries",
    "notes",
)
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)
"""Upper bounds in seconds; 0.5 is the default maximum the alert compares with."""


class Histogram:
    """A cumulative histogram per route (module docstring), or per value of another `label`, described by `about`;
    thread-safe."""

    def __init__(
        self,
        name: str = NAME,
        buckets: Sequence[float] = BUCKETS,
        routes: Sequence[str] = ROUTES,
        *,
        label: str = "route",
        about: str = "Duration of a read of the core pull requests (ADR-1137), by route.",
    ) -> None:
        if list(buckets) != sorted(set(buckets)) or not buckets:
            raise ValueError("the buckets are distinct and ascending")
        self.name = name
        self.label = label
        self.about = about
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
            f"# HELP {self.name} {self.about}",
            f"# TYPE {self.name} histogram",
        ]
        with self._lock:
            for route in self.routes:
                total = 0
                for bound, count in zip((*self.buckets, math.inf), self._counts[route], strict=True):
                    total += count
                    label = "+Inf" if bound == math.inf else repr(bound)
                    lines.append(f'{self.name}_bucket{{{self.label}="{route}",le="{label}"}} {total}')
                lines.append(f'{self.name}_sum{{{self.label}="{route}"}} {round(self._sums[route], 6)}')
                lines.append(f'{self.name}_count{{{self.label}="{route}"}} {total}')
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

FACTS_WAITING = "agent_hub_pull_facts_waiting"
FACTS_WAIT = "agent_hub_pull_facts_wait_seconds"
FACTS_LAG = "agent_hub_pull_facts_lag_seconds"
FACTS_LATE = "agent_hub_pull_facts_late_total"
FACTS_FAILING = "agent_hub_pull_facts_failing"
FACTS_DEFERRED = "agent_hub_pull_facts_deferred_total"
FACTS_JOBS = ("pulls.read", "pulls.ready")
"""The jobs that build the facts (`buildhours.READ`, `buildhours.READY`), the values of the label `job`."""
LAG_BUCKETS = (5.0, 15.0, 30.0, 60.0, 120.0, 300.0, 900.0, 3600.0)
"""Upper bounds in seconds of the lag of a build after its change; 120 is the bound of `hubfacts.LATE_S`."""


class Facts:
    """The lag of the hub's facts of auto-merge after a change of their head (`agent_hub.automerge.hubfacts`, incident
    of 2026-12-24): the gauges `agent_hub_pull_facts_waiting` (open heads whose kept facts are older than their newest
    change, or than `hubfacts.AGED_WAIT_S` without one) and `agent_hub_pull_facts_wait_seconds` (how long the oldest of
    them waits, aged facts since that age, so more than 120 is more than `hubfacts.BOUND_S`, but not before the pull
    request became due), as the reader last measured them (`hubfacts.look`, every `hubfacts.WAITING_EVERY_S`), and
    `agent_hub_pull_facts_failing` (open heads whose last build failed with nothing changed since, which wait for no
    change and are measured apart, Reviews 1 and 2 of #2576); the histogram `agent_hub_pull_facts_lag_seconds` of the
    lag of each build of a change when its facts were kept (`hubfacts._lagged`, Review 2 of #2617: before, when it was
    taken, without the time of the build), and the counter `agent_hub_pull_facts_late_total` of those kept later than
    `hubfacts.LATE_S`. Where a build waited on purpose while only checks changed (`agent_hub.automerge.pendingwait`),
    the wait and the lag count from the end of that wait, and the counter `agent_hub_pull_facts_deferred_total{job}`
    counts how often a job took a pull request and left it to wait. Cumulative since the start of the hub process where
    it counts, written by the job `storage.textfile`; the alert rule `agent-hub-pull-facts-late` fires on the wait.
    Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting = 0
        self._wait = 0.0
        self._failing = 0
        self._counts = [0] * (len(LAG_BUCKETS) + 1)
        self._sum = 0.0
        self._late = 0
        self._deferred = dict.fromkeys(FACTS_JOBS, 0)

    def waiting(self, count: int, oldest_s: float, *, failing: int = 0) -> None:
        """The reader's last measurement of what waits, and of the failing builds."""
        with self._lock:
            self._waiting, self._wait, self._failing = max(0, count), max(0.0, oldest_s), max(0, failing)

    def taken(self, lag_s: float, *, late: bool) -> None:
        """The facts of one build of a change kept `lag_s` after the change."""
        slot = next((index for index, bound in enumerate(LAG_BUCKETS) if lag_s <= bound), len(LAG_BUCKETS))
        with self._lock:
            self._counts[slot] += 1
            self._sum += max(0.0, lag_s)
            self._late += int(late)

    def deferred(self, job: str, count: int) -> None:
        """`count` pull requests a call of `job` (`FACTS_JOBS`) took and did not build, because only their checks
        changed (`hubfacts._waited`)."""
        if job not in FACTS_JOBS:
            raise ValueError(f"unknown job {job!r}")
        with self._lock:
            self._deferred[job] += count

    def lines(self) -> list[str]:
        """The gauges, the histogram and the counters in the Prometheus text format, every job also without one yet."""
        with self._lock:
            waiting, wait, counts, total, late = self._waiting, self._wait, list(self._counts), self._sum, self._late
            failing, deferred = self._failing, dict(self._deferred)
        lines = [
            f"# HELP {FACTS_WAITING} Open heads whose facts of auto-merge are older than their newest change or 780 s.",
            f"# TYPE {FACTS_WAITING} gauge",
            f"{FACTS_WAITING} {waiting}",
            f"# HELP {FACTS_WAIT} Seconds the oldest change or aged facts of an open head wait for a build.",
            f"# TYPE {FACTS_WAIT} gauge",
            f"{FACTS_WAIT} {round(wait, 3)}",
            f"# HELP {FACTS_FAILING} Open heads whose last facts build failed, unchanged since.",
            f"# TYPE {FACTS_FAILING} gauge",
            f"{FACTS_FAILING} {failing}",
            f"# HELP {FACTS_LAG} Seconds from a change of an open head to the build of its facts of auto-merge.",
            f"# TYPE {FACTS_LAG} histogram",
        ]
        running = 0
        for bound, count in zip((*LAG_BUCKETS, math.inf), counts, strict=True):
            running += count
            label = "+Inf" if bound == math.inf else repr(bound)
            lines.append(f'{FACTS_LAG}_bucket{{le="{label}"}} {running}')
        lines += [
            f"{FACTS_LAG}_sum {round(total, 3)}",
            f"{FACTS_LAG}_count {running}",
            f"# HELP {FACTS_LATE} Builds of the facts of auto-merge kept more than 120 s after the head changed.",
            f"# TYPE {FACTS_LATE} counter",
            f"{FACTS_LATE} {late}",
            f"# HELP {FACTS_DEFERRED} Pull requests taken and not built yet, as only their running checks changed.",
            f"# TYPE {FACTS_DEFERRED} counter",
            *(f'{FACTS_DEFERRED}{{job="{job}"}} {deferred[job]}' for job in FACTS_JOBS),
        ]
        return lines


FACTS = Facts()
"""The lag of the facts in the hub process (`Facts`)."""
