"""The device capacity charts of the monitoring page (08-monitoring.md section 6.3, 03-api.md section 4.11): the
free device capacity of an organization over time (`GET /v1/monitoring/capacity`) and who used how much runner
capacity (`GET /v1/monitoring/runner-usage`), behind the feature `device_capacity_charts`.

**Window.** `range` is one of `RANGES` (length and step in seconds, the chart steps of "My subscriptions"); the hub
answers the window of that length that ends with the step holding its clock, `[to - length, to)`, by the rule of
`GET /v1/monitoring/series` (`agent_hub.monitoring.read.range_window`); `rollup` of the answer says that the window
starts before the raw retention (`agent_hub.monitoring.read.rolled_up`: `24h` and longer). Every step is a multiple of
the 5-minute bucket, so a bucket lies in one step, and the steps of `30d` and `90d` are whole two-hour buckets of
`metric_rollup_2h` (`agent_hub.monitoring.rollup`). Where a part of a window is read from is a `Plan`: the two-hour
rollups only from the bound their back-fill reached (`progress`), the 5-minute rollups elsewhere.

**Free device capacity.** The devices are those that were the org's devices at that time (`members`): every device
member of the org with a membership that meets the window, in the order of the device list and at most its cap
(`devices_truncated`); a device counts only in the steps that lie wholly within one of its memberships - each from the
receipt of the log entry that made it a member to the receipt of the entry that removed it
(`hub.membership_entry.received_at` of `org_member_span.joined_seq` and `removed_seq`, one row per membership, so a
device that left and joined again counts in both and not in the gap) - and that start before it was retired
(`device.retired_at`), so a past step never changes when a device leaves later and the org never sees what a device
measured while it was not its device (`Member.steps`). Per device and step the hub
averages the device's own samples - `cpu_ratio`, `mem_used_bytes` and `mem_limit_bytes` (`device_plan`): `1h` and
`5h` the raw samples as the series does (`agent_hub.monitoring.read.aggregate`); `24h` and `7d` the 5-minute rollups,
`30d` and `90d` the two-hour rollups, both weighted by their sample count by summing the terms of
`agent_hub.monitoring.rollup.COARSE_TERMS` in `numeric`, so a step gives exactly the same figure from either table;
after the bucket the rollup pass reached, the raw samples as the 5-minute rollups the next pass writes of them
(`agent_hub.monitoring.rollup.raw_buckets`), so a step gives the same figure before and after that pass.
A device that has a sample (a rollup) in a step is available in it. The owner's formula is `device_free` and
`total_free`: the CPU utilisation is the averaged `cpu_ratio` over the device's `cpus`, the RAM utilisation the
averaged used over the averaged present memory, each by the one rule `agent_hub.monitoring.read.share`; a device is
free by the product of its free CPU and free RAM share, and the organization by the average of its available devices'
free shares weighted by their CPU cores (`cpus`), in percent (order of 2026-12-16: the product over the devices fell
towards 0 % with every device added). This is measured headroom - CPU and memory the devices did not use -, not the
VMs the scheduler could still place. A step without an available device is null, and so is a step in which an
available device has no figure: the average without it would claim the rest for the whole. `total_missing` says why
(`total_missing`): null when every step with an available device has a total, else how many such steps have none,
whether no step of the window has one (`all`), and at most `MISSING_MAX` devices without a figure in them, most steps
first, each with its reason - `no_cores` (its reported capacity names no positive number of cores) or `no_measurement`
(its samples gave no CPU or memory share) - and its count of those steps (`devices_total` before the cut). Both paths
give it alike: the loop over `device_steps` collects the order numbers of the devices without a figure per step, and
`device_frees` hands over the same numbers per step from the database.

**No central executor's host.** The central executor's host is no device of this chart (`MEMBERS`, the rule
`agent_hub.device.features.central_host_sql` that the fleet's `CENTRAL_HOSTS_SQL` uses as well): a device whose runner
announced `host.central_executor` or that any stored central certificate names is not in `devices`, not counted in
`available` and not weighed in the total, in no step, past or present, and it takes no place under the cap of the
device list. Unlike the fleet the rule takes no state: a removed or retired host stays out of the past steps too. It
is a VM on the hub host that sends samples but reports no cores, so it would make every step null. Nothing stored
needs a repair: `device_capacity_step`, `metric_rollup` and `metric_rollup_2h` hold one row per device (entity) and
step or bucket, and the total is computed per request from the devices `MEMBERS` lists.

**Runner capacity per person.** The measured CPU core-seconds of the sessions and work VMs of the organization's
workgroups the caller reads (`wg:read`), integrated by the rule of a task's consumption (ADR-477 section 2): a raw
sample covers `SAMPLE_SECONDS`, a rollup bucket its samples' seconds up to the bucket (`agent_hub.monitoring.rollup.
FIGURES`); the samples of a work VM that did not run are left out (`agent_hub.monitoring.rollup.ran`, and the rollups
hold none). Every range is read by `usage_plan`: the raw samples after the bucket the rollup pass reached, before it
the two-hour rollups where complete and the 5-minute rollups at the edges, summed in `numeric`. The raw samples are
read for at most the newest `RAW_SPAN` up to the end of the 5-minute bucket holding the hub clock: an older span the
pass has not reached counts nothing and the answer names it (`pending`, still being computed), so the read stays
bounded while the pass lags. A session counts for its owner, a work VM for the owner of its session
(`agent_hub.monitoring.rollup.owners`). The sessions are those whose lifetime meets the window, and in the
per-session read (`measured_entities`) a part of the plan that starts more than `SESSION_GRACE` after a session ended
is not read for it; the work VMs are found by their raw samples that name a session of those workgroups and, from the
rollups, by the totals folded for such a session (`hub.metric_total`), and then attributed by `owners`. `people_of`
sums per person; `before` and `limit` answer them page by page (`people_page`). Once the back-fill of
`runner_usage_entity`, `runner_usage_last`, `runner_usage_2h` and `runner_usage_day` reached the window
(`usage_progress`), `measured` reads the same per person and bucket instead of per session; it applies the lifetime
and `SESSION_GRACE` only in the raw part, so samples stamped later than a session's end plus the grace count in its
rolled-up parts.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.features import CENTRAL_HOST, central_host_sql
from agent_hub.errors import HubError
from agent_hub.events.paging import LIST_DEFAULT, LIST_MAX
from agent_hub.events.routes import parse_count
from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import (
    BUCKET_SECONDS,
    COARSE_SECONDS,
    COARSE_TERMS,
    DEVICE_STEPS,
    GAUGE_SUMS,
    NEVER,
    SAMPLE_SECONDS,
    TOTAL_KINDS,
    bucket_start,
    coarse_start,
    cores,
    owners,
    ran,
    raw_buckets,
)
from agent_hub.scheduler.core import Capacity
from agent_hub.workgroups import read as workgroups_read

Connection = read.Connection
RANGES: Mapping[str, tuple[int, int]] = {
    "1h": (3600, 300),
    "5h": (18_000, 300),
    "24h": (86_400, 300),
    "7d": (604_800, 1800),
    "30d": (2_592_000, 7200),
    "90d": (7_776_000, 21_600),
}
"""The ranges of both charts: id -> (length, step) in seconds."""
_TERMS = dict(COARSE_TERMS)
_GAUGES = GAUGE_SUMS
"""The averaged gauges of a step: the sum of the averages times their samples over the samples that measured it."""
_DEVICE_UNITS = tuple(name for pair in _GAUGES for name in pair)
_STEP_GAUGES = ("cpu_ratio", "mem_used_bytes", "mem_limit_bytes")
"""The gauges of a device step: what the rows of the tail (`Plan.tail`) need for the terms of `_DEVICE_UNITS`."""
_RAW_CORE = f"({cores('r')}::float8 * {SAMPLE_SECONDS})::numeric"
_RAW_SECONDS = f"CASE WHEN {cores('r')} IS NULL THEN 0 ELSE {SAMPLE_SECONDS} END"
"""The core-seconds and CPU seconds of a raw sample `r`, by the cores the 5-minute rollup takes (`rollup.cores`)."""
RAW_SPAN = 3600
"""The most of a window, in seconds, that the runner usage reads from the raw samples: the newest hour up to the hub
clock (`usage_plan`), whatever the range's step. The rollup pass
runs every 5 minutes, so its raw part is a few minutes long; while the pass lags further (it has never run, or it
stalled) the part between the bucket it reached and this last hour is not read (`Plan.pending`) and the answer names it
as still being computed, so a request reads at most this hour of every session and work VM (hub-call-inventory V34)."""
Span = tuple[datetime, datetime]


@dataclass(frozen=True)
class Plan:
    """Where a window is read from: the two-hour rollups (`coarse`), the 5-minute rollups (`fine`), the raw samples
    (`raw`) and, for the free capacity, the device steps (`steps`, `device_capacity_step`) and the raw samples after the
    bucket the rollup pass reached, read as the 5-minute rollups the next pass writes of them (`tail`), each a half-open
    span of the window; together they cover it once, but for the span of the runner usage that the rollup pass has not
    reached and that lies before the newest `RAW_SPAN` up to the end of the 5-minute bucket holding the hub clock
    (`pending`), which is not read."""

    coarse: Span | None
    fine: tuple[Span, ...]
    raw: Span | None
    steps: Span | None = None
    tail: Span | None = None
    pending: Span | None = None


def progress(connection: Connection) -> tuple[datetime | None, datetime | None]:
    """`(rolled, coarse)`: up to where the 5-minute rollups are written - the start of the bucket holding the rollup
    cursor, None before the first pass - and from where `metric_rollup_2h` is complete (None before its back-fill's
    first step, the epoch once it is done)."""
    found = connection.execute(
        "SELECT received_through, coarse_before FROM hub.metric_rollup_cursor WHERE id = 1"
    ).fetchone()
    if found is None:
        return None, None
    rolled = None if found[0] <= NEVER else bucket_start(found[0])
    return rolled, found[1]


def steps_progress(connection: Connection) -> datetime | None:
    """From where `device_capacity_step` is complete (None before its back-fill's first step, the epoch once it is
    done)."""
    found = connection.execute("SELECT steps_before FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    return None if found is None else cast(datetime | None, found[0])


def _coarse_ceil(moment: datetime) -> datetime:
    start = coarse_start(moment)
    return start if start == moment else start + timedelta(seconds=COARSE_SECONDS)


def _spans(*spans: Span) -> tuple[Span, ...]:
    return tuple(span for span in spans if span[0] < span[1])


def _coarse(start: datetime, end: datetime, complete: datetime | None) -> Span | None:
    """The whole two-hour buckets of `[start, end)` from the bound `complete` on (None: none)."""
    if complete is None:
        return None
    low = max(_coarse_ceil(start), complete)
    high = coarse_start(end)
    return (low, high) if low < high else None


def _edge(window: Window, rolled: datetime | None) -> datetime:
    """Up to where a window is rolled up: the bucket the rollup pass reached (`rolled`, the window's start before the
    first pass), within the window."""
    return min(max(rolled or window.start, window.start), window.end)


def device_plan(
    window: Window, rolled: datetime | None, complete: datetime | None, steps_complete: datetime | None = None
) -> Plan:
    """The free capacity reads a raw window from the raw samples; a rolled-up one from the raw samples after the bucket
    the rollup pass reached (`rolled`) as the 5-minute rollups the next pass writes of them (`tail`), before it from
    the device steps where they are complete (`steps_complete`), hold the window's step (every rolled-up range) and
    the whole step is rolled up, and elsewhere from the two-hour rollups where they are complete and the window's steps
    are whole buckets (`30d`, `90d`) - before the device steps, or, where none are read before them, in the step that
    holds the edge -, else from the 5-minute rollups."""
    if not window.rollup:
        return Plan(None, (), (window.start, window.end))
    edge = _edge(window, rolled)
    tail = (edge, window.end) if edge < window.end else None
    # a step row of the step holding the edge lacks the buckets after it: the device steps end at that step's start
    whole = window.start + timedelta(seconds=(edge - window.start).total_seconds() // window.step * window.step)
    steps = None
    end = edge
    rest: tuple[Span, ...] = ()
    if window.step in DEVICE_STEPS and steps_complete is not None and max(window.start, steps_complete) < whole:
        steps = (max(window.start, steps_complete), whole)
        end, rest = steps[0], ((whole, edge),)
    whole_buckets = window.step % COARSE_SECONDS == 0
    coarse = _coarse(window.start, end, complete) if whole_buckets else None
    if coarse is None and steps is not None and whole_buckets:
        # the step holding the edge (up to 6 hours of `90d`) from its whole two-hour buckets where complete
        coarse = _coarse(whole, edge, complete)
        if coarse is not None:
            return Plan(coarse, _spans((window.start, end), (whole, coarse[0]), (coarse[1], edge)), None, steps, tail)
    if coarse is None:
        return Plan(None, _spans((window.start, end), *rest), None, steps, tail)
    return Plan(coarse, _spans((window.start, coarse[0]), (coarse[1], end), *rest), None, steps, tail)


def usage_plan(window: Window, now: datetime, rolled: datetime | None, complete: datetime | None) -> Plan:
    """The runner usage of every range: the raw samples after the bucket the rollup pass reached (`rolled`), at most the
    newest `RAW_SPAN` up to the end of the 5-minute bucket holding the hub clock `now` - an older part after that
    bucket is `pending`, not read -, before the bucket the two-hour rollups where they are complete and the 5-minute
    rollups for the rest. The hour is counted back from the clock, not from the window's end: a window ends with the
    step holding `now` (`read.range_window`), up to 2 hours (`30d`) or 6 hours (`90d`) ahead of the clock, and an hour
    before that end would leave the newest samples pending while the pass runs (Review 2 of #1437)."""
    edge = _edge(window, rolled)
    newest = min(window.end, bucket_start(now) + timedelta(seconds=BUCKET_SECONDS))
    raw_from = max(edge, newest - timedelta(seconds=RAW_SPAN))
    raw = (raw_from, window.end) if raw_from < window.end else None
    pending = (edge, raw_from) if edge < raw_from else None
    coarse = _coarse(window.start, edge, complete)
    if coarse is None:
        return Plan(None, _spans((window.start, edge)), raw, pending=pending)
    return Plan(coarse, _spans((window.start, coarse[0]), (coarse[1], edge)), raw, pending=pending)


def _parts(plan: Plan) -> tuple[list[tuple[str, str, str]], dict[str, Any]]:
    """The parts of a plan: `(source, condition on r.ts, name of its start)` - source `coarse`, `fine` or `raw` - and
    their bounds."""
    params: dict[str, Any] = {}
    parts = []
    named = [("coarse", plan.coarse), *(("fine", span) for span in plan.fine), ("raw", plan.raw)]
    for index, (source, span) in enumerate(named):
        if span is not None:
            params.update({f"from_{index}": span[0], f"to_{index}": span[1]})
            parts.append((source, f"r.ts >= %(from_{index})s AND r.ts < %(to_{index})s", f"from_{index}"))
    return parts, params


@dataclass(frozen=True)
class Window:
    """The window of a range: `[start, end)` in steps of `step` seconds, read from the rollups when `rollup`."""

    start: datetime
    end: datetime
    step: int
    rollup: bool

    @property
    def points(self) -> int:
        return math.ceil((self.end - self.start).total_seconds() / self.step)

    @property
    def seconds(self) -> int:
        return int((self.end - self.start).total_seconds())

    def moments(self) -> list[str]:
        """The start of every step."""
        return [format_time(self.start + timedelta(seconds=index * self.step)) for index in range(self.points)]

    def json(self) -> dict[str, Any]:
        return {"from": format_time(self.start), "to": format_time(self.end), "step": self.step, "rollup": self.rollup}


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def parse_org(text: str | None) -> UUID:
    """The organization of the query: a UUID in canonical form (`400 request_invalid` at `/org` otherwise)."""
    try:
        if text is not None and str(UUID(text)) == text:
            return UUID(text)
    except ValueError:
        pass
    raise _invalid("/org")


def parse_window(range_id: str | None, now: datetime) -> Window:
    """The window of `range` (one of `RANGES`, `400 request_invalid` at `/range` otherwise) by the hub clock `now`."""
    if range_id is None or range_id not in RANGES:
        raise _invalid("/range")
    start, end, step = read.range_window(range_id, now, RANGES)
    return Window(start, end, step, read.rolled_up(start, now))


# --- the formula ---


def device_free(
    cpu_ratio: float | None, cpus: int | None, mem_used: float | None, mem_limit: float | None
) -> float | None:
    """The free share 0..1 of one device in one step: (1 - CPU utilisation) x (1 - RAM utilisation), the utilisations
    by `read.share` (`cpu_ratio` over `cpus`, used over present memory); None when either has no figure."""
    cpu = read.share(cpu_ratio, cpus)
    ram = read.share(mem_used, mem_limit)
    if cpu is None or ram is None:
        return None
    return (1 - cpu) * (1 - ram)


Weighted = tuple[int | None, float | None]
"""One device available in a step: its CPU cores (`cpus` of its reported capacity) and its `device_free` value."""


def total_free(values: Sequence[Weighted]) -> float | None:
    """The free capacity in percent 0..100 of the devices available in a step (their CPU cores and `device_free`
    values): the average of the device-free values weighted by the cores, sum(cpus x free) / sum(cpus), so eight devices
    80 % free are 80 % free together, not 0.8 to the eighth. None without an available device, or when one of them has
    no figure or no positive number of cores: the average without it would claim the rest for the whole, and a weight
    of 0 would leave it out silently. Summed with `math.fsum`, so the figure does not depend on the order of the
    devices."""
    if not values or any(free is None or cpus is None or cpus <= 0 for cpus, free in values):
        return None
    pairs = cast(Sequence[tuple[int, float]], values)
    return 100 * math.fsum(cpus * free for cpus, free in pairs) / math.fsum(cpus for cpus, _ in pairs)


def _percent(value: float | None) -> float | None:
    return None if value is None else 100 * value


_TABLES = {"coarse": "hub.metric_rollup_2h", "fine": "hub.metric_rollup", "raw": "hub.metric_sample"}
_SOURCE_SECONDS = {"coarse": COARSE_SECONDS, "fine": BUCKET_SECONDS}
"""The bucket of a rolled-up source: a row of it lies in one step, and in exactly one when the step is its bucket."""
_BIN = "date_bin(make_interval(secs => %(step)s), {ts}, %(start)s)"
"""The start of the step that holds `{ts}` (whole microseconds, no rounding)."""
_INDEX = "floor(extract(epoch FROM {start} - %(start)s) / %(step)s)::bigint"
"""The index of the step that starts at `{start}`."""
_ALIGNED_INDEX = "((date_part('epoch', ts) - date_part('epoch', %(start)s::timestamptz)) / %(step)s)::bigint"
"""The index of the step that starts at `ts`, a row's own step start: whole seconds, exact in `float8`."""
WORK_MEM = "32MB"
"""The memory of the grouping of these reads: their numeric sums of up to some 20 000 steps of 50 devices fit, so the
grouping does not spill to disk (measured: the default of 4 MB doubled the time of a 90-day read)."""


def device_steps(
    connection: Connection, ids: Sequence[str], window: Window, plan: Plan
) -> dict[str, dict[int, tuple[Any, ...]]]:
    """`device -> step index -> (cpu_ratio, mem_used_bytes, mem_limit_bytes)`, averaged over the step, for every step in
    which the device sent a sample: a raw plan averages the raw samples (`read.aggregate`); a rolled-up one sums the
    terms of `COARSE_TERMS` from the two-hour and the 5-minute rollups alike, so both give the same figures. Where one
    source holds the whole window in buckets of the step, every row is a step of its own and is read without a
    grouping, by the same arithmetic (a sum of one term is the term). The span of the device steps (`steps`) reads the
    rows the rollup pass computed by that same arithmetic (`agent_hub.monitoring.rollup.STEP_FILL`), the tail
    (`Plan.tail`) the raw samples grouped into the 5-minute rollup rows the next pass writes of them."""
    if not ids:
        return {}
    query, params = _device_query(ids, window, plan)
    connection.execute(f"SET LOCAL work_mem = '{WORK_MEM}'")
    found: dict[str, dict[int, tuple[Any, ...]]] = {}
    for row in connection.execute(query, params).fetchall():
        found.setdefault(row[0], {})[row[1]] = row[2:]
    return found


def _share(used: str, whole: str) -> str:
    """`read.share` in SQL, in `float8` as Python computes it."""
    return (
        f"CASE WHEN {used} IS NULL OR {whole} IS NULL OR {whole} <= 0 OR {used} > {whole} THEN NULL"
        f" ELSE {used}::float8 / {whole}::float8 END"
    )


Counted = tuple[list[Weighted], list[int]]
"""The devices counted in one step: their cores and `device_free` values in the order of the devices, and the order
numbers (positions in the device list) of those of them without a figure (`device_free` None: no positive number of
cores, or no CPU or memory share), ascending."""


def device_frees(connection: Connection, devices: Sequence[Member], window: Window, plan: Plan) -> dict[int, Counted]:
    """`step index -> Counted`: the cores and device-free values of the devices counted in the step, in the order of
    `devices`, and the order numbers of those without a figure - what the Python loop of `capacity` collects from
    `device_steps`, computed in the database - each device's share by the rule of `device_free` (`read.share` in
    `float8`, as Python's `float`; a device without a positive number of cores has no CPU share), only in the steps of
    its memberships (`Member.steps`, one row per membership; they never overlap), each with the cores of its member row
    - so a window of many devices hands over three arrays per step instead of a row per device and step. The weighted
    average stays Python's (`total_free`), over the same pairs in the same order, so both give the same figure, and
    `total_missing` reads the same order numbers from either path."""
    if not devices:
        return {}
    query, params = _device_query([device.device_id for device in devices], window, plan)
    counted = [(order, device, steps) for order, device in enumerate(devices) for steps in device.steps(window)]
    params.update(
        {
            "member_ids": [device.device_id for _, device, _ in counted],
            "member_cpus": [device.cpus for _, device, _ in counted],
            "member_low": [steps.start for _, _, steps in counted],
            "member_high": [steps.stop for _, _, steps in counted],
            "member_ord": [order for order, _, _ in counted],
        }
    )
    free = f"(1 - {_share('s.cpu', 'd.cpus')}) * (1 - {_share('s.used', 's.present')})"
    connection.execute(f"SET LOCAL work_mem = '{WORK_MEM}'")
    # the arrays in binary form, the same float8 values: parsing their text took a quarter of a 90-day read of 200
    # devices (72 000 values, 12 of 44 ms, measured)
    rows = connection.execute(
        f"WITH s (id, step, cpu, used, present) AS ({query}),"
        " d AS (SELECT * FROM unnest(%(member_ids)s::text[], %(member_cpus)s::int[], %(member_low)s::int[],"
        " %(member_high)s::int[], %(member_ord)s::int[]) AS d (id, cpus, low, high, ord))"
        f" SELECT s.step, array_agg(d.cpus ORDER BY d.ord), array_agg({free} ORDER BY d.ord),"
        # only the order numbers of the devices without a figure, none in the usual step
        f" coalesce(array_agg(d.ord ORDER BY d.ord) FILTER (WHERE {free} IS NULL), '{{}}'::int[])"
        " FROM s JOIN d ON d.id = s.id WHERE s.step >= d.low AND s.step < d.high GROUP BY s.step",
        params,
        binary=True,
    ).fetchall()
    return {int(row[0]): (list(zip(row[1], row[2], strict=True)), [int(order) for order in row[3]]) for row in rows}


def _device_query(ids: Sequence[str], window: Window, plan: Plan) -> tuple[str, dict[str, Any]]:
    """The query of `device_steps`: `(device, step index, cpu_ratio, mem_used_bytes, mem_limit_bytes)` per device and
    step in which it sent a sample, with its parameters."""
    params: dict[str, Any] = {"ids": list(ids), "start": window.start, "end": window.end, "step": window.step}
    queries = []
    if plan.steps is not None:
        params.update({"steps_from": plan.steps[0], "steps_to": plan.steps[1]})
        queries.append(
            f"SELECT device_id::text, {_ALIGNED_INDEX}, cpu_ratio, mem_used_bytes, mem_limit_bytes"
            " FROM hub.device_capacity_step WHERE device_id = ANY(%(ids)s::uuid[]) AND step = %(step)s"
            " AND ts >= %(steps_from)s AND ts < %(steps_to)s"
        )
    parts, bounds = _parts(plan)
    params.update(bounds)
    if plan.raw is not None:
        values = ", ".join(read.aggregate(name, False) for name in ("cpu_ratio", "mem_used_bytes", "mem_limit_bytes"))
        bucket = _BIN.format(ts="ts")
        queries.append(
            f"SELECT entity_id, {_INDEX.format(start=bucket)}, {values} FROM hub.metric_sample"
            " WHERE entity_kind = 'device' AND entity_id = ANY(%(ids)s::text[]) AND ts >= %(start)s AND ts < %(end)s"
            f" GROUP BY entity_id, {bucket}"
        )
    elif parts or plan.tail is not None:
        single = len(parts) == 1 and plan.tail is None and _SOURCE_SECONDS[parts[0][0]] == window.step
        sources = [(f"{_TABLES[source]} r", source, f" AND {condition}") for source, condition, _ in parts]
        if plan.tail is not None:
            params.update({"tail_from": plan.tail[0], "tail_to": plan.tail[1]})
            where = (
                "s.entity_kind = 'device' AND s.entity_id = ANY(%(ids)s::text[])"
                " AND s.ts >= %(tail_from)s AND s.ts < %(tail_to)s"
            )
            sources.append((f"({raw_buckets(_STEP_GAUGES, where)}) r", "fine", ""))
        units = " UNION ALL ".join(
            "SELECT r.entity_id, r.ts, "
            + ", ".join(f"{f'r.{name}' if source == 'coarse' else _TERMS[name]} AS {name}" for name in _DEVICE_UNITS)
            + f" FROM {table} WHERE r.entity_kind = 'device' AND r.entity_id = ANY(%(ids)s::text[]){condition}"
            for table, source, condition in sources
        )
        if single:
            values = ", ".join(f"({total} / NULLIF({count}, 0))::float8" for total, count in _GAUGES)
            queries.append(f"SELECT entity_id, {_ALIGNED_INDEX}, {values} FROM ({units}) u")
        else:
            values = ", ".join(f"(sum({total}) / NULLIF(sum({count}), 0))::float8" for total, count in _GAUGES)
            bucket = _BIN.format(ts="ts")
            queries.append(
                f"SELECT entity_id, {_INDEX.format(start=bucket)}, {values} FROM ({units}) u"
                f" GROUP BY entity_id, {bucket}"
            )
    return " UNION ALL ".join(queries), params


DEVICE_LINES = 3
"""The most devices the chart draws a line for beside the total (`DEVICE_LINES` of the web's
`core/monitoring/capacity.ts`): with more devices listed, the answer leaves every device's points out
(`device_points` false), so it holds at most this many devices times the window's steps of device points."""


Membership = tuple[datetime, datetime | None]
"""One membership of a device in the organization: since (the receipt of the log entry that made it a member) and
until (the receipt of the entry that removed it, None while it is a member)."""


@dataclass(frozen=True)
class Member:
    """A device of the organization in a window: its memberships that meet the window (`spans`, oldest first, from
    `hub.org_member_span`) and when it was retired (`retired`, ADR-1006, None while it is not)."""

    device_id: str
    name_hint: str | None
    cpus: int | None
    spans: tuple[Membership, ...]
    retired: datetime | None = None

    def steps(self, window: Window) -> tuple[range, ...]:
        """The steps of `window` the device counts in, one range per membership (none empty): those that lie wholly
        within a membership - from the first step that starts at or after its start up to the last that ends at or
        before its end, so no step holds a sample the device sent while it was no device of the org, also not in the
        gap between two memberships - and that start before it was retired (a retired device is refused and sends
        nothing after)."""
        step = timedelta(seconds=window.step)
        found = []
        for since, until in self.spans:
            low = max(0, -((window.start - since) // step))
            high = window.points
            if until is not None:
                high = min(high, (until - window.start) // step)
            if self.retired is not None:
                high = min(high, -((window.start - self.retired) // step))
            if low < high:
                found.append(range(low, high))
        return tuple(found)


MEMBERS = (
    "SELECT d.id::text, d.name_hint, d.capacity, d.retired_at, array_agg(j.received_at ORDER BY s.joined_seq),"
    " array_agg(r.received_at ORDER BY s.joined_seq) FROM hub.org_member_span s"
    " JOIN hub.device d ON d.id = s.principal_id"
    " JOIN hub.membership_entry j ON j.org_id = s.org_id AND j.seq = s.joined_seq"
    " LEFT JOIN hub.membership_entry r ON r.org_id = s.org_id AND r.seq = s.removed_seq"
    " WHERE s.org_id = %(org)s AND s.kind = 'device' AND j.received_at < %(end)s"
    " AND (s.removed_seq IS NULL OR r.received_at > %(start)s) AND (d.retired_at IS NULL OR d.retired_at > %(start)s)"
    f" AND NOT {central_host_sql('d', '%(central)s')}"
    " GROUP BY d.id ORDER BY d.enrolled_at DESC, d.id DESC LIMIT %(limit)s"
)
"""The device members of an org with their memberships that meet the window `[start, end)`, not retired before it,
in the order of the device list, at most `limit` (a removal without its stored entry is never taken for none: that
membership is left out) - never a central executor's host (`central_host_sql`, whatever its state: a removed or retired
host stays out of the past steps too), so such a host takes no place under `limit`."""


def members(connection: Connection, org: UUID, window: Window) -> tuple[list[Member], bool]:
    """The devices of `org` in `window` (module docstring), at most the cap of the device list
    (`agent_hub.workgroups.read.DEVICES_MAX`), and whether there were more."""
    cap = workgroups_read.DEVICES_MAX
    rows = connection.execute(
        MEMBERS, {"org": org, "start": window.start, "end": window.end, "central": CENTRAL_HOST, "limit": cap + 1}
    ).fetchall()
    found = [
        Member(row[0], row[1], Capacity.of(row[2]).json().get("cpus"), tuple(zip(row[4], row[5], strict=True)), row[3])
        for row in rows[:cap]
    ]
    return found, len(rows) > cap


def capacity(connection: Connection, org: UUID, user: UUID, window: Window) -> dict[str, Any]:
    """`GET /v1/monitoring/capacity` (module docstring); `404 not_found` for a caller who is no member of `org`."""
    with connection.transaction():
        _no_jit(connection)
        read.readable_wgs(connection, org, user)
        devices, truncated = members(connection, org, window)
        plan = device_plan(window, *progress(connection), steps_progress(connection))
        lines = len(devices) <= DEVICE_LINES
        found: dict[str, dict[int, tuple[Any, ...]]] = {}
        frees: dict[int, Counted] = {}
        if lines:
            found = device_steps(connection, [device.device_id for device in devices], window, plan)
        else:
            # without device lines the database hands over the device-free values per step
            frees = device_frees(connection, devices, window, plan)
    moments = window.moments()
    shown = []
    steps: list[Counted] = [frees.get(index, ([], [])) for index in range(len(moments))]
    for order, device in enumerate(devices):
        points: list[list[Any]] = [[moment, None] for moment in moments] if lines else []
        counted = device.steps(window)
        # only the steps of its memberships the device sent samples in; each step's list keeps the order of the devices
        # (`found` holds rows only with device lines: without them the database handed over `frees` above)
        for index, values in found.get(device.device_id, {}).items():
            if any(index in span for span in counted):
                value = device_free(values[0], device.cpus, values[1], values[2])
                steps[index][0].append((device.cpus, value))
                if value is None:
                    steps[index][1].append(order)
                points[index][1] = _percent(value)
        name = {} if device.name_hint is None else {"name_hint": device.name_hint}
        shown.append({"device_id": device.device_id, **name, "cpus": device.cpus, "points": points})
    totals = [total_free(free) for free, _ in steps]
    return {
        **window.json(),
        "points": [[moment, totals[index]] for index, moment in enumerate(moments)],
        "available": [[moment, len(steps[index][0])] for index, moment in enumerate(moments)],
        "total_missing": total_missing(devices, steps, totals),
        "devices": shown,
        "devices_truncated": truncated,
        "device_points": lines,
    }


MISSING_MAX = 10
"""The most devices `total_missing` names (`devices`, most steps first); `devices_total` counts them all."""


def total_missing(
    devices: Sequence[Member], steps: Sequence[Counted], totals: Sequence[float | None]
) -> dict[str, Any] | None:
    """Why the total of a step is missing (`total_missing` of `GET /v1/monitoring/capacity`, module docstring): None
    when every step with an available device has a total; else how many such steps have none (`steps`), whether no step
    of the window has a total (`all`), and the devices without a figure in them (at most `MISSING_MAX`, by those steps
    descending, then in the order of `devices`; `devices_total` before the cut), each with its reason - `no_cores`
    when its reported capacity names no positive number of cores, else `no_measurement` (its samples gave no CPU or
    memory share) - and its count of those steps. `steps` holds the counted devices of each step and the order numbers
    of those without a figure, the same from `device_frees` and from the loop over `device_steps`."""
    gaps = sum(1 for (free, _), total in zip(steps, totals, strict=True) if free and total is None)
    if gaps == 0:
        return None
    counts: dict[int, int] = {}
    for _, orders in steps:
        for order in orders:
            counts[order] = counts.get(order, 0) + 1
    named = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    listed = []
    for order, count in named[:MISSING_MAX]:
        device = devices[order]
        name = {} if device.name_hint is None else {"name_hint": device.name_hint}
        reason = "no_measurement" if device.cpus is not None and device.cpus > 0 else "no_cores"
        listed.append({"device_id": device.device_id, **name, "reason": reason, "steps": count})
    return {
        "steps": gaps,
        "all": all(total is None for total in totals),
        "devices": listed,
        "devices_total": len(named),
    }


# --- runner capacity per person ---


@dataclass(frozen=True)
class Measured:
    """The measured CPU of sessions or of work VMs in the window, for the owner of their sessions: of one entity, or the
    sums of `entities` of them (`measured` sums per person and kind in the database)."""

    user_id: str
    entity_kind: str
    core_seconds: float
    measured_seconds: int
    entities: int = 1


def people_of(entities: Iterable[Measured], seconds: int) -> dict[str, Any]:
    """`people` and `total` of `GET /v1/monitoring/runner-usage` from the entities that measured CPU in a window of
    `seconds`: per person the core-seconds, the seconds measured, the core-seconds of its sessions and of its work VMs
    (None where that kind measured nothing), how many of each, the mean cores over the window and the share of
    everybody's core-seconds (0 when that is 0); ordered by core-seconds, most first, then user ID. Nothing measured is
    None, never 0."""
    people: dict[str, dict[str, Any]] = {}
    for entity in entities:
        person = people.setdefault(
            entity.user_id,
            {
                "user_id": entity.user_id,
                "core_seconds": 0.0,
                "measured_seconds": 0,
                "session_core_seconds": None,
                "workvm_core_seconds": None,
                "sessions": 0,
                "workvms": 0,
            },
        )
        kind = "session" if entity.entity_kind == "session" else "workvm"
        person["core_seconds"] += entity.core_seconds
        person["measured_seconds"] += entity.measured_seconds
        person[f"{kind}_core_seconds"] = (person[f"{kind}_core_seconds"] or 0.0) + entity.core_seconds
        person[f"{kind}s"] += entity.entities
    total = sum(person["core_seconds"] for person in people.values())
    listed = sorted(people.values(), key=lambda person: (-person["core_seconds"], person["user_id"]))
    for person in listed:
        person["mean_cores"] = person["core_seconds"] / seconds
        person["share"] = 0.0 if total == 0 else person["core_seconds"] / total
    return {
        "people": listed,
        "total": {
            "people": len(listed),
            "core_seconds": total if listed else None,
            "measured_seconds": sum(person["measured_seconds"] for person in listed),
            "sessions": sum(person["sessions"] for person in listed),
            "workvms": sum(person["workvms"] for person in listed),
            "mean_cores": total / seconds if listed else None,
        },
    }


_USAGE = {
    "coarse": ("r.cpu_core_seconds", "r.cpu_seconds", ""),
    "fine": (_TERMS["cpu_core_seconds"], _TERMS["cpu_seconds"], ""),
    "raw": (_RAW_CORE, _RAW_SECONDS, f" AND {ran('r')}"),
}
"""Per source the core-seconds and CPU seconds of a row `r`, and the filter of the samples that count."""
SESSION_GRACE = BUCKET_SECONDS
"""How long after its end a session's samples may still be stamped (a runner clock ahead of the hub's): in the
per-session read (`measured_entities`) a part of a window that starts later than this after the session ended is not
read for it - the window itself takes a session by its lifetime the same way; the per-person read (`measured`) applies
it only in the raw part."""


def _no_jit(connection: Connection) -> None:
    """No JIT compilation for the reads of this transaction: compiling costs more than these short queries take, and
    it would break the bound of 100 ms for every single request (CONTRIBUTING.md, "Every hub call within 100 ms")."""
    connection.execute("SET LOCAL jit = off")


def usage_progress(connection: Connection) -> datetime | None:
    """From where `runner_usage_entity`, `runner_usage_last`, `runner_usage_2h` and `runner_usage_day` are complete
    (None before their back-fill's first step, the epoch once it is done)."""
    found = connection.execute("SELECT usage_before FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    return None if found is None else cast(datetime | None, found[0])


_UUID_TEXT = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
"""A session's entity ID that names a session row (the canonical text of a UUID); any other matches none, as the join
of `owners` by text matches none."""
_MEASURED_ROW = {"coarse": "r.cpu_core_seconds IS NOT NULL", "fine": "r.cpu_ratio_avg IS NOT NULL"}
"""Per rolled-up source: its row `r` holds a CPU value (a two-hour row's sum is null only when none of its 5-minute
rows has one)."""


def _inside(parts: list[tuple[str, str, str]]) -> str:
    """The row `u` of `runner_usage_entity` has a row in a rolled-up part of the plan that holds a CPU value."""
    return " OR ".join(
        f"EXISTS (SELECT 1 FROM {_TABLES[source]} r WHERE r.entity_kind = u.entity_kind AND r.entity_id = u.entity_id"
        f" AND {condition} AND {_MEASURED_ROW[source]})"
        for source, condition, _ in parts
        if source != "raw"
    )


def _counted(parts: list[tuple[str, str, str]], rolled: bool) -> str:
    """The rows `u` of `runner_usage_entity` that measured CPU in the rolled-up part of the window, `[start, edge)`: an
    entity whose first measured bucket lies before the edge and whose last one at or after the start - and, only when
    it measured both before the start and at or after the edge, one of its rows in a rolled-up part of the plan holds a
    CPU value (it may have paused over the whole part)."""
    if not rolled:
        return "false"
    return (
        "u.wg_id = ANY(%(wgs)s::uuid[]) AND u.last_at >= %(start)s AND u.first_at < %(edge)s"
        f" AND CASE WHEN u.first_at >= %(start)s OR u.last_at < %(edge)s THEN true ELSE {_inside(parts)} END"
    )


def _counts(parts: list[tuple[str, str, str]], rolled: bool) -> str:
    """Per person and kind the entities `_counted` takes, without reading them one by one: those whose last measured
    bucket lies on a day after the start's (`runner_usage_last`) and those of the start's own day from it on, less
    those first measured at or after the edge (they measured in the raw part at most) and less those that measured
    before the start and at or after the edge but in no rolled-up part between (each by an index range of entities
    measured since the edge, a few)."""
    if not rolled:
        return "SELECT NULL::uuid AS owner_id, NULL::text AS entity_kind, 0 AS entities WHERE false"
    wgs = "u.wg_id = ANY(%(wgs)s::uuid[])"
    # each read of the entities is fenced on its one narrow range of an index (`runner_usage_entity_window` or
    # `_first`): the newest times lie past the statistics, and a plan that combined the ranges read the first times
    # of every entity (200 000 index rows per request at 150 000 sessions, measured)
    return (
        "SELECT u.owner_id, u.entity_kind, u.entities FROM hub.runner_usage_last u"
        f" WHERE {wgs} AND u.day > %(start_day)s"
        " UNION ALL SELECT u.owner_id, u.entity_kind, 1 FROM (SELECT * FROM hub.runner_usage_entity u"
        f" WHERE {wgs} AND u.last_at >= %(start)s AND u.last_at < %(next_day)s OFFSET 0) u"
        " UNION ALL SELECT u.owner_id, u.entity_kind, -1 FROM (SELECT * FROM hub.runner_usage_entity u"
        f" WHERE {wgs} AND u.first_at >= %(edge)s OFFSET 0) u"
        " UNION ALL SELECT u.owner_id, u.entity_kind, -1 FROM (SELECT * FROM hub.runner_usage_entity u"
        f" WHERE {wgs} AND u.last_at >= %(edge)s OFFSET 0) u WHERE u.first_at < %(start)s AND NOT ({_inside(parts)})"
    )


def _day(moment: datetime) -> datetime:
    """The start of the UTC day that holds `moment`."""
    return datetime(moment.year, moment.month, moment.day, tzinfo=UTC)


def _coarse_sums(coarse: Span | None) -> tuple[list[str], dict[str, Any]]:
    """The reads of the whole two-hour buckets `coarse` of a plan: its whole UTC days from `runner_usage_day`, the
    buckets before the first and after the last whole day from `runner_usage_2h` - each per person and kind, and their
    bounds."""
    if coarse is None:
        return [], {}
    first, last = _day(coarse[0] + timedelta(days=1) - timedelta(microseconds=1)), _day(coarse[1])
    reads, params = [], {}
    buckets: tuple[Span, ...] = (coarse,)
    if first < last:
        params.update({"days_from": first.date(), "days_to": last.date()})
        reads.append(
            "SELECT r.owner_id, r.entity_kind, r.core_seconds AS core, r.cpu_seconds AS secs"
            " FROM hub.runner_usage_day r WHERE r.wg_id = ANY(%(wgs)s::uuid[])"
            " AND r.day >= %(days_from)s AND r.day < %(days_to)s"
        )
        buckets = _spans((coarse[0], first), (last, coarse[1]))
    for index, span in enumerate(buckets):
        params.update({f"buckets_from_{index}": span[0], f"buckets_to_{index}": span[1]})
        reads.append(
            "SELECT r.owner_id, r.entity_kind, r.core_seconds AS core, r.cpu_seconds AS secs FROM hub.runner_usage_2h r"
            f" WHERE r.wg_id = ANY(%(wgs)s::uuid[]) AND r.ts >= %(buckets_from_{index})s"
            f" AND r.ts < %(buckets_to_{index})s"
        )
    return reads, params


def measured(connection: Connection, org: UUID, wgs: Sequence[str], window: Window, plan: Plan) -> list[Measured]:
    """`measured_entities` read per person and bucket, never per session (Review 2 of #1234, defect 1): the whole
    two-hour buckets of the plan from the sums of `runner_usage_2h`, the 5-minute edges from `metric_rollup` with the
    person and workgroup of each entity from `runner_usage_entity`, the raw part after the rollup pass from the raw
    samples of that part; the counts of sessions and work VMs from the measured span of each entity
    (`runner_usage_entity`, `_counted`) and the entities of the raw part that measured nothing before it. Every part is
    bounded by the window and an index (the sums by workgroup and bucket, the entities by workgroup and last bucket,
    the rollups and samples by time), so the cost follows the people, the buckets and the entities at the edges.
    It gives what `measured_entities` gives for samples within the lifetime of their session plus `SESSION_GRACE` and
    a work VM that keeps its session; the caller uses it once the back-fill of both tables reached the window
    (`usage_progress`)."""
    parts, bounds = _parts(plan)
    # the raw part starts at `raw_from`; the rolled-up part ends at `edge`, before a pending part (`usage_plan`)
    raw_from = plan.raw[0] if plan.raw is not None else window.end
    edge = plan.pending[0] if plan.pending is not None else raw_from
    rolled = edge > window.start
    counted = _counted(parts, rolled)
    start_day = window.start.date()
    sums, days = _coarse_sums(plan.coarse)
    for source, condition, _ in parts:
        if source == "fine":
            # the rows of the edge by their time (`metric_rollup_ts`, fenced as the raw part below: on the primary key
            # the edge read every session's rollups), summed per entity first and then each entity's person by its key
            # (fenced too: flattened into a hash join, it read all 200 000 entities at 150 000 sessions, measured): one
            # look per entity, not one per 5-minute row, of which an edge holds up to 24 per entity
            sums.append(
                f"SELECT u.owner_id, r.entity_kind, r.core, r.secs FROM (SELECT r.entity_kind, r.entity_id,"
                f" sum({_USAGE['fine'][0]}) AS core, sum({_USAGE['fine'][1]}) AS secs"
                f" FROM (SELECT * FROM hub.metric_rollup r WHERE {condition} OFFSET 0) r"
                " WHERE r.entity_kind = ANY(%(kinds)s) GROUP BY r.entity_kind, r.entity_id OFFSET 0) r"
                " CROSS JOIN LATERAL (SELECT u.owner_id FROM hub.runner_usage_entity u"
                " WHERE u.entity_kind = r.entity_kind AND u.entity_id = r.entity_id"
                " AND u.wg_id = ANY(%(wgs)s::uuid[]) OFFSET 0) u"
            )
    sums.append("SELECT t.owner_id, t.entity_kind, t.core, t.secs FROM tail t")
    # the samples of the raw part by their time (`metric_sample_ts`), fenced: the newest minutes lie past the
    # statistics, and a plan that took the primary key for them read the 7 hours of every session (15 of 17 ms)
    raw = (
        f"SELECT r.entity_kind, r.entity_id, sum({_RAW_CORE}) AS core, sum({_RAW_SECONDS}) AS secs FROM (SELECT *"
        " FROM hub.metric_sample WHERE ts >= %(raw_from)s AND ts < %(end)s OFFSET 0) r"
        f" WHERE r.entity_kind = ANY(%(kinds)s) AND {ran('r')} GROUP BY r.entity_kind, r.entity_id"
    )
    rows = connection.execute(
        f"WITH x AS ({raw}),"
        # the raw part: each entity with its session by the rule of `owners` - a session itself, a work VM the session
        # of its newest raw sample, else of its folded totals - each looked up by its key; a session by its lifetime
        # and grace as in `measured_entities`; whether it counted before the raw part already
        # (computed per entity first and then fetched by the key, so no plan pairs the entities with the sessions)
        " o AS MATERIALIZED (SELECT x.*, CASE WHEN x.entity_kind <> 'session' THEN coalesce((SELECT m.session_id"
        " FROM hub.metric_sample m WHERE m.entity_kind = 'workvm' AND m.entity_id = x.entity_id ORDER BY m.ts DESC"
        " LIMIT 1), (SELECT k.session_id FROM hub.metric_total k WHERE k.entity_kind = 'workvm'"
        f" AND k.entity_id = x.entity_id)) WHEN x.entity_id ~ '{_UUID_TEXT}' THEN x.entity_id::uuid END AS session_id"
        " FROM x WHERE x.core IS NOT NULL),"
        " tail AS (SELECT g.owner_id, x.entity_kind, x.core, x.secs, EXISTS (SELECT 1 FROM (SELECT *"
        " FROM hub.runner_usage_entity u WHERE u.entity_kind = x.entity_kind AND u.entity_id = x.entity_id OFFSET 0) u"
        f" WHERE {counted}) AS before FROM o x"
        " CROSS JOIN LATERAL (SELECT g.owner_id, g.created_at, g.ended_at FROM hub.session g WHERE g.id = x.session_id"
        " AND g.org_id = %(org)s AND g.wg_id = ANY(%(wgs)s::uuid[]) OFFSET 0) g"
        " WHERE (x.entity_kind = 'workvm' OR (g.created_at < %(end)s"
        " AND (g.ended_at IS NULL OR g.ended_at >= %(start)s)"
        f" AND (g.ended_at IS NULL OR g.ended_at >= %(raw_from)s - make_interval(secs => {SESSION_GRACE}))))),"
        f" s AS (SELECT owner_id, entity_kind, sum(core) AS core, sum(secs) AS secs FROM ({' UNION ALL '.join(sums)}) p"
        " GROUP BY owner_id, entity_kind),"
        f" n AS (SELECT owner_id, entity_kind, sum(entities) AS entities FROM ({_counts(parts, rolled)}"
        " UNION ALL SELECT t.owner_id, t.entity_kind, 1 FROM tail t WHERE NOT t.before) c"
        " GROUP BY owner_id, entity_kind)"
        " SELECT n.owner_id, n.entity_kind, s.core::float8, s.secs, n.entities FROM n JOIN s"
        " ON s.owner_id = n.owner_id AND s.entity_kind = n.entity_kind WHERE n.entities > 0",
        {
            "org": org,
            "wgs": list(wgs),
            "kinds": list(TOTAL_KINDS),
            "start": window.start,
            "edge": edge,
            "raw_from": raw_from,
            "end": window.end,
            "start_day": start_day,
            "next_day": _day(window.start) + timedelta(days=1),
            **bounds,
            **days,
        },
    ).fetchall()
    return [Measured(str(row[0]), str(row[1]), float(row[2]), int(row[3]), int(row[4])) for row in rows]


def measured_entities(
    connection: Connection, org: UUID, wgs: Sequence[str], window: Window, plan: Plan
) -> list[Measured]:
    """The sessions and work VMs of the workgroups `wgs` of `org` that measured CPU in the window, each with the owner
    of its session (module docstring), summed over the parts of `plan` (`usage_plan`): one look per session and work
    VM, so its cost grows with the sessions of the workgroups - read only until the back-fill of the tables of
    `measured` reached the window."""
    parts, bounds = _parts(plan)
    # a part that starts after a session ended (one bucket of grace for a clock ahead) holds none of its samples: it is
    # not read for that session (`SESSION_GRACE`); a work VM has no end of its own and reads every part
    units = " UNION ALL ".join(
        f"SELECT {_USAGE[source][0]} AS core, {_USAGE[source][1]} AS secs FROM {_TABLES[source]} r"
        f" WHERE (e.ended_at IS NULL OR e.ended_at >= %({start})s - make_interval(secs => {SESSION_GRACE}))"
        f" AND r.entity_kind = e.entity_kind AND r.entity_id = e.entity_id AND {condition}{_USAGE[source][2]}"
        for source, condition, start in parts
    )
    # the work VMs: those whose raw samples name a session of the workgroups and, for the rollups, those whose totals
    # were folded for one; `owners` then gives each its session (the newest raw sample's, else the folded one's)
    folded = (
        " UNION SELECT k.entity_id FROM hub.metric_total k JOIN wg_sessions g ON g.id = k.session_id"
        " WHERE k.entity_kind = 'workvm' AND k.last_at >= %(start)s"
        if window.rollup
        else ""
    )
    # their raw samples from the first part the plan reads: one only in a pending part counts nothing
    since = window.start if any(source != "raw" for source, _, _ in parts) or plan.raw is None else plan.raw[0]
    candidates = (
        "(SELECT 'workvm'::text AS entity_kind, c.entity_id FROM (SELECT DISTINCT m.entity_id FROM hub.metric_sample m"
        " JOIN wg_sessions g ON g.id = m.session_id WHERE m.entity_kind = 'workvm' AND m.ts >= %(since)s"
        f"{folded}) c)"
    )
    rows = connection.execute(
        "WITH wg_sessions AS (SELECT id, owner_id, created_at, ended_at FROM hub.session"
        " WHERE org_id = %(org)s AND wg_id = ANY(%(wgs)s::uuid[])),"
        " e AS (SELECT 'session'::text AS entity_kind, g.id::text AS entity_id, g.owner_id, g.ended_at"
        " FROM wg_sessions g WHERE g.created_at < %(end)s AND (g.ended_at IS NULL OR g.ended_at >= %(start)s)"
        # the work VM's session by its key, not by a join with `wg_sessions`: a plan that took that list for a single
        # row (statistics behind a burst of new sessions) ran the whole lookup of the work VMs once per session (1 s
        # instead of 5 ms, measured)
        f" UNION ALL SELECT o.entity_kind, o.entity_id, g.owner_id, NULL::timestamptz FROM ({owners(candidates)}) o"
        " JOIN hub.session g ON g.id = o.session_id AND g.org_id = %(org)s AND g.wg_id = ANY(%(wgs)s::uuid[]))"
        # summed per person and kind here, exactly in `numeric`, so the answer carries a few rows, not one per entity
        " SELECT e.owner_id, e.entity_kind, sum(f.core)::float8, sum(f.measured), count(*) FROM e CROSS JOIN LATERAL"
        f" (SELECT sum(u.core) AS core, sum(u.secs) AS measured FROM ({units}) u) f WHERE f.core IS NOT NULL"
        " GROUP BY e.owner_id, e.entity_kind",
        {"org": org, "wgs": list(wgs), "start": window.start, "since": since, "end": window.end, **bounds},
    ).fetchall()
    return [Measured(str(row[0]), str(row[1]), float(row[2]), int(row[3]), int(row[4])) for row in rows]


@dataclass(frozen=True)
class PeoplePage:
    """One page of the runner usage's people: at most `limit` after the person `(core-seconds, user ID)` of the
    cursor."""

    limit: int
    before: tuple[float, str] | None = None


def person_cursor(core_seconds: float, user_id: str) -> str:
    """The opaque cursor of a person in the order of `people_of`; the core-seconds as the exact text of the float, for
    canonical JSON holds integers only."""
    return b64u_encode(canonical({"core_seconds": repr(core_seconds), "id": user_id}))


def parse_page(before: str | None, limit: str | None) -> PeoplePage | None:
    """The page a request asks for, None without `before` and `limit`: then the answer holds everybody."""
    if before is None and limit is None:
        return None
    count = parse_count(limit, LIST_DEFAULT, 1, LIST_MAX)
    if before is None:
        return PeoplePage(count)
    try:
        data = json.loads(b64u_decode(before))
        found = (float(data["core_seconds"]), str(UUID(data["id"])))
        if not math.isfinite(found[0]) or person_cursor(*found) != before:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise _invalid("/before") from None
    return PeoplePage(count, found)


def people_page(usage: dict[str, Any], page: PeoplePage) -> dict[str, Any]:
    """`usage` (`people_of`) with the people of one page and `next_before`; its `total` stays the total of everybody.
    The figures are measured anew with every request, so between two pages a person whose use grew can move up and be on
    neither page, and one whose use fell can move down and be on both: a client keeps one row per person and reads the
    first page again for the present order."""
    people = usage["people"]
    if page.before is not None:
        after = (-page.before[0], page.before[1])
        people = [person for person in people if (-person["core_seconds"], person["user_id"]) > after]
    shown = people[: page.limit]
    more = len(people) > page.limit
    cursor = person_cursor(shown[-1]["core_seconds"], shown[-1]["user_id"]) if more else None
    return {**usage, "people": shown, "next_before": cursor}


def runner_usage(
    connection: Connection, org: UUID, user: UUID, window: Window, now: datetime, *, page: PeoplePage | None = None
) -> dict[str, Any]:
    """`GET /v1/monitoring/runner-usage` (module docstring) by the hub clock `now`, everybody or one `page`;
    `404 not_found` for a caller who is no member of `org`."""
    with connection.transaction():
        _no_jit(connection)
        wgs = read.readable_wgs(connection, org, user)
        plan = usage_plan(window, now, *progress(connection))
        usage = usage_progress(connection)
        read_by = measured if usage is not None and usage <= window.start else measured_entities
        found = read_by(connection, org, wgs, window, plan)
    span = plan.pending
    pending = None if span is None else {"from": format_time(span[0]), "to": format_time(span[1])}
    usage_of = people_of(found, window.seconds)
    return {
        **window.json(),
        "pending": pending,
        **(usage_of if page is None else people_page(usage_of, page)),
    }
