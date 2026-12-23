"""The figures of the installations' walk and comparison for the hub's textfile (ADR-2032 S5a).

Kept in the hub process, cumulative since its start, no statement and no table, so no figure counts rows that grow
with the data; every series of the fixed grid is written from zero while the switch `github_mirror_refs` is on, none
while it is off (`switch`, set by the job's pass):

- `agent_hub_github_installation_deliveries_total{event,outcome}`: the walked deliveries by event and outcome
  (`walk.OUTCOMES`);
- `agent_hub_github_installation_compared_total{outcome}`: the answers of the installation's read compared, by
  outcome (`compare.OUTCOMES`);
- `agent_hub_github_installation_differences_total{cause}`: the differences that held through the settling time,
  each counted once while it holds (`compare.CAUSES`) - the figure of a clean day;
- `agent_hub_github_installation_differing{cause}`: the differences that hold at the newest comparison of each
  installation, a gauge;
- `agent_hub_github_installation_failures_total{stage}`: a failed `observe` of the read, a delivery the walk could not
  apply (`apply`), a comparison that failed (`compare`).
"""

from __future__ import annotations

import threading
from collections import Counter

from agent_hub.ghinstall import facts

DELIVERIES_NAME = "agent_hub_github_installation_deliveries_total"
COMPARED_NAME = "agent_hub_github_installation_compared_total"
DIFFERENCES_NAME = "agent_hub_github_installation_differences_total"
DIFFERING_NAME = "agent_hub_github_installation_differing"
FAILURES_NAME = "agent_hub_github_installation_failures_total"
WALK_OUTCOMES = ("projected", "unchanged", "skipped", "refused", "failed")
"""The outcomes of a walked delivery (`agent_hub.ghinstall.walk`)."""
COMPARE_OUTCOMES = ("equal", "settling", "differs", "seeded", "capped", "other_app")
"""The outcomes of a compared answer (`agent_hub.ghinstall.compare`)."""
CAUSES = ("missing", "extra", "name", "deleted")
"""The causes of a difference (`agent_hub.ghinstall.compare`)."""
STAGES = ("observe", "apply", "compare")


class Figures:
    """The counters of the module docstring."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.on = False
        self._deliveries = Counter[tuple[str, str]]()
        self._compared = Counter[str]()
        self._differences = Counter[str]()
        self._differing: dict[tuple[int, int], Counter[str]] = {}
        self._failures = Counter[str]()

    def switch(self, on: bool) -> None:
        with self._lock:
            self.on = on

    def walked(self, event: str, outcome: str) -> None:
        with self._lock:
            self._deliveries[event if event in facts.EVENTS else "other", outcome] += 1

    def compared(self, key: tuple[int, int], outcome: str, new: Counter[str], holding: Counter[str]) -> None:
        """One compared answer: its outcome, the differences it counts for the first time and those that hold now."""
        with self._lock:
            self._compared[outcome] += 1
            self._differences.update(new)
            self._differing[key] = Counter(holding)

    def failed(self, stage: str) -> None:
        with self._lock:
            self._failures[stage] += 1

    def lines(self, observe_failures: int = 0) -> list[str]:
        """The figures in the Prometheus text format, every series of the grid from zero; none while the switch is
        off. `observe_failures` are those of `observed.OBSERVED`."""
        with self._lock:
            if not self.on:
                return []
            deliveries, compared = dict(self._deliveries), dict(self._compared)
            differences, failures = dict(self._differences), dict(self._failures)
            differing = Counter[str]()
            for held in self._differing.values():
                differing.update(held)
        failures["observe"] = failures.get("observe", 0) + observe_failures
        events = (*facts.EVENTS, "other")
        return [
            f"# HELP {DELIVERIES_NAME} Stored deliveries of an App's installations the walk took, by event and outcome"
            " (ADR-2032 S5a).",
            f"# TYPE {DELIVERIES_NAME} counter",
            *(
                f'{DELIVERIES_NAME}{{event="{event}",outcome="{outcome}"}} {deliveries.get((event, outcome), 0)}'
                for event in events
                for outcome in WALK_OUTCOMES
            ),
            f"# HELP {COMPARED_NAME} Answers of the installation's read compared with the mirror, by outcome"
            " (ADR-2032 S5a).",
            f"# TYPE {COMPARED_NAME} counter",
            *(f'{COMPARED_NAME}{{outcome="{outcome}"}} {compared.get(outcome, 0)}' for outcome in COMPARE_OUTCOMES),
            f"# HELP {DIFFERENCES_NAME} Differences of the mirror's installation repositories from the installation's"
            " read that held through the settling time, by cause (ADR-2032 S5a).",
            f"# TYPE {DIFFERENCES_NAME} counter",
            *(f'{DIFFERENCES_NAME}{{cause="{cause}"}} {differences.get(cause, 0)}' for cause in CAUSES),
            f"# HELP {DIFFERING_NAME} Differences that hold at the newest comparison of each installation, by cause"
            " (ADR-2032 S5a).",
            f"# TYPE {DIFFERING_NAME} gauge",
            *(f'{DIFFERING_NAME}{{cause="{cause}"}} {differing.get(cause, 0)}' for cause in CAUSES),
            f"# HELP {FAILURES_NAME} Failures of the installations' walk and comparison, by stage; none reached the"
            " read or a request (ADR-2032 S5a).",
            f"# TYPE {FAILURES_NAME} counter",
            *(f'{FAILURES_NAME}{{stage="{stage}"}} {failures.get(stage, 0)}' for stage in STAGES),
        ]


FIGURES = Figures()
"""The one set of figures of the hub process."""
