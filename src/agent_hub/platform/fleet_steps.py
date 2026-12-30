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
only by its own recomputation (derived, E-66 class 3c); nothing is deleted. The free percentages the pages show
(`free_pct` of both tables, `free_cpu_pct`, `free_memory_pct` and `free_disk_pct` of a device) are written by the
database with every row this pass writes (the triggers of migration `20261228174450_fleet_step_free`).

**Late work.** A 5-minute rollup changes whenever a sample of its bucket arrives, also hours later (a runner's outbox
after an outage, `agent_hub.monitoring.rollup`), long after `RECENT` passed its step. The rollup pass marks every
longest step but the current one whose sessions' and work VMs' (`TOTAL_KINDS`) rollups it wrote, in the transaction in
which it writes them (`hub.fleet_work_mark`, `rollup.mark_fleet_steps`): the mark is durable exactly when the rollups
are, and the raw samples that same transaction may prune are not needed. After a rollup pass that set no marks (the
release before, also one whose database clock stepped back; `metric_rollup_cursor.fleet_marked_through` NULL or other
than the cursor) the next one marks every longest step of the rollups' retention. Each pass reads at most
`LATE_WINDOWS` open marks (`OPEN_MARKS`: first those whose step reaches the retention edge within `EXPIRING`, oldest
first, then the newest), the count of marks of each as it read it, and recomputes the platform steps of every step
length of each marked step it computed before - from `backfill_before` up to the longest step the recent steps begin
in, which `compute` recomputes anyway - that ends after `work_kept` (`LATE`, which keeps the stored work of each step
that starts before it). A marked step not computed yet takes the work in when the back-fill or the recent steps reach
it, one whose rollups may all be pruned keeps its stored work; both are marked done unchanged. Right before it moves
its cursor the pass sets each mark's `done` to the count it read (`take_marks`, `MARK_DONE`): a mark the rollup pass
set again meanwhile stays open for the next pass, and no row is deleted. `fleet_step_cursor.received_through` is no
longer read or written.

**Redo.** `redo_before` recomputes the stored steps once more, one longest step per pass backwards down to
`backfill_before`, then it is NULL (`redo`): migration `20261227221157_fleet_step_late_and_redo` set it so the steps
stored before take the load figure rounded per measurement, and `20261228174450_fleet_step_free` once more so those
no range shows take their free percentages too (it filled the others itself). It recomputes the load alone: the device
steps from the measurements (kept without a bound, each stored step of every length with exactly the cores it was
computed with, also none) and the platform's load from them (`PLATFORM_LOAD`); the stored work of a step stays exactly
as it is, since the rollups it came from may be pruned since. Every step stays computed
meanwhile: the reader's bounds are `backfill_before` and `computed_through` alone.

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
    FLEET_STEP_SECONDS,
    LATE_COMMIT_SECONDS,
    ROLLUP_RETENTION,
    TOTAL_KINDS,
)
from agent_hub.platform.fleet import CENTRAL_HOSTS_MAX
from agent_hub.scheduler.core import FREE_FULL_MILLI
from agent_hub.scheduler.load import PCT_MILLI

PASS_SECONDS = 300.0
"""The interval of the job `monitoring.fleet_steps`: the shortest step."""
FINE = 300
"""The shortest step, summed from the measurements."""
STEPS = (300, 1800, 7200, FLEET_STEP_SECONDS)
"""The step lengths of the ranges of the capacity charts (`agent_hub.monitoring.capacity.RANGES`); the longest is the
step the rollup pass marks (`agent_hub.monitoring.rollup.FLEET_STEP_SECONDS`)."""
COARSE = STEPS[1:]
LONGEST = STEPS[-1]
"""Each step length divides it, so a bound at a multiple of it is a step boundary of every one."""
RECENT = timedelta(hours=1)
"""How far before `computed_through` each pass recomputes: later measurements and rollups of those steps."""
CATCH_UP = timedelta(hours=6)
"""The most 300-s steps a pass computes forwards after a standstill; the rest follows with the next passes."""
CHUNK = timedelta(minutes=15)
"""The measurements one statement of `DEVICE_FILL` sums: 60 rows per device, so a statement stays far within its maximum
also at a few hundred devices (ADR-1191 section 1)."""
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
LATE_WINDOWS = 8
"""The open marks a pass takes at most for the late work (`OPEN_MARKS`): one statement of `PLATFORM_FILL` each; the
rest stays open for the next passes."""
EXPIRING = timedelta(hours=24)
"""How far ahead of the rollups' retention edge (`work_kept`) a marked step is taken first (`OPEN_MARKS`): it would
otherwise fall behind the edge while newer marks go first, and be taken in without its work."""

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
_KEEP_CORES = ("cores = EXCLUDED.cores", "cores = hub.fleet_device_step.cores")
REDO_DEVICE_FILL = DEVICE_FILL.replace(*_KEEP_CORES)
"""`DEVICE_FILL` for the redo: the measurements are summed again, but a stored step keeps exactly the cores it was
computed with, also none (NULL): the device reports its cores of today, not those of the step."""
REDO_COARSE_FILL = COARSE_FILL.replace(*_KEEP_CORES)
"""`COARSE_FILL` for the redo: a stored longer step keeps exactly its cores too, also NULL, not the most of its 300-s
steps (one of them may be new, with the cores of today)."""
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
_PLATFORM_INSERT = (
    "INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)"
)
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
    "SELECT computed_through, backfill_before, backfill_done, redo_before FROM hub.fleet_step_cursor WHERE id = 1"
    " FOR UPDATE"
)
"""The cursor, locked: one pass at a time. Its column `received_through` is no longer read (module docstring)."""
OPEN_MARKS = (
    "SELECT ts, marks FROM ((SELECT ts, marks, 0 AS expiring FROM hub.fleet_work_mark WHERE done < marks"
    " AND ts < %(soon)s ORDER BY ts LIMIT %(most)s) UNION ALL (SELECT ts, marks, 1 FROM hub.fleet_work_mark"
    " WHERE done < marks AND ts >= %(soon)s ORDER BY ts DESC LIMIT %(most)s)) m"
    " ORDER BY expiring, CASE WHEN expiring = 0 THEN ts END, ts DESC LIMIT %(most)s"
)
"""At most `most` open marks of the late work, with the count of marks as read (index `fleet_work_mark_open`): first
those whose step starts before `soon` (`work_kept` + `EXPIRING`), oldest first, then the others, newest first."""
MARK_DONE = "UPDATE hub.fleet_work_mark SET done = greatest(done, %s) WHERE ts = %s"
"""Take in a mark up to the count read: one the rollup pass set again since stays open (`done < marks`)."""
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
    take only the load (`PLATFORM_LOAD`) and a stored device step of every length keeps exactly its cores, also NULL
    (`REDO_DEVICE_FILL`, `REDO_COARSE_FILL`)."""
    fill, coarse_fill = (DEVICE_FILL, COARSE_FILL) if work else (REDO_DEVICE_FILL, REDO_COARSE_FILL)
    fine = sum(
        connection.execute(fill, {"hidden": hidden, "since": start, "before": end}).rowcount
        for start, end in _chunks(since, before)
    )
    wide = {"since": floor_to(since, LONGEST), "before": ceil_to(before, LONGEST)}
    coarse = connection.execute(coarse_fill, {**wide, "steps": list(COARSE)}).rowcount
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


def open_marks(connection: Connection[Any], now: datetime) -> list[tuple[datetime, int]]:
    """At most `LATE_WINDOWS` open marks of the late work (`OPEN_MARKS`), each with the count of marks as read: first
    those whose step reaches the rollups' retention edge within `EXPIRING` (oldest first: at most five steps that
    still overlap it, as a day holds four longest steps), then the newest. A mark whose step is completely behind the
    edge sorts first too and is taken in by the pass that reads it, so it holds a place for one pass only."""
    params = {"soon": work_kept(now) + EXPIRING, "most": LATE_WINDOWS}
    return [(row[0], int(row[1])) for row in connection.execute(OPEN_MARKS, params).fetchall()]


def late(
    connection: Connection[Any],
    now: datetime,
    marks: list[tuple[datetime, int]],
    *,
    low: datetime | None,
    high: datetime,
    hidden: list[str],
) -> int:
    """The late work (module docstring): the platform steps of every marked longest step (`marks`, read by `open_marks`
    before the recent steps were computed) from `low` (`backfill_before`) up to `high` (exclusive, where the recent
    steps begin) that overlaps the steps whose work is recomputed (it ends after `work_kept`), recomputed; `LATE`
    decides per step which work it replaces, so a longest step that straddles the retention's edge takes the late work
    of its shorter steps that start after it and keeps the stored work of the others. The rows written."""
    written = 0
    kept = work_kept(now)
    for ts, _ in marks:
        end = ts + timedelta(seconds=LONGEST)
        if low is not None and low <= ts and end <= high and end > kept:
            params = {"since": ts, "before": end, "steps": list(STEPS)}
            late_params = {**params, "hidden": hidden, "kinds": list(TOTAL_KINDS), "kept": kept}
            written += connection.execute(LATE, late_params).rowcount
    return written


def take_marks(connection: Connection[Any], marks: list[tuple[datetime, int]]) -> None:
    """Take in every mark read (`marks`) up to the count read (`MARK_DONE`), in the order of the steps as the rollup
    pass marks them, right before the pass moves its cursor: a mark row stays locked only until the pass commits."""
    for ts, count in sorted(marks):
        connection.execute(MARK_DONE, (count, ts))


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
        through, before, done, again = cast(
            tuple[datetime | None, datetime | None, bool, datetime | None],
            connection.execute(CURSOR_SQL).fetchone(),
        )
        # the marks before the recent steps: a mark it takes in without recomputing its step (the recent steps', one
        # not computed yet) stands for rollups committed before these read them
        marks = open_marks(connection, now)
        hidden = hidden_hosts(connection)
        since, end = window(now, through)
        fine, coarse, platform = compute(connection, now, since, end, hidden) if since < end else (0, 0, 0)
        late_rows = late(connection, now, marks, low=before, high=floor_to(since, LONGEST), hidden=hidden)
        redone, again = redo(connection, now, again, before, hidden)
        if before is None:
            before = since  # the first pass: the back-fill goes backwards from where it started
        backfilled = 0
        if not done:
            backfilled, before, done = backfill(connection, now, before, hidden)
        take_marks(connection, marks)
        connection.execute(
            "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = %s,"
            " redo_before = %s WHERE id = 1",
            (end if through is None else max(end, through), before, done, again),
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
