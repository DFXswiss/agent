"""The background pass that stores the steps of the fleet's charts (ADR-3035, migration `20261226213000_fleet_steps`).

The charts of the fleet (`agent_hub.platform.fleet_series`) read only stored rows: nothing is aggregated in a request.
This pass writes them, once every `PASS_SECONDS` (job `monitoring.fleet_steps`, `agent_hub.monitoring.jobs`).

**The device steps** (`hub.fleet_device_step`): per device, step length of `STEPS` and step, the sums of its load
measurements (`hub.device_load`, one row per device and heartbeat): how many there are and how many carry a free
figure, and the sums of the CPU use, the memory use, the use of the disk share (1000 - `free_disk_milli`) and the load
figure in thousandths, each measurement's figure rounded up to a whole percent first, as the device table rounds it
(`USE_MILLI`, `agent_hub.scheduler.load.use_pct`): a chart's step then averages the same figures the table shows, so a
device that shows 61 % in the table at a steady load shows 61 % in its chart too, not 60.1 %. The 300-s steps are
summed from the measurements, each device by the primary key of its history (`DEVICE_FILL`, `LATERAL`); the longer
steps from the 300-s steps (`COARSE_FILL`, index `(step, ts)`). The CPU cores of the device as it reports them when the
step is computed go with the row (`cores`; NULL without a figure): the weight of the device in the platform's load.

**The platform steps** (`hub.fleet_platform_step`, `PLATFORM_FILL`): per step length and step, the runner devices with
a measurement (`devices`), those of them with a figure and known cores (`measured`), their cores and the sum of each
one's averaged load figure times its cores (`use_core_milli`), so the load of the platform is that sum over the cores:
the load figure weighted by CPU cores. A device without a figure or without cores is counted in `devices` and never
makes the line null. `core_seconds` is the work the platform carried: the CPU core-seconds the sessions and work VMs
measured in the step, the term of the runner usage (`agent_hub.monitoring.rollup.COARSE_TERMS`, ADR-477), from the
5-minute rollups of `hub.metric_rollup` (index `metric_rollup_ts`). The central executors' hosts (`HIDDEN_SQL`, also
one removed since) are no runner devices: neither table counts them, nor their VMs' work.

**When.** Each pass recomputes the 300-s steps from an hour before `computed_through` on (`RECENT`: a measurement
arrives with the heartbeat and a 5-minute rollup up to `LATE_COMMIT_SECONDS` after its bucket), at most `CATCH_UP`
of them after a standstill, then every longer step that holds one of them and the platform steps of those. The first
pass starts at the longest step that holds the hour before `now`, and the history before it is back-filled by the same
pass in bounded steps backwards (`backfill`, one longest step per pass) down to the oldest measurement or the start of
the rollups' retention (`ROLLUP_RETENTION`), whichever is later, where it stops (`backfill_done`). A row is replaced
only by its own recomputation (derived, E-66 class 3c); nothing is deleted.

**Late work.** A 5-minute rollup changes whenever a sample of its bucket arrives, also hours later (a runner's outbox
after an outage, `agent_hub.monitoring.rollup`), long after `RECENT` passed its step. So each pass also reads the
samples of the sessions and work VMs (`TOTAL_KINDS`) the rollup pass has taken in since its own cursor
(`received_through`), as the rollup pass reads its touched buckets (`rollup.SLICE_END`, `received_at`'s index, slices of
`rollup.SLICE_ROWS` samples): up to the rollup pass's cursor less `LATE_COMMIT_SECONDS` (everything received before
that is in the rollups it committed), at most `LATE_SLICES` slices and, once it has some, no more than `LATE_WINDOWS`
longest steps per pass; the rest follows with the next passes. It recomputes the platform steps of every step length of
each longest step those samples fall in that the pass computed before - from `backfill_before` up to the longest step
the recent steps begin in, which `compute` recomputes anyway (`LATE`). A longest step not computed yet takes the work in
when the back-fill or the recent steps reach it. The first pass that reads the cursor starts at the rollup pass's.

**Redo.** `redo_before` recomputes the stored steps once more, one longest step per pass backwards down to
`backfill_before`, then it is NULL (`redo`): migration `20261227221157_fleet_step_late_and_redo` set it so the steps
stored before take the load figure rounded per measurement. It recomputes the load alone: the device steps from the
measurements (kept without a bound, each stored step with the cores it was computed with) and the platform's load from
them (`PLATFORM_LOAD`); the stored work of a step stays exactly as it is, since the rollups it came from may be pruned
since. Every step stays computed meanwhile: the reader's bounds are `backfill_before` and `computed_through` alone.

**Retention.** No recomputation replaces the work of a step from rollups that may no longer cover it: `PLATFORM_FILL`
keeps the stored work of every step that starts before `work_kept` (the rollups' retention plus `WORK_MARGIN`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from psycopg import Connection

from agent_hub.device.features import CENTRAL_HOST
from agent_hub.monitoring.rollup import (
    COARSE_TERMS,
    LATE_COMMIT_SECONDS,
    ROLLUP_RETENTION,
    SLICE_END,
    SLICE_ROWS,
    TOTAL_KINDS,
)
from agent_hub.platform.fleet import CENTRAL_HOSTS_MAX
from agent_hub.scheduler.core import FREE_FULL_MILLI
from agent_hub.scheduler.load import PCT_MILLI

PASS_SECONDS = 300.0
"""The interval of the job `monitoring.fleet_steps`: the shortest step."""
FINE = 300
"""The shortest step, summed from the measurements."""
STEPS = (300, 1800, 7200, 21600)
"""The step lengths of the ranges of the capacity charts (`agent_hub.monitoring.capacity.RANGES`)."""
COARSE = STEPS[1:]
LONGEST = STEPS[-1]
"""Each step length divides it, so a bound at a multiple of it is a step boundary of every one."""
RECENT = timedelta(hours=1)
"""How far before `computed_through` each pass recomputes: later measurements and rollups of those steps."""
CATCH_UP = timedelta(hours=6)
"""The most 300-s steps a pass computes forwards after a standstill; the rest follows with the next passes."""
CHUNK = timedelta(minutes=15)
"""The measurements one statement of `DEVICE_FILL` sums: 60 rows per device, so a statement stays far within 100 ms
also at a few hundred devices (ADR-1191 section 1)."""
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LATE_SLICES = 6
"""The slices of `SLICE_ROWS` samples a pass reads at most for the late work: 60,000 samples, some 20 minutes of 400
work VMs' samples, each slice one statement of some 3 ms (`agent_hub.monitoring.rollup.SLICE_ROWS`)."""
LATE_WINDOWS = 8
"""The longest steps a pass recomputes at most for the late work, unless the first slice alone holds more: one statement
of `PLATFORM_FILL` each."""

USE_MILLI = f"({FREE_FULL_MILLI} - l.free_milli + {PCT_MILLI - 1}) / {PCT_MILLI} * {PCT_MILLI}"
"""The load figure of one measurement in thousandths, rounded up to a whole percent as
`agent_hub.scheduler.load.use_pct` rounds it for the device table (integer division of a non-negative number: 601
thousandths are 610)."""
CORES_SQL = (
    "CASE WHEN jsonb_typeof(d.capacity->'cpus') = 'number' AND (d.capacity->>'cpus')::numeric >= 1"
    " THEN floor((d.capacity->>'cpus')::numeric)::int END"
)
"""The CPU cores a device reports (`capacity.cpus`, as the fleet's summary reads them); NULL without a whole figure."""
_DEVICE_COLUMNS = (
    "measurements",
    "figures",
    "cpu_use_sum",
    "memory_use_sum",
    "disk_use_milli_sum",
    "use_milli_sum",
    "cores",
)
_DEVICE_INSERT = f"INSERT INTO hub.fleet_device_step (device_id, step, ts, {', '.join(_DEVICE_COLUMNS)})"
_DEVICE_UPSERT = (
    " ON CONFLICT (device_id, step, ts) DO UPDATE SET"
    f" {', '.join(f'{name} = EXCLUDED.{name}' for name in _DEVICE_COLUMNS)}"
)
DEVICE_FILL = (
    f"{_DEVICE_INSERT} SELECT d.id, {FINE},"
    f" date_bin(make_interval(secs => {FINE}), l.measured_at, '1970-01-01T00:00:00Z'), count(*), count(l.free_milli),"
    " sum(l.cpu_use_pct), sum(l.memory_use_pct), coalesce(sum(1000 - l.free_disk_milli), 0),"
    f" coalesce(sum({USE_MILLI}), 0), max(d.cores)"
    f" FROM (SELECT d.id, {CORES_SQL} AS cores FROM hub.device d WHERE NOT (d.id = ANY(%(hidden)s::uuid[]))) d"
    " CROSS JOIN LATERAL (SELECT l.measured_at, l.cpu_use_pct, l.memory_use_pct, l.free_milli, l.free_disk_milli"
    " FROM hub.device_load l WHERE l.device_id = d.id AND l.measured_at >= %(since)s AND l.measured_at < %(before)s"
    " OFFSET 0) l GROUP BY d.id, 3" + _DEVICE_UPSERT
)
"""Recompute the 300-s device steps of `[since, before)` (300-s bounds) from the measurements of every device but the
central executors' hosts, each read by the primary key of its history (removed devices too: their past steps count)."""
COARSE_FILL = (
    f"{_DEVICE_INSERT} SELECT s.device_id, l.step,"
    " date_bin(make_interval(secs => l.step), s.ts, '1970-01-01T00:00:00Z'), sum(s.measurements), sum(s.figures),"
    " sum(s.cpu_use_sum), sum(s.memory_use_sum), sum(s.disk_use_milli_sum), sum(s.use_milli_sum), max(s.cores)"
    f" FROM hub.fleet_device_step s CROSS JOIN unnest(%(steps)s::int[]) l(step) WHERE s.step = {FINE}"
    " AND s.ts >= %(since)s AND s.ts < %(before)s GROUP BY s.device_id, l.step, 3" + _DEVICE_UPSERT
)
"""Recompute the longer device steps of `[since, before)` (multiples of `LONGEST`) from their 300-s steps."""
REDO_DEVICE_FILL = DEVICE_FILL.replace(
    "cores = EXCLUDED.cores", "cores = coalesce(hub.fleet_device_step.cores, EXCLUDED.cores)"
)
"""`DEVICE_FILL` for the redo: the measurements are summed again, but a stored step keeps the cores it was computed
with (the device reports its cores of today, not those of the step)."""
_MEASURED = "s.figures > 0 AND s.cores IS NOT NULL"
_WORK = dict(COARSE_TERMS)["cpu_core_seconds"]
_LOAD = (
    "WITH d AS (SELECT s.step, s.ts, count(*) AS devices,"
    f" count(*) FILTER (WHERE {_MEASURED}) AS measured,"
    f" coalesce(sum(s.cores) FILTER (WHERE {_MEASURED}), 0) AS cores,"
    f" coalesce(sum(s.use_milli_sum::numeric / s.figures * s.cores) FILTER (WHERE {_MEASURED}), 0) AS use_core_milli"
    " FROM hub.fleet_device_step s WHERE s.step = ANY(%(steps)s::int[]) AND s.ts >= %(since)s AND s.ts < %(before)s"
    " AND NOT (s.device_id = ANY(%(hidden)s::uuid[])) GROUP BY s.step, s.ts)"
)
_LOAD_UPSERT = (
    " ON CONFLICT (step, ts) DO UPDATE SET devices = EXCLUDED.devices, measured = EXCLUDED.measured,"
    " cores = EXCLUDED.cores, use_core_milli = EXCLUDED.use_core_milli"
)
_PLATFORM_INSERT = "INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)"
PLATFORM_FILL = (
    f"{_LOAD},"
    " w AS (SELECT l.step, date_bin(make_interval(secs => l.step), r.ts, '1970-01-01T00:00:00Z') AS ts,"
    f" sum({_WORK}) AS core_seconds FROM hub.metric_rollup r CROSS JOIN unnest(%(steps)s::int[]) l(step)"
    " WHERE r.ts >= %(since)s AND r.ts < %(before)s AND r.entity_kind = ANY(%(kinds)s::text[])"
    " AND NOT (r.device_id = ANY(%(hidden)s::uuid[])) GROUP BY 1, 2)"
    f" {_PLATFORM_INSERT} SELECT coalesce(d.step, w.step), coalesce(d.ts, w.ts), coalesce(d.devices, 0),"
    " coalesce(d.measured, 0), coalesce(d.cores, 0), coalesce(d.use_core_milli, 0),"
    " CASE WHEN coalesce(d.ts, w.ts) >= %(kept)s THEN w.core_seconds END FROM d FULL JOIN w ON w.step = d.step"
    " AND w.ts = d.ts WHERE d.ts IS NOT NULL OR w.ts >= %(kept)s"
    f"{_LOAD_UPSERT}, core_seconds = CASE WHEN EXCLUDED.ts >= %(kept)s THEN EXCLUDED.core_seconds"
    " ELSE hub.fleet_platform_step.core_seconds END"
)
"""Recompute every platform step of `[since, before)` (multiples of `LONGEST`) from the device steps and the 5-minute
rollups of the sessions and work VMs (`TOTAL_KINDS`), the central executors' hosts left out. A step with neither a
measurement nor measured work gets no row: the reader shows it as computed and empty. The work of a step that starts
before `kept` (`work_kept`) is left as it is stored, and a new row of such a step gets none: its rollups may be pruned
completely or in part, and a sum of what is left would replace the work the step carried (as `rollup.COARSE_FILL`
keeps a two-hour bucket past the retention)."""
PLATFORM_LOAD = (
    f"{_LOAD} {_PLATFORM_INSERT} SELECT d.step, d.ts, d.devices, d.measured, d.cores, d.use_core_milli, NULL FROM d"
    f"{_LOAD_UPSERT}"
)
"""Recompute the load of every platform step of `[since, before)` from the device steps alone, for the redo: the stored
work of a step (`core_seconds`) stays exactly as it is, and a new row gets none."""
WORK_MARGIN = timedelta(seconds=LATE_COMMIT_SECONDS)
"""How far after the rollups' retention edge a step must start for its work to be recomputed: the rollup pass that
prunes may start while the pass of the steps runs, with a later clock."""
OLDEST_SQL = (
    "SELECT min(l.measured_at) FROM hub.device d CROSS JOIN LATERAL (SELECT l.measured_at FROM hub.device_load l"
    " WHERE l.device_id = d.id ORDER BY l.measured_at LIMIT 1) l WHERE NOT (d.id = ANY(%s::uuid[]))"
)
"""The oldest measurement of a runner device: the first row of each device's history by its primary key."""
CURSOR_SQL = (
    "SELECT computed_through, backfill_before, backfill_done, received_through, redo_before FROM hub.fleet_step_cursor"
    " WHERE id = 1 FOR UPDATE"
)
ROLLED_SQL = "SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1"
"""The rollup pass's cursor, without its lock: the start of its newest committed pass (`rollup.STARTED`)."""
LATE_SQL = (
    f"SELECT DISTINCT date_bin(make_interval(secs => {LONGEST}), n.ts, '1970-01-01T00:00:00Z') FROM hub.metric_sample n"
    " WHERE n.received_at > %(low)s AND n.received_at <= %(high)s AND n.entity_kind = ANY(%(kinds)s::text[])"
)
"""The longest steps of the samples of sessions and work VMs received in `(low, high]` (one slice, `received_at`'s
index): those whose work a rollup took in since the cursor."""
LATE = PLATFORM_FILL
"""A longest step's platform steps of every length, recomputed for late work (`PLATFORM_FILL` over
`[ts, ts + LONGEST)`): the work comes from the rollups, and the device steps it reads stay as they are."""
HIDDEN_SQL = (
    "SELECT d.id FROM hub.device d WHERE %s = ANY(d.features)"
    " OR EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = d.id) ORDER BY d.id LIMIT %s"
)
"""The central executors' hosts the pass leaves out: the rule of `agent_hub.platform.fleet.CENTRAL_HOSTS_SQL`, but
removed devices too, since the pass also sums the history of removed devices and a host that was removed stays one
for its past steps (its certificate rows are append-only)."""


def hidden_hosts(connection: Connection[Any]) -> list[str]:
    """The IDs of `HIDDEN_SQL`, at most `CENTRAL_HOSTS_MAX`."""
    rows = connection.execute(HIDDEN_SQL, (CENTRAL_HOST, CENTRAL_HOSTS_MAX)).fetchall()
    return [str(row[0]) for row in rows]


@dataclass(frozen=True)
class FleetPass:
    """What one pass wrote: the rows of the 300-s steps, the longer steps, the platform steps, the back-fill's, the
    platform steps recomputed for late work, and the rows of the redo."""

    fine: int
    coarse: int
    platform: int
    backfilled: int
    late: int = 0
    redone: int = 0


def floor_to(moment: datetime, seconds: int) -> datetime:
    """The start of the step of `seconds` that holds `moment`."""
    return EPOCH + timedelta(seconds=math.floor((moment - EPOCH).total_seconds() / seconds) * seconds)


def ceil_to(moment: datetime, seconds: int) -> datetime:
    """The first step boundary of `seconds` at or after `moment`."""
    return EPOCH + timedelta(seconds=math.ceil((moment - EPOCH).total_seconds() / seconds) * seconds)


def _chunks(since: datetime, before: datetime) -> list[tuple[datetime, datetime]]:
    spans, start = [], since
    while start < before:
        spans.append((start, min(start + CHUNK, before)))
        start += CHUNK
    return spans


def work_kept(now: datetime) -> datetime:
    """The oldest start of a step whose work a pass at `now` recomputes (`PLATFORM_FILL`): its 5-minute rollups are all
    within their retention, also for a rollup pass that prunes `WORK_MARGIN` later."""
    return now - ROLLUP_RETENTION + WORK_MARGIN


def compute(
    connection: Connection[Any],
    now: datetime,
    since: datetime,
    before: datetime,
    hidden: list[str],
    *,
    work: bool = True,
) -> tuple[int, int, int]:
    """Recompute the 300-s device steps of `[since, before)` (300-s bounds), then every longer device step and every
    platform step of the longest steps that hold them; the rows of each. Without `work` (the redo) the platform steps
    take only the load (`PLATFORM_LOAD`) and a stored step keeps its cores (`REDO_DEVICE_FILL`)."""
    fill = DEVICE_FILL if work else REDO_DEVICE_FILL
    fine = sum(
        connection.execute(fill, {"hidden": hidden, "since": start, "before": end}).rowcount
        for start, end in _chunks(since, before)
    )
    wide = {"since": floor_to(since, LONGEST), "before": ceil_to(before, LONGEST)}
    coarse = connection.execute(COARSE_FILL, {**wide, "steps": list(COARSE)}).rowcount
    params = {**wide, "steps": list(STEPS), "hidden": hidden}
    if work:
        platform = connection.execute(
            PLATFORM_FILL, {**params, "kinds": list(TOTAL_KINDS), "kept": work_kept(now)}
        ).rowcount
    else:
        platform = connection.execute(PLATFORM_LOAD, params).rowcount
    return fine, coarse, platform


def backfill_bound(connection: Connection[Any], now: datetime, hidden: list[str]) -> datetime:
    """Where the back-fill stops: the longest step that holds the oldest measurement, but not before the first longest
    step whose 5-minute rollups are all within their retention (the work of an older step is partly pruned)."""
    kept = ceil_to(now - ROLLUP_RETENTION, LONGEST)
    oldest = cast(tuple[datetime | None], connection.execute(OLDEST_SQL, (hidden,)).fetchone())[0]
    return kept if oldest is None else max(kept, floor_to(oldest, LONGEST))


def backfill(
    connection: Connection[Any], now: datetime, before: datetime, hidden: list[str]
) -> tuple[int, datetime, bool]:
    """One back-fill step: the longest step before `before` (a multiple of `LONGEST`), unless the bound is reached;
    the rows written, the new `backfill_before` and whether the back-fill is done."""
    bound = backfill_bound(connection, now, hidden)
    if before <= bound:
        return 0, before, True
    since = max(before - timedelta(seconds=LONGEST), bound)
    written = sum(compute(connection, now, since, before, hidden))
    return written, since, since <= bound


def late_steps(connection: Connection[Any], low: datetime, high: datetime) -> tuple[set[datetime], datetime]:
    """The longest steps of the samples of sessions and work VMs received in `(low, high]`, read slice by slice
    (`SLICE_END`, `LATE_SQL`; module docstring, "Late work"), and how far the reading reached: at most `LATE_SLICES`
    slices, and a slice that would bring the steps past `LATE_WINDOWS` is left to the next pass, unless it is the
    first."""
    found: set[datetime] = set()
    start = low
    for _ in range(LATE_SLICES):
        end = connection.execute(SLICE_END, {"low": start, "rows": SLICE_ROWS - 1}).fetchone()
        stop = high if end is None or end[0] >= high else cast(datetime, end[0])
        steps = {
            row[0] for row in connection.execute(LATE_SQL, {"low": start, "high": stop, "kinds": list(TOTAL_KINDS)})
        }
        if found and len(found | steps) > LATE_WINDOWS:
            return found, start
        found |= steps
        start = stop
        if stop >= high:
            break
    return found, start


def late(
    connection: Connection[Any],
    now: datetime,
    received: datetime | None,
    low: datetime | None,
    high: datetime,
    hidden: list[str],
) -> tuple[int, datetime | None]:
    """The late work (module docstring): the platform steps of every longest step from `low` (`backfill_before`) up to
    `high` (exclusive, where the recent steps begin) whose sessions' and work VMs' samples the rollup pass took in
    since `received`; the rows written and the new `received_through`."""
    found = connection.execute(ROLLED_SQL).fetchone()
    if found is None or found[0] is None:
        return 0, received  # no rollup pass yet
    rolled = cast(datetime, found[0]) - timedelta(seconds=LATE_COMMIT_SECONDS)
    if received is None:
        return 0, rolled  # the first pass: everything before is in the steps computed so far or still to come
    if received >= rolled:
        return 0, received  # nothing new, or the rollup pass's clock stepped back: keep the cursor
    steps, reached = late_steps(connection, received, rolled)
    written = 0
    for ts in sorted(steps):
        if low is not None and low <= ts and ts + timedelta(seconds=LONGEST) <= high:
            params = {"since": ts, "before": ts + timedelta(seconds=LONGEST), "steps": list(STEPS)}
            late_params = {**params, "hidden": hidden, "kinds": list(TOTAL_KINDS), "kept": work_kept(now)}
            written += connection.execute(LATE, late_params).rowcount
    return written, reached


def redo(
    connection: Connection[Any], now: datetime, before: datetime | None, low: datetime | None, hidden: list[str]
) -> tuple[int, datetime | None]:
    """One step of the redo (module docstring): the longest step that ends at `before` (`redo_before`; the part of it
    from `low`, `backfill_before`, on), its load recomputed and its work left as stored (`compute` without `work`);
    the rows written and the new `redo_before`, None once it reached `low`."""
    if before is None or low is None or before <= low:
        return 0, None
    since = max(floor_to(before - timedelta(microseconds=1), LONGEST), low)
    written = sum(compute(connection, now, since, before, hidden, work=False))
    return written, since if since > low else None


def run(connection: Connection[Any], now: datetime) -> FleetPass:
    """One pass in one transaction (module docstring): the recent steps, the late work, one step of the redo and one
    back-fill step."""
    with connection.transaction():
        through, before, done, received, again = cast(
            tuple[datetime | None, datetime | None, bool, datetime | None, datetime | None],
            connection.execute(CURSOR_SQL).fetchone(),
        )
        hidden = hidden_hosts(connection)
        since, end = window(now, through)
        fine, coarse, platform = compute(connection, now, since, end, hidden) if since < end else (0, 0, 0)
        late_rows, received = late(connection, now, received, before, floor_to(since, LONGEST), hidden)
        redone, again = redo(connection, now, again, before, hidden)
        if before is None:
            before = since  # the first pass: the back-fill goes backwards from where it started
        backfilled = 0
        if not done:
            backfilled, before, done = backfill(connection, now, before, hidden)
        connection.execute(
            "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = %s,"
            " received_through = %s, redo_before = %s WHERE id = 1",
            (end if through is None else max(end, through), before, done, received, again),
        )
    return FleetPass(fine, coarse, platform, backfilled, late_rows, redone)


def window(now: datetime, through: datetime | None) -> tuple[datetime, datetime]:
    """The 300-s steps `[since, end)` a pass recomputes: before the first pass from the longest step that holds the
    hour before `now`; then from `RECENT` before `computed_through` (not before the rollups' retention), at most
    `CATCH_UP` beyond it; never past the 300-s step that holds `now`, which is not over yet."""
    end = floor_to(now, FINE)
    if through is None:
        return min(floor_to(now - RECENT, LONGEST), end), end
    since = max(through - RECENT, ceil_to(now - ROLLUP_RETENTION, LONGEST))
    return min(since, end), min(end, max(through, since) + CATCH_UP)
