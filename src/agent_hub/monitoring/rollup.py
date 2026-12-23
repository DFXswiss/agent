"""5-minute rollups and retention of the metric samples (02-data-model.md section 2.8, 08-monitoring.md section 4).

`metric_sample` keeps the raw samples for 7 h (48 h before HOT-37: only the rollups are kept for longer, ADR-111
section 3), `metric_rollup` one row per entity and 5-minute bucket for 90 days.
A bucket starts at a multiple of 300 s since the epoch and holds the samples with `bucket <= ts < bucket + 300 s`.
Per bucket the rollup keeps

- gauges (`cpu_ratio`, memory, disk, `free_vm_slots`, `free_mem_bytes`; the CPU health of CPU-HEALTH:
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
`metric_total` (`fold`, from `metric_rollup_cursor.folded_through` on) and prunes the raw samples only up to that same
bucket start, so every bucket not yet folded keeps the raw samples that name a work VM's session. Folding exactly once
per bucket keeps the totals of a task after the rollups are gone (90 days). The same fold adds the network egress of
those buckets - the increase of the `net_tx_bytes` counter - to `reservation_counter` at the egress price of each
bucket's start (`EGRESS_FOLD`, ADR-477 section 7), and the same bytes to `hub.cost_hour` at the UTC hour of each
bucket's start (`EGRESS_HOURS`, ADR-1010 section 4).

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
recomputes every UTC hour a received sample or a newly recorded CI VM touches (`TOUCHED_HOURS`, `HOURS_FILL`) - per
workgroup, owner and kind (`HOUR_KINDS`: a session, a work VM, a CI VM that `hub.ci_vm` names) the core-seconds of the
5-minute rollups, their sums per workgroup, hour and kind (`runner_usage_hour_kind`), per workgroup, hour and person
(`runner_usage_person_hour`) and per workgroup, UTC day and person (`runner_usage_person_day`) - and back-fills the
history the same way (`backfill_hours`, `RANGE_HOURS`, `metric_rollup_cursor.hours_before`), never below the bound of
`runner_usage_entity`. A key an hour no longer holds keeps its row with 0; no job deletes such a row.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import psycopg

Connection = psycopg.Connection[Any]
BUCKET_SECONDS = 300
RAW_RETENTION = timedelta(hours=7)
"""An hour above the longest raw range of the web (6 h, step 60): its window ends up to a step after the browser's
clock, and the request reaches the hub later - the start must stay within the raw retention by the hub's clock."""
PRUNE_BATCH = 50_000
"""Raw rows deleted per pass at most (the job runs every 5 minutes, so a backlog goes in steps); only those no rollup
took in are copied to the archive (decision B of 2026-12-14, migration `20261214164822_narrow_archives`)."""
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
    "free_vm_slots",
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
# Integer gauges are stored rounded; the averages of `cpu_ratio`, `free_vm_slots`, the CPU health (CPU-HEALTH: busy
# shares, CPU pressure, load) and the memory pressure inside a VM are `real` columns.
_REAL_AVERAGES = frozenset(
    {
        "cpu_ratio",
        "free_vm_slots",
        "cpu_busy_ratio",
        "cpu_job_busy_ratio",
        "cpu_psi_some_avg10",
        "load1",
        *(name for name in MEMORY_GAUGES if name.startswith("mem_psi_")),
    }
)
_ROUNDED_AVERAGES = _REAL_AVERAGES - {"cpu_ratio", "free_vm_slots"}
"""The `real` averages of CPU-HEALTH and of the memory inside a VM, computed in `numeric` and rounded to 6 decimals:
the `float8` average of subnormal `real` samples (a forged tiny value) cannot be cast back to `real` and would abort
every rollup pass. `cpu_ratio` and `free_vm_slots` keep their plain `avg`."""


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


def bucket_start(moment: datetime) -> datetime:
    """The start of the 5-minute bucket that holds `moment` (UTC)."""
    seconds = int(moment.timestamp() // BUCKET_SECONDS) * BUCKET_SECONDS
    return datetime.fromtimestamp(seconds, UTC)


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
    "SELECT DISTINCT n.entity_kind, n.entity_id, date_bin('300 seconds', n.ts, timestamptz 'epoch') AS bucket"
    f" FROM hub.metric_sample n WHERE n.received_at > %(low)s AND n.received_at <= %(high)s AND {ran('n')}"
)
"""The buckets of the samples that count (`RAN`) received in `(low, high]`, read through `received_at`'s index: one
slice of what a pass rolls up (`touched_buckets`). The bucket start is `date_bin` from the epoch, the same moment as
`to_timestamp(floor(extract(epoch FROM ts) / 300) * 300)` without that expression's `numeric` arithmetic for every
sample read (#2074)."""
SLICE_END = (
    "SELECT received_at FROM hub.metric_sample WHERE received_at > %(low)s ORDER BY received_at OFFSET %(rows)s LIMIT 1"
)
"""The end of the next slice of `touched_buckets`: the `received_at` of the sample `SLICE_ROWS` places after `low`
(`received_at`'s index), none when fewer samples follow."""
SLICE_ROWS = 10_000
"""The samples `TOUCHED` reads in one statement (#2074), bounded by rows, not by time: a runner that reconnects after an
outage sends hours of samples within a minute (`agent_runner.metrics.outbox`), and a slice of one minute of
`received_at` then held 436,080 samples (178.5 and 215.7 ms). A slice ends at the `received_at` of its last sample and
takes every sample received at that moment too, so it holds at most `SLICE_ROWS` and the rest of one push transaction;
10,000 samples take some 3 ms on a work VM with 1 core."""
INFINITY = datetime.max.replace(tzinfo=UTC)
"""The open end of the last slice of `touched_buckets`."""
CHUNK = 250
"""The touched buckets `ROLLUP` takes in one statement (#2074): its time follows the buckets it rolls up, about 40 µs
each on a work VM with 1 core (chunks of 500 took 13-30 ms in a pass, but up to 81 ms in a catch-up pass over hours of
history), so a chunk stays far within ADR-1191's 100 ms however many buckets a pass touches."""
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


_NET_TX_LAST = "(array_agg(r.net_tx_bytes ORDER BY r.ts DESC) FILTER (WHERE r.net_tx_bytes IS NOT NULL))[1]"
FOLD = (
    f"WITH e AS (SELECT r.entity_kind, r.entity_id, {FIGURES_SQL}, {_NET_TX_LAST} AS net_tx_last"
    " FROM hub.metric_rollup r WHERE r.entity_kind = ANY(%(kinds)s) AND r.ts >= %(since)s AND r.ts < %(through)s"
    " GROUP BY r.entity_kind, r.entity_id),"
    f" linked AS (SELECT e.*, w.session_id, w.task_id FROM e JOIN ({owners('e')}) w"
    " ON w.entity_kind = e.entity_kind AND w.entity_id = e.entity_id)"
    " INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id,"
    f" {', '.join(FIGURE_NAMES)}, net_tx_last)"
    f" SELECT entity_kind, entity_id, session_id, task_id, {', '.join(FIGURE_NAMES)}, net_tx_last FROM linked"
    " ON CONFLICT (entity_kind, entity_id) DO UPDATE SET session_id = EXCLUDED.session_id,"
    f" task_id = EXCLUDED.task_id, {', '.join(_merge(name) for name in FIGURE_NAMES)},"
    " net_tx_last = coalesce(EXCLUDED.net_tx_last, hub.metric_total.net_tx_last)"
)
"""Fold the final rollups of `[since, through)` into `metric_total` (ADR-477 section 2), each entity to its owner
(`owners`); `net_tx_last` keeps the newest egress counter, where the next fold's egress continues (`EGRESS_FOLD`)."""


def egress_deltas(where: str) -> str:
    """The egress of each rollup row `r` that matches `where` and has an egress counter (ADR-477 section 7):
    `entity_kind, entity_id, ts, bytes` - the counter's increase over the entity's previous rollup (the previous fold's
    `metric_total.net_tx_last` for the first row); a counter below its predecessor started again (a restart) and counts
    from 0, as does the first counter of an entity."""
    return (
        "SELECT d.entity_kind, d.entity_id, d.ts,"
        " CASE WHEN d.prev IS NULL OR d.tx < d.prev THEN d.tx ELSE d.tx - d.prev END AS bytes"
        " FROM (SELECT r.entity_kind, r.entity_id, r.ts, r.net_tx_bytes AS tx, coalesce(lag(r.net_tx_bytes)"
        " OVER (PARTITION BY r.entity_kind, r.entity_id ORDER BY r.ts), k.net_tx_last) AS prev"
        " FROM hub.metric_rollup r LEFT JOIN hub.metric_total k ON k.entity_kind = r.entity_kind"
        f" AND k.entity_id = r.entity_id WHERE r.net_tx_bytes IS NOT NULL AND {where}) d"
    )


def egress_price(moment: str) -> str:
    """The ID of the egress price in force at `moment` (an SQL time), 0 where none was: a bucket keeps the price in
    force at its start."""
    return (
        "coalesce((SELECT m.id FROM hub.market_price m WHERE m.resource = 'egress'"
        f" AND m.valid_from <= {moment} ORDER BY m.valid_from DESC LIMIT 1), 0)"
    )


EGRESS_VM_KIND = "CASE x.entity_kind WHEN 'session' THEN 'session' ELSE 'work' END"
"""The `reservation_counter.vm_kind` of an entity's egress: a session's own (its model requests), a work VM's."""
EGRESS_OF = (
    "WITH x AS (SELECT d.*, "
    + egress_price("d.ts")
    + " AS price_id FROM ("
    + egress_deltas("r.entity_kind = ANY(%(kinds)s) AND r.ts >= %(since)s AND r.ts < %(through)s")
    + ") d WHERE d.bytes > 0),"
    " o AS (SELECT DISTINCT entity_kind, entity_id FROM x),"
    f" w AS ({owners('o')})"
)
"""The egress of the final rollups of `[since, through)` (`x`: per entity and bucket its bytes and the price of the
bucket's start) and the owners of its entities (`w`): the source of `EGRESS_FOLD` and `EGRESS_HOURS`."""
EGRESS_HOURS = (
    EGRESS_OF + " INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, price_id, quantity)"
    " SELECT to_timestamp(floor(extract(epoch FROM x.ts) / 3600) * 3600), s.id, s.task_id, s.org_id, s.wg_id,"
    " 'egress', x.price_id, sum(x.bytes) FROM x JOIN w ON w.entity_kind = x.entity_kind AND w.entity_id = x.entity_id"
    " JOIN hub.session s ON s.id = w.session_id"
    " GROUP BY 1, s.id, s.task_id, s.org_id, s.wg_id, x.price_id"
    " ON CONFLICT (hour, session_id, source, model_id, price_id, spread)"
    " DO UPDATE SET quantity = hub.cost_hour.quantity + EXCLUDED.quantity"
)
"""Add the egress of the final rollups of `[since, through)` to `hub.cost_hour` (ADR-1010 section 4): per owner, the
UTC hour of each bucket's start and its price, in bytes - the same bytes `EGRESS_FOLD` adds to `reservation_counter`,
in the same transaction."""
EGRESS_FOLD = (
    EGRESS_OF + " INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
    f" SELECT w.session_id, x.entity_id, {EGRESS_VM_KIND}, 'egress', x.price_id, sum(x.bytes)"
    " FROM x JOIN w ON w.entity_kind = x.entity_kind AND w.entity_id = x.entity_id"
    " GROUP BY w.session_id, x.entity_id, x.entity_kind, x.price_id"
    " ON CONFLICT (session_id, vm_id, resource, price_id)"
    " DO UPDATE SET quantity = hub.reservation_counter.quantity + EXCLUDED.quantity"
)
"""Add the egress of the final rollups of `[since, through)` to `reservation_counter` (ADR-477 section 7): per owner,
entity and the price in force at each bucket's start, in bytes. Runs before `FOLD`, which moves `net_tx_last`."""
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
    "WITH touched AS (SELECT DISTINCT entity_kind, entity_id, "
    + _COARSE_BUCKET.format(ts="ts")
    + " AS bucket FROM hub.metric_sample WHERE entity_kind = ANY(%(kinds)s) AND received_at >"
    " (SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1) - make_interval(secs => %(late)s))"
    f" {_COARSE_INSERT} SELECT r.entity_kind, r.entity_id, t.bucket, {_COARSE_VALUES}"
    " FROM touched t JOIN hub.metric_rollup r ON r.entity_kind = t.entity_kind AND r.entity_id = t.entity_id"
    f" AND r.ts >= t.bucket AND r.ts < t.bucket + make_interval(secs => {COARSE_SECONDS})"
    f" GROUP BY r.entity_kind, r.entity_id, t.bucket{_COARSE_UPSERT}"
    " WHERE hub.metric_rollup_2h.ts >= %(kept)s"
)
"""Recompute the two-hour buckets touched by any sample received since the cursor, counted or not (the cursor rule of
`ROLLUP`, without its `RAN` filter: a recompute from unchanged rollups writes the same sums). A row is
replaced only while every 5-minute rollup of its bucket is still in the live table (bucket start within
`ROLLUP_RETENTION`): a late sample of an older bucket would otherwise replace the complete sums by those of the rollups
that are left."""
COARSE_RANGE = (
    f"{_COARSE_INSERT} SELECT r.entity_kind, r.entity_id, {_COARSE_BUCKET.format(ts='r.ts')}, {_COARSE_VALUES}"
    " FROM hub.metric_rollup r WHERE r.entity_kind = ANY(%(kinds)s) AND r.ts >= %(since)s AND r.ts < %(before)s"
    f" GROUP BY r.entity_kind, r.entity_id, 3{_COARSE_UPSERT}"
)
"""Recompute the two-hour buckets of `[since, before)` (both bucket starts) from the 5-minute rollups: the back-fill."""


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
    "WITH touched AS (SELECT DISTINCT s.entity_id, l.step, "
    + _STEP_BIN.format(step="l.step", ts="s.ts")
    + " AS bucket FROM hub.metric_sample s CROSS JOIN unnest(%(steps)s::int[]) l(step) WHERE s.entity_kind = 'device'"
    " AND s.received_at > (SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1)"
    " - make_interval(secs => %(late)s))"
    f" {_STEP_INSERT} SELECT t.entity_id::uuid, t.step, t.bucket, {_STEP_VALUES}"
    " FROM touched t JOIN hub.metric_rollup r ON r.entity_kind = 'device' AND r.entity_id = t.entity_id"
    " AND r.ts >= t.bucket AND r.ts < t.bucket + make_interval(secs => t.step)"
    f" GROUP BY t.entity_id, t.step, t.bucket{_STEP_UPSERT} WHERE hub.device_capacity_step.ts >= %(kept)s"
)
"""Recompute the device steps touched by the samples received since the cursor, as `COARSE_FILL` the two-hour
buckets (a step that starts before the rollup retention keeps its row)."""
STEP_RANGE = (
    f"{_STEP_INSERT} SELECT r.entity_id::uuid, l.step, {_STEP_BIN.format(step='l.step', ts='r.ts')}, {_STEP_VALUES}"
    " FROM hub.metric_rollup r CROSS JOIN unnest(%(steps)s::int[]) l(step) WHERE r.entity_kind = 'device'"
    f" AND r.ts >= %(since)s AND r.ts < %(before)s GROUP BY r.entity_id, l.step, 3{_STEP_UPSERT}"
)
"""Recompute the device steps of `[since, before)` (multiples of `STEPS_SECONDS`) from the 5-minute rollups: the
back-fill."""


_LAST_DAY = "(last_at AT TIME ZONE 'UTC')::date"
_USAGE_ENTITY = (
    "WITH m AS ({rows}), e AS (SELECT m.entity_kind, m.entity_id, min(m.ts) AS first_at, max(m.ts) AS last_at FROM m"
    " GROUP BY m.entity_kind, m.entity_id),"
    " n AS (SELECT e.entity_kind, e.entity_id, s.id AS session_id, s.owner_id, s.wg_id, e.first_at, e.last_at FROM e"
    " JOIN ({owners}) w ON w.entity_kind = e.entity_kind AND w.entity_id = e.entity_id"
    " JOIN hub.session s ON s.id = w.session_id),"
    # the rows as they were (every part of the statement sees the table before it) and as they are written
    " prior AS (SELECT u.wg_id, u.owner_id, u.entity_kind, u.last_at FROM hub.runner_usage_entity u JOIN n"
    " ON n.entity_kind = u.entity_kind AND n.entity_id = u.entity_id),"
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
its first and last such bucket, and the session it counts for (`owners`, the rule of the totals) with that session's
owner and workgroup; an entity without a session row counts for nobody and gets no row. The same statement moves each
merged entity in `runner_usage_last` from the day of its last bucket before to the day after (a new one is added),
so a day row counts the entities whose last measured bucket lies on it."""
_MEASURED = "r.entity_kind = ANY(%(kinds)s) AND r.cpu_ratio_avg IS NOT NULL"
USAGE_ENTITY_FILL = _USAGE_ENTITY.format(
    rows="SELECT DISTINCT r.entity_kind, r.entity_id, r.ts FROM (SELECT DISTINCT entity_kind, entity_id,"
    " to_timestamp(floor(extract(epoch FROM ts) / 300) * 300) AS bucket FROM hub.metric_sample"
    " WHERE entity_kind = ANY(%(kinds)s) AND received_at > (SELECT received_through FROM hub.metric_rollup_cursor"
    " WHERE id = 1) - make_interval(secs => %(late)s)) t JOIN hub.metric_rollup r ON r.entity_kind = t.entity_kind"
    f" AND r.entity_id = t.entity_id AND r.ts = t.bucket WHERE {_MEASURED}",
    owners=owners("e"),
)
"""`_USAGE_ENTITY` for the buckets touched by any sample received since the cursor, counted or not (the cursor rule of
`ROLLUP`, without its `RAN` filter: a bucket's rollup is merged again as it is)."""
USAGE_ENTITY_RANGE = _USAGE_ENTITY.format(
    rows=f"SELECT r.entity_kind, r.entity_id, r.ts FROM hub.metric_rollup r WHERE {_MEASURED}"
    " AND r.ts >= %(since)s AND r.ts < %(before)s",
    owners=owners("e"),
)
"""`_USAGE_ENTITY` for the 5-minute rollups of `[since, before)`: the back-fill."""
_USAGE_SUMS = (
    "INSERT INTO hub.runner_usage_2h (wg_id, ts, owner_id, entity_kind, core_seconds, cpu_seconds)"
    " SELECT u.wg_id, r.ts, u.owner_id, r.entity_kind, sum(r.cpu_core_seconds), sum(r.cpu_seconds)"
    " FROM hub.metric_rollup_2h r JOIN hub.runner_usage_entity u ON u.entity_kind = r.entity_kind"
    " AND u.entity_id = r.entity_id WHERE r.entity_kind = ANY(%(kinds)s) AND {where}"
    " GROUP BY u.wg_id, r.ts, u.owner_id, r.entity_kind"
    " ON CONFLICT (wg_id, ts, owner_id, entity_kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds,"
    " cpu_seconds = EXCLUDED.cpu_seconds"
)
USAGE_FILL = (
    _USAGE_SUMS.format(
        where="r.ts IN (SELECT DISTINCT "
        + _COARSE_BUCKET.format(ts="ts")
        + " FROM hub.metric_sample WHERE entity_kind = ANY(%(kinds)s) AND received_at >"
        " (SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1) - make_interval(secs => %(late)s))"
    )
    + " WHERE hub.runner_usage_2h.ts >= %(kept)s"
)
"""Recompute per workgroup, owner and kind the sums of the two-hour buckets touched by the samples received since the
cursor, from every session and work VM of `metric_rollup_2h` in them (a row older than the rollup retention keeps its
sums, as `COARSE_FILL` keeps its rows)."""
USAGE_RANGE = _USAGE_SUMS.format(where="r.ts >= %(since)s AND r.ts < %(before)s")
"""Recompute the sums of the two-hour buckets of `[since, before)`: the back-fill."""
_DAY_START = "date_trunc('day', {ts} AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"
_USAGE_DAYS = (
    "INSERT INTO hub.runner_usage_day (wg_id, day, owner_id, entity_kind, core_seconds, cpu_seconds)"
    " SELECT r.wg_id, (r.ts AT TIME ZONE 'UTC')::date, r.owner_id, r.entity_kind, sum(r.core_seconds),"
    " sum(r.cpu_seconds) FROM {days} JOIN hub.runner_usage_2h r ON r.ts >= t.day AND r.ts < t.day + interval '1 day'"
    " GROUP BY r.wg_id, 2, r.owner_id, r.entity_kind ON CONFLICT (wg_id, day, owner_id, entity_kind)"
    " DO UPDATE SET core_seconds = EXCLUDED.core_seconds, cpu_seconds = EXCLUDED.cpu_seconds"
)
USAGE_DAYS_FILL = _USAGE_DAYS.format(
    days="(SELECT DISTINCT "
    + _DAY_START.format(ts="ts")
    + " AS day FROM hub.metric_sample WHERE entity_kind = ANY(%(kinds)s) AND received_at >"
    " (SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1) - make_interval(secs => %(late)s)) t"
)
"""Recompute `runner_usage_day` for the UTC days of the samples received since the cursor, from all two-hour sums of
each such day (after `USAGE_FILL`)."""
USAGE_DAYS_RANGE = _USAGE_DAYS.format(
    days="generate_series("
    + _DAY_START.format(ts="%(since)s::timestamptz")
    + ", %(before)s::timestamptz - interval '1 microsecond', interval '1 day') t(day)"
)
"""Recompute `runner_usage_day` for the UTC days that `[since, before)` touches: the back-fill (a day partly before
`since` is recomputed again by the next step)."""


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
        params = {"kinds": kinds, "since": since, "before": before}
        written = connection.execute(USAGE_ENTITY_RANGE, params).rowcount
        written += connection.execute(USAGE_RANGE, params).rowcount
        written += connection.execute(USAGE_DAYS_RANGE, params).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET usage_before = %s WHERE id = 1", (since,))
    return int(written)


HOUR_SECONDS = 3600
"""The hour of `runner_usage_hour` (UTC, a multiple of 3600 s since the epoch): the bar of the hourly charts."""
_HOUR = f"to_timestamp(floor(extract(epoch FROM {{ts}}) / {HOUR_SECONDS}) * {HOUR_SECONDS})"
HOUR_KINDS = ("session", "workvm", "ci", "test_run")
"""The kinds of `runner_usage_hour`: a session (a "Claude session"), an ordinary work VM (an "Ubuntu VM"), a CI VM - a
work VM that `hub.ci_vm` names, or `hub.test_vm` with the purpose `ci`, with the session it counts for (migration
`20261215132200_runner_usage_hour`) - and the test VM of one `test.run` - a work VM `hub.test_vm` names with the
purpose `test_run` (ADR-1836, migration `20261219183000_test_vm`). Each VM counts in exactly one kind."""
_HOUR_KIND = (
    "CASE WHEN r.entity_kind = 'session' THEN 'session'"
    # by its ID and its session: a later work VM that draws the random ID of a former CI VM stays a work VM
    " WHEN EXISTS (SELECT 1 FROM hub.ci_vm c WHERE c.vm_id = r.entity_id AND c.session_id = u.session_id) THEN 'ci'"
    # the purpose `hub.test_vm` records is the kind (`ci` or `test_run`): one keyed probe per rollup, never a scan of
    # the table (ADR-1836)
    " ELSE coalesce((SELECT t.purpose FROM hub.test_vm t WHERE t.vm_id = r.entity_id AND t.session_id = u.session_id),"
    " 'workvm') END"
)
_HOUR_SUMS = (
    "SELECT u.wg_id, {hour} AS ts, u.owner_id, " + _HOUR_KIND + " AS kind,"
    f" sum({_COARSE_TERM['cpu_core_seconds']}) AS core_seconds"
    " FROM {rows} JOIN hub.runner_usage_entity u ON u.entity_kind = r.entity_kind AND u.entity_id = r.entity_id"
    " WHERE r.entity_kind = ANY(%(kinds)s) AND r.cpu_ratio_avg IS NOT NULL{where} GROUP BY 1, 2, 3, 4"
)
"""Per workgroup, hour, owner and kind the core-seconds of the 5-minute rollups `r` of `{rows}` that hold a CPU value
(the term of `COARSE_TERMS`, so the hours of a two-hour bucket add up to its row of `runner_usage_2h`), each entity with
its owner and workgroup from `runner_usage_entity`."""
_HOUR_UPSERT = " ON CONFLICT (wg_id, ts, owner_id, kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
CI_VMS_FILL = (
    "INSERT INTO hub.ci_vm (vm_id, session_id) SELECT DISTINCT r.vm_id, r.session_id"
    " FROM hub.reservation_counter r WHERE r.vm_kind = 'ci'"
    " AND NOT EXISTS (SELECT 1 FROM hub.ci_vm c WHERE c.vm_id = r.vm_id AND c.session_id = r.session_id)"
    " ON CONFLICT (vm_id, session_id) DO NOTHING"
)
"""Add the CI VMs `reservation_counter` names that `hub.ci_vm` does not know yet (by the partial index
`reservation_counter_ci`), by VM ID and session - a later CI VM of another session that drew the random ID of an earlier
one is a CI VM of its own -, each with `recorded_at` the start of this pass: the runner
samples a CI VM as a work VM, and only its `runtime` items, which the counter adds up, name it a CI VM. Before
`HOURS_FILL`, whose `TOUCHED_HOURS` then recomputes every hour of the new CI VMs' rollups."""
_SINCE_CURSOR = "(SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1) - make_interval(secs => %(late)s)"
TOUCHED_HOURS = (
    "SELECT DISTINCT "
    + _HOUR.format(ts="ts")
    + f" AS hour FROM hub.metric_sample WHERE entity_kind = ANY(%(kinds)s) AND received_at > {_SINCE_CURSOR}"
    " UNION SELECT DISTINCT "
    + _HOUR.format(ts="r.ts")
    + " FROM hub.ci_vm c JOIN hub.metric_rollup r ON r.entity_kind = 'workvm' AND r.entity_id = c.vm_id"
    f" WHERE c.recorded_at > {_SINCE_CURSOR}"
    " UNION SELECT DISTINCT "
    + _HOUR.format(ts="r.ts")
    + " FROM hub.test_vm t JOIN hub.metric_rollup r ON r.entity_kind = 'workvm' AND r.entity_id = t.vm_id"
    f" WHERE t.recorded_at > {_SINCE_CURSOR}"
)
"""The hours the pass recomputes: those of the samples received since the cursor (the rule of `ROLLUP`), and every hour
of the 5-minute rollups of a CI VM recorded since then (`hub.ci_vm.recorded_at`), so a CI VM whose first `runtime` item
arrives after its samples moves to CI however late it arrives; the same for a test VM whose purpose was recorded since
then (`hub.test_vm.recorded_at`, ADR-1836)."""
RANGE_HOURS = (
    "SELECT generate_series(%(since)s::timestamptz, %(before)s::timestamptz - interval '1 hour',"
    " interval '1 hour') AS hour"
)
"""The hours of `[since, before)` (both hour starts): the back-fill."""


def hours_statement(touched: str, *, kept: bool) -> str:
    """Recompute per workgroup, owner and kind the hours `touched` names (after `USAGE_ENTITY_FILL`): a key of such an
    hour the sums no longer hold (an entity that left it, a work VM known as a CI VM since) keeps its row with 0 (no row
    is deleted, E-66); with `kept`, a row older than the rollup retention keeps its sums, as `COARSE_FILL` keeps its
    rows."""
    sums = _HOUR_SUMS.format(
        hour="t.hour",
        rows="touched t JOIN hub.metric_rollup r ON r.ts >= t.hour"
        f" AND r.ts < t.hour + make_interval(secs => {HOUR_SECONDS})",
        where="",
    )
    return (
        f"WITH touched AS ({touched}), sums AS ({sums}),"
        " stale AS (SELECT h.wg_id, h.ts, h.owner_id, h.kind, 0::numeric AS core_seconds FROM hub.runner_usage_hour h"
        " JOIN touched t ON h.ts = t.hour WHERE NOT EXISTS (SELECT 1 FROM sums s WHERE s.wg_id = h.wg_id"
        " AND s.ts = h.ts AND s.owner_id = h.owner_id AND s.kind = h.kind))"
        " INSERT INTO hub.runner_usage_hour (wg_id, ts, owner_id, kind, core_seconds)"
        " SELECT wg_id, ts, owner_id, kind, core_seconds FROM sums"
        f" UNION ALL SELECT wg_id, ts, owner_id, kind, core_seconds FROM stale{_HOUR_UPSERT}"
        + (" WHERE hub.runner_usage_hour.ts >= %(kept)s" if kept else "")
    )


def kinds_statement(touched: str) -> str:
    """Recompute `runner_usage_hour_kind` for the hours `touched` names from every row of `runner_usage_hour` of each
    such hour (after `hours_statement`; a key kept with 0 there adds 0 here, so no kind row goes stale)."""
    return (
        "INSERT INTO hub.runner_usage_hour_kind (wg_id, ts, kind, core_seconds)"
        f" SELECT h.wg_id, h.ts, h.kind, sum(h.core_seconds) FROM hub.runner_usage_hour h WHERE h.ts IN ({touched})"
        " GROUP BY h.wg_id, h.ts, h.kind"
        " ON CONFLICT (wg_id, ts, kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
    )


def person_hours_statement(touched: str) -> str:
    """Recompute `runner_usage_person_hour` for the hours `touched` names from every row of `runner_usage_hour` of each
    such hour, summed over the kinds (after `hours_statement`; a key kept with 0 there adds 0 here, so no person's hour
    goes stale): the lines of the people of `GET /v1/monitoring/runner-hours` read one row per hour instead of one per
    kind."""
    return (
        "INSERT INTO hub.runner_usage_person_hour (wg_id, ts, owner_id, core_seconds)"
        f" SELECT h.wg_id, h.ts, h.owner_id, sum(h.core_seconds) FROM hub.runner_usage_hour h WHERE h.ts IN ({touched})"
        " GROUP BY h.wg_id, h.ts, h.owner_id"
        " ON CONFLICT (wg_id, ts, owner_id) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
    )


def person_days_statement(touched: str) -> str:
    """Recompute `runner_usage_person_day` for the UTC days of the hours `touched` names from every row of
    `runner_usage_hour` of each such day (a day partly before a back-fill step is recomputed again by the next one)."""
    day = "date_trunc('day', t.hour AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'"
    return (
        f"WITH d AS (SELECT DISTINCT {day} AS day FROM ({touched}) t)"
        " INSERT INTO hub.runner_usage_person_day (wg_id, day, owner_id, core_seconds)"
        " SELECT h.wg_id, (d.day AT TIME ZONE 'UTC')::date, h.owner_id, sum(h.core_seconds) FROM d"
        " JOIN hub.runner_usage_hour h ON h.ts >= d.day AND h.ts < d.day + interval '1 day'"
        " GROUP BY h.wg_id, d.day, h.owner_id"
        " ON CONFLICT (wg_id, day, owner_id) DO UPDATE SET core_seconds = EXCLUDED.core_seconds"
    )


HOURS_FILL = hours_statement(TOUCHED_HOURS, kept=True)
HOUR_KINDS_FILL = kinds_statement(TOUCHED_HOURS)
PERSON_HOURS_FILL = person_hours_statement(TOUCHED_HOURS)
PERSON_DAYS_FILL = person_days_statement(TOUCHED_HOURS)
HOURS_RANGE = hours_statement(RANGE_HOURS, kept=False)
HOUR_KINDS_RANGE = kinds_statement(RANGE_HOURS)
PERSON_HOURS_RANGE = person_hours_statement(RANGE_HOURS)
PERSON_DAYS_RANGE = person_days_statement(RANGE_HOURS)


def hour_start(moment: datetime) -> datetime:
    """The start of the UTC hour that holds `moment`."""
    seconds = int(moment.timestamp() // HOUR_SECONDS) * HOUR_SECONDS
    return datetime.fromtimestamp(seconds, UTC)


NO_JIT = "SET LOCAL jit = off"
"""The hours' statements run without JIT (as `agent_hub.monitoring.runner_hours` reads them): their estimate counts each
rollup's keyed probes of `hub.ci_vm` and `hub.test_vm` high, so PostgreSQL would compile and optimize them for about
200 ms, while they take about 30 ms at the volume of `tests/platform/hub/monitoring/test_test_vm_timing.py`. For the
rest of the transaction (the pass, or the back-fill step)."""


def fill_hours(connection: Connection, now: datetime) -> int:
    """The hours of the hourly charts the pass recomputes (`CI_VMS_FILL`, `HOURS_FILL`, `HOUR_KINDS_FILL`,
    `PERSON_HOURS_FILL`, `PERSON_DAYS_FILL`), without JIT (`NO_JIT`); how many rows they wrote. Inside the pass's
    transaction."""
    params = {"late": LATE_COMMIT_SECONDS, "kinds": list(TOTAL_KINDS), "kept": now - ROLLUP_RETENTION}
    connection.execute(NO_JIT)
    hours = connection.execute(CI_VMS_FILL).rowcount
    hours += connection.execute(HOURS_FILL, params).rowcount
    hours += connection.execute(HOUR_KINDS_FILL, params).rowcount
    hours += connection.execute(PERSON_HOURS_FILL, params).rowcount
    hours += connection.execute(PERSON_DAYS_FILL, params).rowcount
    return int(hours)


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
        params = {"kinds": kinds, "since": since, "before": before}
        connection.execute(NO_JIT)
        written = connection.execute(HOURS_RANGE, params).rowcount
        written += connection.execute(HOUR_KINDS_RANGE, params).rowcount
        written += connection.execute(PERSON_HOURS_RANGE, params).rowcount
        written += connection.execute(PERSON_DAYS_RANGE, params).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET hours_before = %s WHERE id = 1", (since,))
    return int(written)


def steps_start(moment: datetime) -> datetime:
    """The start of the longest device step that holds `moment` (UTC)."""
    seconds = int(moment.timestamp() // STEPS_SECONDS) * STEPS_SECONDS
    return datetime.fromtimestamp(seconds, UTC)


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
        params = {"steps": list(DEVICE_STEPS), "since": since, "before": before}
        written = connection.execute(STEP_RANGE, params).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET steps_before = %s WHERE id = 1", (since,))
    return int(written)


def coarse_start(moment: datetime) -> datetime:
    """The start of the two-hour bucket that holds `moment` (UTC)."""
    seconds = int(moment.timestamp() // COARSE_SECONDS) * COARSE_SECONDS
    return datetime.fromtimestamp(seconds, UTC)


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
        written = connection.execute(COARSE_RANGE, {"kinds": kinds, "since": since, "before": before}).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET coarse_before = %s WHERE id = 1", (since,))
    return int(written)


@dataclass(frozen=True)
class RollupPass:
    """What one pass did: rollup rows written, raw rows and rollups pruned, entities folded into the totals, two-hour
    rows and device steps recomputed and back-filled."""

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


def fold(connection: Connection, through: datetime) -> int:
    """Fold the final rollups since the cursor's `folded_through` up to `through` into `metric_total` and move the
    cursor (the caller holds the cursor row); how many entities."""
    found = connection.execute("SELECT folded_through FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
    assert found is not None  # `roll_up` inserted the row
    since = found[0] or NEVER
    if since >= through:
        return 0
    bounds = {"kinds": list(TOTAL_KINDS), "since": since, "through": through}
    connection.execute(EGRESS_FOLD, bounds)
    connection.execute(EGRESS_HOURS, bounds)
    folded = connection.execute(FOLD, bounds).rowcount
    connection.execute("UPDATE hub.metric_rollup_cursor SET folded_through = %s WHERE id = 1", (through,))
    return int(folded)


def prune_bound(connection: Connection, now: datetime) -> datetime:
    """Up to where raw samples may go (ADR-477 section 2): before the start of the bucket at the raw retention's edge
    and before what the pass has folded (nothing before the first fold), so a bucket not yet folded keeps the samples
    that name a work VM's session."""
    found = connection.execute("SELECT max(folded_through) FROM hub.metric_rollup_cursor").fetchone()
    folded = cast(tuple[datetime | None], found)[0] or NEVER
    return min(bucket_start(now - RAW_RETENTION), folded)


def prune_samples(connection: Connection, before: datetime, batch: int) -> int:
    """Delete at most `batch` raw samples taken before `before`; how many."""
    return int(
        connection.execute(
            "DELETE FROM hub.metric_sample WHERE ctid IN (SELECT ctid FROM hub.metric_sample WHERE ts < %s LIMIT %s)",
            (before, batch),
        ).rowcount
    )


def touched_buckets(connection: Connection, bounds: dict[str, Any]) -> list[tuple[str, str, datetime]]:
    """The buckets the pass rolls up, in key order: those of every sample that counts received since the cursor
    (`since`, which `LOCK` returns) less `LATE_COMMIT_SECONDS` - read `SLICE_ROWS` samples at a time in the order of
    `received_at` (`SLICE_END`, `TOUCHED`), the last slice open once fewer follow, so no statement reads more than one
    slice however long the hub stood still or however many samples a runner sent at once (#2074)."""
    low = bounds["since"] - timedelta(seconds=bounds["late"])
    found: set[tuple[str, str, datetime]] = set()
    while True:
        end = connection.execute(SLICE_END, {"low": low, "rows": SLICE_ROWS - 1}).fetchone()
        high = INFINITY if end is None else end[0]
        rows = connection.execute(TOUCHED, {"low": low, "high": high}).fetchall()
        found.update(cast(list[tuple[str, str, datetime]], rows))
        if end is None:
            break
        low = high
    return sorted(found)


def roll_up_buckets(connection: Connection, bounds: dict[str, Any]) -> int:
    """The rollups of the buckets the pass touched (`TOUCHED`) inside the pass's transaction, `CHUNK` buckets per
    `ROLLUP` (#2074): each `ROLLUP` stays within ADR-1191's 100 ms however many buckets the pass touched. Without JIT
    compilation (`NO_JIT`, as `agent_hub.monitoring.capacity._no_jit` does for its reads): the plan's cost is above the
    server's JIT threshold, and compiling took 30-40 ms of each run at 400 work VMs, more than the read itself. The
    setting is restored at once, so the pass's other statements plan as before. The number of buckets written."""
    touched = touched_buckets(connection, bounds)
    rolled = 0
    connection.execute(NO_JIT)
    for first in range(0, len(touched), CHUNK):
        chunk = touched[first : first + CHUNK]
        kinds, ids, buckets = (list(column) for column in zip(*chunk, strict=True))
        rolled += connection.execute(ROLLUP, {**bounds, "kinds": kinds, "ids": ids, "buckets": buckets}).rowcount
    connection.execute("SET LOCAL jit TO DEFAULT")
    return rolled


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
        rolled = roll_up_buckets(connection, bounds)
        coarse = connection.execute(
            COARSE_FILL,
            {"late": LATE_COMMIT_SECONDS, "kinds": list(COARSE_KINDS), "kept": now - ROLLUP_RETENTION},
        ).rowcount
        backfilled = backfill_coarse(connection, now)
        steps = connection.execute(
            STEP_FILL,
            {"late": LATE_COMMIT_SECONDS, "steps": list(DEVICE_STEPS), "kept": now - ROLLUP_RETENTION},
        ).rowcount
        steps_backfilled = backfill_steps(connection, now)
        # the runner usage: the entities before their sums, which take each entity's person and workgroup from them
        usage = connection.execute(
            USAGE_ENTITY_FILL, {"late": LATE_COMMIT_SECONDS, "kinds": list(TOTAL_KINDS)}
        ).rowcount
        usage += connection.execute(
            USAGE_FILL, {"late": LATE_COMMIT_SECONDS, "kinds": list(TOTAL_KINDS), "kept": now - ROLLUP_RETENTION}
        ).rowcount
        usage += connection.execute(USAGE_DAYS_FILL, {"late": LATE_COMMIT_SECONDS, "kinds": list(TOTAL_KINDS)}).rowcount
        usage_backfilled = backfill_usage(connection, now)
        # the hours of the hourly charts, after the entities whose person and workgroup they take
        hours = fill_hours(connection, now)
        hours_backfilled = backfill_hours(connection, now)
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", started)
        # the totals take the final buckets; the prune keeps the raw samples of every bucket not yet folded, which
        # name a work VM's session
        final = bucket_start(complete)
        folded = fold(connection, final)
        samples = prune_samples(connection, final, PRUNE_BATCH)
        rollups = connection.execute("DELETE FROM hub.metric_rollup WHERE ts < %s", (now - ROLLUP_RETENTION,)).rowcount
    return RollupPass(
        rolled_up=rolled,
        samples_pruned=samples,
        rollups_pruned=rollups,
        folded=folded,
        coarse=int(coarse),
        backfilled=backfilled,
        steps=int(steps),
        steps_backfilled=steps_backfilled,
        usage=int(usage),
        usage_backfilled=usage_backfilled,
        hours=int(hours),
        hours_backfilled=hours_backfilled,
    )
