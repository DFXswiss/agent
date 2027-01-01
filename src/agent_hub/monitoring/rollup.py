"""5-minute rollups and retention of the metric samples (02-data-model.md section 2.8, 08-monitoring.md section 4).

`metric_sample` keeps the raw samples for 7 h (48 h before HOT-37: only the rollups are kept for longer, ADR-111
section 3), `metric_rollup` one row per entity and 5-minute bucket for 90 days.
A bucket starts at a multiple of 300 s since the epoch and holds the samples with `bucket <= ts < bucket + 300 s`.
Per bucket the rollup keeps

- gauges (`cpu_ratio`, memory, disk, `free_mem_bytes`; the CPU health of CPU-HEALTH:
  `cpu_busy_ratio`, `cpu_job_busy_ratio`, `cpu_psi_some_avg10`, `load1`; the memory inside a VM, `MEMORY_GAUGES`):
  the average and the maximum of the non-null values (null when the bucket has none); `cpu_ratio` of the cores a
  sample measured (`cores`: the host value, else the guest's busy share times the vCPUs);
- counters (`net_rx_bytes`, `net_tx_bytes`, `cpu_psi_some_total_usec`, `oom_kills` of the memory inside a VM) and
  `uptime_seconds`: the value of the newest sample that has one;
- `reachable`, `state` and `device_id`: the newest sample's value; `samples`: the number of samples.

The samples of a work VM that did not run (`RAN`) are left out: a bucket with only such samples has no rollup.

`roll_up` is one pass of the job (`agent_hub.monitoring.jobs`), in one transaction: it locks the cursor row (one pass
at a time across hub processes), recomputes from the raw rows every bucket touched by a sample that counts (`RAN`)
received since the cursor (minus `LATE_COMMIT_SECONDS` for transactions that committed after a pass read the
table), moves the cursor to its start - the `statement_timestamp()` of a statement it runs once it holds the lock
(`STARTED`) - and prunes raw rows older than 7 h (at most `PRUNE_BATCH` per pass, so a backlog goes in
short steps) and rollups older than 90 days. A pruned rollup moves to `hub.metric_rollup_removed` (rule E-66,
migration `20261210092541_removed_archives`); of the pruned raw samples only those no rollup took in move to
`hub.metric_sample_removed` (`RAN` false, or received after the newest sample the rollup of their bucket took in under
the pass's late-commit bound - `metric_rollup.received_through` (`TAKEN_IN_THROUGH`), NULL for a rollup written before
that column -, or a bucket without a rollup:
decision B of 2026-12-14, migration `20261214164822_narrow_archives`); the others are summed up in their rollup. The
retention bounds what the readers of the live tables load. The timelines of jobs (`hub.job_memory`, JOB-TIMELINE) are
kept as they are: no job prunes them (E-66). Recomputing is idempotent; after an outage the pass
catches up with everything received meanwhile. A bucket that already has a rollup is only replaced while all its raw
samples are still kept (bucket start within the raw retention): a late sample of an older bucket would otherwise
replace the complete rollup by one built from that sample alone.

The totals of a task (ADR-477 section 2): in the same transaction the pass folds the rollups of sessions and work VMs
that became final - buckets that start before the start of the bucket at the raw retention's edge - into
`metric_total` (`fold`, from `metric_rollup_cursor.folded_through` on, a backlog in steps of `FOLD_BATCH` rollups per
pass) and prunes the raw samples only up to what it folded (`prune_bound`), so every bucket not yet folded keeps the
raw samples that name a work VM's session. Folding exactly once per bucket keeps the totals of a task after the rollups
are gone (90 days). The same fold adds the network egress of those buckets - the increase of the `net_tx_bytes`
counter - to `reservation_counter` at the egress price of each bucket's start (`EGRESS_FOLD`, ADR-477 section 7), and
the same bytes to `hub.cost_hour` at the UTC hour of each bucket's start (`EGRESS_HOURS`, ADR-1010 section 4).

The two-hour rollups of devices, sessions and work VMs (`metric_rollup_2h`, migration
`20261214200254_metric_rollup_2h`, read by `agent_hub.monitoring.capacity`): in the same transaction, right after the
5-minute rollups and before the cursor moves, the pass recomputes every two-hour bucket that a sample received since
the cursor touches, from the 5-minute rollups of the bucket (`COARSE_FILL`). A row holds sums of the per-row terms of
`COARSE_TERMS` - per gauge the samples that measured it and its average times its samples, the CPU seconds and
core-seconds of ADR-477 section 2 - in `numeric`, so a window summed from these rows equals the same window summed
from the 5-minute rows exactly. The history before the table is back-filled by the same pass, `COARSE_BACKFILL` per
pass backwards from the end of the two-hour bucket of its first run (`backfill_coarse`,
`metric_rollup_cursor.coarse_before`: the start of the oldest bucket done, the epoch once nothing older is left); it
is restartable, because the bound moves in the transaction of the rows it covers. Readers use the two-hour rows only
from that bound on (`agent_hub.monitoring.capacity.progress`). No job deletes a two-hour row.

The device steps of the free capacity chart (`device_capacity_step`, migration `20261214230136_device_capacity_step`):
in the same way the pass recomputes, for every device and step length of `DEVICE_STEPS`, each step a received sample
touches (`STEP_FILL`) - the device's averaged CPU and memory by the chart's own expression over the 5-minute rollups of
the step - and back-fills the history (`backfill_steps`, `metric_rollup_cursor.steps_before`, steps of
`STEPS_SECONDS`). No job deletes such a row.

The hours of the hourly charts of the used device capacity (`runner_usage_hour`, migration
`20261215132200_runner_usage_hour`, read by `agent_hub.monitoring.runner_hours`): after the runner usage, the pass
recomputes every UTC hour a received sample or a newly recorded CI VM touches (`NAMED_HOURS`, `HOURS_FILL`) - per
workgroup, owner and kind (`HOUR_KINDS`: a session, a work VM, a CI VM that `hub.ci_vm` names) the core-seconds of the
5-minute rollups, their sums per workgroup, hour and kind (`runner_usage_hour_kind`), per workgroup, hour and person
(`runner_usage_person_hour`) and per workgroup, UTC day and person (`runner_usage_person_day`) - and back-fills the
history the same way (`backfill_hours`, `HOURS_RANGE`, `metric_rollup_cursor.hours_before`), never below the bound of
`runner_usage_entity`. A key an hour no longer holds keeps its row with 0; no job deletes such a row.

The marks of the fleet's charts (`hub.fleet_work_mark`, migrations `20261228004001_fleet_work_mark` and
`20261228015409_fleet_marked_through`, read by `agent_hub.platform.fleet_steps`): at the end of the pass, in its
transaction, the pass marks every longest step of the fleet's charts (`FLEET_STEP_SECONDS`) but the one that holds its
clock whose sessions' and work VMs' rollups it wrote (`mark_fleet_steps`), and records in
`metric_rollup_cursor.fleet_marked_through` the cursor up to which it marked. A pass that finds that column NULL or
other than the cursor it locked follows a writer that set no marks (the release before): it marks every longest step
of the rollups' retention once more (`FLEET_MARK`, `generate_series`); the pass of the fleet's steps recomputes them
at eight per pass, those that reach the retention edge within a day first. No mark is deleted.

Every statement of the pass stays within ADR-1191's maximum (#2074, #2752): the pass reads the buckets of the received
samples once (`read_touched`, in slices), and every recompute takes the keys that follow from them as parameters, a
chunk, an hour, a two-hour bucket or a day per statement; the back-fills, the fold and the prunes go in such steps
too. Limit: this is not proven for the passes that fold a history not folded yet, where one statement took over 100 ms
in three of five runs, in two of them while the disk stalled, nor for the pass after hours of standstill, where
`PRUNE_SAMPLES` took 136.4 ms once on a test VM with 2 cores (`docs/platform/hub-call-inventory/F-PR2752.md`).
Statements that found the touched rows themselves, with the cursor in a subquery, made the planner expect a third of
the samples and read the whole history of rollups for them. The pass stays one transaction: the archive rule of the
pruned samples (`agent_hub.storage.classes._BUILT_BEFORE`) needs the prune and the cursor's move in the same one.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import psycopg

Connection = psycopg.Connection[Any]
Key = tuple[str, str, datetime]
"""An entity's kind and ID and the start of a bucket."""
KEY_NAMES = ("kinds", "ids", "buckets")
"""The parameters a chunk of keys fills (`_chunks`)."""
BUCKET_SECONDS = 300
RAW_RETENTION = timedelta(hours=7)
"""An hour above the longest raw range of the web (6 h, step 60): its window ends up to a step after the browser's
clock, and the request reaches the hub later - the start must stay within the raw retention by the hub's clock."""
PRUNE_BATCH = 50_000
"""Raw rows deleted per pass at most (the job runs every 5 minutes, so a backlog goes in steps); only those no rollup
took in are copied to the archive (decision B of 2026-12-14, migration `20261214164822_narrow_archives`)."""
PRUNE_CHUNK = 2_500
"""Raw rows one statement deletes (#2752): the trigger looks up the rollup of each, and 50,000 at once took 330-410
ms."""
PRUNE_ROLLUPS_CHUNK = 1_000
"""Rollups one statement deletes: the trigger copies each to `hub.metric_rollup_removed`."""
PRUNE_SAMPLES = (
    "DELETE FROM hub.metric_sample WHERE ctid = ANY(ARRAY(SELECT ctid FROM hub.metric_sample"
    " WHERE ts >= %(low)s AND ts < %(before)s ORDER BY ts LIMIT %(rows)s)) RETURNING ts"
)
"""Delete the oldest `rows` rows from `low` on before `before` (by the index on `ts`). Each table is written out, so
the guard of the deletes (`tests/platform/hub/storage/test_history.py`) sees which one a statement empties."""
PRUNE_ROLLUPS = (
    "DELETE FROM hub.metric_rollup WHERE ctid = ANY(ARRAY(SELECT ctid FROM hub.metric_rollup"
    " WHERE ts >= %(low)s AND ts < %(before)s ORDER BY ts LIMIT %(rows)s)) RETURNING ts"
)
"""As `PRUNE_SAMPLES`, for the rollups."""
LONG_AGO = datetime.min.replace(tzinfo=UTC)
ROLLUP_RETENTION = timedelta(days=90)
LATE_COMMIT_SECONDS = 300

MEMORY_GAUGES = (
    "guest_mem_total_bytes",
    "guest_mem_available_bytes",
    "swap_total_bytes",
    "mem_psi_some_avg10",
    "mem_psi_full_avg10",
    "mem_psi_some_avg60",
    "mem_psi_full_avg60",
)
"""The memory inside a VM or work VM kept as series (08-monitoring.md section 1.1, migration
`20261210090918_cpu_health`); its counter `oom_kills` is one of `LAST_VALUES`."""
GAUGES = (
    "cpu_ratio",
    "mem_used_bytes",
    "mem_limit_bytes",
    "disk_used_bytes",
    "disk_limit_bytes",
    "free_mem_bytes",
    "cpu_busy_ratio",
    "cpu_job_busy_ratio",
    "cpu_psi_some_avg10",
    "load1",
    *MEMORY_GAUGES,
)
LAST_VALUES = ("net_rx_bytes", "net_tx_bytes", "uptime_seconds", "cpu_psi_some_total_usec", "oom_kills")
DISK_PEAKS = ("guest_root_used_bytes", "guest_task_used_bytes")
"""The guest's file systems kept as their peak in a bucket (DISK-SERIES, #1865, migration `20261219200000_disk_series`):
the most a job wrote never disappears in an average."""
DISK_LOWS = (
    "guest_root_avail_bytes",
    "guest_task_avail_bytes",
    "guest_root_inodes_free",
    "guest_task_inodes_free",
    "disk_avail_bytes",
    "host_work_avail_bytes",
)
"""Kept as their lowest value in a bucket: the least room a job had (its low watermark)."""


def disk_measured(sample: str) -> str:
    """The samples (alias `sample`, or empty for the bare columns) of an entity whose disk is measured."""
    prefix = f"{sample}." if sample else ""
    return f"{prefix}entity_kind IN ('device', 'vm', 'workvm')"


def disk_probed(sample: str) -> str:
    """The samples (alias `sample`, or empty) that carried the disk (`DISK_PROBED`)."""
    p = f"{sample}." if sample else ""
    return (
        f"coalesce({p}disk_guest_probe = 'ok' OR ({p}entity_kind = 'device' AND {p}disk_host_probe = 'ok')"
        f" OR ({p}entity_kind IN ('vm', 'workvm') AND {p}disk_guest_probe = 'not_running'"
        f" AND {p}disk_host_probe = 'ok'), false)"
    )


DISK_MEASURED_KIND = disk_measured("s")
"""The entities whose disk is measured: a device (its volume) and every VM (its guest); a session is none."""
DISK_PROBED = disk_probed("s")
"""A sample with the disk (the bucket's `disk_probed`): a VM whose guest was read, a stopped VM whose guest cannot
answer but whose disk the host read (no gap then), a device whose volume was read; a work VM whose task volume could
not be read (`task_unreadable`) is missing. Every
other sample of a measured entity - also one of a runner before DISK-SERIES, which sends no status - counts as missing
(`disk_missing`): a gap is counted, never left out - `coalesce`, so a sample without any status (NULL) is missing
rather than neither."""
# Integer gauges are stored rounded; the averages of `cpu_ratio`, the CPU health (CPU-HEALTH: busy shares, CPU pressure,
# load) and the memory pressure inside a VM are `real` columns.
_REAL_AVERAGES = frozenset(
    {
        "cpu_ratio",
        "cpu_busy_ratio",
        "cpu_job_busy_ratio",
        "cpu_psi_some_avg10",
        "load1",
        *(name for name in MEMORY_GAUGES if name.startswith("mem_psi_")),
    }
)
_ROUNDED_AVERAGES = _REAL_AVERAGES - {"cpu_ratio"}
"""The `real` averages of CPU-HEALTH and of the memory inside a VM, computed in `numeric` and rounded to 6 decimals:
the `float8` average of subnormal `real` samples (a forged tiny value) cannot be cast back to `real` and would abort
every rollup pass. `cpu_ratio` keeps its plain `avg`."""


def cores(sample: str) -> str:
    """The cores the raw sample `sample` (an alias, or empty for the bare columns) measured, 1.0 = one core: the
    runner's host value `cpu_ratio`, else the busy share of the vCPUs measured inside the guest (`cpu_busy_ratio`) times
    the configured vCPUs (`cpus`) - the only CPU figure of a work VM or CI VM whose host process the runner cannot read
    (slot accounts, `agent_runner.metrics.workvm`); null when the sample has neither. Every reader of the cores of a raw
    sample and the 5-minute rollup's `cpu_ratio_*` take this one expression, so a work VM counts as a session counts."""
    prefix = f"{sample}." if sample else ""
    return f"coalesce({prefix}cpu_ratio, ({prefix}cpu_busy_ratio * {prefix}cpus)::real)"


def _value(name: str) -> str:
    """The value of the gauge `name` of a raw sample `s`: its column, the cores for `cpu_ratio` (`cores`)."""
    return cores("s") if name == "cpu_ratio" else f"s.{name}"


def _average(name: str) -> str:
    if name in _ROUNDED_AVERAGES:
        return f"round(avg({_value(name)})::numeric, 6)::real"
    if name in _REAL_AVERAGES:
        return f"avg({_value(name)})"
    return f"round(avg({_value(name)}))::bigint"


def _start(moment: datetime, seconds: int) -> datetime:
    """The start of the span of `seconds` (counted from the epoch) that holds `moment` (UTC)."""
    return datetime.fromtimestamp(int(moment.timestamp() // seconds) * seconds, UTC)


def _starts(moments: Iterable[datetime], seconds: int) -> list[datetime]:
    """The starts of the spans of `seconds` that hold `moments`, each once, in order."""
    return sorted({_start(moment, seconds) for moment in moments})


def _spans(since: datetime, before: datetime, seconds: int) -> Iterator[tuple[datetime, datetime]]:
    """`[since, before)` in spans of `seconds`, the last cut at `before`: each what one back-fill statement reads."""
    while since < before:
        end = min(since + timedelta(seconds=seconds), before)
        yield since, end
        since = end


@dataclass(frozen=True)
class Touched:
    """The 5-minute buckets of the samples a pass takes in: those received after `low`, the cursor less
    `LATE_COMMIT_SECONDS`, each bucket with whether one of these samples counts (`RAN`)."""

    low: datetime
    buckets: dict[Key, bool]

    def counted(self) -> list[Key]:
        """The buckets a sample that counts touches, in key order: those the pass rolls up."""
        return sorted(key for key, counts in self.buckets.items() if counts)

    def starts(self, kinds: Collection[str], seconds: int) -> set[datetime]:
        """The starts of the spans of `seconds` (a multiple of a bucket) the samples of `kinds` touch."""
        return {_start(moment, seconds) for moment in {key[2] for key in self.buckets if key[0] in kinds}}


def bucket_start(moment: datetime) -> datetime:
    """The start of the 5-minute bucket that holds `moment` (UTC)."""
    return _start(moment, BUCKET_SECONDS)


def _aggregates() -> tuple[list[str], list[str]]:
    columns: list[str] = []
    values: list[str] = []
    for name in GAUGES:
        columns += [f"{name}_avg", f"{name}_max"]
        values += [_average(name), f"max({_value(name)})"]
    for name in LAST_VALUES:
        columns.append(name)
        values.append(f"(array_agg(s.{name} ORDER BY s.ts DESC) FILTER (WHERE s.{name} IS NOT NULL))[1]")
    for name in DISK_PEAKS:
        columns.append(f"{name}_max")
        values.append(f"max(s.{name})")
    for name in DISK_LOWS:
        columns.append(f"{name}_min")
        values.append(f"min(s.{name})")
    columns += ["disk_probed", "disk_missing"]
    values += [
        f"count(*) FILTER (WHERE {DISK_PROBED})",
        f"count(*) FILTER (WHERE {DISK_MEASURED_KIND} AND NOT {DISK_PROBED})",
    ]
    return columns, values


WORKVM_RAN = ("starting", "running")
"""The states of a work VM sample that are runtime. The runner also samples a stopped work VM (`stopping`, `stopped`,
`deleting`) for its sizes in the platform overview (13-work-vm.md section 10); those samples stay raw samples and never
reach a rollup, so they add no measured seconds to a task (ADR-477 section 2), as before they were sent."""


def ran(sample: str) -> str:
    """The raw samples (alias `sample`, or empty for the bare columns) that count: every sample but that of a work VM
    that did not run (`WORKVM_RAN`)."""
    p = f"{sample}." if sample else ""
    states = ", ".join(f"'{state}'" for state in WORKVM_RAN)
    return f"({p}entity_kind <> 'workvm' OR {p}state IS NULL OR {p}state IN ({states}))"


RAN = ran("s")


def raw_buckets(gauges: tuple[str, ...], where: str) -> str:
    """The 5-minute rollup rows `ROLLUP` writes for the raw samples `s` that match `where`, before a pass wrote them:
    `entity_kind, entity_id, ts` (the bucket), `samples` and `<gauge>_avg` of each of `gauges`, by the same expressions
    and stored as the same types - a reader of the newest buckets gets exactly what it reads once they are rolled up."""
    averages = "".join(
        f", {_average(name)}{'::real' if name in _REAL_AVERAGES - _ROUNDED_AVERAGES else ''} AS {name}_avg"
        for name in gauges
    )
    return (
        "SELECT s.entity_kind, s.entity_id, to_timestamp(floor(extract(epoch FROM s.ts) / 300) * 300) AS ts,"
        f" count(*) AS samples{averages} FROM hub.metric_sample s WHERE {where} AND {RAN} GROUP BY 1, 2, 3"
    )


_COLUMNS, _VALUES = _aggregates()
_UPDATED = ("device_id", "samples", *_COLUMNS, "reachable", "state", "received_through")
"""`received_through` is the newest `received_at` of the raw samples the rollup took in, under the pass's late-commit
bound (`TAKEN_IN_THROUGH`; migration `20261214164822_narrow_archives`): the archive trigger of `metric_sample` copies a
deleted sample unless it counts (`RAN`) and was received no later than that - a sample that arrived after its bucket's
rollup became final reached no rollup and is kept."""
LOCK = "SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1 FOR UPDATE"
"""The cursor's lock: one pass at a time across hub processes. It returns the cursor, which `TOUCHED` takes as its
parameter `since` (the pass moves the cursor only after `ROLLUP`)."""
STARTED = "SELECT statement_timestamp()"
"""The start of a pass, read in a statement after `LOCK` returned: PostgreSQL does not hand the cursor row to waiting
passes in the order their locking statements began, but a statement that begins once the lock is held begins after the
pass that held it committed, so the start is later than the cursor that pass left. A cursor ahead of the database's
clock (a clock stepped back) is replaced by the clock, as before #1279."""
TAKEN_IN_THROUGH = "least(max(s.received_at), %(started)s - make_interval(secs => %(late)s))"
"""`received_through` of a rollup the pass writes: the newest `received_at` it took in, but at most the pass's start
(`STARTED`) minus `LATE_COMMIT_SECONDS`. `received_at` is the start of the inserting transaction, not its commit: a
sample whose transaction started before the newest one the pass read but committed after the pass is not in the
rollup, and only below this bound does the pass assume, as its cursor does, that every transaction has committed. A
sample received later counts as not taken in until a later pass raises the bound; if its bucket is final by then, it is
copied."""
TOUCHED = (
    "SELECT n.entity_kind, n.entity_id, date_bin('300 seconds', n.ts, timestamptz 'epoch') AS bucket,"
    f" bool_or({ran('n')}) AS counts"
    " FROM hub.metric_sample n WHERE n.received_at > %(low)s AND n.received_at <= %(high)s GROUP BY 1, 2, 3"
)
"""The buckets of the samples received in `(low, high]`, read through `received_at`'s index, each with whether one of
those samples counts (`RAN`): one slice of what a pass recomputes (`read_touched`). The bucket start is `date_bin` from
the epoch, the same moment as `to_timestamp(floor(extract(epoch FROM ts) / 300) * 300)` without that expression's
`numeric` arithmetic for every sample read (#2074)."""
SLICE_END = (
    "SELECT received_at FROM hub.metric_sample WHERE received_at > %(low)s ORDER BY received_at OFFSET %(rows)s LIMIT 1"
)
"""The end of the next slice of `read_touched`: the `received_at` of the sample `SLICE_ROWS` places after `low`
(`received_at`'s index), none when fewer samples follow."""
SLICE_ROWS = 10_000
"""The samples `TOUCHED` reads in one statement (#2074), bounded by rows, not by time: a runner that reconnects after an
outage sends hours of samples within a minute (`agent_runner.metrics.outbox`), and a slice of one minute of
`received_at` then held 436,080 samples (178.5 and 215.7 ms). A slice ends at the `received_at` of its last sample and
takes every sample received at that moment too, so it holds at most `SLICE_ROWS` and the rest of one push transaction;
10,000 samples take some 3 ms on a work VM with 1 core."""
INFINITY = datetime.max.replace(tzinfo=UTC)
"""The open end of the last slice of `read_touched`."""
CHUNK = 250
"""The touched keys one statement takes. For the buckets of `ROLLUP` (#2074): its time follows the buckets it rolls up,
about 40 µs each on a work VM with 1 core (chunks of 500 took 13-30 ms in a pass, but up to 81 ms in a catch-up pass
over hours of history), so a chunk stays far within ADR-1191's maximum however many buckets a pass touches. Likewise the
two-hour buckets of `COARSE_FILL`, the device steps of `STEP_FILL`, the buckets of `USAGE_ENTITY_FILL` and the VMs of
`NAMED_HOURS` (#2752)."""
ROLLUP = (
    "WITH touched AS (SELECT * FROM unnest(%(kinds)s::text[], %(ids)s::text[], %(buckets)s::timestamptz[])"
    " AS t(entity_kind, entity_id, bucket))"
    f" INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, {', '.join(_UPDATED)})"
    " SELECT s.entity_kind, s.entity_id, t.bucket, (array_agg(s.device_id ORDER BY s.ts DESC))[1], count(*),"
    f" {', '.join(_VALUES)},"
    " (array_agg(s.reachable ORDER BY s.ts DESC))[1], (array_agg(s.state ORDER BY s.ts DESC))[1],"
    f" {TAKEN_IN_THROUGH}"
    " FROM touched t CROSS JOIN LATERAL (SELECT * FROM hub.metric_sample s WHERE s.entity_kind = t.entity_kind"
    " AND s.entity_id = t.entity_id AND s.ts >= t.bucket AND s.ts < t.bucket + interval '300 seconds'"
    f" AND {RAN} OFFSET 0) s"
    " GROUP BY s.entity_kind, s.entity_id, t.bucket"
    f" ON CONFLICT (entity_kind, entity_id, ts) DO UPDATE SET"
    f" {', '.join(f'{name} = EXCLUDED.{name}' for name in _UPDATED)}"
    " WHERE hub.metric_rollup.ts >= %(complete)s"
)
"""The rollups of one chunk of touched buckets (`TOUCHED`, at most `CHUNK`, as the arrays `kinds`, `ids` and
`buckets`). ADR-1191 (#2074): each touched bucket reads its own five minutes of samples through the primary key
(`LATERAL`; `OFFSET 0` keeps the planner from pulling it up into a plain join), run without JIT (`roll_up_buckets`).
Before #2074 one statement found the touched buckets with the cursor read in a subquery - the planner guessed a third
of the table (190,753 samples for some thousand, 55,815 buckets for 800) - and joined them to every raw sample: at 400
work VMs over 568,000 raw samples, with the 1,200 buckets a pass touches, 311-365 ms (a merge join, JIT compiled);
read through the key in one statement it still took 208-307 ms for the 5,451 buckets of 1,817 work VMs over 2,580,140
raw samples (production's raw table). The figures are in #2074.
Only a sample that counts (`RAN`) touches its bucket: the rollup takes in only such samples, so a sample that
does not count changes no rollup. A rollup the pass builds after a sample of its bucket was pruned therefore took in a
counted sample received after the cursor less `LATE_COMMIT_SECONDS`, and the pass's start (`STARTED`) is not before
that cursor, which is the start of the pruning pass or later; so its `received_through` is later than that pruned
sample's `removed_at` less `LATE_COMMIT_SECONDS` (`agent_hub.storage.classes._BUILT_BEFORE`). Before #1279 a
sample of a stopped work VM touched its bucket too and could make the pass build a rollup of a bucket without one from
older counted samples still raw in it, which `sample-archive` then took as the rollup that took in an archived sample of
that bucket."""


SAMPLE_SECONDS = 15
"""The sampling interval of the runner (08-monitoring.md section 1): one sample stands for this many seconds."""
TOTAL_KINDS = ("session", "workvm")
"""The entities whose consumption counts for a task (ADR-477): its sessions and their work VMs."""
_COVERED = f"least(r.samples * {SAMPLE_SECONDS}, {BUCKET_SECONDS})"
FIGURES = (
    ("samples", "sum(r.samples)"),
    ("measured_seconds", f"sum({_COVERED})"),
    ("cpu_seconds", f"coalesce(sum({_COVERED}) FILTER (WHERE r.cpu_ratio_avg IS NOT NULL), 0)"),
    ("cpu_core_seconds", f"sum(r.cpu_ratio_avg::float8 * {_COVERED})"),
    ("cpu_peak", "max(r.cpu_ratio_max)"),
    ("mem_seconds", f"coalesce(sum({_COVERED}) FILTER (WHERE r.mem_used_bytes_avg IS NOT NULL), 0)"),
    ("mem_byte_seconds", f"sum(r.mem_used_bytes_avg::float8 * {_COVERED})"),
    ("mem_peak_bytes", "max(r.mem_used_bytes_max)"),
    ("first_at", "min(r.ts)"),
    ("last_at", "max(r.ts)"),
)
"""The consumption of the rollup rows `r` of one entity (ADR-477 section 2): per bucket its samples cover 15 s each, at
most the bucket; the integrals are the bucket's average times the seconds it covers (an unmeasured value adds nothing
and no seconds; no value at all is NULL, never 0)."""
FIGURE_NAMES = tuple(name for name, _ in FIGURES)
FIGURES_SQL = ", ".join(f"{value} AS {name}" for name, value in FIGURES)
_ADDED = ("samples", "measured_seconds", "cpu_seconds", "mem_seconds")
_NULLABLE_SUMS = ("cpu_core_seconds", "mem_byte_seconds")


def _merge(name: str) -> str:
    old, new = f"hub.metric_total.{name}", f"EXCLUDED.{name}"
    if name in _ADDED:
        return f"{name} = {old} + {new}"
    if name in _NULLABLE_SUMS:
        return f"{name} = CASE WHEN {old} IS NULL THEN {new} ELSE {old} + coalesce({new}, 0) END"
    return f"{name} = {'least' if name == 'first_at' else 'greatest'}({old}, {new})"


def owners(source: str) -> str:
    """The owner of each entity `(entity_kind, entity_id)` of the relation `source`: `entity_kind, entity_id,
    session_id, task_id` - a session is its own, a work VM belongs to the session of its newest raw sample (else the
    session its totals were folded for); an entity without a session row is not attributable and has no row."""
    return (
        f"SELECT o.entity_kind, o.entity_id, s.id AS session_id, s.task_id FROM {source} o JOIN hub.session s"
        " ON o.entity_kind = 'session' AND s.id::text = o.entity_id"
        f" UNION ALL SELECT o.entity_kind, o.entity_id, s.id, s.task_id FROM {source} o LEFT JOIN LATERAL"
        " (SELECT m.session_id FROM hub.metric_sample m WHERE m.entity_kind = 'workvm' AND m.entity_id = o.entity_id"
        " ORDER BY m.ts DESC LIMIT 1) w ON true"
        " LEFT JOIN hub.metric_total k ON k.entity_kind = 'workvm' AND k.entity_id = o.entity_id"
        " JOIN hub.session s ON s.id = coalesce(w.session_id, k.session_id) WHERE o.entity_kind = 'workvm'"
    )


_SESSION_ID = "^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"
"""The text of a session's ID as PostgreSQL writes it."""


def owned(entity: str) -> str:
    """`CROSS JOIN LATERAL` the session `s` the entity of the alias `entity` counts for, by the rule of `owners`: each
    entity by the keys of `hub.metric_sample`, `hub.metric_total` and `hub.session` (`OFFSET 0`), whatever number of
    entities the planner expects (#2752). `owners` compares the text of every session's ID with the entities, and the
    entities joined to it again; where the planner expects one entity it reads all sessions once per entity (460 ms for
    94 entities and 42,192 sessions)."""
    return (
        f" CROSS JOIN LATERAL (SELECT s.id AS session_id, s.task_id, s.org_id, s.wg_id, s.owner_id FROM hub.session s"
        f" WHERE s.id = CASE {entity}.entity_kind"
        f" WHEN 'session' THEN CASE WHEN {entity}.entity_id ~ '{_SESSION_ID}' THEN {entity}.entity_id::uuid END"
        " WHEN 'workvm' THEN coalesce((SELECT m.session_id FROM hub.metric_sample m WHERE m.entity_kind = 'workvm'"
        f" AND m.entity_id = {entity}.entity_id ORDER BY m.ts DESC LIMIT 1),"
        " (SELECT k.session_id FROM hub.metric_total k"
        f" WHERE k.entity_kind = 'workvm' AND k.entity_id = {entity}.entity_id)) END OFFSET 0) s"
    )


_NET_TX_LAST = "(array_agg(r.net_tx_bytes ORDER BY r.ts DESC) FILTER (WHERE r.net_tx_bytes IS NOT NULL))[1]"
FOLD = (
    f"WITH e AS (SELECT r.entity_kind, r.entity_id, {FIGURES_SQL}, {_NET_TX_LAST} AS net_tx_last"
    " FROM hub.metric_rollup r WHERE r.entity_kind = ANY(%(kinds)s) AND r.ts >= %(since)s AND r.ts < %(through)s"
    " GROUP BY r.entity_kind, r.entity_id),"
    f" linked AS (SELECT e.*, s.session_id, s.task_id FROM e{owned('e')})"
    " INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id,"
    f" {', '.join(FIGURE_NAMES)}, net_tx_last)"
    f" SELECT entity_kind, entity_id, session_id, task_id, {', '.join(FIGURE_NAMES)}, net_tx_last FROM linked"
    " ON CONFLICT (entity_kind, entity_id) DO UPDATE SET session_id = EXCLUDED.session_id,"
    f" task_id = EXCLUDED.task_id, {', '.join(_merge(name) for name in FIGURE_NAMES)},"
    " net_tx_last = coalesce(EXCLUDED.net_tx_last, hub.metric_total.net_tx_last)"
    " RETURNING entity_kind, entity_id"
)
"""Fold the final rollups of `[since, through)` into `metric_total` (ADR-477 section 2), each entity to its owner
(`owned`); `net_tx_last` keeps the newest egress counter, where the next fold's egress continues (`EGRESS_FOLD`)."""


def egress_deltas(where: str, rollups: str = "hub.metric_rollup") -> str:
    """The egress of each rollup row `r` that matches `where` and has an egress counter (ADR-477 section 7):
    `entity_kind, entity_id, ts, bytes` - the counter's increase over the entity's previous rollup (the previous fold's
    `metric_total.net_tx_last` for the first row); a counter below its predecessor started again (a restart) and counts
    from 0, as does the first counter of an entity."""
    return (
        "SELECT d.entity_kind, d.entity_id, d.ts,"
        " CASE WHEN d.prev IS NULL OR d.tx < d.prev THEN d.tx ELSE d.tx - d.prev END AS bytes"
        " FROM (SELECT r.entity_kind, r.entity_id, r.ts, r.net_tx_bytes AS tx, coalesce(lag(r.net_tx_bytes)"
        " OVER (PARTITION BY r.entity_kind, r.entity_id ORDER BY r.ts), k.net_tx_last) AS prev"
        f" FROM {rollups} r LEFT JOIN hub.metric_total k ON k.entity_kind = r.entity_kind"
        f" AND k.entity_id = r.entity_id WHERE r.net_tx_bytes IS NOT NULL AND {where}) d"
    )


def egress_price(moment: str) -> str:
    """The ID of the egress price in force at `moment` (an SQL time), 0 where none was: a bucket keeps the price in
    force at its start."""
    return (
        "coalesce((SELECT m.id FROM hub.market_price m WHERE m.resource = 'egress'"
        f" AND m.valid_from <= {moment} ORDER BY m.valid_from DESC LIMIT 1), 0)"
    )


EGRESS_VM_KIND = "CASE h.entity_kind WHEN 'session' THEN 'session' ELSE 'work' END"
"""The `reservation_counter.vm_kind` of an entity's egress: a session's own (its model requests), a work VM's."""
EGRESS_OF = (
    "WITH x AS (SELECT d.*, "
    + egress_price("d.ts")
    + " AS price_id FROM ("
    + egress_deltas("r.entity_kind = ANY(%(kinds)s) AND r.ts >= %(since)s AND r.ts < %(through)s")
    + ") d WHERE d.bytes > 0)"
)
"""The egress of the final rollups of `[since, through)` (`x`: per entity and bucket its bytes and the price of the
bucket's start): the source of `EGRESS_FOLD` and `EGRESS_HOURS`, which add it up per entity before they look up the
entity's owner (`owned`)."""
EGRESS_HOURS = (
    EGRESS_OF + ", h AS MATERIALIZED (SELECT x.entity_kind, x.entity_id,"
    " to_timestamp(floor(extract(epoch FROM x.ts) / 3600) * 3600) AS hour, x.price_id, sum(x.bytes) AS bytes FROM x"
    " GROUP BY 1, 2, 3, 4)"
    " INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, price_id, quantity)"
    " SELECT h.hour, s.session_id, s.task_id, s.org_id, s.wg_id, 'egress', h.price_id, sum(h.bytes)"
    f" FROM h{owned('h')} GROUP BY h.hour, s.session_id, s.task_id, s.org_id, s.wg_id, h.price_id"
    " ON CONFLICT (hour, session_id, source, model_id, price_id, spread)"
    " DO UPDATE SET quantity = hub.cost_hour.quantity + EXCLUDED.quantity"
)
"""Add the egress of the final rollups of `[since, through)` to `hub.cost_hour` (ADR-1010 section 4): per owner, the
UTC hour of each bucket's start and its price, in bytes - the same bytes `EGRESS_FOLD` adds to `reservation_counter`,
in the same transaction."""
EGRESS_FOLD = (
    EGRESS_OF + ", h AS MATERIALIZED (SELECT x.entity_kind, x.entity_id, x.price_id, sum(x.bytes) AS bytes FROM x"
    " GROUP BY 1, 2, 3)"
    " INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
    f" SELECT s.session_id, h.entity_id, {EGRESS_VM_KIND}, 'egress', h.price_id, h.bytes FROM h{owned('h')}"
    " ON CONFLICT (session_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.reservation_counter.quantity + EXCLUDED.quantity"
)
"""Add the egress of the final rollups of `[since, through)` to `reservation_counter` (ADR-477 section 7): per owner,
entity and the price in force at each bucket's start, in bytes. Runs before `FOLD`, which moves `net_tx_last`."""
FOLD_END = (
    "SELECT ts FROM hub.metric_rollup WHERE ts >= %(since)s AND ts < %(through)s ORDER BY ts OFFSET %(rows)s LIMIT 1"
)
"""The bucket of the rollup `FOLD_ROWS` places after `since` (by the index on `ts`): the last bucket of the next slice
of `fold`; none when fewer follow."""
FOLD_ROWS = 1_000
"""The rollups a slice of `fold` reads before the bucket that ends it (#2752): the fold adds up whole buckets, so a
slice holds at most these and the rollups of one bucket. One statement over the whole span took 6 s for 1.5 million
rollups."""
FOLD_BATCH = 25_000
"""The rollups one pass folds at most, to a slice (as `PRUNE_BATCH`, a backlog goes in steps, #2752): some 8 hours of
production's, so only a longer standstill or a history not folded yet takes several passes. All 1.9 million of one in a
single pass kept its transaction open for about 30 s by hand."""
NEVER = datetime(1970, 1, 1, tzinfo=UTC)

COARSE_SECONDS = 7200
"""The two-hour bucket of `metric_rollup_2h`: a divisor of the steps of the long ranges of the capacity charts (2 h and
6 h), so a step is a whole number of buckets."""
COARSE_KINDS = ("device", "session", "workvm")
"""The entities of `metric_rollup_2h`: the devices of the capacity chart, the sessions and work VMs of the runner
usage."""
COARSE_BACKFILL = timedelta(days=2)
"""The span of 5-minute rollups one pass back-fills into `metric_rollup_2h`."""
COARSE_TERMS = (
    ("samples", "r.samples"),
    ("cpu_samples", "CASE WHEN r.cpu_ratio_avg IS NULL THEN 0 ELSE r.samples END"),
    ("cpu_sum", "(r.cpu_ratio_avg::float8 * r.samples)::numeric"),
    ("mem_used_samples", "CASE WHEN r.mem_used_bytes_avg IS NULL THEN 0 ELSE r.samples END"),
    ("mem_used_sum", "r.mem_used_bytes_avg::numeric * r.samples"),
    ("mem_limit_samples", "CASE WHEN r.mem_limit_bytes_avg IS NULL THEN 0 ELSE r.samples END"),
    ("mem_limit_sum", "r.mem_limit_bytes_avg::numeric * r.samples"),
    ("cpu_seconds", f"CASE WHEN r.cpu_ratio_avg IS NULL THEN 0 ELSE {_COVERED} END"),
    ("cpu_core_seconds", f"(r.cpu_ratio_avg::float8 * {_COVERED})::numeric"),
)
"""The terms of one 5-minute rollup row `r` that `metric_rollup_2h` sums per bucket (a sum of nulls is null): what a
reader adds up the same way from either table (`agent_hub.monitoring.capacity`)."""
COARSE_NAMES = tuple(name for name, _ in COARSE_TERMS)
_COARSE_COLUMNS = ("device_id", *COARSE_NAMES)
_COARSE_VALUES = ", ".join(("(array_agg(r.device_id ORDER BY r.ts DESC))[1]", *(f"sum({t})" for _, t in COARSE_TERMS)))
_COARSE_BUCKET = f"to_timestamp(floor(extract(epoch FROM {{ts}}) / {COARSE_SECONDS}) * {COARSE_SECONDS})"
_COARSE_UPSERT = (
    " ON CONFLICT (entity_kind, entity_id, ts) DO UPDATE SET"
    f" {', '.join(f'{name} = EXCLUDED.{name}' for name in _COARSE_COLUMNS)}"
)
_COARSE_INSERT = f"INSERT INTO hub.metric_rollup_2h (entity_kind, entity_id, ts, {', '.join(_COARSE_COLUMNS)})"
COARSE_FILL = (
    "WITH touched AS (SELECT * FROM unnest(%(kinds)s::text[], %(ids)s::text[], %(buckets)s::timestamptz[])"
    " AS t(entity_kind, entity_id, bucket))"
    f" {_COARSE_INSERT} SELECT r.entity_kind, r.entity_id, t.bucket, {_COARSE_VALUES}"
    " FROM touched t CROSS JOIN LATERAL (SELECT * FROM hub.metric_rollup r WHERE r.entity_kind = t.entity_kind"
    " AND r.entity_id = t.entity_id AND r.ts >= t.bucket"
    f" AND r.ts < t.bucket + make_interval(secs => {COARSE_SECONDS}) OFFSET 0) r"
    f" GROUP BY r.entity_kind, r.entity_id, t.bucket{_COARSE_UPSERT}"
    " WHERE hub.metric_rollup_2h.ts >= %(kept)s"
)
"""Recompute a chunk of the two-hour buckets touched by any sample received since the cursor, counted or not (the
cursor rule of `ROLLUP`, without its `RAN` filter: a recompute from unchanged rollups writes the same sums), each
from its own 5-minute rollups by their key (`LATERAL`, `OFFSET 0`, as `ROLLUP`; #2752). A row is
replaced only while every 5-minute rollup of its bucket is still in the live table (bucket start within
`ROLLUP_RETENTION`): a late sample of an older bucket would otherwise replace the complete sums by those of the rollups
that are left."""
COARSE_RANGE = (
    f"{_COARSE_INSERT} SELECT r.entity_kind, r.entity_id, {_COARSE_BUCKET.format(ts='r.ts')}, {_COARSE_VALUES}"
    " FROM hub.metric_rollup r WHERE r.entity_kind = ANY(%(kinds)s) AND r.ts >= %(since)s AND r.ts < %(before)s"
    f" GROUP BY r.entity_kind, r.entity_id, 3{_COARSE_UPSERT}"
)
"""Recompute the two-hour buckets of `[since, before)` (both bucket starts) from the 5-minute rollups: the back-fill,
one bucket per statement (#2752: two days in one statement took 250-370 ms)."""


DEVICE_STEPS = (300, 1800, 7200, 21600)
"""The steps of the free capacity chart that `device_capacity_step` holds (`24h`, `7d`, `30d`, `90d`). Each divides the
longest, so a bound at a multiple of it is a step boundary of every one."""
STEPS_SECONDS = DEVICE_STEPS[-1]
GAUGE_SUMS = (("cpu_sum", "cpu_samples"), ("mem_used_sum", "mem_used_samples"), ("mem_limit_sum", "mem_limit_samples"))
"""The averaged gauges of the capacity chart: per gauge the sum term of `COARSE_TERMS` and its samples."""
_COARSE_TERM = dict(COARSE_TERMS)
_STEP_VALUES = ", ".join(
    f"(sum({_COARSE_TERM[total]}) / NULLIF(sum({_COARSE_TERM[count]}), 0))::float8" for total, count in GAUGE_SUMS
)
"""A device's `cpu_ratio`, `mem_used_bytes` and `mem_limit_bytes` over its 5-minute rollups `r` in a step: the
expression the chart uses for a step it sums from them (`agent_hub.monitoring.capacity.device_steps`)."""
_STEP_COLUMNS = ("cpu_ratio", "mem_used_bytes", "mem_limit_bytes")
_STEP_BIN = "date_bin(make_interval(secs => {step}), {ts}, '1970-01-01T00:00:00Z')"
_STEP_INSERT = f"INSERT INTO hub.device_capacity_step (device_id, step, ts, {', '.join(_STEP_COLUMNS)})"
_STEP_UPSERT = (
    " ON CONFLICT (device_id, step, ts) DO UPDATE SET"
    f" {', '.join(f'{name} = EXCLUDED.{name}' for name in _STEP_COLUMNS)}"
)
STEP_FILL = (
    "WITH touched AS (SELECT * FROM unnest(%(ids)s::text[], %(steps)s::int[], %(buckets)s::timestamptz[])"
    " AS t(entity_id, step, bucket))"
    f" {_STEP_INSERT} SELECT t.entity_id::uuid, t.step, t.bucket, {_STEP_VALUES}"
    " FROM touched t CROSS JOIN LATERAL (SELECT * FROM hub.metric_rollup r WHERE r.entity_kind = 'device'"
    " AND r.entity_id = t.entity_id AND r.ts >= t.bucket AND r.ts < t.bucket + make_interval(secs => t.step)"
    " OFFSET 0) r"
    f" GROUP BY t.entity_id, t.step, t.bucket{_STEP_UPSERT} WHERE hub.device_capacity_step.ts >= %(kept)s"
)
"""Recompute a chunk of the device steps touched by the samples received since the cursor, as `COARSE_FILL` the two-hour
buckets (a step that starts before the rollup retention keeps its row)."""
STEP_RANGE = (
    f"{_STEP_INSERT} SELECT r.entity_id::uuid, l.step, {_STEP_BIN.format(step='l.step', ts='r.ts')}, {_STEP_VALUES}"
    " FROM hub.metric_rollup r CROSS JOIN unnest(%(steps)s::int[]) l(step) WHERE r.entity_kind = 'device'"
    f" AND r.ts >= %(since)s AND r.ts < %(before)s GROUP BY r.entity_id, l.step, 3{_STEP_UPSERT}"
)
"""Recompute the device steps of `[since, before)` (multiples of `STEPS_SECONDS`) from the 5-minute rollups: the
back-fill, one longest step per statement."""


_LAST_DAY = "(last_at AT TIME ZONE 'UTC')::date"
_USAGE_ENTITY = (
    "WITH m AS ({rows}), e AS (SELECT m.entity_kind, m.entity_id, min(m.ts) AS first_at, max(m.ts) AS last_at FROM m"
    " GROUP BY m.entity_kind, m.entity_id),"
    " n AS MATERIALIZED (SELECT e.entity_kind, e.entity_id, s.session_id, s.owner_id, s.wg_id, e.first_at, e.last_at"
    " FROM e{owned}),"
    # the rows as they were (every part of the statement sees the table before it) and as they are written
    " prior AS (SELECT u.wg_id, u.owner_id, u.entity_kind, u.last_at FROM n CROSS JOIN LATERAL"
    " (SELECT * FROM hub.runner_usage_entity u WHERE u.entity_kind = n.entity_kind AND u.entity_id = n.entity_id"
    " OFFSET 0) u),"
    " up AS (INSERT INTO hub.runner_usage_entity (entity_kind, entity_id, session_id, owner_id, wg_id, first_at,"
    " last_at) SELECT entity_kind, entity_id, session_id, owner_id, wg_id, first_at, last_at FROM n"
    " ON CONFLICT (entity_kind, entity_id) DO UPDATE SET session_id = EXCLUDED.session_id,"
    " owner_id = EXCLUDED.owner_id, wg_id = EXCLUDED.wg_id,"
    " first_at = least(hub.runner_usage_entity.first_at, EXCLUDED.first_at),"
    " last_at = greatest(hub.runner_usage_entity.last_at, EXCLUDED.last_at)"
    " RETURNING wg_id, owner_id, entity_kind, last_at),"
    f" moved AS (SELECT wg_id, {_LAST_DAY} AS day, owner_id, entity_kind, 1 AS entities FROM up"
    f" UNION ALL SELECT wg_id, {_LAST_DAY}, owner_id, entity_kind, -1 FROM prior)"
    " INSERT INTO hub.runner_usage_last (wg_id, day, owner_id, entity_kind, entities)"
    " SELECT wg_id, day, owner_id, entity_kind, sum(entities) FROM moved GROUP BY wg_id, day, owner_id, entity_kind"
    " HAVING sum(entities) <> 0 ON CONFLICT (wg_id, day, owner_id, entity_kind)"
    " DO UPDATE SET entities = hub.runner_usage_last.entities + EXCLUDED.entities"
)
"""Merge the 5-minute rollups `m` of sessions and work VMs that hold a CPU value into `runner_usage_entity`: per entity
its first and last such bucket, and the session it counts for (`owned`, the rule of the totals) with that session's
owner and workgroup; an entity without a session row counts for nobody and gets no row. The same statement moves each
merged entity in `runner_usage_last` from the day of its last bucket before to the day after (a new one is added),
so a day row counts the entities whose last measured bucket lies on it."""
USAGE_ENTITY_FILL = _USAGE_ENTITY.format(
    rows="SELECT r.entity_kind, r.entity_id, r.ts FROM unnest(%(kinds)s::text[], %(ids)s::text[],"
    " %(buckets)s::timestamptz[]) AS t(entity_kind, entity_id, bucket) CROSS JOIN LATERAL (SELECT * FROM"
    " hub.metric_rollup r WHERE r.entity_kind = t.entity_kind AND r.entity_id = t.entity_id AND r.ts = t.bucket"
    " AND r.cpu_ratio_avg IS NOT NULL OFFSET 0) r",
    owned=owned("e"),
)
"""`_USAGE_ENTITY` for a chunk of the buckets touched by any sample received since the cursor, counted or not (the
cursor rule of `ROLLUP`, without its `RAN` filter: a bucket's rollup is merged again as it is), each rollup read by
its key. Before #2752 the touched buckets stood in a subquery and the planner read every rollup there is to find them
(up to 815 ms in production, 1.2-1.6 s by hand at 2.28 million rollups)."""
USAGE_ENTITY_RANGE = _USAGE_ENTITY.format(
    rows="SELECT r.entity_kind, r.entity_id, r.ts FROM hub.metric_rollup r WHERE r.entity_kind = ANY(%(kinds)s)"
    " AND r.cpu_ratio_avg IS NOT NULL AND r.ts >= %(since)s AND r.ts < %(before)s",
    owned=owned("e"),
)
"""`_USAGE_ENTITY` for the 5-minute rollups of `[since, before)`: the back-fill, a two-hour bucket per statement."""
_USAGE_SUMS = (
    "INSERT INTO hub.runner_usage_2h (wg_id, ts, owner_id, entity_kind, core_seconds, cpu_seconds)"
    " SELECT u.wg_id, r.ts, u.owner_id, r.entity_kind, sum(r.cpu_core_seconds), sum(r.cpu_seconds)"
    " FROM hub.metric_rollup_2h r JOIN hub.runner_usage_entity u ON u.entity_kind = r.entity_kind"
    " AND u.entity_id = r.entity_id WHERE r.entity_kind = ANY(%(kinds)s) AND {where}"
    " GROUP BY u.wg_id, r.ts, u.owner_id, r.entity_kind"
    " ON CONFLICT (wg_id, ts, owner_id, entity_kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds,"
    " cpu_seconds = EXCLUDED.cpu_seconds"
)
USAGE_RANGE = _USAGE_SUMS.format(where="r.ts = %(bucket)s")
"""Recompute per workgroup, owner and kind the sums of one two-hour bucket from every session and work VM of
`metric_rollup_2h` in it: the back-fill."""
USAGE_FILL = USAGE_RANGE + " WHERE hub.runner_usage_2h.ts >= %(kept)s"
"""`USAGE_RANGE` for a bucket touched by the samples received since the cursor (a row older than the rollup retention
keeps its sums, as `COARSE_FILL` keeps its rows)."""
DAY_SECONDS = 86_400
USAGE_DAYS_FILL = (
    "INSERT INTO hub.runner_usage_day (wg_id, day, owner_id, entity_kind, core_seconds, cpu_seconds)"
    " SELECT r.wg_id, (r.ts AT TIME ZONE 'UTC')::date, r.owner_id, r.entity_kind, sum(r.core_seconds),"
    " sum(r.cpu_seconds) FROM hub.runner_usage_2h r WHERE r.ts >= %(day)s AND r.ts < %(day)s + interval '24 hours'"
    " GROUP BY r.wg_id, 2, r.owner_id, r.entity_kind ON CONFLICT (wg_id, day, owner_id, entity_kind)"
    " DO UPDATE SET core_seconds = EXCLUDED.core_seconds, cpu_seconds = EXCLUDED.cpu_seconds"
)
"""Recompute `runner_usage_day` for the UTC day that starts at `day` from all its two-hour sums (after `USAGE_FILL`):
one day per statement, those of the samples received since the cursor and those of a back-fill step (a day partly before
that step is recomputed again by the next one)."""


def backfill_usage(connection: Connection, now: datetime) -> int:
    """One back-fill step of `runner_usage_entity` and `runner_usage_2h` (the caller holds the cursor row), as
    `backfill_coarse` and behind it: the two-hour buckets of `COARSE_BACKFILL` before `usage_before` (at first the end
    of the bucket holding `now`), down to the oldest 5-minute rollup of a session or work VM, never below the bound the
    two-hour rollups are complete from (it waits for them there); how many rows it wrote."""
    found = connection.execute(
        "SELECT usage_before, coarse_before FROM hub.metric_rollup_cursor WHERE id = 1"
    ).fetchone()
    stored, complete = cast(tuple[datetime | None, datetime | None], found)
    before = stored or coarse_start(now) + timedelta(seconds=COARSE_SECONDS)
    if before <= NEVER or complete is None or complete >= before:
        return 0
    kinds = list(TOTAL_KINDS)
    oldest = connection.execute(
        "SELECT min(ts) FROM hub.metric_rollup WHERE entity_kind = ANY(%s) AND ts < %s", (kinds, before)
    ).fetchone()
    written = 0
    since = NEVER
    if cast(tuple[datetime | None], oldest)[0] is not None:
        since = max(before - COARSE_BACKFILL, coarse_start(cast(tuple[datetime], oldest)[0]), complete)
        spans = list(_spans(since, before, COARSE_SECONDS))
        for start, end in spans:
            params = {"kinds": kinds, "since": start, "before": end}
            written += connection.execute(USAGE_ENTITY_RANGE, params).rowcount
        for start, _ in spans:
            written += connection.execute(USAGE_RANGE, {"kinds": kinds, "bucket": start}).rowcount
        for day in _starts((start for start, _ in spans), DAY_SECONDS):
            written += connection.execute(USAGE_DAYS_FILL, {"day": day}).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET usage_before = %s WHERE id = 1", (since,))
    return int(written)


HOUR_SECONDS = 3600
"""The hour of `runner_usage_hour` (UTC, a multiple of 3600 s since the epoch): the bar of the hourly charts."""
HOUR_KINDS = ("session", "workvm", "ci", "test_run")
"""The kinds of `runner_usage_hour`: a session (an "agent session"), an ordinary work VM (an "Ubuntu VM"), a CI VM - a
work VM that `hub.ci_vm` names, or `hub.test_vm` with the purpose `ci`, with the session it counts for (migration
`20261215132200_runner_usage_hour`) - and the test VM of one `test.run` - a work VM `hub.test_vm` names with the
purpose `test_run` (ADR-1836, migration `20261219183000_test_vm`). Each VM counts in exactly one kind."""
_HOUR_KIND = (
    "CASE WHEN r.entity_kind = 'session' THEN 'session'"
    # by its ID and its session: a later work VM that draws the random ID of a former CI VM stays a work VM
    # (a scalar subquery: the planner may turn EXISTS into a hash of the whole table)
    " WHEN (SELECT true FROM hub.ci_vm c WHERE c.vm_id = r.entity_id AND c.session_id = u.session_id) THEN 'ci'"
    # the purpose `hub.test_vm` records is the kind (`ci` or `test_run`): one keyed probe per entity, never a scan of
    # the table (ADR-1836)
    " ELSE coalesce((SELECT t.purpose FROM hub.test_vm t WHERE t.vm_id = r.entity_id AND t.session_id = u.session_id),"
    " 'workvm') END"
)
_HOUR_SUMS = (
    "e AS MATERIALIZED (SELECT r.entity_kind, r.entity_id,"
    f" sum({_COARSE_TERM['cpu_core_seconds']}) AS core_seconds FROM hub.metric_rollup r"
    " WHERE r.entity_kind = ANY(%(kinds)s) AND r.cpu_ratio_avg IS NOT NULL AND r.ts >= %(hour)s"
    f" AND r.ts < %(hour)s + make_interval(secs => {HOUR_SECONDS}) GROUP BY r.entity_kind, r.entity_id),"
    " sums AS (SELECT u.wg_id, u.owner_id, " + _HOUR_KIND + " AS kind, sum(r.core_seconds) AS core_seconds"
    " FROM e r CROSS JOIN LATERAL (SELECT * FROM hub.runner_usage_entity u WHERE u.entity_kind = r.entity_kind"
    " AND u.entity_id = r.entity_id OFFSET 0) u GROUP BY 1, 2, 3)"
)
"""Per workgroup, owner and kind the core-seconds of the 5-minute rollups of one hour that hold a CPU value (the term of
`COARSE_TERMS`, so the hours of a two-hour bucket add up to its row of `runner_usage_2h`): first per entity (`e`, by the
index on `ts`), then each entity once with its owner and workgroup from `runner_usage_entity` and its kind, all three by
their keys (`LATERAL`, `OFFSET 0`). The sums are `numeric`, so the order of adding changes nothing."""
_HOUR_UPSERT = " ON CONFLICT (wg_id, ts, owner_id, kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
CI_PAGE = 2_500
"""The rows of `reservation_counter` one `CI_VMS_FILL` reads. Each is read in the table as well as in the index: the
counter's rows change with every runtime item, so few of its pages are marked all-visible."""
CI_VMS_FILL = (
    "WITH page AS MATERIALIZED (SELECT r.vm_id, r.session_id FROM hub.reservation_counter r"
    " WHERE r.vm_kind = 'ci' AND r.vm_id > %(after)s ORDER BY r.vm_id FETCH FIRST %(rows)s ROWS WITH TIES),"
    " named AS MATERIALIZED (SELECT DISTINCT vm_id, session_id FROM page),"
    " added AS (INSERT INTO hub.ci_vm (vm_id, session_id) SELECT n.vm_id, n.session_id FROM named n"
    " WHERE (SELECT true FROM hub.ci_vm c WHERE c.vm_id = n.vm_id AND c.session_id = n.session_id) IS NULL"
    " ON CONFLICT (vm_id, session_id) DO NOTHING RETURNING vm_id)"
    " SELECT (SELECT max(vm_id) FROM page), (SELECT count(*) FROM page), (SELECT count(*) FROM added)"
)
"""Add the CI VMs `reservation_counter` names that `hub.ci_vm` does not know yet (by the partial index
`reservation_counter_ci`), by VM ID and session - a later CI VM of another session that drew the random ID of an earlier
one is a CI VM of its own -, each with `recorded_at` the start of this pass: the runner
samples a CI VM as a work VM, and only its `runtime` items, which the counter adds up, name it a CI VM. Before
`HOURS_FILL`: the pass then recomputes every hour of the new CI VMs' rollups (`NAMED_HOURS`). One page of `CI_PAGE` rows
in the order of the VM's ID (`WITH TIES`: every row of its last VM) per statement (#2752): the CI VMs only grow, and one
statement over all of them grew with them. It returns the last ID read, how many rows it read and how many it added."""
NAMED_VMS = (
    "SELECT c.vm_id FROM hub.ci_vm c WHERE c.recorded_at > %(low)s"
    " UNION SELECT t.vm_id FROM hub.test_vm t WHERE t.recorded_at > %(low)s"
)
"""The CI VMs recorded since the cursor (less `LATE_COMMIT_SECONDS`, `hub.ci_vm.recorded_at`) and the test VMs whose
purpose was (`hub.test_vm.recorded_at`, ADR-1836)."""
NAMED_HOURS = (
    "SELECT DISTINCT date_bin('1 hour', r.ts, timestamptz 'epoch') FROM unnest(%(ids)s::text[]) v(vm_id)"
    " CROSS JOIN LATERAL (SELECT r.ts FROM hub.metric_rollup r WHERE r.entity_kind = 'workvm' AND r.entity_id = v.vm_id"
    " OFFSET 0) r"
)
"""Every hour of the 5-minute rollups of a chunk of `NAMED_VMS`: the pass recomputes them beside the hours of the
samples received since the cursor, so a CI VM whose first `runtime` item arrives after its samples moves to CI however
late it arrives, and a test VM likewise."""
HOURS_CHUNK = 4
"""The hours one `HOUR_KINDS_FILL` or `PERSON_HOURS_FILL` takes (24 at once took up to 84 ms by hand)."""


HOURS_RANGE = (
    f"WITH {_HOUR_SUMS},"
    " stale AS (SELECT h.wg_id, h.owner_id, h.kind, 0::numeric AS core_seconds FROM hub.runner_usage_hour h"
    " WHERE h.ts = %(hour)s AND NOT EXISTS (SELECT 1 FROM sums s WHERE s.wg_id = h.wg_id"
    " AND s.owner_id = h.owner_id AND s.kind = h.kind))"
    " INSERT INTO hub.runner_usage_hour (wg_id, ts, owner_id, kind, core_seconds)"
    " SELECT wg_id, %(hour)s, owner_id, kind, core_seconds FROM sums"
    f" UNION ALL SELECT wg_id, %(hour)s, owner_id, kind, core_seconds FROM stale{_HOUR_UPSERT}"
)
"""Recompute per workgroup, owner and kind one hour (after `USAGE_ENTITY_FILL`): a key of the hour the sums no longer
hold (an entity that left it, a work VM known as a CI VM since) keeps its row with 0 (no row is deleted, E-66). One hour
per statement (#2752): one statement over all touched hours joined every entity of the history with its rollups for each
of them: 6.1-6.9 s in every pass of production, 2.7-4.2 s by hand at 2.28 million rollups. The back-fill."""
HOURS_FILL = HOURS_RANGE + " WHERE hub.runner_usage_hour.ts >= %(kept)s"
"""`HOURS_RANGE` for an hour the pass touches; a row older than the rollup retention keeps its sums, as `COARSE_FILL`
keeps its rows."""
HOUR_KINDS_FILL = (
    "INSERT INTO hub.runner_usage_hour_kind (wg_id, ts, kind, core_seconds)"
    " SELECT h.wg_id, h.ts, h.kind, sum(h.core_seconds) FROM hub.runner_usage_hour h"
    " WHERE h.ts = ANY(%(hours)s::timestamptz[]) GROUP BY h.wg_id, h.ts, h.kind"
    " ON CONFLICT (wg_id, ts, kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
)
"""Recompute `runner_usage_hour_kind` for a chunk of hours from every row of `runner_usage_hour` of each such hour
(after `HOURS_FILL` or `HOURS_RANGE`; a key kept with 0 there adds 0 here, so no kind row goes stale)."""
PERSON_HOURS_FILL = (
    "INSERT INTO hub.runner_usage_person_hour (wg_id, ts, owner_id, core_seconds)"
    " SELECT h.wg_id, h.ts, h.owner_id, sum(h.core_seconds) FROM hub.runner_usage_hour h"
    " WHERE h.ts = ANY(%(hours)s::timestamptz[]) GROUP BY h.wg_id, h.ts, h.owner_id"
    " ON CONFLICT (wg_id, ts, owner_id) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
)
"""Recompute `runner_usage_person_hour` for a chunk of hours from every row of `runner_usage_hour` of each such hour,
summed over the kinds (as `HOUR_KINDS_FILL`, so no person's hour goes stale): the lines of the people of
`GET /v1/monitoring/runner-hours` read one row per hour instead of one per kind."""
PERSON_DAYS_FILL = (
    "INSERT INTO hub.runner_usage_person_day (wg_id, day, owner_id, core_seconds)"
    " SELECT h.wg_id, (%(day)s AT TIME ZONE 'UTC')::date, h.owner_id, sum(h.core_seconds) FROM hub.runner_usage_hour h"
    " WHERE h.ts >= %(day)s AND h.ts < %(day)s + interval '24 hours' GROUP BY h.wg_id, h.owner_id"
    " ON CONFLICT (wg_id, day, owner_id) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
)
"""Recompute `runner_usage_person_day` for the UTC day that starts at `day` from every row of `runner_usage_hour` of
that day, one day per statement (a day partly before a back-fill step is recomputed again by the next one)."""


def hour_start(moment: datetime) -> datetime:
    """The start of the UTC hour that holds `moment`."""
    return _start(moment, HOUR_SECONDS)


NO_JIT = "SET LOCAL jit = off"
"""The whole pass runs without JIT (`roll_up`, and the parts of it that run on their own; as
`agent_hub.monitoring.runner_hours` reads the hours): its statements are short, and their estimates count the keyed
probes high, so PostgreSQL would compile and optimize them for longer than they run (about 200 ms for the hours, 30-40
ms for a chunk of `ROLLUP`). For the rest of the transaction (the pass, or the back-fill step)."""


OWN_PLANS = "SET LOCAL plan_cache_mode = force_custom_plan"
"""The pass plans every statement with its own values (#2752). psycopg prepares a statement after five runs, and
PostgreSQL may then keep one plan for all values: a plan made while `runner_usage_entity` was empty read that whole
table for each entity of `USAGE_ENTITY_FILL` while the back-fill filled it, 55 to 273 ms, until its next analyze."""
KEPT_PLANS = "SET LOCAL plan_cache_mode TO DEFAULT"
"""The prunes keep their plans: the trigger of the raw samples runs a statement per row, and planning it for each row
took twice as long as the delete (53 to 64 ms instead of 25 ms for `PRUNE_CHUNK` rows)."""


def write_hours(connection: Connection, hours: Iterable[datetime], statement: str, params: dict[str, Any]) -> int:
    """Recompute `hours` in the four tables of the hours - `statement` (`HOURS_FILL` or `HOURS_RANGE`) per hour, then
    the sums per kind, per person's hour and per person's day from them; how many rows it wrote."""
    ordered = sorted(hours)
    written = 0
    for hour in ordered:
        written += connection.execute(statement, {**params, "hour": hour}).rowcount
    for first in range(0, len(ordered), HOURS_CHUNK):
        chunk = {"hours": ordered[first : first + HOURS_CHUNK]}
        written += connection.execute(HOUR_KINDS_FILL, chunk).rowcount
        written += connection.execute(PERSON_HOURS_FILL, chunk).rowcount
    for day in _starts(ordered, DAY_SECONDS):
        written += connection.execute(PERSON_DAYS_FILL, {"day": day}).rowcount
    return written


def add_ci_vms(connection: Connection) -> int:
    """`CI_VMS_FILL` page by page over all CI VMs the counter names; how many it added."""
    added = 0
    after = ""
    while True:
        row = connection.execute(CI_VMS_FILL, {"after": after, "rows": CI_PAGE}).fetchone()
        last, read, new = cast(tuple[str | None, int, int], row)
        added += new
        if last is None or read < CI_PAGE:
            return added
        after = last


def named_hours(connection: Connection, low: datetime) -> set[datetime]:
    """The hours of the CI VMs and test VMs named after `low` (`NAMED_VMS`, `NAMED_HOURS`)."""
    vms = sorted(row[0] for row in connection.execute(NAMED_VMS, {"low": low}).fetchall())
    hours: set[datetime] = set()
    for first in range(0, len(vms), CHUNK):
        hours.update(row[0] for row in connection.execute(NAMED_HOURS, {"ids": vms[first : first + CHUNK]}).fetchall())
    return hours


def fill_hours(connection: Connection, now: datetime, touched: Touched) -> int:
    """The hours of the hourly charts the pass recomputes: those of the samples received since the cursor (the rule of
    `ROLLUP`) and those of the VMs named since then (`CI_VMS_FILL`, `named_hours`), without JIT (`NO_JIT`); how many
    rows it wrote. Inside the pass's transaction."""
    connection.execute(NO_JIT)
    added = add_ci_vms(connection)
    hours = touched.starts(TOTAL_KINDS, HOUR_SECONDS)
    hours.update(hour_start(hour) for hour in named_hours(connection, touched.low))
    params = {"kinds": list(TOTAL_KINDS), "kept": now - ROLLUP_RETENTION}
    return added + write_hours(connection, hours, HOURS_FILL, params)


def backfill_hours(connection: Connection, now: datetime) -> int:
    """One back-fill step of `runner_usage_hour` (the caller holds the cursor row), as `backfill_usage`: the hours of
    `COARSE_BACKFILL` before `hours_before` (at first the end of the hour holding `now`), down to the oldest 5-minute
    rollup of a session or work VM, never below the bound `runner_usage_entity` is complete from (`usage_before`: it
    waits for it there); how many rows it wrote."""
    found = connection.execute(
        "SELECT hours_before, usage_before FROM hub.metric_rollup_cursor WHERE id = 1"
    ).fetchone()
    stored, complete = cast(tuple[datetime | None, datetime | None], found)
    before = stored or hour_start(now) + timedelta(seconds=HOUR_SECONDS)
    if before <= NEVER or complete is None or complete >= before:
        return 0
    kinds = list(TOTAL_KINDS)
    oldest = connection.execute(
        "SELECT min(ts) FROM hub.metric_rollup WHERE entity_kind = ANY(%s) AND ts < %s", (kinds, before)
    ).fetchone()
    written = 0
    since = NEVER
    if cast(tuple[datetime | None], oldest)[0] is not None:
        since = max(before - COARSE_BACKFILL, hour_start(cast(tuple[datetime], oldest)[0]), complete)
        connection.execute(NO_JIT)
        hours = [start for start, _ in _spans(since, before, HOUR_SECONDS)]
        written = write_hours(connection, hours, HOURS_RANGE, {"kinds": kinds})
    connection.execute("UPDATE hub.metric_rollup_cursor SET hours_before = %s WHERE id = 1", (since,))
    return int(written)


def steps_start(moment: datetime) -> datetime:
    """The start of the longest device step that holds `moment` (UTC)."""
    return _start(moment, STEPS_SECONDS)


def backfill_steps(connection: Connection, now: datetime) -> int:
    """One back-fill step of `device_capacity_step` (the caller holds the cursor row), as `backfill_coarse`: the steps
    of `COARSE_BACKFILL` before `steps_before` (at first the end of the longest step holding `now`), down to the oldest
    5-minute rollup of a device; how many rows it wrote."""
    found = connection.execute("SELECT steps_before FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    before = cast(tuple[datetime | None], found)[0] or steps_start(now) + timedelta(seconds=STEPS_SECONDS)
    if before <= NEVER:
        return 0
    oldest = connection.execute(
        "SELECT min(ts) FROM hub.metric_rollup WHERE entity_kind = 'device' AND ts < %s", (before,)
    ).fetchone()
    written = 0
    since = NEVER
    if cast(tuple[datetime | None], oldest)[0] is not None:
        since = max(before - COARSE_BACKFILL, steps_start(cast(tuple[datetime], oldest)[0]))
        for start, end in _spans(since, before, STEPS_SECONDS):
            params = {"steps": list(DEVICE_STEPS), "since": start, "before": end}
            written += connection.execute(STEP_RANGE, params).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET steps_before = %s WHERE id = 1", (since,))
    return int(written)


def coarse_start(moment: datetime) -> datetime:
    """The start of the two-hour bucket that holds `moment` (UTC)."""
    return _start(moment, COARSE_SECONDS)


def backfill_coarse(connection: Connection, now: datetime) -> int:
    """One back-fill step of `metric_rollup_2h` (module docstring; the caller holds the cursor row): the two-hour
    buckets of `COARSE_BACKFILL` before `coarse_before` (at first the end of the bucket holding `now`), down to the
    oldest 5-minute rollup; how many rows it wrote."""
    found = connection.execute("SELECT coarse_before FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    before = cast(tuple[datetime | None], found)[0] or coarse_start(now) + timedelta(seconds=COARSE_SECONDS)
    if before <= NEVER:
        return 0
    kinds = list(COARSE_KINDS)
    oldest = connection.execute(
        "SELECT min(ts) FROM hub.metric_rollup WHERE entity_kind = ANY(%s) AND ts < %s", (kinds, before)
    ).fetchone()
    written = 0
    since = NEVER
    if cast(tuple[datetime | None], oldest)[0] is not None:
        since = max(before - COARSE_BACKFILL, coarse_start(cast(tuple[datetime], oldest)[0]))
        for start, end in _spans(since, before, COARSE_SECONDS):
            written += connection.execute(COARSE_RANGE, {"kinds": kinds, "since": start, "before": end}).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET coarse_before = %s WHERE id = 1", (since,))
    return int(written)


@dataclass(frozen=True)
class RollupPass:
    """What one pass did: rollup rows written, raw rows and rollups pruned, entities folded into the totals, two-hour
    rows and device steps recomputed and back-filled, and the longest steps of the fleet's charts marked."""

    rolled_up: int
    samples_pruned: int
    rollups_pruned: int
    folded: int = 0
    coarse: int = 0
    backfilled: int = 0
    steps: int = 0
    steps_backfilled: int = 0
    usage: int = 0
    usage_backfilled: int = 0
    hours: int = 0
    hours_backfilled: int = 0
    fleet_marks: int = 0


def fold(connection: Connection, through: datetime) -> int:
    """Fold the final rollups since the cursor's `folded_through` up to `through` into `metric_total` and move the
    cursor (the caller holds the cursor row); how many entities. In slices of whole buckets (`FOLD_END`, #2752), each
    the egress first and then the totals, whose `net_tx_last` the next slice's egress continues from - as one pass's
    fold continues the one before. At most about `FOLD_BATCH` rollups: the cursor then stops at the last slice's end,
    and the next pass goes on from there."""
    found = connection.execute("SELECT folded_through FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    assert found is not None  # `roll_up` inserted the row
    since = found[0] or NEVER
    if since >= through:
        return 0
    folded: set[tuple[str, str]] = set()
    read = 0
    while since < through and read < FOLD_BATCH:
        read += FOLD_ROWS
        last = connection.execute(FOLD_END, {"since": since, "through": through, "rows": FOLD_ROWS}).fetchone()
        end = through if last is None else min(last[0] + timedelta(seconds=BUCKET_SECONDS), through)
        bounds = {"kinds": list(TOTAL_KINDS), "since": since, "through": end}
        connection.execute(EGRESS_FOLD, bounds)
        connection.execute(EGRESS_HOURS, bounds)
        folded.update(connection.execute(FOLD, bounds).fetchall())
        since = end
    connection.execute("UPDATE hub.metric_rollup_cursor SET folded_through = %s WHERE id = 1", (since,))
    return len(folded)


def prune_bound(connection: Connection, now: datetime) -> datetime:
    """Up to where raw samples may go (ADR-477 section 2): before the start of the bucket at the raw retention's edge
    and before what the pass has folded (nothing before the first fold), so a bucket not yet folded keeps the samples
    that name a work VM's session."""
    found = connection.execute("SELECT max(folded_through) FROM hub.metric_rollup_cursor").fetchone()
    folded = cast(tuple[datetime | None], found)[0] or NEVER
    return min(bucket_start(now - RAW_RETENTION), folded)


def _prune(connection: Connection, statement: str, before: datetime, most: int | None, chunk: int) -> int:
    """Run `statement` (`PRUNE_SAMPLES`, `PRUNE_ROLLUPS`) `chunk` rows at a time, the oldest first, until none before
    `before` is left or `most` are deleted; how many. Each statement starts at the newest time the one before deleted,
    so it does not walk the rows deleted already."""
    pruned = 0
    low = LONG_AGO
    while most is None or pruned < most:
        rows = chunk if most is None else min(chunk, most - pruned)
        gone = connection.execute(statement, {"low": low, "before": before, "rows": rows}).fetchall()
        pruned += len(gone)
        if len(gone) < rows:
            break
        low = max(row[0] for row in gone)
    return pruned


def prune_samples(connection: Connection, before: datetime, batch: int) -> int:
    """Delete at most `batch` raw samples taken before `before`; how many."""
    return _prune(connection, PRUNE_SAMPLES, before, batch, PRUNE_CHUNK)


def prune_rollups(connection: Connection, before: datetime) -> int:
    """Delete the 5-minute rollups before `before`; how many."""
    return _prune(connection, PRUNE_ROLLUPS, before, None, PRUNE_ROLLUPS_CHUNK)


def read_touched(connection: Connection, since: datetime) -> Touched:
    """The buckets of every sample received since the cursor `since` (which `LOCK` returns) less `LATE_COMMIT_SECONDS`,
    read `SLICE_ROWS` samples at a time in the order of `received_at` (`SLICE_END`, `TOUCHED`), the last slice open once
    fewer follow, so no statement reads more than one slice however long the hub stood still or however many samples a
    runner sent at once (#2074)."""
    low = since - timedelta(seconds=LATE_COMMIT_SECONDS)
    found: dict[Key, bool] = {}
    start = low
    while True:
        end = connection.execute(SLICE_END, {"low": start, "rows": SLICE_ROWS - 1}).fetchone()
        high = INFINITY if end is None else end[0]
        for kind, entity, bucket, counts in connection.execute(TOUCHED, {"low": start, "high": high}).fetchall():
            key = (kind, entity, bucket)
            found[key] = counts or found.get(key, False)
        if end is None:
            return Touched(low, found)
        start = high


def touched_buckets(connection: Connection, bounds: dict[str, Any]) -> list[Key]:
    """The buckets the pass rolls up, in key order: those of every sample that counts received since the cursor."""
    return read_touched(connection, bounds["since"]).counted()


def _chunks(connection: Connection, statement: str, names: tuple[str, ...], keys: list[Any], params: Any) -> int:
    """Run `statement` for `CHUNK` of `keys` at a time, their columns as the arrays `names`; how many rows it wrote."""
    written = 0
    for first in range(0, len(keys), CHUNK):
        columns = (list(column) for column in zip(*keys[first : first + CHUNK], strict=True))
        written += connection.execute(statement, {**params, **dict(zip(names, columns, strict=True))}).rowcount
    return written


def roll_up_buckets(connection: Connection, bounds: dict[str, Any], touched: Touched | None = None) -> int:
    """The rollups of the buckets the pass touched (`TOUCHED`, read here unless given) inside the pass's transaction,
    `CHUNK` buckets per `ROLLUP` (#2074): each `ROLLUP` stays within ADR-1191's maximum however many buckets the pass
    touched. Without JIT compilation (`NO_JIT`): the plan's cost is above the server's JIT threshold, and compiling took
    30-40 ms of each run at 400 work VMs, more than the read itself. The number of buckets written."""
    keys = (touched or read_touched(connection, bounds["since"])).counted()
    connection.execute(NO_JIT)
    return _chunks(connection, ROLLUP, KEY_NAMES, keys, bounds)


def fill_coarse(connection: Connection, touched: Touched, kept: datetime) -> int:
    """The two-hour buckets the pass touched (`COARSE_FILL`); how many rows."""
    keys = {(kind, entity, coarse_start(bucket)) for kind, entity, bucket in touched.buckets if kind in COARSE_KINDS}
    return _chunks(connection, COARSE_FILL, KEY_NAMES, sorted(keys), {"kept": kept})


def fill_steps(connection: Connection, touched: Touched, kept: datetime) -> int:
    """The device steps the pass touched (`STEP_FILL`); how many rows. Every step is a multiple of a bucket, so the step
    of a sample is that of its bucket."""
    keys = {
        (entity, step, _start(bucket, step))
        for kind, entity, bucket in touched.buckets
        if kind == "device"
        for step in DEVICE_STEPS
    }
    return _chunks(connection, STEP_FILL, ("ids", "steps", "buckets"), sorted(keys), {"kept": kept})


def fill_usage(connection: Connection, touched: Touched, kept: datetime) -> int:
    """The runner usage the pass touched: the entities before their sums, which take each entity's person and workgroup
    from them; how many rows."""
    kinds = list(TOTAL_KINDS)
    keys = sorted(key for key in touched.buckets if key[0] in TOTAL_KINDS)
    written = _chunks(connection, USAGE_ENTITY_FILL, KEY_NAMES, keys, {})
    for bucket in sorted(touched.starts(TOTAL_KINDS, COARSE_SECONDS)):
        written += connection.execute(USAGE_FILL, {"kinds": kinds, "bucket": bucket, "kept": kept}).rowcount
    for day in sorted(touched.starts(TOTAL_KINDS, DAY_SECONDS)):
        written += connection.execute(USAGE_DAYS_FILL, {"day": day}).rowcount
    return written


FLEET_STEP_SECONDS = 21600
"""The longest step of the fleet's charts, the steps the marks stand for; `agent_hub.platform.fleet_steps.STEPS` ends
with it (one source: that module imports this one)."""
FLEET_MARK = (
    "INSERT INTO hub.fleet_work_mark AS m (ts) SELECT s.ts FROM (SELECT unnest(%(steps)s::timestamptz[]) AS ts"
    " UNION SELECT generate_series(%(first)s::timestamptz, %(before)s::timestamptz - make_interval(secs => %(step)s),"
    " make_interval(secs => %(step)s))) s ORDER BY s.ts ON CONFLICT (ts) DO UPDATE SET marks = m.marks + 1"
)
"""Mark longest steps of the fleet's charts whose work changed (`hub.fleet_work_mark`, migration
`20261228004001_fleet_work_mark`): those of `steps`, and after a writer without marks every step from `first` up to
`before` (`generate_series`; none while `first` is NULL), each once and in key order, as the fleet's pass takes the
rows. A new row, or one mark more on a row there, done or open; idempotent in what it means (the step is open until the
pass of the fleet's steps took in this mark)."""
FLEET_MARKED = (
    "UPDATE hub.metric_rollup_cursor c SET fleet_marked_through = c.received_through FROM"
    " (SELECT fleet_marked_through FROM hub.metric_rollup_cursor WHERE id = 1) o WHERE c.id = 1"
    " RETURNING o.fleet_marked_through"
)
"""Record that the pass marked up to the cursor it moved (`received_through`, its start) and return the point the
pass before recorded (migration `20261228015409_fleet_marked_through`); the caller holds the row."""


def mark_fleet_steps(connection: Connection, touched: Touched, now: datetime, since: datetime) -> int:
    """Mark the longest steps of the fleet's charts (`agent_hub.platform.fleet_steps`) the samples of sessions and work
    VMs of this pass touch (`FLEET_MARK`), in the pass's transaction, so a mark exists exactly when the rollups it
    stands for do, also once the raw samples are pruned. Not the step that holds `now`: the fleet's pass recomputes the
    hour before its own cursor in every pass, and that step's end is after `now`, so whichever fleet pass comes next
    after this one commits still recomputes it. A writer without marks worked since the pass before that marked when
    the point that pass recorded (`FLEET_MARKED`) is NULL or not exactly `since`, the cursor this pass locked (every
    pass of this release leaves the two equal, so also a writer whose database clock stepped back is seen; a cursor of
    `NEVER`: no pass took anything in yet): then every longest step from the one that holds the rollups' retention edge
    is marked too, so the late work that writer took in reaches its steps. The caller moved the cursor to its start
    and holds it; how many rows."""
    current = _start(now, FLEET_STEP_SECONDS)
    steps = sorted(step for step in touched.starts(TOTAL_KINDS, FLEET_STEP_SECONDS) if step < current)
    marked = cast(tuple[datetime | None], connection.execute(FLEET_MARKED).fetchone())[0]
    gap = since > NEVER and (marked is None or marked != since)
    first = _start(now - ROLLUP_RETENTION, FLEET_STEP_SECONDS) if gap else None
    if not steps and first is None:
        return 0
    params = {"steps": steps, "first": first, "before": current, "step": FLEET_STEP_SECONDS}
    return connection.execute(FLEET_MARK, params).rowcount


def roll_up(connection: Connection, now: datetime) -> RollupPass:
    """One pass of the rollup and the retention (module docstring); `now` is the hub clock."""
    with connection.transaction():
        connection.execute(
            "INSERT INTO hub.metric_rollup_cursor (id, received_through) VALUES (1, '1970-01-01T00:00:00Z')"
            " ON CONFLICT (id) DO NOTHING"
        )
        locked = connection.execute(LOCK).fetchone()
        assert locked is not None  # the row exists: inserted above or by migration 0005
        started = connection.execute(STARTED).fetchone()
        assert started is not None  # a SELECT without FROM returns one row
        complete = now - RAW_RETENTION
        bounds = {"late": LATE_COMMIT_SECONDS, "complete": complete, "started": started[0], "since": locked[0]}
        connection.execute(NO_JIT)  # for the whole pass, as the next
        connection.execute(OWN_PLANS)
        kept = now - ROLLUP_RETENTION
        touched = read_touched(connection, locked[0])  # read once: every table below is recomputed for the same samples
        rolled = roll_up_buckets(connection, bounds, touched)
        coarse = fill_coarse(connection, touched, kept)
        backfilled = backfill_coarse(connection, now)
        steps = fill_steps(connection, touched, kept)
        steps_backfilled = backfill_steps(connection, now)
        usage = fill_usage(connection, touched, kept)
        usage_backfilled = backfill_usage(connection, now)
        # the hours of the hourly charts, after the entities whose person and workgroup they take
        hours = fill_hours(connection, now, touched)
        hours_backfilled = backfill_hours(connection, now)
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", started)
        # the totals take the final buckets; the prune keeps the raw samples of every bucket not yet folded, which
        # name a work VM's session
        folded = fold(connection, bucket_start(complete))
        bound = prune_bound(connection, now)
        connection.execute(KEPT_PLANS)
        samples = prune_samples(connection, bound, PRUNE_BATCH)
        rollups = prune_rollups(connection, min(kept, bound))
        # the fleet's charts: the longest steps whose work changed, last, so the pass holds the rows of the marks
        # only until it commits, in the same transaction as the rollups and the prune
        marks = mark_fleet_steps(connection, touched, now, locked[0])
    return RollupPass(
        rolled_up=rolled,
        samples_pruned=samples,
        rollups_pruned=rollups,
        folded=folded,
        coarse=coarse,
        backfilled=backfilled,
        steps=steps,
        steps_backfilled=steps_backfilled,
        usage=usage,
        usage_backfilled=usage_backfilled,
        hours=hours,
        hours_backfilled=hours_backfilled,
        fleet_marks=marks,
    )
