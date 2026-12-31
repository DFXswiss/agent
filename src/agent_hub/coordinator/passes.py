"""How long the passes of the coordinator's decisions take (ADR-3487 amendment "The step runs in a job of its own").

`coordinator.sweep` decides the tasks in the mode, at most `jobs.SWEEP_LIMIT` a pass, a minute after its last pass, and
`coordinator.step` the ones an event noted. These figures show whether a pass stays below a minute, and what it decided:

- `agent_hub_coordinator_pass_seconds`: a histogram of the time of each pass, by `job`; one bucket ends at 60 seconds.
- `agent_hub_coordinator_pass_tasks_total`: the decisions of a task the passes completed, by `job`; not one that failed,
  nor one of a task whose row another transaction held.
- `agent_hub_coordinator_pass_pulls_total`: the pull requests whose facts they read for it, by `job`.

A pass that tried no task is not counted. Each counted pass also writes one line to the hub's log. The counts stand in
the memory of the hub process since its start; the job `storage.textfile` writes them every minute. They decide nothing.
"""

from __future__ import annotations

import logging
import threading

from agent_hub.pulls.metrics import Histogram

from . import noted

LOG = logging.getLogger("agent_hub.coordinator")
SWEEP = "coordinator.sweep"
NAMES = (SWEEP, noted.JOB)
"""The jobs whose passes are counted."""
SECONDS_NAME = "agent_hub_coordinator_pass_seconds"
TOTALS = {
    "agent_hub_coordinator_pass_tasks_total": "Decisions of a task the passes of the coordinator completed, by job.",
    "agent_hub_coordinator_pass_pulls_total": "Pull requests whose facts these passes read, by job.",
}
BUCKETS = (0.1, 0.5, 1.0, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0)


class Passes:
    """The figures of the hub process (module docstring); safe for the jobs that count and the one that writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seconds = Histogram(
            SECONDS_NAME, BUCKETS, NAMES, label="job", about="Duration of a pass of the coordinator, by job."
        )
        self._totals = {name: dict.fromkeys(NAMES, 0) for name in TOTALS}

    def ended(self, job: str, seconds: float, *, tried: int, tasks: int, pulls: int) -> None:
        """One pass of `job` ended after `seconds`: it `tried` so many tasks and completed the decision of `tasks` of
        them; one that tried none counts for nothing."""
        if not tried:
            return
        self._seconds.observe(job, seconds)
        with self._lock:
            for name, count in zip(TOTALS, (tasks, pulls), strict=True):
                self._totals[name][job] += count
        LOG.info("%s pass seconds=%.3f tasks=%d pulls=%d", job, seconds, tasks, pulls)

    def lines(self) -> list[str]:
        """The histogram and the counters in the Prometheus text format, from zero on."""
        lines = self._seconds.lines()
        with self._lock:
            for name, about in TOTALS.items():
                lines += [f"# HELP {name} {about}", f"# TYPE {name} counter"]
                lines += [f'{name}{{job="{job}"}} {count}' for job, count in self._totals[name].items()]
        return lines


PASSES = Passes()
"""The figures of the hub process (`Passes`)."""
