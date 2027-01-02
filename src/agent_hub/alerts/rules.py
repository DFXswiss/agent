"""The catalogue of the platform's alert rules and what each one measures (ADR-4754, 08-monitoring.md section 5).

`RULES` names every rule of `deploy/monitoring/alerting/agent-platform.yaml` and `ci-queue.yaml` with the same
identifier, title, severity, component, threshold and `for` (a test compares them, so the two cannot drift). A rule has
either a `measure`, which gives the value of each of its series from what the hub holds (`Inputs`), or the reason
`missing`: the hub holds nothing that means the same, so the rule is shown as `no_data` and never as in order.

A `measure` raises `NoData` when its input is absent or too old. A series of a metric that names only what is wrong
(`agent_hub_device_start_failures`) is absent while all is well: there only the missing metric is `no_data`.

| Reason | Meaning |
|---|---|
| `device_only` | only the runner's own file on the device carries the value |
| `device_similar` | the hub holds a figure close to it, with another meaning |
| `device_first_only` | the hub is told of the first failure only and never that it is over |
| `device_sync_stopped` | the device that has it no longer sends its samples to the hub |
| `ci_controller` | only the CI controller's own file carries the value |
| `figures_old` | the hub's own figures, or those of its mirror process the rule needs, are older than two minutes |
| `no_series` | the hub measures nothing for the rule now |
| `no_history` | the hub does not hold the past values yet that the rule compares with |
| `more_series` | more series are not in order than the hub lists one by one |
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from agent_hub.alerts.figures import Figures, Labels, Samples, Series, grouped, increase, labels_of, quantile
from agent_hub.http import maximum

Severity = Literal["critical", "warning"]
Operator = Literal["gt", "lt"]
PLATFORM = "agent-platform"
CI = "ci"
MINUTE = 60
HOUR = 3600
DAY = 86_400

DEVICE_ONLY = "device_only"
DEVICE_SIMILAR = "device_similar"
DEVICE_FIRST_ONLY = "device_first_only"
DEVICE_SYNC_STOPPED = "device_sync_stopped"
CI_CONTROLLER = "ci_controller"
FIGURES_OLD = "figures_old"
NO_SERIES = "no_series"
NO_HISTORY = "no_history"
MORE_SERIES = "more_series"
REASONS = (
    DEVICE_ONLY,
    DEVICE_SIMILAR,
    DEVICE_FIRST_ONLY,
    DEVICE_SYNC_STOPPED,
    CI_CONTROLLER,
    FIGURES_OLD,
    NO_SERIES,
    NO_HISTORY,
    MORE_SERIES,
)


class NoData(Exception):
    """The hub does not hold the input of a rule now; `reason` is one of `REASONS`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Devices:
    """What the devices reported: each active platform device with since when its connection is lost (None while it
    stands), each device with a fresh sample and its VMs set aside, each fresh VM (device, VM, kind) with whether its
    memory raised an alarm, and each device whose fresh sample measured the remains of ended test runs with their
    number."""

    connected: Mapping[str, datetime | None] = field(default_factory=dict)
    set_aside: Mapping[str, int] = field(default_factory=dict)
    memory: Mapping[tuple[str, str, str], bool] = field(default_factory=dict)
    run_remains: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Inputs:
    """All a pass measured: the hub's figures (None: none fresh), the kept values per kept metric, the devices."""

    figures: Figures | None
    past: Mapping[str, Mapping[Labels, Samples]]
    devices: Devices

    def now(self) -> Figures:
        """The hub's fresh figures."""
        if self.figures is None:
            raise NoData(FIGURES_OLD)
        return self.figures


Measure = Callable[[Inputs], Series]


@dataclass(frozen=True)
class Rule:
    """One rule: it is violated by a series whose value is above (`gt`) or below (`lt`) `threshold`, and fires once that
    has lasted `for_seconds`. Exactly one of `measure` and `missing` is set."""

    id: str
    title: str
    severity: Severity
    component: str
    operator: Operator
    threshold: float
    for_seconds: int
    measure: Measure | None = None
    missing: str | None = None

    def violated(self, value: float) -> bool:
        """`value` is on the wrong side of the threshold."""
        return value > self.threshold if self.operator == "gt" else value < self.threshold


# --- kept values -----------------------------------------------------------------------------------------------------

OVER_KEPT = 200
"""At most so many routes or statements over their maximum are kept per pass, the longest first."""
REQUEST_OWNER = re.compile(r"(GET|HEAD|POST|PUT|DELETE|OTHER) .+")
REFUSED = ("refused", "unauthorized", "forbidden", "rate_limited", "server_error")
FAILED = ("no_answer", "unrecorded", "not_sent", "error")
LOST = ("expired", "import")
PERSON_LANES = ("write", "read", "operation")

BUCKETS = "agent_hub_pulls_read_seconds_bucket"
READ_FAILURES = "agent_hub_pulls_read_failures_total"
DATABASE = "agent_hub_database_bytes"
DELIVERY_BYTES = "agent_hub_github_delivery_bytes_total"
GAPS_CLOSED = "agent_hub_github_delivery_gaps_closed_total"
REDELIVERIES = "agent_hub_github_redeliveries_total"
QUOTA_WAITS = "agent_hub_github_quota_waits_total"
HANDOFFS = "agent_hub_github_handoff_failures_total"
REQUESTS = "agent_hub_request_duration_seconds_max"
STATEMENTS = "agent_hub_statement_duration_seconds_max"
REQUEST_LIMITS = "agent_hub_request_limit_seconds"
STATEMENT_LIMITS = "agent_hub_statement_limit_seconds"
"""The maximum the hub judges each of those series by (`agent_hub.http.timing`), with the labels of its duration."""
FREE = "agent_hub_data_volume_free_bytes"
USED = "agent_hub_data_volume_used_ratio"
PER_TASK = "agent_hub_database_bytes_per_active_task"
FACTS_WAIT = "agent_hub_pull_facts_wait_seconds"
UNHEALTHY = "agent_hub_github_hook_unhealthy"
START_FAILURES = "agent_hub_device_start_failures"
PROMPT_WAIT = "agent_hub_device_prompt_wait_seconds"
START_UNDECIDED = "agent_hub_start_undecided_seconds"
START_MEASURED_AGE = "agent_hub_start_measured_age_seconds"
ACCESS_STILL = "agent_hub_access_pending_still_seconds"
OPERATIONS_WAITING = "agent_hub_device_operations_waiting"
UNCLEAN = "agent_hub_unclean_starts"
BUDGET_LIMIT = "agent_hub_github_budget_limit"
BUDGET_LEFT = "agent_hub_github_budget_remaining"
BUDGET_RESET = "agent_hub_github_budget_reset_timestamp_seconds"
EVENTS_MISSING = "agent_hub_github_app_events_missing"
SILENT = "agent_hub_github_hook_silent_seconds"
STATEMENT_INFO = "agent_hub_statement_info"
MIRROR_LAG = "agent_hub_github_mirror_lag_seconds"
MIRROR_REBUILD = "agent_hub_github_mirror_rebuild"
MIRROR_DUTY = "agent_hub_mirror_duty"
RECONCILED_AGE = "agent_hub_github_reconciled_age_seconds"
REPORT_AGE = "agent_hub_github_budget_report_age_seconds"
STANDSTILL = "agent_hub_coordinator_standstill"
SPLIT = frozenset({READ_FAILURES, GAPS_CLOSED, REDELIVERIES})
"""The counters the hub and the mirror process (ADR-4716) each keep a part of: a rule needs both parts."""
WANTED = frozenset(
    {
        MIRROR_LAG,
        MIRROR_REBUILD,
        MIRROR_DUTY,
        RECONCILED_AGE,
        REPORT_AGE,
        BUCKETS,
        READ_FAILURES,
        DATABASE,
        DELIVERY_BYTES,
        GAPS_CLOSED,
        REDELIVERIES,
        QUOTA_WAITS,
        HANDOFFS,
        REQUESTS,
        STATEMENTS,
        REQUEST_LIMITS,
        STATEMENT_LIMITS,
        FREE,
        USED,
        PER_TASK,
        FACTS_WAIT,
        UNHEALTHY,
        START_FAILURES,
        PROMPT_WAIT,
        START_UNDECIDED,
        START_MEASURED_AGE,
        ACCESS_STILL,
        OPERATIONS_WAITING,
        UNCLEAN,
        BUDGET_LIMIT,
        BUDGET_LEFT,
        BUDGET_RESET,
        EVENTS_MISSING,
        SILENT,
        STATEMENT_INFO,
        STANDSTILL,
    }
)
"""The sample names of `agent_hub.prom` the rules read."""


def _with(series: Series, name: str, values: Sequence[str]) -> dict[Labels, float]:
    return {labels: value for labels, value in series.items() if dict(labels).get(name) in values}


def _over(durations: Series, maxima: Series) -> dict[Labels, float]:
    """The durations above the maximum of their own series, the `OVER_KEPT` longest; a series without a maximum has
    none to be above."""
    found = sorted(
        (item for item in durations.items() if item[0] in maxima and item[1] > maxima[item[0]]),
        key=lambda item: (-item[1], item[0]),
    )
    return dict(found[:OVER_KEPT])


def _requests(series: Series) -> dict[Labels, float]:
    """The statements of requests (the owner is a route, not a job)."""
    return {labels: value for labels, value in series.items() if REQUEST_OWNER.fullmatch(dict(labels)["owner"])}


@dataclass(frozen=True)
class Kept:
    """The values of a metric a rule compares over time: which are kept of each measurement, and for how long.

    `over` names the metric of the durations and that of their maxima for a metric that is one of the two: of each
    measurement only the series whose duration is above its maximum are kept (`_over`), the duration and the maximum
    alike, and `pick` chooses among the durations first."""

    metric: str
    seconds: int
    pick: Callable[[Series], dict[Labels, float]] = dict
    over: tuple[str, str] | None = None

    def values(self, figures: Figures) -> dict[Labels, float]:
        """What is kept of the measurement `figures`."""
        own = figures.of(self.metric)
        if self.over is None:
            return self.pick(own)
        durations, maxima = self.over
        return {labels: own[labels] for labels in _over(self.pick(figures.of(durations)), figures.of(maxima))}


REQUESTS_OVER = (REQUESTS, REQUEST_LIMITS)
STATEMENTS_OVER = (STATEMENTS, STATEMENT_LIMITS)


LOOKBACK = 5 * MINUTE
"""How old the value may be that stands for a moment in the past."""
KEPT = (
    Kept(BUCKETS, 10 * MINUTE),
    Kept(READ_FAILURES, 15 * MINUTE),
    Kept(DATABASE, DAY + LOOKBACK),
    Kept(DELIVERY_BYTES, 6 * HOUR, lambda series: grouped(series, (), "sum")),
    Kept(GAPS_CLOSED, HOUR, lambda series: _with(series, "closed_by", LOST)),
    Kept(REDELIVERIES, HOUR, lambda series: _with(series, "outcome", (*REFUSED, *FAILED))),
    Kept(QUOTA_WAITS, 15 * MINUTE),
    Kept(HANDOFFS, 15 * MINUTE),
    Kept(REQUESTS, 15 * MINUTE, over=REQUESTS_OVER),
    Kept(REQUEST_LIMITS, 15 * MINUTE, over=REQUESTS_OVER),
    Kept(STATEMENTS, 15 * MINUTE, _requests, STATEMENTS_OVER),
    Kept(STATEMENT_LIMITS, 15 * MINUTE, _requests, STATEMENTS_OVER),
    Kept(MIRROR_DUTY, DAY, lambda series: _with(series, "holder", ("mirror",))),
)


# --- measures --------------------------------------------------------------------------------------------------------


def _latest(metric: str, by: Sequence[str] = (), *, only: Mapping[str, str] | None = None) -> Measure:
    """The largest current value of `metric` per `by`; a metric without a series is `no_series`."""

    def measure(inputs: Inputs) -> Series:
        wanted = set(labels_of(only or {}))
        found = {labels: value for labels, value in inputs.now().of(metric).items() if wanted <= set(labels)}
        if not found:
            raise NoData(NO_SERIES)
        return grouped(found, by)

    return measure


def _wrong_only(metric: str, by: Sequence[str]) -> Measure:
    """As `_latest` for a metric that has a series only for what is wrong: without one all is well."""

    def measure(inputs: Inputs) -> Series:
        now = inputs.now()
        if metric not in now.named:
            raise NoData(NO_SERIES)
        return grouped(now.of(metric), by)

    return measure


def _grown(
    inputs: Inputs, metric: str, window: int, by: Sequence[str], only: tuple[str, Sequence[str]] | None = None
) -> dict[Labels, float]:
    """The growth of the counter `metric` in the window, summed per `by`."""
    now = inputs.now()
    if metric in now.incomplete:
        raise NoData(FIGURES_OLD)
    measured: Series = now.of(metric)
    past: Mapping[Labels, Samples] = inputs.past.get(metric, {})
    if only is not None:
        measured = _with(measured, *only)
        past = {labels: samples for labels, samples in past.items() if dict(labels).get(only[0]) in only[1]}
    if not measured:
        raise NoData(NO_SERIES)
    found = {}
    for labels, samples in past.items():
        grown = increase(samples, now.at, window)
        if grown is not None:
            found[labels] = grown
    if not found:
        raise NoData(NO_HISTORY)
    return grouped(found, by, "sum")


def _counted(metric: str, window: int, by: Sequence[str], only: tuple[str, Sequence[str]] | None = None) -> Measure:
    return lambda inputs: _grown(inputs, metric, window, by, only)


def _slow_reads(inputs: Inputs) -> Series:
    """The 95th percentile of the reads of the core pull requests in ten minutes per route; a route without a read in
    them has none."""
    routes: dict[Labels, list[tuple[float, float]]] = {}
    for labels, count in _grown(inputs, BUCKETS, 10 * MINUTE, ("route", "le")).items():
        named = dict(labels)
        bound = math.inf if named["le"] == "+Inf" else float(named["le"])
        routes.setdefault(labels_of({"route": named["route"]}), []).append((bound, count))
    found = {route: quantile(0.95, buckets) for route, buckets in routes.items()}
    return {route: value for route, value in found.items() if value is not None}


def _database_growth(inputs: Inputs) -> Series:
    """The size of the database less its size a day before."""
    now = inputs.now()
    size = now.of(DATABASE).get(())
    if size is None:
        raise NoData(NO_SERIES)
    then = now.at - DAY
    before = [value for at, value in inputs.past.get(DATABASE, {}).get((), ()) if then - LOOKBACK < at <= then]
    if not before:
        raise NoData(NO_HISTORY)
    return {(): size - before[-1]}


def _projector_lag(inputs: Inputs) -> Series:
    """The age of the oldest delivery the mirror has not projected; none during a rebuild, whose replay walks old
    deliveries."""
    now = inputs.now()
    lag = now.of(MIRROR_LAG)
    if not lag:
        raise NoData(NO_SERIES)
    at_rest = _with(now.of(MIRROR_REBUILD), "state", ("none",))
    return grouped(lag, ()) if 1 in at_rest.values() else {}


def _mirror_gone(inputs: Inputs) -> Series:
    """1 when a mirror process ran the lane jobs within the last day and none does now, else 0. That none ran is known
    only once a day is kept."""
    now = inputs.now()
    current = _with(now.of(MIRROR_DUTY), "holder", ("mirror",))
    if not current:
        raise NoData(NO_SERIES)
    runs = max(current.values())
    past = [sample for samples in inputs.past.get(MIRROR_DUTY, {}).values() for sample in samples]
    gone = max([runs, *(value for at, value in past if now.at - DAY < at <= now.at)]) - runs
    if not runs and not gone and all(at > now.at - DAY + LOOKBACK for at, _ in past):
        raise NoData(NO_HISTORY)
    return {(): gone}


def _days_left(inputs: Inputs) -> Series:
    """The days the free bytes of the data volume last at the stored deliveries' bytes per day of six hours."""
    free = inputs.now().of(FREE).get(())
    if free is None:
        raise NoData(NO_SERIES)
    grown = _grown(inputs, DELIVERY_BYTES, 6 * HOUR, ())[()]
    return {(): free / max(grown / (6 * HOUR) * DAY, 1)}


def _budget_left(inputs: Inputs) -> Series:
    """The share left of each GitHub budget that ends its window later than in 15 minutes."""
    now = inputs.now()
    limits, resets = now.of(BUDGET_LIMIT), now.of(BUDGET_RESET)
    if not limits:
        raise NoData(NO_SERIES)
    return {
        labels: left / limits[labels]
        for labels, left in now.of(BUDGET_LEFT).items()
        if limits.get(labels) and resets.get(labels, 0) - now.at > 15 * MINUTE
    }


def _window(samples: Samples, end: float) -> list[float]:
    """The values of the 15 minutes up to `end`."""
    return [value for at, value in samples if end - 15 * MINUTE < at <= end]


def _over_maximum(inputs: Inputs, over: tuple[str, str]) -> dict[Labels, float]:
    """The longest duration of 15 minutes of each series where it is above the largest maximum the hub held for that
    series in those 15 minutes: `max_over_time` of the duration above `max_over_time` of `..._limit_seconds`, whose
    value is the duration. So the rule's threshold is 0 and holds no number of a maximum. The maximum of now counts
    as well, also of a series that is within it now."""
    durations, maxima = over
    now = inputs.now()
    if durations not in now.named:
        raise NoData(NO_SERIES)
    current, held = now.of(maxima), inputs.past.get(maxima, {})
    found = {}
    for labels, samples in inputs.past.get(durations, {}).items():
        longest = _window(samples, now.at)
        allowed = [*_window(held.get(labels, ()), now.at), *([current[labels]] if labels in current else [])]
        if longest and allowed and max(longest) > max(allowed):
            found[labels] = max(longest)
    return found


def _requests_over(inputs: Inputs) -> Series:
    """The longest requests per route that are over the maximum of their endpoint."""
    return _over_maximum(inputs, REQUESTS_OVER)


def _statements_over(inputs: Inputs) -> Series:
    """The longest statements of requests that are over their maximum, each with the start of its text."""
    texts = {}
    for labels in inputs.now().of(STATEMENT_INFO):
        named = dict(labels)
        texts[named["statement"]] = named["sql"]
    return {
        labels_of({**dict(labels), "sql": texts[dict(labels)["statement"]]}): value
        for labels, value in _over_maximum(inputs, STATEMENTS_OVER).items()
        if dict(labels)["statement"] in texts
    }


def _connected(inputs: Inputs) -> Series:
    """1 for a platform device whose connection to the hub stands, 0 for one whose does not."""
    if not inputs.devices.connected:
        raise NoData(NO_SERIES)
    return {labels_of({"device": device}): float(lost is None) for device, lost in inputs.devices.connected.items()}


def begins(rule: Rule, inputs: Inputs) -> dict[Labels, datetime]:
    """Since when each violated series of `rule` is violated, where the hub holds that as a fact: for the connections
    alone. Of every other rule it knows only what it measures once a minute."""
    if rule.measure is not _connected:
        return {}
    return {labels_of({"device": device}): lost for device, lost in inputs.devices.connected.items() if lost}


def _set_aside(inputs: Inputs) -> Series:
    """The VMs set aside after a failed restart per device with a fresh sample."""
    if not inputs.devices.set_aside:
        raise NoData(NO_SERIES)
    return {labels_of({"device": device}): float(count) for device, count in inputs.devices.set_aside.items()}


def _run_remains(inputs: Inputs) -> Series:
    """The remains of ended test runs per device whose fresh sample measured them (rule E-112); a device that did not
    report them has no series."""
    if not inputs.devices.run_remains:
        raise NoData(NO_SERIES)
    return {labels_of({"device": device}): float(count) for device, count in inputs.devices.run_remains.items()}


def _short_of_memory(inputs: Inputs) -> Series:
    """1 for a VM whose newest fresh sample raised a memory alarm, 0 for the others."""
    if not inputs.devices.memory:
        raise NoData(NO_SERIES)
    return {
        labels_of({"device": device, "vm": vm, "kind": kind}): float(alarm)
        for (device, vm, kind), alarm in inputs.devices.memory.items()
    }


# --- catalogue -------------------------------------------------------------------------------------------------------


def _runner(  # noqa: PLR0917 - the columns of one line of the catalogue
    name: str,
    title: str,
    severity: Severity,
    operator: Operator,
    threshold: float,
    wait: int,
    source: Measure | str = DEVICE_ONLY,
) -> Rule:
    return _rule(f"agent-runner-{name}", title, severity, PLATFORM, operator, threshold, wait, source)


def _hub(  # noqa: PLR0917 - the columns of one line of the catalogue
    name: str, title: str, severity: Severity, operator: Operator, threshold: float, wait: int, source: Measure
) -> Rule:
    return _rule(f"agent-hub-{name}", title, severity, PLATFORM, operator, threshold, wait, source)


def _ci(  # noqa: PLR0917 - the columns of one line of the catalogue
    name: str, title: str, severity: Severity, operator: Operator, threshold: float, wait: int
) -> Rule:
    return _rule(f"ci-{name}", title, severity, CI, operator, threshold, wait, CI_CONTROLLER)


def _rule(  # noqa: PLR0917 - the columns of one line of the catalogue
    name: str,
    title: str,
    severity: Severity,
    component: str,
    operator: Operator,
    threshold: float,
    wait: int,
    source: Measure | str,
) -> Rule:
    if isinstance(source, str):
        return Rule(name, title, severity, component, operator, threshold, wait, missing=source)
    return Rule(name, title, severity, component, operator, threshold, wait, measure=source)


RULES = (
    _runner("textfile-absent", "Agent runner samples missing", "critical", "lt", 20, 10 * MINUTE),
    _runner("textfile-stale", "Agent runner textfile is stale", "warning", "gt", 120, 5 * MINUTE),
    _runner("capacity-low", "Agent runner capacity low", "warning", "gt", 0, 10 * MINUTE, DEVICE_SIMILAR),
    _runner("vm-probe-failed", "Agent runner VM does not answer", "warning", "lt", 1, 5 * MINUTE, DEVICE_SIMILAR),
    _runner("session-oom", "Agent session OOM kill", "warning", "gt", 0, 0),
    _runner("sync-fatal", "Agent runner sync stopped", "critical", "gt", 0, 0, DEVICE_SYNC_STOPPED),
    _runner(
        "hub-disconnected",
        "Agent runner disconnected from the hub",
        "critical",
        "lt",
        1,
        10 * MINUTE,
        _connected,
    ),
    _hub(
        "database-per-task",
        "Agent hub database grows beyond its tasks",
        "warning",
        "gt",
        52_428_800,
        30 * MINUTE,
        _latest(PER_TASK),
    ),
    _hub(
        "pulls-read-slow",
        "Agent hub reads of the core pull requests slower than the default maximum",
        "warning",
        "gt",
        maximum.DEFAULT_SECONDS,
        10 * MINUTE,
        _slow_reads,
    ),
    _hub(
        "pulls-read-failing",
        "Agent hub's pull reader keeps failing",
        "warning",
        "gt",
        5,
        15 * MINUTE,
        _counted(READ_FAILURES, 15 * MINUTE, ()),
    ),
    _hub(
        "pull-facts-late",
        "Agent hub builds the facts of an open head late",
        "warning",
        "gt",
        120,
        0,
        _latest(FACTS_WAIT),
    ),
    _hub(
        "coordinator-standstill",
        "A pull request the agent hub leads stands still",
        "warning",
        "gt",
        0,
        5 * MINUTE,
        _latest(STANDSTILL, ("cause",)),
    ),
    _hub(
        "mirror-projector-late",
        "Agent hub's webhook mirror stands still",
        "warning",
        "gt",
        30,
        2 * MINUTE,
        _projector_lag,
    ),
    _hub(
        "mirror-reconciliation-late",
        "Agent hub reconciles a repository late",
        "warning",
        "gt",
        120,
        2 * MINUTE,
        _latest(RECONCILED_AGE, ("repository",)),
    ),
    _hub(
        "github-reports-unfolded",
        "Agent hub's GitHub budget reports wait for their fold",
        "warning",
        "gt",
        60,
        2 * MINUTE,
        _latest(REPORT_AGE),
    ),
    _hub(
        "mirror-process-gone",
        "Agent hub runs without its mirror process",
        "warning",
        "gt",
        0,
        10 * MINUTE,
        _mirror_gone,
    ),
    _hub(
        "database-growth",
        "Agent hub database grows faster than expected",
        "warning",
        "gt",
        2_147_483_648,
        60 * MINUTE,
        _database_growth,
    ),
    _hub(
        "data-volume-warning",
        "Agent hub data volume above 80 percent",
        "warning",
        "gt",
        0.8,
        10 * MINUTE,
        _latest(USED),
    ),
    _hub(
        "data-volume-critical",
        "Agent hub data volume above 90 percent",
        "critical",
        "gt",
        0.9,
        5 * MINUTE,
        _latest(USED),
    ),
    _hub(
        "github-deliveries-fill-disk",
        "Agent hub stored GitHub deliveries fill the disk within 30 days",
        "warning",
        "lt",
        30,
        60 * MINUTE,
        _days_left,
    ),
    _hub(
        "github-hook-unhealthy",
        "Agent hub GitHub webhook not healthy",
        "warning",
        "gt",
        0,
        5 * MINUTE,
        _latest(UNHEALTHY, ("hook", "reason")),
    ),
    _hub(
        "github-deliveries-lost",
        "Agent hub lost GitHub deliveries",
        "warning",
        "gt",
        0,
        0,
        _counted(GAPS_CLOSED, HOUR, ("hook", "closed_by"), ("closed_by", LOST)),
    ),
    _hub(
        "github-redelivery-refused",
        "Agent hub GitHub redelivery refused",
        "warning",
        "gt",
        0,
        0,
        _counted(REDELIVERIES, HOUR, ("hook", "outcome"), ("outcome", REFUSED)),
    ),
    _hub(
        "github-redelivery-failing",
        "Agent hub GitHub redelivery failing in the hub",
        "warning",
        "gt",
        0,
        0,
        _counted(REDELIVERIES, HOUR, ("hook", "outcome"), ("outcome", FAILED)),
    ),
    _runner("vm-broken", "Agent runner VM set aside after a failed restart", "critical", "gt", 0, 0, _set_aside),
    _runner(
        "run-remains", "Agent runner keeps remains of ended test runs", "warning", "gt", 0, 5 * MINUTE, _run_remains
    ),
    _runner("store-pool-timeouts", "Agent runner store connection requests timed out", "warning", "gt", 0, 0),
    _runner("vm-start-failed", "Agent runner VM start failed", "warning", "gt", 0, 0),
    _runner("workvm-steps-failing", "Agent runner work VM steps keep failing", "critical", "gt", 100, 0),
    _runner(
        "self-check-failed",
        "Agent runner process refused threads, files or processes, or its sampling round hung",
        "critical",
        "gt",
        0,
        0,
    ),
    _runner("agent-start-timeout", "Agent runner session start timed out", "warning", "gt", 0, 0),
    _runner("admission-wait", "Agent runner requests wait for admission", "warning", "gt", 120, 0),
    _runner("reads-slow", "Agent session platform calls answered late", "critical", "gt", 0, 0),
    _runner(
        "github-identity-foreign", "Agent GitHub step named another person's GitHub account", "critical", "gt", 0, 0
    ),
    _runner("outbox-rejected", "Agent runner outbox items refused by the hub", "warning", "gt", 0, 0),
    _runner("outbox-backlog", "Agent runner outbox waits for the hub", "warning", "gt", 50, 15 * MINUTE),
    _runner("subscription-unmeasurable", "Agent subscription not measurable", "warning", "gt", 1800, 0),
    _runner("workvm-unresponsive", "Agent work VM does not answer", "critical", "gt", 0, 0),
    _runner("vm-memory", "Agent VM short of memory inside", "warning", "gt", 0, 5 * MINUTE, _short_of_memory),
    _runner("vm-disk-low", "Agent VM short of disk inside", "critical", "gt", 0, 5 * MINUTE),
    _runner("workvm-boundary", "Agent work VM boundary not loaded", "critical", "gt", 0, 0),
    _runner("workvm-volume", "Agent work VM volume not mounted", "critical", "gt", 0, 2 * MINUTE),
    _runner("guest-memory-high", "Agent guest services use much memory", "warning", "gt", 300_000_000, 15 * MINUTE),
    _runner("guest-memory-growing", "Agent guest services keep growing", "warning", "gt", 100_000_000, 30 * MINUTE),
    _runner("threads-high", "Agent runner holds too many threads", "critical", "gt", 2048, 5 * MINUTE),
    _runner("memory-high", "Agent runner holds too much memory", "critical", "gt", 2_147_483_648, 15 * MINUTE),
    _runner("loop-stalls", "Agent runner event loop stalls often", "critical", "gt", 25, 5 * MINUTE),
    _runner("github-quota-low", "GitHub quota below 20 %", "warning", "lt", 0.2, 0),
    _runner("task-wipe-failed", "Agent runner cannot wipe a closed task", "critical", "gt", 0, 0, DEVICE_FIRST_ONLY),
    _runner("hub-unreachable", "Agent runner cannot reach the hub", "critical", "gt", 600, 0),
    _hub(
        "device-start-failing",
        "Starts keep failing on a device",
        "warning",
        "gt",
        2,
        0,
        _wrong_only(START_FAILURES, ("device",)),
    ),
    _hub(
        "device-prompts-late",
        "Prompts wait for their delivery on a device",
        "warning",
        "gt",
        10,
        2 * MINUTE,
        _wrong_only(PROMPT_WAIT, ("device",)),
    ),
    _hub(
        "start-undecided",
        "The start of a session waits for a decision of the hub",
        "critical",
        "gt",
        10,
        0,
        _latest(START_UNDECIDED, ("kind",)),
    ),
    _hub(
        "start-unmeasured",
        "The hub no longer measures late starts of sessions",
        "warning",
        "gt",
        120,
        0,
        _latest(START_MEASURED_AGE),
    ),
    _hub(
        "access-queue-still",
        "The queue of the access decisions stands still",
        "warning",
        "gt",
        180,
        0,
        _latest(ACCESS_STILL),
    ),
    _hub(
        "device-operations-waiting",
        "Operations of a device wait for their start",
        "warning",
        "gt",
        0,
        5 * MINUTE,
        _wrong_only(OPERATIONS_WAITING, ("device",)),
    ),
    _hub(
        "restarts-unclean",
        "The hub process keeps ending without its orderly stop",
        "warning",
        "gt",
        1,
        0,
        _latest(UNCLEAN, only={"window": "24h"}),
    ),
    _hub(
        "github-budget-low",
        "GitHub budget below 30 % early in its window",
        "warning",
        "lt",
        0.3,
        0,
        _budget_left,
    ),
    _hub(
        "github-quota-wait",
        "A task waited for a GitHub quota - a defect",
        "critical",
        "gt",
        0,
        0,
        _counted(QUOTA_WAITS, 15 * MINUTE, ("identity", "resource", "lane"), ("lane", PERSON_LANES)),
    ),
    _hub(
        "github-quota-wait-background",
        "Background work waited for a GitHub quota - a defect",
        "warning",
        "gt",
        0,
        0,
        _counted(QUOTA_WAITS, 15 * MINUTE, ("identity", "resource", "lane"), ("lane", ("background",))),
    ),
    _hub(
        "github-app-events-missing",
        "A GitHub App does not send the webhook events the platform routes",
        "critical",
        "gt",
        0,
        0,
        _latest(EVENTS_MISSING, ("app",)),
    ),
    _hub(
        "github-hook-silent",
        "A GitHub webhook has been silent for 30 minutes",
        "warning",
        "gt",
        1800,
        0,
        _latest(SILENT, ("owner",)),
    ),
    _hub(
        "github-handoff-failed",
        "The hand-off of a GitHub webhook delivery to the pull reader failed",
        "warning",
        "gt",
        0,
        0,
        _counted(HANDOFFS, 15 * MINUTE, ("event",)),
    ),
    _hub(
        "request-over-budget",
        "Agent hub request over its maximum",
        "warning",
        "gt",
        0,
        0,
        _requests_over,
    ),
    _hub(
        "statement-over-budget",
        "Agent hub statement over its maximum",
        "warning",
        "gt",
        0,
        0,
        _statements_over,
    ),
    _ci(
        "github-actions-queue-wait",
        "GitHub Actions runs wait for a runner",
        "warning",
        "gt",
        900,
        5 * MINUTE,
    ),
    _ci("platform-checks-wait", "Platform CI checks wait for room", "warning", "gt", 900, 5 * MINUTE),
    _ci("github-actions-exporter-stale", "GitHub Actions queue exporter is stale", "warning", "gt", 900, 5 * MINUTE),
    _ci(
        "github-actions-read-failed",
        "GitHub Actions runs of a repository unreadable",
        "warning",
        "lt",
        1,
        15 * MINUTE,
    ),
    _ci("controller-stale", "CI controller stopped", "critical", "gt", 900, 5 * MINUTE),
    _ci("controller-polls-failing", "CI controller cannot poll GitHub", "warning", "gt", 900, 5 * MINUTE),
)
"""Every rule, in the order of the provisioned files."""
DISCONNECTED = next(rule for rule in RULES if rule.measure is _connected)
"""The rule about the connections of the devices, whose input changes by an event (`agent_hub.alerts.jobs`)."""
