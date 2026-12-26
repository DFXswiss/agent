"""The GitHub consumption of one credential by caller, endpoint and task, per hour (ADR-1914 addendum).

The owner's addition of 2026-12-21: the capacity view also shows where the requests of a credential go - by endpoint,
by caller (an operation type, `keeper`, `outcomes`, `auto_merge`, `auto_merge_attempt`, `ci`, `other`) and by task -,
the share of background work, and what the response cache already saved.

**The source**: the executors' reports (folded by `store.fold`) and the hub's own requests (`store.record_hub`, their
callers named `hub.<job>`, `agent_hub.github_calls.kind_of`), kept per identity, resource and hour in
`hub.github_call_hour` (requests by type, endpoint and outcome) and `hub.github_task_hour` (counted requests per task);
the lanes of `hub.github_budget_hour` give the share of background work.

**One hour** (`Hour`) and the whole window (`Breakdown.total`):

- `outcomes`: the requests per outcome - `counted` asked GitHub and cost the quota; `not_modified` asked GitHub with
  a kept answer's ETag (GitHub's `304` does not count against the quota); `cached`, `fresh`, `coalesced` and `batched`
  were answered without asking GitHub at all. `saved` is every outcome but `counted`, `saved_share` its share of all.
- `endpoints` and `callers`: the `top` largest by counted requests, each with its counted and all requests.
- `tasks`: the `top` tasks by counted requests; `untasked`: the counted requests no task named (background work, the
  CI controller, a session the hub does not know).
- `background_share`: the counted requests of the lane `background` over all counted ones (`hub.github_budget_hour`:
  the executors' and the hub's own clients' - `hub_meter`, ADR-1914 section 2a -, which never use `background`). The
  endpoints and callers name the requests of both, the tasks the executors' only: the hub's count as `untasked`.

Every statement reads one identity, resource and window and ranks in the database (`row_number`), so the answer holds
at most `top` rows per list and hour (ADR-1191); the call rows of the window are read once (`CALL_ROWS`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_hub.github_budgets import capacity

OUTCOMES = ("counted", "not_modified", "cached", "fresh", "coalesced", "batched")
DEFAULT_HOURS = 24
MAX_HOURS = 24
"""The breakdown covers at most a day: over 168 hours at 300 labels an hour (50,000 rows) the first, cold read of
the outcomes took 271 ms on a work VM (ADR-1191); the week's trend is the capacity view's (`capacity.MAX_HOURS`)."""
DEFAULT_TOP = 10
MAX_TOP = 25

_RANGE = "identity = %(identity)s AND resource = %(resource)s AND hour >= %(start)s AND hour <= %(end)s"

BY_OUTCOME = 3
"""`GROUPING(hour, outcome, endpoint, kind)` of the set `(hour, outcome)`: the requests per hour and outcome."""
BY_ENDPOINT = 5
"""... of the set `(hour, endpoint)`: the endpoints of each hour."""
BY_CALLER = 6
"""... of the set `(hour, kind)`: the callers of each hour."""
ENDPOINT_WINDOW = 13
"""... of the set `(endpoint)`: the endpoints of the whole window."""
CALLER_WINDOW = 14
"""... of the set `(kind)`: the callers of the whole window."""
CALL_ROWS = (
    "SELECT grouped, hour, outcome, endpoint, kind, counted, total FROM (SELECT grouped, hour, outcome, endpoint, kind,"
    " counted, total, row_number() OVER (PARTITION BY grouped, hour ORDER BY counted DESC, total DESC, endpoint, kind)"
    " AS rank FROM (SELECT GROUPING(hour, outcome, endpoint, kind) AS grouped, hour, outcome, endpoint, kind,"
    " coalesce(sum(calls) FILTER (WHERE outcome = 'counted'), 0) AS counted, sum(calls) AS total"
    f" FROM hub.github_call_hour WHERE {_RANGE}"
    " GROUP BY GROUPING SETS ((hour, outcome), (hour, endpoint), (hour, kind), (endpoint), (kind))) sets) ranked"
    f" WHERE grouped = {BY_OUTCOME} OR rank <= %(top)s ORDER BY grouped, hour, rank"
)
"""Every figure of `hub.github_call_hour` the breakdown shows, from one read of the window's rows (V63, ADR-1191): the
requests per hour and outcome, and the `top` endpoints and callers by counted requests per hour and over the whole
window, ranked in the database. Each set is told by its `GROUPING` (`BY_OUTCOME` to `CALLER_WINDOW`); a set's rows
come in the order of their hour and rank. Until V63's repair five statements each read the same rows: at 4,320,000
rows (20 budgets, 300 labels in each of 720 hours) each took 9 ms of a request, and the request 116 ms on CI."""
TASK_ROWS = (
    "SELECT hour, task_id::text, calls FROM (SELECT hour, task_id, calls, row_number() OVER (PARTITION BY hour ORDER BY"
    f" calls DESC, task_id) AS rank FROM hub.github_task_hour WHERE {_RANGE}) ranked WHERE rank <= %(top)s"
    " ORDER BY hour, rank"
)
TASK_SUMS = f"SELECT hour, sum(calls) FROM hub.github_task_hour WHERE {_RANGE} GROUP BY hour"
TASK_TOTAL = (
    f"SELECT task_id::text, sum(calls) AS calls FROM hub.github_task_hour WHERE {_RANGE} GROUP BY task_id"
    " ORDER BY calls DESC, task_id LIMIT %(top)s"
)
LANE_ROWS = (
    "SELECT hour, counted_write + counted_read + counted_background, counted_background FROM hub.github_budget_hour"
    f" WHERE {_RANGE} ORDER BY hour"
)


@dataclass(frozen=True)
class Ranked:
    """One endpoint or caller with its counted and all requests."""

    name: str
    counted: int
    total: int


@dataclass
class Part:
    """The breakdown of one hour or of the whole window (module docstring)."""

    outcomes: dict[str, int] = field(default_factory=lambda: dict.fromkeys(OUTCOMES, 0))
    endpoints: list[Ranked] = field(default_factory=list)
    callers: list[Ranked] = field(default_factory=list)
    tasks: list[tuple[str, int]] = field(default_factory=list)
    tasked: int = 0
    counted_lanes: int = 0
    background: int = 0

    @property
    def saved(self) -> int:
        return sum(count for outcome, count in self.outcomes.items() if outcome != "counted")

    @property
    def saved_share(self) -> float:
        return capacity.share(self.saved, sum(self.outcomes.values()))

    @property
    def untasked(self) -> int:
        return max(self.outcomes["counted"] - self.tasked, 0)

    @property
    def background_share(self) -> float:
        return capacity.share(self.background, self.counted_lanes)


@dataclass(frozen=True)
class Breakdown:
    """The hours of one identity and resource, oldest first, and the whole window."""

    identity: str
    resource: str
    hours: list[tuple[datetime, Part]]
    total: Part


def read(connection: Any, identity: str, resource: str, *, now: datetime, hours: int, top: int) -> Breakdown:
    """The breakdown of `identity` and `resource` for the last `hours` hours, the current one included (module
    docstring)."""
    end = now.replace(minute=0, second=0, microsecond=0)
    params = {
        "identity": identity,
        "resource": resource,
        "start": end - timedelta(hours=hours - 1),
        "end": end,
        "top": top,
    }
    parts: dict[datetime, Part] = {}

    def part(hour: datetime) -> Part:
        return parts.setdefault(hour, Part())

    total = Part()
    for grouped, hour, outcome, endpoint, kind, counted, sum_all in connection.execute(CALL_ROWS, params).fetchall():
        if grouped == BY_OUTCOME:
            part(hour).outcomes[str(outcome)] = int(sum_all)
            total.outcomes[str(outcome)] += int(sum_all)
        elif grouped == BY_ENDPOINT:
            part(hour).endpoints.append(Ranked(str(endpoint), int(counted), int(sum_all)))
        elif grouped == BY_CALLER:
            part(hour).callers.append(Ranked(str(kind), int(counted), int(sum_all)))
        elif grouped == ENDPOINT_WINDOW:
            total.endpoints.append(Ranked(str(endpoint), int(counted), int(sum_all)))
        else:  # CALLER_WINDOW, the last set
            total.callers.append(Ranked(str(kind), int(counted), int(sum_all)))
    for hour, task, calls in connection.execute(TASK_ROWS, params).fetchall():
        part(hour).tasks.append((str(task), int(calls)))
    for hour, calls in connection.execute(TASK_SUMS, params).fetchall():
        part(hour).tasked = int(calls)
        total.tasked += int(calls)
    for hour, counted, background in connection.execute(LANE_ROWS, params).fetchall():
        part(hour).counted_lanes, part(hour).background = int(counted), int(background)
        total.counted_lanes += int(counted)
        total.background += int(background)
    total.tasks = [(str(task), int(calls)) for task, calls in connection.execute(TASK_TOTAL, params).fetchall()]
    return Breakdown(identity, resource, sorted(parts.items(), key=lambda entry: entry[0]), total)
