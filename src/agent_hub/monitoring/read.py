"""Monitoring reads: who sees which entity, the overview and the time series (03-api.md section 4.11,
08-monitoring.md section 6).

**Visibility.** An org member sees the devices of the org: every active device member, i.e. the org's own devices and
the platform devices assigned to its workgroups (`agent_hub.workgroups.read.org_devices`). A platform device is shared
between orgs, but only the device sample is shown for it - VMs and sessions are shown only for the workgroups the
member reads (`wg:read`), so another org's VMs and sessions on a shared device never appear. VMs: every VM row of a
readable workgroup except `deleted` ones (a pool VM has no workgroup and is not shown). Sessions: the sessions of
readable workgroups that have not ended or ended less than `SESSION_GRACE` ago (the 15 minutes the Prometheus series
of an ended session stay, 08-monitoring.md section 3): at most `SESSIONS_MAX`, the most recently active first (the hub
time of the session's newest state transition, else its creation; ties by ID), with `sessions_total` (all such
sessions) and `truncated` (ADR-086 section 2). The devices are those of the org's device list (at most its cap,
`devices_truncated` when it cut them) without the retired ones (ADR-1006: `retired` of the list).
Work VMs (KOR-29): the work VMs of those sessions
with a sample within `SESSION_GRACE` (the hub keeps no row per work VM; a work VM that was torn down disappears 15
minutes after its last sample; the newest sample of each is read from `hub.metric_latest`, V57), under the device that
sampled them, with the session's task and workgroup. An ended
session is kept by the sample of a starting or running work VM only: a runner reports stopped work VMs too (with
their sizes, for the platform overview `agent_hub.platform.fleet`), which would otherwise keep it for good.
A work VM whose newest sample has the state `ENDED` - the one sample a runner sends for a work VM whose deletion it
confirmed - is no work VM any more and is listed no more at once (`overview`).

**Overview.** Every entity carries its newest raw sample (`latest`, null without one within the raw retention) and
`stale`: true when there is no sample or the newest one is more than `STALE_SECONDS` (60 s) older than the hub clock
(06-web.md greys such values with their age). Every sample carries the network rates `net_rx_rate`/`net_tx_rate`
(`net_rates`: bytes per second since the entity's sample before it, null without one or after a counter reset), the
shares of memory and disk in use (`mem_share`, `disk_share`; `share`: null without both values, without a positive
limit or when the used value exceeds it), the available share of the memory inside a VM (`guest_mem_available_share`,
null without it), and `stale_at` (the moment it turns stale, `ts` plus `STALE_SECONDS`, so a reader that
counts the age on its own clock greys it without a rule of its own); they are computed when a sample is read, never
stored, so a sample stored before them gets them as well. Sessions carry the share of the context window their newest
request used (`context_share`, null without a usage row or a window; the one rule of it,
`agent_hub.consumption.totals.context_share`, KONZEPT E-58). Devices carry presence and the capacity fields of
the device list (`agent_hub.scheduler.core.Capacity.fields`: `capacity_low` - the host is really short, ADR-364 - with
what is short, `capacity_reasons`, `memory_use`, the load score `load` of ADR-819) and, once their
runner proposed one,
`name_hint` (`agent_hub.device.name_hint`), sessions the VM their row names (`vm_id`, null without one) and their
`usage_counter` row (null before the first `usage` item). `summary` counts what the screen warns about, over every
entity the member sees and before the session cap: the devices with `capacity_low`, the VMs and work VMs whose fresh
memory sample raised an alarm (`mem_alarms`, 08-monitoring.md section 1.1; a stale one counts no more), and the entries
assigned to no listed device or VM (VMs of an unlisted device, sessions without a listed VM; a device the cap of the
device list cut is no unlisted one, `_UNKNOWN_DEVICE`).

Each device carries `vms_total` and `sessions_total`, the listed VMs on it and the visible sessions on them, and each VM
its `sessions_total`: counted without the session cap and in the snapshot of the lists.

**Unassigned entries.** `part=unassigned` answers only those entries, page by page (`unassigned`): first the VMs of an
unlisted device, newest first, then the sessions without a listed VM, the most recently active first. `limit` (at most
`agent_hub.events.paging.LIST_MAX`) counts these entries, `before` is the opaque cursor of the last one (`next_before`),
`total` is the number of all of them, the same as `summary.unassigned`. The statements of a page read one snapshot
(`REPEATABLE READ`), so its entries, its total and what hangs below them belong together. A page carries what hangs
below its entries: the visible sessions on its VMs, the most recently active first and at most `CHILDREN_MAX`
(`truncated` when that cut them), and the work VMs of its sessions. `devices` is empty and the figures of the whole
overview are left out. The order follows live values: between two pages an entry that moves up (a session that becomes
active) can be on neither page and one that moves down (a session whose listed VM is deleted) on both, so a client keeps
one row per ID and reads the first page again for the present order.

**Series.** `entity_kind`, `entity_id`, `metric` and either `range` (one of `RANGES`: the hub answers the window of
that range that ends with the bucket holding its clock, `[to - length, to)` with the range's step) or `from`, `to`,
`step` (seconds). The range `[from, to)` is split into `ceil((to - from) / step)` (at most `MAX_POINTS`) buckets
starting at `from`; each point is `[bucket start, value]` with null for a bucket without data. A range that starts
within the raw retention (`RAW_RETENTION`, 7 h) is read from the raw samples (`step` >= 15 s), an older one from the
5-minute rollups (`step` >= 300 s). Gauges are averaged over a bucket (rollups weighted by their sample count);
counters (`net_rx_bytes`, `net_tx_bytes`, `cpu_psi_some_total_usec`, `oom_kills`), `uptime_seconds` and `reachable`
(1/0) take the newest value in the bucket. The memory inside a VM or work VM is a series too (`MEMORY_SERIES`: total,
available, swap, the memory pressure and the OOM kills; 08-monitoring.md section 1.1), with the same retention.
The derived metrics `net_rx_rate`/`net_tx_rate` (`RATE_METRICS`, only on `GET /v1/monitoring/series`) are the bytes
per second of the counter between a bucket's newest value and the one of the bucket with a value before it (null for
the first such bucket and after a counter reset). The answer of `GET /v1/monitoring/series` names its window (`from`,
`to`, `step`) and whether it was read from the rollups (`rollup`). The rights are those of the overview for the
entity: a device of an org the caller is a member of, a VM or session of a workgroup the caller reads, a work VM whose
session (of its newest sample) is of a workgroup the caller reads; anything else is `404 not_found`.

**One page of a device or a VM** (contracts/changes/LISTS-ADMIN.md): `part=device` with `device` answers that
device and the VMs the member sees on it (`of_device`), `part=vm` with `vm` the visible sessions on that VM with their
work VMs, at most `limit` of each session (`of_vm`), each with `total` and in the order of the whole overview.

**Order of a page** (contracts/changes/LISTS-VIEWS-DEVICES.md): `sort=oldest` turns the page of the unassigned entries,
of the VMs of a device and of the sessions of a VM round, with a cursor of its own (`Part`, `agent_hub.events.views`).

**CPU state** (CPU-HEALTH, `cpu_state`): every VM and work VM of the overview carries `ok`, `tight` or `full` from its
newest fresh sample when that measured the CPU (`cpu_state`, thresholds as constants), null without one; a work VM is
judged on the busy share of its job limit (`cpu_job_busy_ratio`, vCPUs - 1, which its runner sends). The samples carry
the CPU health itself (`cpu_busy_ratio`, `cpu_job_busy_ratio`, `cpu_psi_*`, `load1`, `cpu_probe`).

**Job timeline** (JOB-TIMELINE, `GET /v1/monitoring/job?id=`): the memory and CPU timeline of one ended job of a work
VM (`hub.job_memory`) by its job ID (`j-...`) or the test run it belongs to (`tr-...`): times, `interval_ms`,
`step_ms`, `peak_bytes`, `oom_kills` with `oom_killed` (true when the kernel killed a process of the job for memory,
null when the VM could not say), the session's task and workgroup, and `samples` (`[offset_ms, job_bytes,
available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]`, PSI in percent 0..100, null values for a missed
point). The hub orders the points by offset and computes from them what the clients show (E-58, `job_view`): `cores`
per point (the cores the job used since the point before it) and the `summary` (points, missed points, the largest job
bytes, the smallest available bytes, the largest pressure, the most cores, the peak and the OOM kill). `disk` (JOB-DISK)
is what the VM's virtual disks did during the job as the runner sent it, null for a job without it. The rights are
those of the session's workgroup (`wg:read`), like a session's series; anything else is `404 not_found`.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption.totals import context_share
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.arrays import entity_array, uuid_array
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.monitoring.rollup import (
    BUCKET_SECONDS,
    GAUGES,
    MEMORY_GAUGES,
    RAW_RETENTION,
    cores,
    disk_measured,
    disk_probed,
    ran,
)
from agent_hub.orgs.rights import wg_access
from agent_hub.scheduler.core import CAPACITY_FIELDS
from agent_hub.sessions.work import Meaning, served
from agent_hub.stream.sse import readable_scopes
from agent_hub.workgroups.read import device_window, org_devices

Connection = psycopg.Connection[Any]
STALE_SECONDS = 60
SESSION_GRACE = timedelta(minutes=15)
ENDED = "deleted"
"""The state of the one sample a runner sends for a work VM whose deletion it confirmed (`agent_runner.metrics.workvm`;
ADR-1836 for test and CI VMs, every work VM since task 01a297b9): such a VM is listed no more, here and in the platform
overview (`agent_hub.platform.fleet`), at once instead of after `SESSION_GRACE`."""
SESSIONS_MAX = 2000
CHILDREN_MAX = 200
"""The most sessions on the VMs of one page of the unassigned entries (`unassigned`)."""
UNASSIGNED, DEVICE_PART, VM_PART, SESSION_PART = "unassigned", "device", "vm", "session"
"""The values of `part`: the unassigned entries, the VMs of a device, the sessions of a VM and the work VMs of a
session."""
RAW_MIN_STEP = 15
ROLLUP_MIN_STEP = BUCKET_SECONDS
MAX_POINTS = 20000
SAMPLE_COLUMNS = (
    "cpu_ratio",
    "mem_used_bytes",
    "mem_limit_bytes",
    "disk_used_bytes",
    "disk_limit_bytes",
    "net_rx_bytes",
    "net_tx_bytes",
    "uptime_seconds",
    "reachable",
    "state",
    "free_mem_bytes",
    "cpu_busy_ratio",
    "cpu_job_busy_ratio",
    "cpu_psi_some_avg10",
    "cpu_psi_some_total_usec",
    "load1",
    "cpu_probe",
)
RATIOS = frozenset({"cpu_ratio", "cpu_busy_ratio", "cpu_job_busy_ratio", "cpu_psi_some_avg10", "load1"})
"""Sample columns of type `real`, answered as JSON numbers with a fraction."""
CPU_KINDS = ("vm", "workvm")
"""The entities that carry a `cpu_state` (CPU-HEALTH)."""
USAGE_COLUMNS = (
    "requests",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "thinking_tokens",
    "cost_micro_usd",
    "cost_basis",
    "context_used_tokens",
    "context_window_tokens",
    "last_provider",
    "updated_at",
)
MEMORY_COLUMNS = (
    "guest_mem_total_bytes",
    "guest_mem_available_bytes",
    "mem_reserve_bytes",
    "swap_total_bytes",
    "mem_psi_some_avg10",
    "mem_psi_some_avg60",
    "mem_psi_full_avg10",
    "mem_psi_full_avg60",
    "oom_kills",
    "mem_state",
    "mem_alarms",
)
"""Memory inside a VM or work VM and its light (08-monitoring.md section 1.1, migration `0072_sample_vm_values`): in
`latest` only when the runner reported them (a device or session sample, an older runner or a VM whose guest did not
answer has none)."""
DISK_COLUMNS = (
    "disk_host_probe",
    "disk_guest_probe",
    "disk_avail_bytes",
    "host_work_total_bytes",
    "host_work_used_bytes",
    "host_work_avail_bytes",
    "guest_root_total_bytes",
    "guest_root_used_bytes",
    "guest_root_avail_bytes",
    "guest_root_inodes_free",
    "guest_task_total_bytes",
    "guest_task_used_bytes",
    "guest_task_avail_bytes",
    "guest_task_inodes_free",
)
"""The disk reads of a sample and the guest's file systems (DISK-SERIES, #1865, migration
`20261219200000_disk_series`): in a live frame's sample only when the runner reported them (an older runner sends none;
its sample is a gap, never a zero)."""
FLEET_COLUMNS = (*SAMPLE_COLUMNS, "cpus", *MEMORY_COLUMNS)
"""What the lists of many entities read and answer of a stored sample - the overview (`latest_samples`) and
`GET /v1/platform/fleet` (`agent_hub.platform.fleet`): the columns before the disk reads of DISK-SERIES, which they
leave out (#1865: thousands of samples per answer, V57 and V43 of ADR-1191, take no more work); a prefix of
`LATEST_COLUMNS` that `sample_json` reads with `disk` false. The disk is served by the series and the live frames."""
LATEST_COLUMNS = (*FLEET_COLUMNS, *DISK_COLUMNS)
"""What a stored sample returns: `cpus` (a VM's or work VM's configured vCPUs) only when set, the memory columns only
with `mem_state`."""


def latest_select(sample: str, columns: Sequence[str] = LATEST_COLUMNS) -> str:
    """The `columns` (`LATEST_COLUMNS`, or `FLEET_COLUMNS`) of the raw sample `sample` (an alias) in their order,
    `cpu_ratio` as the cores the rollup takes for it (`rollup.cores`), so the overview and the live frames show the
    figure of the charts."""
    return ", ".join(cores(sample) if name == "cpu_ratio" else f"{sample}.{name}" for name in columns)


RAW_ONLY = ("state", "cpu_probe")
"""Sample columns that are no series: states."""
MEMORY_SERIES = (*MEMORY_GAUGES, "oom_kills")
"""The memory inside a VM or work VM that is also a series (raw and rollups): the reserve, the light and the alarms are
judgements of one sample, no series."""
DISK_PEAK_SERIES = ("guest_root_used_bytes", "guest_task_used_bytes")
"""The guest's file systems as their peak per point (DISK-SERIES, #1865): what a job wrote never disappears in an
average; read from the rollups' `_max`."""
DISK_LOW_SERIES = (
    "guest_root_avail_bytes",
    "guest_task_avail_bytes",
    "guest_root_inodes_free",
    "guest_task_inodes_free",
    "disk_avail_bytes",
    "host_work_avail_bytes",
)
"""The room left as its lowest value per point (the low watermark); read from the rollups' `_min`."""
DISK_COVERAGE = "disk_coverage"
"""The share of a point's samples of a measured entity that carried the disk (0..1): what was measured against what
was sampled; a point without any sample has none (a gap of the whole series, never a zero)."""
METRICS = frozenset(
    (
        *(name for name in SAMPLE_COLUMNS if name not in RAW_ONLY),
        *MEMORY_SERIES,
        *DISK_PEAK_SERIES,
        *DISK_LOW_SERIES,
        DISK_COVERAGE,
    )
)
RATE_METRICS = {"net_rx_rate": "net_rx_bytes", "net_tx_rate": "net_tx_bytes"}
"""The derived series of `GET /v1/monitoring/series`: rate metric -> the counter it is the rate of."""
RANGES = {
    "15m": (900, 15),
    "1h": (3600, 15),
    "6h": (21_600, 60),
    "24h": (86_400, 300),
    "7d": (604_800, 1800),
    "30d": (2_592_000, 7200),
    "90d": (7_776_000, 21_600),
}
"""The ranges of the monitoring charts: id -> (length, step) in seconds. The ranges up to 6 h start within the raw
retention (`RAW_RETENTION`, raw steps from 15 s), the longer ones are read from the rollups (steps from 300 s); each
asks for at most a few hundred buckets."""
PREVIOUS = (
    " LEFT JOIN LATERAL (SELECT p.ts, p.net_rx_bytes, p.net_tx_bytes FROM hub.metric_sample p"
    " WHERE p.entity_kind = {kind} AND p.entity_id = {id} AND p.ts < {ts} ORDER BY p.ts DESC LIMIT 1) prev ON true"
)
"""The sample before the newest one of an entity (`net_rates`), joined as `prev`."""
_FLOATS = RATIOS | {"mem_psi_some_avg10", "mem_psi_some_avg60", "mem_psi_full_avg10", "mem_psi_full_avg60"}
FLOAT_COLUMNS = _FLOATS
"""The sample columns `sample_json` answers as JSON numbers with a fraction (`agent_hub.platform.fleet` writes the same
numbers in SQL)."""
_AT = {name: index for index, name in enumerate(LATEST_COLUMNS)}
"""The position of each of `LATEST_COLUMNS` in a stored sample (`sample_json`)."""
_PLAIN, _REAL, _LIST = 0, 1, 2
_PARTS = tuple(
    (name, _AT[name], _REAL if name in _FLOATS else _LIST if name == "mem_alarms" else _PLAIN)
    for name in (*SAMPLE_COLUMNS, *MEMORY_COLUMNS)
)
"""What `sample_json` answers of a stored sample, in its order: name, position and form (a number with a fraction, a
list, or as stored); the memory columns last, answered only with `mem_state`."""
_DISK_AT = tuple((name, _AT[name]) for name in DISK_COLUMNS)
"""The disk reads of a stored sample by position (`sample_json`), answered only with a read status (DISK-SERIES)."""
CPU_FULL_BUSY = 0.90
"""CPU state `full` (CPU-HEALTH): the guest's vCPUs (a work VM: its job limit) were busy more than 90 % since the
previous sample."""
CPU_FULL_PRESSURE = 20.0
"""CPU state `full`: PSI cpu `some` avg10 above 20 % - runnable tasks waited for a CPU a fifth of the time."""
CPU_TIGHT_BUSY = 0.70
"""CPU state `tight`: busy more than 70 % - little room for the next parallel job."""
CPU_TIGHT_PRESSURE = 5.0
"""CPU state `tight`: PSI cpu `some` avg10 above 5 % - tasks start to queue for a CPU."""
ENTITY_KINDS = ("device", "vm", "session", "workvm")
_VM_ID_RE = re.compile(r"vm-[0-9a-f]{8}")
_WORKVM_ID_RE = re.compile(r"wvm-[0-9a-f]{8}")
_STEP_RE = re.compile(r"[1-9][0-9]{1,6}")
_JOB_RE = re.compile(r"(?:j|tr)-[0-9a-f]{12}")
JOB_COLUMNS = (
    "job_id",
    "run_id",
    "workvm_id",
    "session_id",
    "started_at",
    "ended_at",
    "interval_ms",
    "step_ms",
    "peak_bytes",
    "oom_kills",
    "samples",
    "disk",
)


# --- samples ---


def rate(now: int | None, before: int | None, seconds: float) -> float | None:
    """Bytes per second of a counter between two samples `seconds` (> 0) apart; None without both values or after a
    reset (the counter went back: the entity restarted)."""
    if now is None or before is None or now < before:
        return None
    return (now - before) / seconds


def net_rates(ts: datetime, rx: int | None, tx: int | None, previous: Sequence[Any] | None) -> dict[str, Any]:
    """`net_rx_rate`/`net_tx_rate` of a sample from the sample before it (`(ts, net_rx_bytes, net_tx_bytes)`, None or
    a row of nulls without one)."""
    if previous is None or previous[0] is None:
        return {"net_rx_rate": None, "net_tx_rate": None}
    seconds = (ts - previous[0]).total_seconds()
    return {"net_rx_rate": rate(rx, previous[1], seconds), "net_tx_rate": rate(tx, previous[2], seconds)}


def share(used: float | None, present: float | None) -> float | None:
    """`used` as a share of `present` (0…1): None without both, without a positive `present` and when `used` exceeds
    it - a share is given only between values that fit together (08-monitoring.md section 1: a VM's memory is its host
    footprint, which may lie a little above its configured RAM; a share above 100 % of such a pair would compare
    different things)."""
    if used is None or present is None or present <= 0 or used > present:
        return None
    return float(used) / float(present)


def stale_at(ts: datetime) -> str:
    """The moment a sample taken at `ts` turns stale (`is_stale`: more than `STALE_SECONDS` old), for a reader that
    counts the age on its own clock while it shows the sample."""
    return format_time(ts + timedelta(seconds=STALE_SECONDS))


def sample_json(
    ts: datetime, values: Sequence[Any], previous: Sequence[Any] | None = None, *, disk: bool = True
) -> dict[str, Any]:
    """A stored sample (`ts` and the values of `LATEST_COLUMNS`, or of `FLEET_COLUMNS` with `disk` false) as
    `objects.json#/$defs/metric_sample`, with the network rates since `previous` (`net_rates`), the shares of memory and
    disk in use (`share`: `mem_share`, `disk_share`), the available share of the memory inside the VM
    (`guest_mem_available_share`, null without it) and `stale_at`; `cpus` only when set, the memory columns only when
    the sample has them (`mem_state` set), the disk columns (`DISK_COLUMNS`) only with `disk` and a read status."""
    # by position (`_AT`, `_PARTS`) instead of a mapping of every column per sample: the overview turns thousands of
    # samples into JSON in one request (2,200 work VMs in `monitoring/test_overview_workvm_timing.py`); every caller
    # passes exactly the values of `LATEST_COLUMNS` (`latest_select`)
    found: dict[str, Any] = {"ts": format_time(ts)}
    if values[_AT["cpus"]] is not None:
        found["cpus"] = values[_AT["cpus"]]
    for name, at, kind in _PARTS if values[_AT["mem_state"]] is not None else _PARTS[: len(SAMPLE_COLUMNS)]:
        value = values[at]
        if kind == _REAL and value is not None:
            value = float(value)
        elif kind == _LIST:
            value = list(value or ())
        found[name] = value
    found.update(net_rates(ts, values[_AT["net_rx_bytes"]], values[_AT["net_tx_bytes"]], previous))
    found["mem_share"] = share(values[_AT["mem_used_bytes"]], values[_AT["mem_limit_bytes"]])
    found["disk_share"] = share(values[_AT["disk_used_bytes"]], values[_AT["disk_limit_bytes"]])
    # null without the memory inside the VM (its columns are null then)
    found["guest_mem_available_share"] = share(
        values[_AT["guest_mem_available_bytes"]], values[_AT["guest_mem_total_bytes"]]
    )
    # DISK-SERIES (#1865): the read statuses and the figures of the disk only where the runner reported them - a device
    # has no guest figures and a VM no volume figures, so their nulls would only widen the answer (2,200 work VMs in
    # one overview); an absent figure beside a status other than `ok` is the gap with its reason, and a sample of an
    # older runner has neither
    if disk:
        for name, at in _DISK_AT:
            if (value := values[at]) is not None:
                found[name] = value
    found["stale_at"] = stale_at(ts)
    return found


def cpu_state(
    sample: Mapping[str, Any] | None, now: datetime, kind: str = "vm", *, stale: bool | None = None
) -> str | None:
    """The CPU state of a VM or work VM (CPU-HEALTH): `ok`, `tight` or `full` from its newest sample (thresholds in the
    constants above; a work VM is judged on the busy share of its job limit, `cpu_job_busy_ratio`, when its runner
    sent it), null when that sample is stale or did not measure the CPU (`cpu_probe` not `ok`). `ok` needs a measured
    busy share; without one only what the pressure shows alone counts (`full`, `tight`) - never a guess. `stale`: the
    caller's `is_stale` of the sample at `now` when it judged it already (`Staleness`), None to judge it here."""
    if sample is None or (is_stale(sample, now) if stale is None else stale) or sample.get("cpu_probe") != "ok":
        return None
    busy, some = sample.get("cpu_busy_ratio"), sample.get("cpu_psi_some_avg10")
    if kind == "workvm" and sample.get("cpu_job_busy_ratio") is not None:
        busy = sample["cpu_job_busy_ratio"]

    def over(busy_limit: float, pressure_limit: float) -> bool:
        return (busy is not None and busy > busy_limit) or (some is not None and some > pressure_limit)

    if over(CPU_FULL_BUSY, CPU_FULL_PRESSURE):
        return "full"
    if over(CPU_TIGHT_BUSY, CPU_TIGHT_PRESSURE):
        return "tight"
    return "ok" if busy is not None else None


def latest_samples(connection: Connection, kind: str, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The newest raw sample of every entity of `kind` among `ids` that has one, with its network rates, without the
    disk reads (`FLEET_COLUMNS`: the overview lists thousands of entities, #1865). The IDs go as one array literal
    (`entity_array`) instead of a list psycopg dumps element by element (V57, #2273: 2,200 work VMs in one overview).
    One statement per kind: a statement over the four kinds at once (`unnest` of kinds and IDs) saved nothing that
    counts and took 33 to 43 ms in some requests instead of about 18 ms (#2273, 5 rounds of 50 warm requests)."""
    wanted = sorted(set(ids))
    if not wanted:
        return {}
    width = len(FLEET_COLUMNS)
    rows = connection.execute(
        f"SELECT e.id, s.ts, {latest_select('s', FLEET_COLUMNS)}, prev.ts, prev.net_rx_bytes,"
        " prev.net_tx_bytes FROM unnest(%s::text[]) AS e(id) CROSS JOIN LATERAL (SELECT * FROM hub.metric_sample m"
        " WHERE m.entity_kind = %s AND m.entity_id = e.id ORDER BY m.ts DESC LIMIT 1) s"
        + PREVIOUS.format(kind="s.entity_kind", id="s.entity_id", ts="s.ts"),
        (entity_array(wanted), kind),
    ).fetchall()
    return {str(row[0]): sample_json(row[1], row[2 : 2 + width], row[2 + width :], disk=False) for row in rows}


def memory_alarmed(items: Iterable[Mapping[str, Any]]) -> int:
    """The entities among `items` (with `latest` and `stale`) whose fresh memory sample raised an alarm (below the
    reserve, pressure, a process ended; 08-monitoring.md section 1.1); a stale sample counts no more."""
    return sum(1 for item in items if not item["stale"] and (item["latest"] or {}).get("mem_alarms"))


def is_stale(latest: Mapping[str, Any] | None, now: datetime) -> bool:
    """No sample, or the newest one is more than `STALE_SECONDS` old. `ts` is the hub's own `format_time` of the sample
    (`sample_json`), read by `datetime.fromisoformat` in C: the same moment `parse_time` gives, without the `strptime`
    that took 18 of 92 ms of the platform overview at 2,552 samples (rule E-87)."""
    if latest is None:
        return True
    return (now - datetime.fromisoformat(latest["ts"])).total_seconds() > STALE_SECONDS


class Staleness:
    """`is_stale` of many samples against one clock `now` (the overview judges thousands of samples): the `ts` of a
    sample is the hub's own `format_time` text, fixed in width and in UTC, so it orders as its moment does, and a `ts`
    before the text of the moment `STALE_SECONDS` before `now` is stale, one after it is not - one comparison of texts
    instead of parsing every `ts` again (V57, #2273). Only a `ts` equal to that text is judged by `is_stale` itself: the
    text drops the microseconds of `now`."""

    def __init__(self, now: datetime) -> None:
        self.now = now
        self.cutoff = format_time(now - timedelta(seconds=STALE_SECONDS))

    def __call__(self, latest: Mapping[str, Any] | None) -> bool:
        if latest is None:
            return True
        ts = latest["ts"]
        if ts != self.cutoff:
            return bool(ts < self.cutoff)
        return is_stale(latest, self.now)


# --- visibility ---


Listed = tuple[str, str, str, str, str | None, Meaning]
"""A listed session: `(session_id, task_id, wg_id, state, vm_id, meaning)` (`_session_row`)."""


@dataclass(frozen=True)
class OrgView:
    """What one member sees of an org's monitoring (module docstring)."""

    devices: list[dict[str, Any]]
    vms: list[tuple[str, str, str, str]]
    """`(vm_id, device_id, wg_id, state)`, newest first."""
    sessions: list[Listed]
    """The most recently active first (at most `SESSIONS_MAX`)."""
    sessions_total: int
    """The number of sessions shown without the cap."""
    vms_unassigned: int = 0
    """The listed VMs of a device that is no device of the org (`_UNKNOWN_DEVICE`), whatever the cap of the device
    list."""
    sessions_unassigned: int = 0
    """The sessions without a listed VM (no VM, or one the member does not see), counted without the cap."""
    workvms_alarmed: int | None = 0
    """The work VMs of every visible session whose fresh memory sample raised an alarm, counted without the cap; None
    when the cap cut no session: then `workvms` names every such work VM, and `overview` counts them from their newest
    samples (`memory_alarmed`)."""
    devices_truncated: bool = False
    """The device list's cap cut the devices."""
    vm_sessions: dict[str, int] = field(default_factory=dict)
    """The number of visible sessions per VM, counted without the cap; a VM without one is absent."""
    workvms: list[tuple[str, str, str]] = field(default_factory=list)
    """`(workvm_id, device_id, session_id)` of the visible sessions' work VMs (KOR-29), newest sample first."""


def readable_wgs(connection: Connection, org: UUID, user: UUID) -> list[str]:
    """The workgroups of the org the user reads (`404 not_found` when the user is not a member)."""
    scopes = readable_scopes(connection, org, user)
    if scopes is None:
        raise HubError("not_found")
    return sorted(str(scope) for scope in scopes if scope != org)


_VISIBLE_SESSION = (
    "s.org_id = %(org)s AND s.wg_id = ANY(%(wgs)s::uuid[]) AND (s.ended_at IS NULL OR s.ended_at > %(grace)s"
    " OR s.id IN (SELECT session_id FROM hub.metric_latest WHERE entity_kind = 'workvm' AND ts > %(grace)s"
    " AND state IN ('starting', 'running')))"
)
"""The sessions the member sees (module docstring, `s` the session row; `org`, `wgs`, `grace`): an ended session is
kept while the newest sample of a work VM of it, from `hub.metric_latest` (index `metric_latest_recent`), is starting or
running - the work VM still runs. Read before V57 over every raw sample of the grace, which also kept an ended session
up to 15 minutes after its work VM had stopped."""

_LISTED_VM = (
    "EXISTS (SELECT 1 FROM hub.vm v WHERE v.id = {vm} AND v.wg_id = ANY(%(wgs)s::uuid[]) AND v.state <> 'deleted')"
)
"""SQL: the VM `{vm}` is one the member sees (a listed VM: of a readable workgroup and not deleted)."""
_UNKNOWN_DEVICE = (
    "NOT EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id WHERE m.org_id = %(org)s"
    " AND m.principal_id = v.device_id AND m.kind = 'device' AND m.removed_seq IS NULL AND d.retired_at IS NULL)"
)
"""SQL: the device of the VM `v` is no device of the org's device list, or a retired one. The one rule of the VMs that
count as unassigned (`summary.unassigned` and the pages of `unassigned`): the cap of the device list cuts devices the
org has, so a VM of such a device is not unassigned."""
_SESSION_COLUMNS = "s.id, s.task_id, s.wg_id, s.state, s.vm_id, s.active_at, s.meaning"
_LISTED_COLUMNS = "{t}.id, {t}.task_id, {t}.wg_id, {t}.state, {t}.vm_id, {t}.active_at, {t}.meaning"
"""The columns of a listed session in the derived tables of `_SESSIONS_SQL` (`{t}` the alias), named instead of `*`
(`tests/platform/migrations/test_positions.py`: no code depends on the position of a column)."""
_ENDED_CTE = (
    # the ended sessions `_VISIBLE_SESSION` keeps: ended within the grace (index `session_wg_ended`) or kept by a
    # running work VM (`hub.metric_latest`, index `metric_latest_recent`), each probed by its key (`OFFSET 0`: as a
    # semi-join the planner read the whole session table, which grows with the history); few, whatever the history
    f"ended AS (SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.org_id = %(org)s"
    " AND s.wg_id = ANY(%(wgs)s::uuid[]) AND s.ended_at > %(grace)s"
    f" UNION SELECT {_LISTED_COLUMNS.format(t='k')} FROM (SELECT DISTINCT l.session_id FROM hub.metric_latest l"
    " WHERE l.entity_kind = 'workvm' AND l.ts > %(grace)s AND l.state IN ('starting', 'running')) r"
    f" CROSS JOIN LATERAL (SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.id = r.session_id"
    " AND s.org_id = %(org)s AND s.wg_id = ANY(%(wgs)s::uuid[]) AND s.ended_at IS NOT NULL OFFSET 0) k)"
)
_COUNTED_CTE = (
    # the open sessions per VM of the readable workgroups: the folded totals and the deltas not folded yet
    "counted AS (SELECT c.wg_id, c.vm_id, c.sessions FROM hub.session_open_count c WHERE c.wg_id = ANY(%(wgs)s::uuid[])"
    " UNION ALL SELECT d.wg_id, d.vm_id, d.sessions FROM hub.session_open_delta d WHERE d.wg_id = ANY(%(wgs)s::uuid[]))"
)
_UNASSIGNED_COUNT = (
    f"(SELECT COALESCE(sum(c.sessions), 0) FROM counted c WHERE NOT {_LISTED_VM.format(vm='c.vm_id')})"
    f" + (SELECT count(*) FROM ended e WHERE NOT {_LISTED_VM.format(vm='e.vm_id')})"
)
"""SQL: the visible sessions without a listed VM, from `_ENDED_CTE` and `_COUNTED_CTE`."""
_SESSIONS_SQL = (
    f"WITH {_ENDED_CTE},"
    # the most recently active open sessions of each readable workgroup, at most the cap of each, in the order of the
    # index `session_wg_active`
    f" open AS (SELECT {_LISTED_COLUMNS.format(t='o')} FROM unnest(%(wgs)s::uuid[]) AS w(id) CROSS JOIN LATERAL"
    f" (SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.wg_id = w.id AND s.ended_at IS NULL AND s.org_id = %(org)s"
    " ORDER BY s.active_at DESC, s.id DESC LIMIT %(limit)s) o),"
    f" {_COUNTED_CTE}"
    # every open session counted by `counted`, every kept ended one by `ended`; the IDs as text from the database
    # (thousands of `UUID` objects less to turn into text, as the work VMs' read)
    " SELECT x.id::text, x.task_id::text, x.wg_id::text, x.state, x.vm_id,"
    " (SELECT COALESCE(sum(c.sessions), 0) FROM counted c) + (SELECT count(*) FROM ended),"
    f" {_UNASSIGNED_COUNT}, x.meaning"
    f" FROM (SELECT {_LISTED_COLUMNS.format(t='p')} FROM open p UNION ALL SELECT {_LISTED_COLUMNS.format(t='q')}"
    " FROM ended q) x ORDER BY x.active_at DESC, x.id DESC LIMIT %(limit)s"
)
"""The visible sessions of `_VISIBLE_SESSION`, the most recently active first (`hub.session.active_at`: the newest
transition's `received_at`, else `created_at`), at most `limit`, each row with the number of every visible session and
of those without a listed VM (V57, #2093, migration `20261222182519_session_active_order`).

An open session (`ended_at` IS NULL) is visible in a readable workgroup; the list reads at most `limit` of them per
workgroup through the partial index `session_wg_active` and adds the few ended ones the grace or a running work VM
keeps. The counts take the open sessions per workgroup and VM from the folded totals `hub.session_open_count` and the
delta rows the triggers insert in the writer's transaction and the job `monitoring.session_counts` folds every
`SESSION_COUNTS_SECONDS` (`hub.session_open_delta`, few): no statement reads every visible session (before #2093 the
order probed the newest transition of each and `count(*) OVER ()` kept every row before the cap: 18 to 25 ms at 20,001
sessions on a work VM with 1 core, up to 83 ms on a slower one, V57), and no writer updates a shared row. A session
without a VM is counted under `''`, which no listed VM matches."""

_VM_SESSIONS_SQL = (
    f"WITH {_ENDED_CTE}, {_COUNTED_CTE} SELECT x.vm_id, sum(x.sessions) FROM (SELECT c.vm_id, c.sessions FROM counted c"
    " UNION ALL SELECT e.vm_id, 1 FROM ended e) x WHERE x.vm_id <> ''"
    " AND (%(vms)s::text[] IS NULL OR x.vm_id = ANY(%(vms)s)) GROUP BY x.vm_id"
)
"""The number of the visible sessions of each VM (of the VMs `vms`, every one without), as `_SESSIONS_SQL` counts all of
them."""

SESSION_COUNTS_SECONDS = 10.0
"""The interval of the job `monitoring.session_counts` (`fold_session_counts`)."""


def fold_session_counts(connection: Connection) -> int:
    """One fold of the open sessions' delta rows into their totals (`hub.session_open_fold()`, migration
    `20261222182519_session_active_order`) in its own transaction; the number of folded rows, -1 when another fold
    held the lock."""
    with connection.transaction():
        row = connection.execute("SELECT hub.session_open_fold()").fetchone()
    # a function call always answers one row
    assert row is not None
    return int(row[0])


def org_view(connection: Connection, org: UUID, user: UUID, now: datetime, online_seconds: int) -> OrgView:
    """The devices, VMs and sessions of the org the member sees."""
    wgs = readable_wgs(connection, org, user)
    listed = org_devices(connection, org, now, online_seconds, user=user, window=device_window(None, None))
    # ADR-1006: a retired device is no capacity of the org any more (its VM rows are deleted already)
    devices = [device for device in listed["devices"] if device["retired"] is None]
    vms = connection.execute(
        f"SELECT v.id, v.device_id, v.wg_id, v.state, {_UNKNOWN_DEVICE} FROM hub.vm v"
        " WHERE v.wg_id = ANY(%(wgs)s::uuid[]) AND v.state <> 'deleted' ORDER BY v.created_at DESC, v.id DESC",
        {"org": org, "wgs": wgs},
    ).fetchall()
    # an ended session stays while a work VM it requested still runs (the task VM other sessions use); a stopped work
    # VM, which a runner keeps reporting with its sizes for the platform overview, keeps nothing
    # a session without a listed VM: none, or one that is deleted or of a workgroup the member does not read
    params = {"org": org, "wgs": wgs, "grace": now - SESSION_GRACE, "fresh": now - timedelta(seconds=STALE_SECONDS)}
    sessions = connection.execute(_SESSIONS_SQL, {**params, "limit": SESSIONS_MAX}).fetchall()
    listed_sessions = [_session_row(row) for row in sessions]
    workvms = _workvms_of(connection, listed_sessions, now)
    total = int(sessions[0][5]) if sessions else 0
    alarmed: int | None = None
    on_vm: dict[str, int] = dict(Counter(session[4] for session in listed_sessions if session[4] is not None))
    if total > len(sessions):
        # the cap cut the sessions: their number per VM from the counts, read in the snapshot of the list (`overview`)
        on_vm = {str(vm): int(number) for vm, number in connection.execute(_VM_SESSIONS_SQL, {**params, "vms": None})}
        # the cap cut the sessions: the work VMs of every visible session (not only the listed ones) whose newest
        # sample is fresh and raised an alarm, the newest sample of each from `hub.metric_latest`, its alarms by the
        # sample's key (V57); only the alarmed ones probe their session by its key (`OFFSET 0` keeps the probe per
        # row: as a semi-join the planner filtered every session of the workgroups, 13-19 ms of the overview at 21,000
        # sessions, against 4 ms this way)
        alarms = connection.execute(
            "SELECT count(*) FROM hub.metric_latest l JOIN hub.metric_sample m ON m.entity_kind = l.entity_kind"
            " AND m.entity_id = l.entity_id AND m.ts = l.ts CROSS JOIN LATERAL (SELECT 1 FROM hub.session s"
            f" WHERE s.id = l.session_id AND {_VISIBLE_SESSION} OFFSET 0) v WHERE l.entity_kind = 'workvm'"
            " AND l.ts >= %(fresh)s AND cardinality(m.mem_alarms) > 0",
            params,
        ).fetchone()
        # an aggregate always answers one row
        assert alarms is not None
        alarmed = int(alarms[0])
    return OrgView(
        devices=devices,
        vms=[(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in vms],
        sessions=listed_sessions,
        workvms=workvms,
        vm_sessions=on_vm,
        sessions_total=total,
        vms_unassigned=sum(1 for row in vms if row[4]),
        sessions_unassigned=int(sessions[0][6]) if sessions else 0,
        workvms_alarmed=alarmed,
        devices_truncated=listed.get("truncated", False),
    )


def usage_rows(connection: Connection, sessions: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The `usage_counter` rows of the sessions that have one, as `objects.json#/$defs/usage`."""
    wanted = sorted(set(sessions))
    if not wanted:
        return {}
    rows = connection.execute(
        f"SELECT session_id, {', '.join(USAGE_COLUMNS)} FROM hub.usage_counter WHERE session_id = ANY(%s::uuid[])",
        (uuid_array(wanted),),
    ).fetchall()
    found = {}
    for row in rows:
        usage = dict(zip(USAGE_COLUMNS, row[1:], strict=True))
        usage["updated_at"] = format_time(usage["updated_at"])
        found[str(row[0])] = usage
    return found


def _vm_json(vm: tuple[str, str, str, str], samples: Mapping[str, dict[str, Any]], is_old: Staleness) -> dict[str, Any]:
    """One VM `(vm_id, device_id, wg_id, state)` of the overview with its newest sample."""
    vm_id, device_id, wg_id, state = vm
    latest = samples.get(vm_id)
    old = is_old(latest)
    return {
        "vm_id": vm_id,
        "device_id": device_id,
        "wg_id": wg_id,
        "state": state,
        "latest": latest,
        "stale": old,
        "cpu_state": cpu_state(latest, is_old.now, stale=old),
    }


def _device_json(item: Mapping[str, Any], latest: dict[str, Any] | None, is_old: Staleness) -> dict[str, Any]:
    """One device of `org_devices` in the overview, with its newest sample and without the numbers of its VMs."""
    return {
        "device_id": item["device_id"],
        "online": item["online"],
        **{key: item[key] for key in CAPACITY_FIELDS},
        "latest": latest,
        "stale": is_old(latest),
        **({"name_hint": item["name_hint"]} if "name_hint" in item else {}),
    }


def _session_json(
    session: Listed,
    samples: Mapping[str, dict[str, Any]],
    usage: Mapping[str, dict[str, Any]],
    is_old: Staleness,
) -> dict[str, Any]:
    """One session of the overview with its newest sample and usage."""
    session_id, task_id, wg_id, state, vm_id, meaning = session
    latest = samples.get(session_id)
    counted = usage.get(session_id)
    return {
        "session_id": session_id,
        "task_id": task_id,
        "wg_id": wg_id,
        "state": state,
        "meaning": meaning,
        "vm_id": vm_id,
        "latest": latest,
        "usage": counted,
        "context_share": (
            None if counted is None else context_share(counted["context_used_tokens"], counted["context_window_tokens"])
        ),
        "stale": is_old(latest),
    }


def _workvms_json(
    workvms: Iterable[tuple[str, str, str]],
    sessions: Iterable[Listed],
    samples: Mapping[str, dict[str, Any]],
    is_old: Staleness,
) -> list[dict[str, Any]]:
    """The work VMs `(workvm_id, device_id, session_id)` of `sessions` with their newest samples."""
    of_session = {session_id: (task_id, wg_id) for session_id, task_id, wg_id, *_ in sessions}
    found = []
    for workvm_id, device_id, session_id in workvms:
        latest = samples[workvm_id]  # the work VM was found by a sample within the grace
        if latest["state"] == ENDED:
            # its runner confirmed its deletion (module docstring)
            continue
        task_id, wg_id = of_session[session_id]
        old = is_old(latest)
        found.append(
            {
                "workvm_id": workvm_id,
                "device_id": device_id,
                "session_id": session_id,
                "task_id": task_id,
                "wg_id": wg_id,
                "state": latest["state"],
                "latest": latest,
                "stale": old,
                "cpu_state": cpu_state(latest, is_old.now, "workvm", stale=old),
            }
        )
    return found


def _with_workvms(sessions: list[dict[str, Any]], workvms: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The sessions of an answer, each with the number of its work VMs `workvms` (`workvms_total`)."""
    count = Counter(workvm["session_id"] for workvm in workvms)
    return [{**session, "workvms_total": count[session["session_id"]]} for session in sessions]


def _first_of_each(workvms: Iterable[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The first `limit` work VMs of each session, in the order of `workvms`."""
    seen = Counter[str]()
    first = []
    for workvm in workvms:
        seen[workvm["session_id"]] += 1
        if seen[workvm["session_id"]] <= limit:
            first.append(workvm)
    return first


def _session_row(row: Sequence[Any]) -> Listed:
    """The first five columns of a session read (`_SESSION_COLUMNS`) as text, and its meaning from the last one."""
    vm = None if row[4] is None else str(row[4])
    return str(row[0]), str(row[1]), str(row[2]), str(row[3]), vm, served(row[3], row[-1])


def _workvms_of(
    connection: Connection, sessions: Iterable[Listed], now: datetime
) -> list[tuple[str, str, str]]:
    """`(workvm_id, device_id, session_id)` of the work VMs of `sessions` sampled within the grace, newest sample
    first: the newest sample of each from `hub.metric_latest` (index `metric_latest_recent`, kept by the outbox handler
    in the transaction of the samples, rule E-87) instead of every raw sample of the grace (V57); the IDs as text from
    the database (thousands of `UUID` objects less to turn into text)."""
    rows = connection.execute(
        "SELECT entity_id, device_id::text, session_id::text FROM hub.metric_latest WHERE entity_kind = 'workvm'"
        " AND ts > %s AND session_id = ANY(%s::uuid[]) ORDER BY ts DESC, entity_id",
        (now - SESSION_GRACE, uuid_array(session[0] for session in sessions)),
    ).fetchall()
    return [(str(row[0]), str(row[1]), str(row[2])) for row in rows]


def overview(connection: Connection, org: UUID, user: UUID, now: datetime, online_seconds: int) -> dict[str, Any]:
    """`GET /v1/monitoring/overview` (module docstring)."""
    with connection.transaction():
        # no JIT: the estimate of the visible sessions' order (until #2093 a keyed probe of `session_transition` per
        # session) passed the JIT threshold, and compiling took 10 of its 14 ms at 21,000 sessions of a workgroup; no
        # statement of the overview gains from it (`agent_hub.monitoring.capacity._no_jit`,
        # `tests/platform/hub/monitoring/test_overview_workvm_timing.py`)
        # one snapshot of every statement: the lists and the numbers beside them (`sessions_total`, those per device
        # and VM) belong together, also while sessions start and end
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute("SET LOCAL jit = off")
        view = org_view(connection, org, user, now, online_seconds)
        device_latest = latest_samples(connection, "device", (item["device_id"] for item in view.devices))
        vm_latest = latest_samples(connection, "vm", (vm[0] for vm in view.vms))
        session_latest = latest_samples(connection, "session", (session[0] for session in view.sessions))
        workvm_latest = latest_samples(connection, "workvm", (workvm[0] for workvm in view.workvms))
        usage = usage_rows(connection, (session[0] for session in view.sessions))
    # the staleness of each sample by a comparison of texts against the hub clock (`Staleness`; V57, #2273): once per
    # listed entity, a work VM once more for the alarm count below
    is_old = Staleness(now)
    workvms_alarmed = view.workvms_alarmed
    if workvms_alarmed is None:
        # every visible session is listed, so `view.workvms` names every work VM of them within the grace (also one in
        # the state `deleted`): the alarmed ones are those whose newest sample is fresh and holds an alarm, as the count
        # of `org_view` asks the database when the cap cut the sessions (a sample holds alarms only with the memory
        # inside its VM, `outbox.bodies`, which `sample_json` answers); 5 to 8 ms less at 2,200 work VMs
        workvms_alarmed = memory_alarmed(
            {"latest": latest, "stale": is_old(latest)}
            for latest in (workvm_latest.get(workvm[0]) for workvm in view.workvms)
        )
    device_vms = Counter(vm[1] for vm in view.vms)
    device_sessions = Counter[str]()
    for vm in view.vms:
        device_sessions[vm[1]] += view.vm_sessions.get(vm[0], 0)
    devices = [
        {
            **_device_json(item, device_latest.get(item["device_id"]), is_old),
            "vms_total": device_vms[item["device_id"]],
            "sessions_total": device_sessions[item["device_id"]],
        }
        for item in view.devices
    ]
    vms = [{**_vm_json(vm, vm_latest, is_old), "sessions_total": view.vm_sessions.get(vm[0], 0)} for vm in view.vms]
    sessions = [_session_json(session, session_latest, usage, is_old) for session in view.sessions]
    workvms = _workvms_json(view.workvms, view.sessions, workvm_latest, is_old)
    return {
        "devices": devices,
        "vms": vms,
        "sessions": _with_workvms(sessions, workvms),
        "workvms": workvms,
        "sessions_total": view.sessions_total,
        "truncated": view.sessions_total > len(sessions),
        "devices_truncated": view.devices_truncated,
        "summary": {
            "capacity_low": sum(1 for device in devices if device["capacity_low"]),
            # the VMs are not capped; the work VMs are counted in the database over every visible session
            "memory_alarms": memory_alarmed(vms) + workvms_alarmed,
            "unassigned": view.vms_unassigned + view.sessions_unassigned,
        },
    }


# --- the unassigned entries, page by page ---

_LOOSE_VMS_SQL = (
    "WITH loose AS MATERIALIZED (SELECT v.id, v.device_id, v.wg_id, v.state, v.created_at FROM hub.vm v"
    f" WHERE v.wg_id = ANY(%(wgs)s::uuid[]) AND v.state <> 'deleted' AND {_UNKNOWN_DEVICE})"
    " SELECT t.total, p.id, p.device_id::text, p.wg_id::text, p.state, p.created_at"
    " FROM (SELECT count(*) AS total FROM loose) t LEFT JOIN LATERAL"
    " (SELECT l.id, l.device_id, l.wg_id, l.state, l.created_at FROM loose l WHERE {after}"
    " ORDER BY l.created_at {way}, l.id {way} LIMIT %(limit)s) p ON true ORDER BY p.created_at {way}, p.id {way}"
)
"""The listed VMs of a device that is no device of the org (`_UNKNOWN_DEVICE`), newest first or, with the other `{way}`,
oldest first: at most `limit` of those `{after}` the cursor, each row with the number of all of them; one row of nulls
beside that number when none follows."""

_LOOSE_SESSIONS_SQL = (
    f"WITH {_ENDED_CTE}, {_COUNTED_CTE},"
    # the VMs that are not listed and carry open sessions, by workgroup ('' for the sessions without a VM): from the
    # counts, so no session on a listed VM is read
    " unlisted AS (SELECT c.wg_id, c.vm_id, sum(c.sessions) AS sessions FROM counted c"
    f" WHERE NOT {_LISTED_VM.format(vm='c.vm_id')} GROUP BY c.wg_id, c.vm_id HAVING sum(c.sessions) > 0),"
    # the open sessions of each in the order of the index `session_wg_vm_active`, at most `limit` of each
    f" open AS (SELECT {_LISTED_COLUMNS.format(t='o')} FROM unlisted u CROSS JOIN LATERAL"
    f" (SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.wg_id = u.wg_id AND COALESCE(s.vm_id, '') = u.vm_id"
    " AND s.ended_at IS NULL AND s.org_id = %(org)s AND {after}"
    " ORDER BY s.active_at {way}, s.id {way} LIMIT %(limit)s) o),"
    f" loose AS (SELECT {_LISTED_COLUMNS.format(t='e')} FROM ended e WHERE NOT {_LISTED_VM.format(vm='e.vm_id')}),"
    f" page AS (SELECT {_LISTED_COLUMNS.format(t='x')} FROM (SELECT {_LISTED_COLUMNS.format(t='p')} FROM open p"
    f" UNION ALL SELECT {_LISTED_COLUMNS.format(t='s')} FROM loose s WHERE {{after}}) x"
    " ORDER BY x.active_at {way}, x.id {way} LIMIT %(limit)s)"
    " SELECT p.id::text, p.task_id::text, p.wg_id::text, p.state, p.vm_id, p.active_at,"
    " (SELECT COALESCE(sum(u.sessions), 0) FROM unlisted u) + (SELECT count(*) FROM loose), p.meaning"
    " FROM (SELECT 1) one LEFT JOIN page p ON true ORDER BY p.active_at {way}, p.id {way}"
)
"""The visible sessions without a listed VM, the most recently active first or, with the other `{way}`, last: at most
`limit` of those `{after}` the cursor, each row with the number of all of them (as `_SESSIONS_SQL` counts them); one row
of nulls beside that number when none follows."""

_CHILD_SESSIONS_SQL = (
    f"WITH {_ENDED_CTE}, on_vm AS (SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.wg_id = ANY(%(vm_wgs)s::uuid[])"
    " AND s.ended_at IS NULL AND s.org_id = %(org)s AND COALESCE(s.vm_id, '') = ANY(%(vms)s))"
    " SELECT x.id::text, x.task_id::text, x.wg_id::text, x.state, x.vm_id, x.meaning"
    f" FROM (SELECT {_LISTED_COLUMNS.format(t='p')} FROM on_vm p UNION ALL SELECT {_LISTED_COLUMNS.format(t='q')}"
    " FROM ended q WHERE q.vm_id = ANY(%(vms)s)) x ORDER BY x.active_at DESC, x.id DESC LIMIT %(limit)s"
)
"""The visible sessions on the VMs `vms` of the workgroups `vm_wgs`, the most recently active first."""


def entry_key(text: str) -> str | UUID:
    """The key of an unassigned entry in a cursor: the ID of a VM, or the UUID of a session."""
    return text if _VM_ID_RE.fullmatch(text) else UUID(text)


@dataclass(frozen=True)
class Part:
    """One page of a part of the overview: of the unassigned entries, of the VMs on the device `of`, of the sessions on
    the VM `of` or of the work VMs of the session `of`, in the order of `view` (`agent_hub.events.views`)."""

    name: str
    of: str | None
    page: paging.Window
    view: views.View = views.PLAIN

    @property
    def way(self) -> str:
        """SQL: the direction of the page's order."""
        return "DESC" if self.view.sort == views.NEWEST else "ASC"

    def extra(self, last: tuple[datetime, str] | None) -> dict[str, Any]:
        """`paging.Window.extra` with a cursor of this order."""
        return self.page.extra(None if last is None else (last[0], self.view.mark + last[1]))


def parse_part(
    part: str | None,
    before: str | None,
    limit: str | None,
    *,
    device: str | None = None,
    vm: str | None = None,
    session: str | None = None,
    sort: str | None = None,
) -> Part | None:
    """The part a request of the overview asks for, None for the whole overview; every other parameter belongs to its
    `part`, and `device`, `vm` and `session` name what `part` is of (`400 request_invalid` with the pointer
    otherwise). `sort` is the order by the creation of the VMs and by the last activity of the sessions; the work VMs of
    a session stand by their ID alone (`_WORKVMS_SQL`), so `part=session` has none. A cursor of the order `oldest`
    belongs to that order and to what `part` is of."""
    named = {DEVICE_PART: device, VM_PART: vm, SESSION_PART: session}
    for name, value in (("before", before), ("limit", limit), ("sort", sort)):
        if part is None and value is not None:
            raise _invalid(f"/{name}")
    for name, value in named.items():
        if (value is None) == (part == name):
            raise _invalid(f"/{name}")
    if part is None:
        return None
    if part != UNASSIGNED and part not in named:
        raise _invalid("/part")
    of = named.get(part)
    if part == VM_PART and _VM_ID_RE.fullmatch(str(of)) is None:
        raise _invalid("/vm")
    if part in (DEVICE_PART, SESSION_PART) and not _is_uuid(str(of)):
        raise _invalid(f"/{part}")
    if part == SESSION_PART and sort is not None:
        raise _invalid("/sort")
    view = views.view(sort).bound_to(part=part, of=of)
    count = str(paging.LIST_DEFAULT) if limit is None else limit
    try:
        return Part(part, of, paging.window(before, count, paging.LIST_MAX, view.key(_PART_KEYS[part])), view)
    except RecursionError:  # a cursor of JSON nested too deep to read
        raise _invalid("/before") from None


def _is_uuid(text: str) -> bool:
    try:
        return str(UUID(text)) == text
    except ValueError:
        return False


def _vm_key(text: str) -> str:
    if _VM_ID_RE.fullmatch(text) is None:
        raise ValueError("no VM")
    return text


def _workvm_key(text: str) -> str:
    if _WORKVM_ID_RE.fullmatch(text) is None:
        raise ValueError("no work VM")
    return text


_PART_KEYS: Mapping[str, Callable[[str], str | UUID]] = {
    UNASSIGNED: entry_key,
    DEVICE_PART: _vm_key,
    VM_PART: UUID,
    SESSION_PART: _workvm_key,
}
"""What the cursor of each part names: the ID of its last entry."""


def _after(alias: str, order: str, at: datetime | None, key: Any, params: dict[str, Any], *, way: str) -> str:
    """SQL: the row `{alias}` follows the cursor `(at, key)` in the order of `order` and the ID, both in the
    direction `way`, every row without."""
    if at is None:
        return "true"
    params.update({"at": at, "key": key})
    return f"({alias}.{order}, {alias}.id) {'<' if way == 'DESC' else '>'} (%(at)s, %(key)s)"


def unassigned(connection: Connection, org: UUID, user: UUID, now: datetime, part: Part) -> dict[str, Any]:
    """`GET /v1/monitoring/overview?part=unassigned` (module docstring): one page of the VMs of an unlisted device and
    the sessions without a listed VM. The VMs stand first in either order, for they are ordered by their creation and
    the sessions by their last activity: two times that say nothing of each other."""
    page, way = part.page, part.way
    at, key = page.before if page.before is not None else (None, None)
    of_session = isinstance(key, UUID)
    with connection.transaction():
        # one snapshot of every statement: a VM deleted between the read of the VMs and that of the sessions would else
        # leave its sessions out of the page and the total, or count it and them
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute("SET LOCAL jit = off")  # as `overview`
        wgs = readable_wgs(connection, org, user)
        params: dict[str, Any] = {"org": org, "wgs": wgs, "grace": now - SESSION_GRACE}
        # a cursor of a session stands behind every VM: then only the number of the VMs is read
        values = {**params, "limit": 0 if of_session else page.limit + 1}
        after = "true" if of_session else _after("l", "created_at", at, key, values, way=way)
        found = connection.execute(_LOOSE_VMS_SQL.format(after=after, way=way), values).fetchall()
        total = int(found[0][0])
        found = [row for row in found if row[1] is not None]
        entries = [(row[5], str(row[1])) for row in found]
        vms = [(str(row[1]), str(row[2]), str(row[3]), str(row[4])) for row in found[: page.limit]]
        values = {**params, "limit": page.limit + 1 - len(entries)}
        after = _after("s", "active_at", at, key, values, way=way) if of_session else "true"
        rows = connection.execute(_LOOSE_SESSIONS_SQL.format(after=after, way=way), values).fetchall()
        total += int(rows[0][6])
        rows = [row for row in rows if row[0] is not None]
        entries += [(row[5], str(row[0])) for row in rows]
        loose = [_session_row(row) for row in rows[: page.limit - len(vms)]]
        children: list[Listed] = []
        if vms:
            values = {
                **params,
                "vms": [vm[0] for vm in vms],
                "vm_wgs": sorted({vm[2] for vm in vms}),
                "limit": CHILDREN_MAX + 1,
            }
            children = [_session_row(row) for row in connection.execute(_CHILD_SESSIONS_SQL, values).fetchall()]
        on_vm: dict[str, int] = dict(Counter(str(session[4]) for session in children))
        if len(children) > CHILDREN_MAX:  # cut: the number of the sessions of each VM from the counts, as `org_view`
            counts = {**params, "vms": [vm[0] for vm in vms]}
            on_vm = {str(vm): int(number) for vm, number in connection.execute(_VM_SESSIONS_SQL, counts)}
        sessions = [*children[:CHILDREN_MAX], *loose]
        workvms = _workvms_of(connection, sessions, now)
        vm_latest = latest_samples(connection, "vm", (vm[0] for vm in vms))
        session_latest = latest_samples(connection, "session", (session[0] for session in sessions))
        workvm_latest = latest_samples(connection, "workvm", (workvm[0] for workvm in workvms))
        usage = usage_rows(connection, (session[0] for session in sessions))
    is_old = Staleness(now)
    shown = _workvms_json(workvms, sessions, workvm_latest, is_old)
    return {
        "devices": [],
        "vms": [{**_vm_json(vm, vm_latest, is_old), "sessions_total": on_vm.get(vm[0], 0)} for vm in vms],
        "sessions": _with_workvms(
            [_session_json(session, session_latest, usage, is_old) for session in sessions], shown
        ),
        "workvms": shown,
        "truncated": len(children) > CHILDREN_MAX,
        "total": total,
        **part.extra(entries[page.limit - 1] if len(entries) > page.limit else None),
    }


# --- the VMs of a device, the sessions of a VM and the work VMs of a session, page by page ---

_VMS_SQL = (
    "WITH listed AS MATERIALIZED (SELECT v.id, v.device_id, v.wg_id, v.state, v.created_at FROM hub.vm v"
    " WHERE v.device_id = %(of)s AND v.wg_id = ANY(%(wgs)s::uuid[]) AND v.state <> 'deleted')"
    " SELECT t.total, p.id, p.device_id::text, p.wg_id::text, p.state, p.created_at"
    " FROM (SELECT count(*) AS total FROM listed) t LEFT JOIN LATERAL"
    " (SELECT l.id, l.device_id, l.wg_id, l.state, l.created_at FROM listed l WHERE {after}"
    " ORDER BY l.created_at {way}, l.id {way} LIMIT %(limit)s) p ON true ORDER BY p.created_at {way}, p.id {way}"
)
"""The listed VMs on the device `of`, as `_LOOSE_VMS_SQL` answers its own."""
_ON_VM_SQL = (
    f"WITH {_ENDED_CTE}, on_vm AS MATERIALIZED (SELECT {_SESSION_COLUMNS} FROM hub.session s"
    " WHERE s.wg_id = ANY(%(wgs)s::uuid[]) AND s.ended_at IS NULL AND s.org_id = %(org)s"
    f" AND COALESCE(s.vm_id, '') = %(of)s UNION ALL SELECT {_LISTED_COLUMNS.format(t='q')} FROM ended q"
    " WHERE q.vm_id = %(of)s)"
    " SELECT p.id::text, p.task_id::text, p.wg_id::text, p.state, p.vm_id, p.active_at, t.total,"
    " p.meaning"
    " FROM (SELECT count(*) AS total FROM on_vm) t LEFT JOIN LATERAL"
    f" (SELECT {_LISTED_COLUMNS.format(t='s')} FROM on_vm s WHERE {{after}}"
    " ORDER BY s.active_at {way}, s.id {way} LIMIT %(limit)s) p ON true ORDER BY p.active_at {way}, p.id {way}"
)
"""The visible sessions on the VM `of`, the most recently active first or, with the other `{way}`, last, each row with
the number of all of them; one row of nulls beside that number when none follows. The open ones come from the index
`session_wg_vm_active`."""
_WORKVMS_SQL = (
    "WITH listed AS MATERIALIZED (SELECT l.entity_id AS id, l.device_id, l.session_id FROM hub.metric_latest l"
    " WHERE l.entity_kind = 'workvm' AND l.ts > %(grace)s AND l.session_id = %(of)s"
    " AND l.state IS DISTINCT FROM %(ended)s)"
    " SELECT t.total, p.id, p.device_id::text, p.session_id::text FROM (SELECT count(*) AS total FROM listed) t"
    " LEFT JOIN LATERAL (SELECT w.id, w.device_id, w.session_id FROM listed w WHERE {after} ORDER BY w.id"
    " LIMIT %(limit)s) p ON true ORDER BY p.id"
)
"""The work VMs of the session `of` that `_workvms_of` finds and `_workvms_json` keeps, by ID: the time of the newest
sample changes with every sample, so a cursor on it would skip some. Each row carries the number of all of them; one row
of nulls beside that number when none follows."""


def of_device(
    connection: Connection, org: UUID, user: UUID, now: datetime, part: Part, *, online_seconds: int
) -> dict[str, Any]:
    """`part=device`: a device of the org as the overview shows it, and one page of the VMs the member sees on it, each
    with the number of its visible sessions, but not the sessions themselves. `404 not_found` for a device that is not
    in the org's device list (`_UNKNOWN_DEVICE`)."""
    params: dict[str, Any] = {"org": org, "of": part.of, "limit": part.page.limit + 1}
    at, key = part.page.before if part.page.before is not None else (None, None)
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        params["wgs"] = readable_wgs(connection, org, user)
        one = device_window(None, "1")
        listed = org_devices(
            connection, org, now, online_seconds, user=user, window=one, retired="none", device=part.of
        )
        if not listed["devices"]:
            raise HubError("not_found")
        after = _after("l", "created_at", at, key, params, way=part.way)
        found = connection.execute(_VMS_SQL.format(after=after, way=part.way), params).fetchall()
        rows, more = paging.cut([row[1:] for row in found if row[1] is not None], part.page.limit)
        vms = [(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in rows]
        counts = {"org": org, "wgs": params["wgs"], "grace": now - SESSION_GRACE, "vms": [vm[0] for vm in vms]}
        on_vm = {str(vm): int(number) for vm, number in connection.execute(_VM_SESSIONS_SQL, counts)}
        latest = latest_samples(connection, "vm", (vm[0] for vm in vms))
        measured = latest_samples(connection, "device", (str(part.of),))
    is_old = Staleness(now)
    total = int(found[0][0])
    device = _device_json(listed["devices"][0], measured.get(str(part.of)), is_old)
    return {
        "devices": [{**device, "vms_total": total}],
        "vms": [{**_vm_json(vm, latest, is_old), "sessions_total": on_vm.get(vm[0], 0)} for vm in vms],
        "sessions": [],
        "workvms": [],
        "truncated": False,
        "total": total,
        **part.extra((rows[-1][4], vms[-1][0]) if more else None),
    }


def of_vm(connection: Connection, org: UUID, user: UUID, now: datetime, part: Part) -> dict[str, Any]:
    """`part=vm`: one page of the visible sessions on a VM the member sees, with their work VMs, of each session at most
    as many as the page has sessions (`workvms_total` counts all of them). `404 not_found` for any other VM."""
    params: dict[str, Any] = {"org": org, "of": part.of, "limit": part.page.limit + 1, "grace": now - SESSION_GRACE}
    at, key = part.page.before if part.page.before is not None else (None, None)
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute("SET LOCAL jit = off")  # as `overview`
        params["wgs"] = readable_wgs(connection, org, user)
        listed = connection.execute(f"SELECT {_LISTED_VM.format(vm='%(of)s')}", params).fetchone()
        if listed is None or not listed[0]:
            raise HubError("not_found")
        after = _after("s", "active_at", at, key, params, way=part.way)
        found = connection.execute(_ON_VM_SQL.format(after=after, way=part.way), params).fetchall()
        rows, more = paging.cut([row for row in found if row[0] is not None], part.page.limit)
        sessions = [_session_row(row) for row in rows]
        workvms = _workvms_of(connection, sessions, now)
        latest = latest_samples(connection, "session", (session[0] for session in sessions))
        workvm_latest = latest_samples(connection, "workvm", (workvm[0] for workvm in workvms))
        usage = usage_rows(connection, (session[0] for session in sessions))
    is_old = Staleness(now)
    shown = _workvms_json(workvms, sessions, workvm_latest, is_old)
    return {
        "devices": [],
        "vms": [],
        "sessions": _with_workvms([_session_json(session, latest, usage, is_old) for session in sessions], shown),
        "workvms": _first_of_each(shown, part.page.limit),
        "truncated": False,
        "total": int(found[0][6]),
        **part.extra((rows[-1][5], sessions[-1][0]) if more else None),
    }


def of_session(connection: Connection, org: UUID, user: UUID, now: datetime, part: Part) -> dict[str, Any]:
    """`part=session`: a session the member sees as the overview shows it, and one page of its work VMs by ID; `total`
    and `workvms_total` count all of them. `404 not_found` for any other session."""
    params: dict[str, Any] = {"org": org, "of": part.of, "limit": part.page.limit + 1, "grace": now - SESSION_GRACE}
    params["ended"] = ENDED
    after = "true"
    if part.page.before is not None:
        params["key"] = part.page.before[1]
        after = "w.id > %(key)s"
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.execute("SET LOCAL jit = off")  # as `overview`
        params["wgs"] = readable_wgs(connection, org, user)
        one = connection.execute(
            f"SELECT {_SESSION_COLUMNS} FROM hub.session s WHERE s.id = %(of)s AND {_VISIBLE_SESSION}", params
        ).fetchone()
        if one is None:
            raise HubError("not_found")
        session = _session_row(one)
        found = connection.execute(_WORKVMS_SQL.format(after=after), params).fetchall()
        rows, more = paging.cut([row[1:] for row in found if row[1] is not None], part.page.limit)
        workvms = [(str(row[0]), str(row[1]), str(row[2])) for row in rows]
        latest = latest_samples(connection, "session", (session[0],))
        workvm_latest = latest_samples(connection, "workvm", (workvm[0] for workvm in workvms))
        usage = usage_rows(connection, (session[0],))
    is_old = Staleness(now)
    total = int(found[0][0])
    return {
        "devices": [],
        "vms": [],
        "sessions": [{**_session_json(session, latest, usage, is_old), "workvms_total": total}],
        "workvms": _workvms_json(workvms, [session], workvm_latest, is_old),
        "truncated": False,
        "total": total,
        **part.page.extra((paging.EPOCH, workvms[-1][0]) if more else None),
    }


# --- series ---


@dataclass(frozen=True)
class SeriesQuery:
    """A checked series request."""

    entity_kind: str
    entity_id: str
    metric: str
    start: datetime
    end: datetime
    step: int

    @property
    def points(self) -> int:
        return math.ceil((self.end - self.start).total_seconds() / self.step)


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def _time(text: str | None, pointer: str) -> datetime:
    try:
        return parse_time(text)
    except CryptoError:
        raise _invalid(pointer) from None


def _entity_id(kind: str, text: str | None) -> str:
    if text is not None:
        if kind == "vm" and _VM_ID_RE.fullmatch(text):
            return text
        if kind == "workvm" and _WORKVM_ID_RE.fullmatch(text):
            return text
        if kind not in ("vm", "workvm"):
            try:
                if str(UUID(text)) == text:
                    return text
            except ValueError:
                pass
    raise _invalid("/entity_id")


def range_window(
    range_id: str, now: datetime, ranges: Mapping[str, tuple[int, int]] = RANGES
) -> tuple[datetime, datetime, int]:
    """`(from, to, step)` of a range of `ranges` (`RANGES`, or those of the capacity charts,
    `agent_hub.monitoring.capacity.RANGES`): the window of its length that ends with the bucket holding `now`, aligned
    to the step so that repeated requests ask for the same buckets."""
    seconds, step = ranges[range_id]
    end = datetime.fromtimestamp((math.floor(now.timestamp() / step) + 1) * step, now.tzinfo)
    return end - timedelta(seconds=seconds), end, step


def parse_series(params: Mapping[str, str | None], now: datetime, *, rates: bool = False) -> SeriesQuery:
    """The series request (`400 request_invalid` with the pointer of the first bad parameter): with `range` (one of
    `RANGES`, then without `from`, `to` and `step`) the hub's window of that range, else `from`, `to`, `step`. With
    `rates` the derived metrics of `RATE_METRICS` are allowed as well (`GET /v1/monitoring/series`)."""
    kind = params.get("entity_kind")
    if kind not in ENTITY_KINDS:
        raise _invalid("/entity_kind")
    entity_id = _entity_id(kind, params.get("entity_id"))
    metric = params.get("metric")
    if metric not in METRICS and not (rates and metric in RATE_METRICS):
        raise _invalid("/metric")
    range_id = params.get("range")
    if range_id is not None:
        if range_id not in RANGES:
            raise _invalid("/range")
        for name in ("from", "to", "step"):
            if params.get(name) is not None:
                raise _invalid(f"/{name}")
        return SeriesQuery(kind, entity_id, metric, *range_window(range_id, now))
    start = _time(params.get("from"), "/from")
    end = _time(params.get("to"), "/to")
    if end <= start:
        raise _invalid("/to")
    text = params.get("step")
    if text is None or _STEP_RE.fullmatch(text) is None:
        raise _invalid("/step")
    step = int(text)
    minimum = RAW_MIN_STEP if start >= now - RAW_RETENTION else ROLLUP_MIN_STEP
    query = SeriesQuery(kind, entity_id, metric, start, end, step)
    if step < minimum or query.points > MAX_POINTS:
        raise _invalid("/step")
    return query


def entity_visible(connection: Connection, user: UUID, kind: str, entity_id: str) -> bool:
    """The overview of some org shows the entity to the user (module docstring)."""
    if kind == "device":
        row = connection.execute(
            "SELECT 1 FROM hub.org_member d JOIN hub.org_member u ON u.org_id = d.org_id AND u.principal_id = %s"
            " AND u.removed_seq IS NULL AND u.role IN ('admin', 'member')"
            " WHERE d.principal_id = %s AND d.kind = 'device' AND d.removed_seq IS NULL LIMIT 1",
            (user, entity_id),
        ).fetchone()
        return row is not None
    wg = entity_wg(connection, kind, entity_id)
    return wg is not None and wg_access(connection, wg, user) is not None


def entity_wg(connection: Connection, kind: str, entity_id: str) -> UUID | None:
    """The workgroup of a session, workgroup VM or work VM (the session of its newest sample), None without one."""
    if kind == "workvm":
        found = connection.execute(
            "SELECT s.wg_id FROM hub.session s WHERE s.id = (SELECT session_id FROM hub.metric_sample"
            " WHERE entity_kind = 'workvm' AND entity_id = %s ORDER BY ts DESC LIMIT 1)",
            (entity_id,),
        ).fetchone()
    else:
        table = "hub.vm" if kind == "vm" else "hub.session"
        found = connection.execute(f"SELECT wg_id FROM {table} WHERE id = %s", (entity_id,)).fetchone()
    return None if found is None or found[0] is None else UUID(str(found[0]))


def parse_job(params: Mapping[str, str | None]) -> str:
    """The job of `GET /v1/monitoring/job`: a job ID (`j-...`) or a test run ID (`tr-...`)."""
    found = params.get("id")
    if found is None or _JOB_RE.fullmatch(found) is None:
        raise _invalid("/id")
    return found


def job_memory(connection: Connection, user: UUID, ident: str) -> dict[str, Any]:
    """`GET /v1/monitoring/job` (module docstring): the memory timeline of a job or test run whose session is of a
    workgroup the user reads (the newest readable one when a job ID came from several devices: a row another device
    sent under the same ID never hides it); anything else is `404 not_found`."""
    column = "run_id" if ident.startswith("tr-") else "job_id"
    rows = connection.execute(
        f"SELECT {', '.join(f'm.{name}' for name in JOB_COLUMNS)}, s.task_id, s.wg_id FROM hub.job_memory m"
        f" JOIN hub.session s ON s.id = m.session_id WHERE m.{column} = %s ORDER BY m.ended_at DESC",
        (ident,),
    ).fetchall()
    row = next((found for found in rows if wg_access(connection, UUID(str(found[-1])), user) is not None), None)
    if row is None:
        raise HubError("not_found")
    found = dict(zip(JOB_COLUMNS, row, strict=False))
    kills = found["oom_kills"]
    return {
        "job_id": found["job_id"],
        "run_id": found["run_id"],
        "workvm_id": found["workvm_id"],
        "session_id": str(found["session_id"]),
        "task_id": str(row[-2]),
        "wg_id": str(row[-1]),
        "started_at": format_time(found["started_at"]),
        "ended_at": format_time(found["ended_at"]),
        "interval_ms": found["interval_ms"],
        "step_ms": found["step_ms"],
        "peak_bytes": found["peak_bytes"],
        "oom_kills": kills,
        "oom_killed": None if kills is None else kills > 0,
        "disk": found["disk"],
        **job_view(found["samples"], found["peak_bytes"], None if kills is None else kills > 0),
    }


Point = list[Any]
"""`[offset_ms, job_bytes, available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]` of a job timeline."""


def job_view(samples: list[Point], peak_bytes: int | None, oom_killed: bool | None) -> dict[str, Any]:
    """What `GET /v1/monitoring/job` shows of a stored timeline (E-58: computed once, here; the web and
    `agent-platform test show` only show it): `samples` ordered by offset, `cores` per point (`job_cores`) and the
    `summary` - points, missed points (every value but the offset null; a measured point may still lack one value),
    the largest job bytes, the smallest available bytes, the largest pressure (PSI `some` avg10, percent), the most
    cores, the peak (the cgroup's, else the largest measured job bytes) and whether the OOM killer hit the job."""
    ordered = sorted(samples, key=lambda point: point[0])
    cores = job_cores(ordered)
    job, available, pressure = (_measured(ordered, index) for index in (1, 2, 3))
    return {
        "samples": ordered,
        "cores": cores,
        "summary": {
            "points": len(ordered),
            "missing": sum(1 for point in ordered if all(value is None for value in point[1:])),
            "max_job_bytes": max(job, default=None),
            "min_available_bytes": min(available, default=None),
            "max_psi_some_avg10": max(pressure, default=None),
            "max_job_cores": max((value for value in cores if value is not None), default=None),
            "peak_bytes": peak_bytes if peak_bytes is not None else max(job, default=None),
            "oom_killed": oom_killed,
        },
    }


def _measured(points: list[Point], index: int) -> list[Any]:
    return [point[index] for point in points if point[index] is not None]


def job_cores(points: list[Point]) -> list[float | None]:
    """The cores the job used between each point and the one before it: the CPU time between them (microseconds) over
    the time between them, rounded to 3 decimals; null for the first point, for a pair with a missed point (no CPU
    time), for a CPU time that fell and for two points at the same offset - never 0 for a value that is not known."""
    found: list[float | None] = [None] if points else []
    for before, after in itertools.pairwise(points):
        known = before[5] is not None and after[5] is not None
        if not known or after[0] <= before[0] or after[5] < before[5]:
            found.append(None)
        else:
            found.append(round((after[5] - before[5]) / ((after[0] - before[0]) * 1000), 3))
    return found


def aggregate(metric: str, rollup: bool) -> str:
    """The SQL value of `metric` over a bucket of raw samples or rollups (module docstring, "Series"): a gauge's
    average (the rollups weighted by their sample count), else the newest value. `cpu_ratio` of raw samples is the
    cores the rollup takes for it (`rollup.cores`), so a series reads the same figure from either table."""
    if metric in (*DISK_PEAK_SERIES, *DISK_LOW_SERIES, DISK_COVERAGE):
        return disk_aggregate(metric, rollup)
    if metric in GAUGES:
        if rollup:
            return (
                f"sum({metric}_avg::float8 * samples) / NULLIF(sum(samples) FILTER (WHERE {metric}_avg IS NOT NULL), 0)"
            )
        return f"avg({cores('') if metric == 'cpu_ratio' else metric})::float8"
    value = "reachable::int" if metric == "reachable" else metric
    return f"(array_agg({value} ORDER BY ts DESC) FILTER (WHERE {value} IS NOT NULL))[1]"


def disk_aggregate(metric: str, rollup: bool) -> str:
    """The SQL value of a disk series (DISK-SERIES): the peak of the used bytes, the lowest of the room left, and the
    coverage - probed samples against the samples of a measured entity, from the rollups' counts or the raw samples.
    The raw coverage counts only the samples the rollup takes in (`rollup.ran`: no sample of a work VM that did not
    run), so a bucket reads the same coverage from either table."""
    if metric in DISK_PEAK_SERIES:
        return f"max({metric}_max)" if rollup else f"max({metric})"
    if metric in DISK_LOW_SERIES:
        return f"min({metric}_min)" if rollup else f"min({metric})"
    if rollup:
        return "sum(disk_probed)::float8 / NULLIF(sum(disk_probed) + sum(disk_missing), 0)"
    counted = ran("")
    probed, measured = disk_probed(""), disk_measured("")
    return (
        f"(count(*) FILTER (WHERE {counted} AND {probed}))::float8"
        f" / NULLIF(count(*) FILTER (WHERE {counted} AND {measured}), 0)"
    )


def is_rollup(query: SeriesQuery, now: datetime) -> bool:
    """The query starts before the raw retention: it is read from the rollups (`rolled_up`)."""
    return rolled_up(query.start, now)


def rolled_up(start: datetime, now: datetime) -> bool:
    """A window that starts at `start` lies partly before the raw retention by the hub clock `now`: it is read from the
    5-minute rollups (also `agent_hub.monitoring.capacity`)."""
    return start < now - RAW_RETENTION


def counter_rates(values: Mapping[int, Any], step: int) -> dict[int, float | None]:
    """Bucket -> bytes per second of a counter since the bucket with a value before it (`rate`: null for the first
    one and after a reset)."""
    found: dict[int, float | None] = {}
    before: tuple[int, int] | None = None
    for index in sorted(values):
        value = values[index]
        found[index] = None if before is None else rate(value, before[1], (index - before[0]) * step)
        before = (index, value)
    return found


def series(connection: Connection, query: SeriesQuery, now: datetime) -> dict[str, Any]:
    """The points of a checked query of a visible entity (module docstring)."""
    rollup = is_rollup(query, now)
    table = "hub.metric_rollup" if rollup else "hub.metric_sample"
    counter = RATE_METRICS.get(query.metric)
    value = aggregate(counter or query.metric, rollup)
    rows = connection.execute(
        f"SELECT floor(extract(epoch FROM ts - %(start)s) / %(step)s)::bigint AS bucket, {value}"
        f" FROM {table} WHERE entity_kind = %(kind)s AND entity_id = %(id)s AND ts >= %(start)s AND ts < %(end)s"
        " GROUP BY bucket",
        {"start": query.start, "end": query.end, "step": query.step, "kind": query.entity_kind, "id": query.entity_id},
    ).fetchall()
    values = {int(row[0]): row[1] for row in rows if row[1] is not None}
    shown: Mapping[int, Any] = values if counter is None else counter_rates(values, query.step)
    points = []
    for index in range(query.points):
        moment = query.start + timedelta(seconds=index * query.step)
        points.append([format_time(moment), shown.get(index)])
    return {"points": points}


def window_json(query: SeriesQuery, now: datetime) -> dict[str, Any]:
    """The window of an answer of `GET /v1/monitoring/series`: `from`, `to`, `step` and `rollup`."""
    return {
        "from": format_time(query.start),
        "to": format_time(query.end),
        "step": query.step,
        "rollup": is_rollup(query, now),
    }
