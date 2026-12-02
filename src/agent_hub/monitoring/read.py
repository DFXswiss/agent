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
`devices_truncated` when it cut them).
Work VMs (KOR-29): the work VMs of those sessions
with a sample within `SESSION_GRACE` (the hub keeps no row per work VM; a work VM that was torn down disappears 15
minutes after its last sample), under the device that sampled them, with the session's task and workgroup.

**Overview.** Every entity carries its newest raw sample (`latest`, null without one within the raw retention) and
`stale`: true when there is no sample or the newest one is more than `STALE_SECONDS` (60 s) older than the hub clock
(06-web.md greys such values with their age). Devices carry presence, capacity and `capacity_low` (the host is really
short, ADR-364) and, once their runner proposed one, `name_hint` (`agent_hub.device.name_hint`), sessions their
`usage_counter` row (null before the first `usage` item).

**Series.** `entity_kind`, `entity_id`, `metric`, `from`, `to`, `step` (seconds). The range `[from, to)` is split into
`ceil((to - from) / step)` (at most `MAX_POINTS`) buckets starting at `from`; each point is `[bucket start, value]`
with null for a bucket without data. A range that starts within the raw retention (48 h) is read from the raw samples
(`step` >= 15 s), an older one from the 5-minute rollups (`step` >= 300 s). Gauges are averaged over a bucket (rollups
weighted by their sample count); counters (`net_rx_bytes`, `net_tx_bytes`), `uptime_seconds` and `reachable` (1/0)
take the newest value in the bucket. The rights are those of the overview for the entity: a device of an org the
caller is a member of, a VM or session of a workgroup the caller reads, a work VM whose session (of its newest sample)
is of a workgroup the caller reads; anything else is `404 not_found`.

**Memory alerts** (MEMORY-HEALTH, `memory_alerts`): in the overview every VM and work VM carries the list of its memory
alerts, empty when nothing is flagged: `available_low` (MemAvailable below `AVAILABLE_LOW_RATIO` of MemTotal),
`pressure` (PSI some avg10 above `PRESSURE_SOME_RATIO`), both from its newest sample when that was measured and is
fresh, and `oom_kill` (a new OOM kill within `OOM_WINDOW`). The samples carry the measured values themselves (`mem_*`,
`oom_kills_total`, `mem_probe`).

**Status** (CPU-HEALTH, DEVICE-LOAD; `status`): every VM and work VM of the overview carries `{memory, cpu}`, each `ok`,
`tight` or `at_limit` from its newest fresh measured sample (`vm_status`, thresholds as constants), null without one;
a work VM's busy share counts against the vCPUs its jobs may use (`job_busy`). The samples carry the CPU health
(`cpu_busy_ratio`, `cpu_psi_*`, `load1`, `vcpus`, `cpu_probe`) and what a VM holds on the device (`host_mem_bytes`,
`host_cpu_ratio`), a device sample its `device_load` (the split of its RAM and cores: device totals per category, no
VM, session or org, so it goes wherever the device's other totals go, also in the `metrics` frames). The admin page
"Device load" of the web reads them from the overview; nothing asks a device live.

**Job memory** (MEMORY-HEALTH, `GET /v1/monitoring/job?id=`): the memory timeline of one ended job of a work VM
(`hub.job_memory`) by its job ID (`j-...`) or the test run it belongs to (`tr-...`): times, `interval_ms`, `step_ms`,
`peak_bytes`, `oom_kills` with `oom_killed` (true when the kernel killed a process of the job for memory, null when the
VM could not say), the session's task and workgroup, and `samples` (`[offset_ms, job_bytes, available_bytes,
psi_some_avg10, psi_full_avg10, job_cpu_usec]`, null values for a missed point). The rights are those of the session's
workgroup (`wg:read`), like a session's series; anything else is `404 not_found`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.monitoring.rollup import BUCKET_SECONDS, GAUGES, RAW_RETENTION
from agent_hub.orgs.rights import wg_access
from agent_hub.stream.sse import readable_scopes
from agent_hub.workgroups.read import device_window, org_devices

Connection = psycopg.Connection[Any]
STALE_SECONDS = 60
SESSION_GRACE = timedelta(minutes=15)
SESSIONS_MAX = 2000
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
    "free_vm_slots",
    "free_mem_bytes",
    "mem_total_bytes",
    "mem_available_bytes",
    "mem_psi_some_avg10",
    "mem_psi_full_avg10",
    "mem_psi_some_total_usec",
    "mem_psi_full_total_usec",
    "oom_kills_total",
    "mem_probe",
    "cpu_busy_ratio",
    "cpu_psi_some_avg10",
    "cpu_psi_some_total_usec",
    "load1",
    "vcpus",
    "cpu_probe",
    "host_mem_bytes",
    "host_cpu_ratio",
    "device_load",
    "job_id",
    "job_kind",
    "job_started_at",
)
RATIOS = frozenset(
    {
        "cpu_ratio",
        "mem_psi_some_avg10",
        "mem_psi_full_avg10",
        "cpu_busy_ratio",
        "cpu_psi_some_avg10",
        "load1",
        "host_cpu_ratio",
    }
)
"""Sample columns of type `real`, answered as JSON numbers with a fraction."""
AVAILABLE_LOW_RATIO = 0.10
"""Memory alert `available_low` (MEMORY-HEALTH): MemAvailable below 10 % of MemTotal inside the guest. Below that the
kernel reclaims the page cache hard and the next allocation peak can end in the OOM killer; on 2026-12-01 a session VM
at 14 % was one step away from it, so 10 % is the line where a VM needs action, not just attention."""
PRESSURE_SOME_RATIO = 0.01
"""Memory alert `pressure`: PSI `some` avg10 above 1 % - at least one task of the VM waited for memory for more than
0.1 s of the last 10 s. A healthy VM shows 0; a value above 1 % means its programs are already slowed by reclaim."""
OOM_WINDOW = timedelta(minutes=15)
"""Memory alert `oom_kill`: the kernel killed a process of the VM for memory within the last 15 minutes (the window of
the session rule `agent-runner-session-oom`, 08-monitoring.md section 5). A count is compared with the newest earlier
count of the VM within the raw retention, however long the VM did not answer in between (a VM that thrashes under
memory pressure often misses rounds); a counter that fell (the VM restarted) counts its new value as new kills, as
Prometheus' `increase` does."""
MEMORY_KINDS = ("vm", "workvm")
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
RAW_ONLY = (
    "state",
    "mem_probe",
    "cpu_probe",
    "host_mem_bytes",
    "host_cpu_ratio",
    "device_load",
    "job_id",
    "job_kind",
    "job_started_at",
)
"""Sample columns that are no series: states, and the device load page's values (DEVICE-LOAD), which are not rolled
up."""
METRICS = frozenset(name for name in SAMPLE_COLUMNS if name not in RAW_ONLY)
MEMORY_TIGHT_RATIO = 0.25
"""Memory status `tight` (DEVICE-LOAD badge): MemAvailable below 25 % of MemTotal - a quarter of reserve is what a
work VM needs for the next build step or test batch without the kernel starting to reclaim hard."""
MEMORY_TIGHT_PRESSURE = 0.001
"""Memory status `tight`: PSI `some` avg10 above 0.1 % - tasks already waited for memory now and then."""
CPU_SATURATED_BUSY = 0.90
"""CPU status `at_limit` (CPU-HEALTH): the guest's vCPUs were busy more than 90 % since the previous sample."""
CPU_SATURATED_PRESSURE = 0.20
"""CPU status `at_limit`: PSI cpu `some` avg10 above 20 % - runnable tasks waited for a CPU a fifth of the time."""
CPU_TIGHT_BUSY = 0.70
"""CPU status `tight`: busy more than 70 % - little room for the next parallel job."""
CPU_TIGHT_PRESSURE = 0.05
"""CPU status `tight`: PSI cpu `some` avg10 above 5 % - tasks start to queue for a CPU."""
WORKVM_RESERVED_VCPUS = 1
"""The vCPUs of a work VM its jobs may not use (#374: the job slice's CPUQuota is `vcpus - 1`, so the guest's own
services keep one), see `job_busy`."""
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
)


# --- samples ---


def sample_json(ts: datetime, values: Sequence[Any]) -> dict[str, Any]:
    """A stored sample (`ts` and the values of `SAMPLE_COLUMNS`) as `objects.json#/$defs/metric_sample`."""
    found: dict[str, Any] = {"ts": format_time(ts)}
    for name, value in zip(SAMPLE_COLUMNS, values, strict=True):
        if isinstance(value, datetime):
            found[name] = format_time(value)
        else:
            found[name] = float(value) if name in RATIOS and value is not None else value
    return found


def memory_alerts(
    connection: Connection, kind: str, latest: Mapping[str, dict[str, Any] | None], now: datetime
) -> dict[str, list[str]]:
    """The memory alerts of the VMs or work VMs `latest` names (MEMORY-HEALTH): `available_low` and `pressure` from the
    newest sample when it was measured (`mem_probe` `ok`) and is fresh (an old value is no state of now), `oom_kill`
    from the OOM counts within `OOM_WINDOW` (thresholds in the constants above). Every entity gets a list; an empty
    list flags nothing."""
    found: dict[str, list[str]] = {entity_id: [] for entity_id in latest}
    for entity_id, sample in latest.items():
        if sample is None or sample.get("mem_probe") != "ok" or is_stale(sample, now):
            continue
        total, available = sample["mem_total_bytes"], sample["mem_available_bytes"]
        if total and available is not None and available < total * AVAILABLE_LOW_RATIO:
            found[entity_id].append("available_low")
        some = sample["mem_psi_some_avg10"]
        if some is not None and some > PRESSURE_SOME_RATIO:
            found[entity_id].append("pressure")
    rows = connection.execute(
        "SELECT DISTINCT entity_id FROM (SELECT entity_id, ts, oom_kills_total AS kills,"
        " lag(oom_kills_total) OVER (PARTITION BY entity_id ORDER BY ts) AS before FROM hub.metric_sample"
        " WHERE entity_kind = %s AND entity_id = ANY(%s::text[]) AND ts > %s AND oom_kills_total IS NOT NULL) s"
        " WHERE ts > %s AND before IS NOT NULL AND (kills > before OR (kills < before AND kills > 0))",
        (kind, sorted(found), now - RAW_RETENTION, now - OOM_WINDOW),
    ).fetchall()
    for (entity_id,) in rows:
        found[str(entity_id)].append("oom_kill")
    return found


def _level(at_limit: bool, tight: bool) -> str:
    return "at_limit" if at_limit else "tight" if tight else "ok"


def job_busy(busy: float, vcpus: int | None) -> float:
    """The busy share of a work VM measured against what its jobs may use (CPU-HEALTH): the job slice of a work VM is
    capped at `vcpus - WORKVM_RESERVED_VCPUS` (#374, HOT-45), so a job that uses all it may shows as `vcpus - 1` of
    `vcpus` busy; scaled by `vcpus / (vcpus - 1)` (at most 1) it is the share of the job limit. A VM with one vCPU has
    no reserve and keeps its value."""
    if vcpus is None or vcpus <= WORKVM_RESERVED_VCPUS:
        return busy
    return min(1.0, busy * vcpus / (vcpus - WORKVM_RESERVED_VCPUS))


def vm_status(
    sample: Mapping[str, Any] | None, alerts: Sequence[str], now: datetime, kind: str = "vm"
) -> dict[str, Any]:
    """The memory and CPU status of a VM or work VM (CPU-HEALTH, DEVICE-LOAD): `ok`, `tight` or `at_limit` from its
    newest sample (thresholds in the constants above; a memory alert is `at_limit`, also when the newest sample did
    not measure the memory; a work VM's busy share against its
    job limit, `job_busy`, which a work VM's status names as `job_busy_ratio` so the page shows the figure the level was
    judged on), null when that sample is stale or was not measured, and `ok` only when its main figure was measured
    (`_measured_level`) - never a guess."""
    found: dict[str, Any] = {"memory": None, "cpu": None}
    if kind == "workvm":
        found["job_busy_ratio"] = None
    if sample is None or is_stale(sample, now):
        return found
    if sample.get("mem_probe") == "ok":
        total, available, some = sample["mem_total_bytes"], sample["mem_available_bytes"], sample["mem_psi_some_avg10"]
        share = available / total if total and available is not None else None
        low = share is not None and share < MEMORY_TIGHT_RATIO
        tight = low or (some is not None and some > MEMORY_TIGHT_PRESSURE)
        found["memory"] = _measured_level(share is not None, bool(alerts), tight)
    elif alerts:
        # an OOM kill within the window is a fact of its own sample, not of the newest one: it stays `at_limit` even
        # when the newest sample could not measure the memory
        found["memory"] = "at_limit"
    if sample.get("cpu_probe") == "ok":
        busy, some = sample["cpu_busy_ratio"], sample["cpu_psi_some_avg10"]
        if kind == "workvm" and busy is not None:
            busy = job_busy(busy, sample["vcpus"])
            found["job_busy_ratio"] = round(busy, 4)

        def over(busy_limit: float, pressure_limit: float) -> bool:
            return (busy is not None and busy > busy_limit) or (some is not None and some > pressure_limit)

        found["cpu"] = _measured_level(
            busy is not None, over(CPU_SATURATED_BUSY, CPU_SATURATED_PRESSURE), over(CPU_TIGHT_BUSY, CPU_TIGHT_PRESSURE)
        )
    return found


def _measured_level(measured: bool, at_limit: bool, tight: bool) -> str | None:
    """The level when its main figure was measured (MemAvailable of MemTotal, the busy share); without it only what the
    pressure or an alert shows alone counts (`at_limit`, `tight`) - "enough reserve" is never said of a value that was
    not measured, the level is null then."""
    if measured or at_limit or tight:
        return _level(at_limit, tight)
    return None


def latest_samples(connection: Connection, kind: str, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The newest raw sample of every entity of `kind` among `ids` that has one."""
    wanted = sorted(set(ids))
    if not wanted:
        return {}
    rows = connection.execute(
        f"SELECT e.id, s.ts, {', '.join(f's.{name}' for name in SAMPLE_COLUMNS)}"
        " FROM unnest(%s::text[]) AS e(id) CROSS JOIN LATERAL (SELECT * FROM hub.metric_sample m"
        " WHERE m.entity_kind = %s AND m.entity_id = e.id ORDER BY m.ts DESC LIMIT 1) s",
        (wanted, kind),
    ).fetchall()
    return {str(row[0]): sample_json(row[1], row[2:]) for row in rows}


def is_stale(latest: Mapping[str, Any] | None, now: datetime) -> bool:
    """No sample, or the newest one is more than `STALE_SECONDS` old."""
    if latest is None:
        return True
    return (now - parse_time(latest["ts"])).total_seconds() > STALE_SECONDS


# --- visibility ---


@dataclass(frozen=True)
class OrgView:
    """What one member sees of an org's monitoring (module docstring)."""

    devices: list[dict[str, Any]]
    vms: list[tuple[str, str, str, str]]
    """`(vm_id, device_id, wg_id, state)`, newest first."""
    sessions: list[tuple[str, str, str, str]]
    """`(session_id, task_id, wg_id, state)`, the most recently active first (at most `SESSIONS_MAX`)."""
    sessions_total: int
    """The number of sessions shown without the cap."""
    devices_truncated: bool = False
    """The device list's cap cut the devices."""
    workvms: list[tuple[str, str, str]] = field(default_factory=list)
    """`(workvm_id, device_id, session_id)` of the visible sessions' work VMs (KOR-29), newest sample first."""


def readable_wgs(connection: Connection, org: UUID, user: UUID) -> list[str]:
    """The workgroups of the org the user reads (`404 not_found` when the user is not a member)."""
    scopes = readable_scopes(connection, org, user)
    if scopes is None:
        raise HubError("not_found")
    return sorted(str(scope) for scope in scopes if scope != org)


def org_view(connection: Connection, org: UUID, user: UUID, now: datetime, online_seconds: int) -> OrgView:
    """The devices, VMs and sessions of the org the member sees."""
    wgs = readable_wgs(connection, org, user)
    listed = org_devices(connection, org, now, online_seconds, user=user, window=device_window(None, None))
    devices = listed["devices"]
    vms = connection.execute(
        "SELECT id, device_id, wg_id, state FROM hub.vm WHERE wg_id = ANY(%s::uuid[]) AND state <> 'deleted'"
        " ORDER BY created_at DESC, id DESC",
        (wgs,),
    ).fetchall()
    # an ended session stays while a work VM it requested still sends samples (the task VM other sessions use)
    sessions = connection.execute(
        "SELECT s.id, s.task_id, s.wg_id, s.state, count(*) OVER () FROM hub.session s WHERE s.org_id = %s"
        " AND s.wg_id = ANY(%s::uuid[]) AND (s.ended_at IS NULL OR s.ended_at > %s OR s.id IN (SELECT session_id"
        " FROM hub.metric_sample WHERE entity_kind = 'workvm' AND ts > %s))"
        " ORDER BY COALESCE((SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = s.id"
        " ORDER BY t.seq DESC LIMIT 1), s.created_at) DESC, s.id DESC LIMIT %s",
        (org, wgs, now - SESSION_GRACE, now - SESSION_GRACE, SESSIONS_MAX),
    ).fetchall()
    workvms = connection.execute(
        "SELECT entity_id, device_id, session_id FROM (SELECT DISTINCT ON (entity_id) entity_id, device_id, session_id,"
        " ts FROM hub.metric_sample WHERE entity_kind = 'workvm' AND session_id = ANY(%s::uuid[]) AND ts > %s"
        " ORDER BY entity_id, ts DESC) w ORDER BY ts DESC, entity_id",
        ([str(row[0]) for row in sessions], now - SESSION_GRACE),
    ).fetchall()
    return OrgView(
        devices=devices,
        vms=[(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in vms],
        sessions=[(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in sessions],
        workvms=[(str(row[0]), str(row[1]), str(row[2])) for row in workvms],
        sessions_total=int(sessions[0][4]) if sessions else 0,
        devices_truncated=listed.get("truncated", False),
    )


def usage_rows(connection: Connection, sessions: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The `usage_counter` rows of the sessions that have one, as `objects.json#/$defs/usage`."""
    wanted = sorted(set(sessions))
    if not wanted:
        return {}
    rows = connection.execute(
        f"SELECT session_id, {', '.join(USAGE_COLUMNS)} FROM hub.usage_counter WHERE session_id = ANY(%s::uuid[])",
        (wanted,),
    ).fetchall()
    found = {}
    for row in rows:
        usage = dict(zip(USAGE_COLUMNS, row[1:], strict=True))
        usage["updated_at"] = format_time(usage["updated_at"])
        found[str(row[0])] = usage
    return found


def overview(connection: Connection, org: UUID, user: UUID, now: datetime, online_seconds: int) -> dict[str, Any]:
    """`GET /v1/monitoring/overview` (module docstring)."""
    view = org_view(connection, org, user, now, online_seconds)
    device_latest = latest_samples(connection, "device", (item["device_id"] for item in view.devices))
    vm_latest = latest_samples(connection, "vm", (vm[0] for vm in view.vms))
    session_latest = latest_samples(connection, "session", (session[0] for session in view.sessions))
    workvm_latest = latest_samples(connection, "workvm", (workvm[0] for workvm in view.workvms))
    usage = usage_rows(connection, (session[0] for session in view.sessions))
    vm_alerts = memory_alerts(connection, "vm", {vm[0]: vm_latest.get(vm[0]) for vm in view.vms}, now)
    workvm_alerts = memory_alerts(connection, "workvm", {item[0]: workvm_latest[item[0]] for item in view.workvms}, now)
    devices = []
    for item in view.devices:
        latest = device_latest.get(item["device_id"])
        devices.append(
            {
                "device_id": item["device_id"],
                "online": item["online"],
                "capacity": item["capacity"],
                "capacity_low": item["capacity_low"],
                "latest": latest,
                "stale": is_stale(latest, now),
                **({"name_hint": item["name_hint"]} if "name_hint" in item else {}),
            }
        )
    vms = []
    for vm_id, device_id, wg_id, state in view.vms:
        latest = vm_latest.get(vm_id)
        vms.append(
            {
                "vm_id": vm_id,
                "device_id": device_id,
                "wg_id": wg_id,
                "state": state,
                "latest": latest,
                "stale": is_stale(latest, now),
                "memory_alerts": vm_alerts[vm_id],
                "status": vm_status(latest, vm_alerts[vm_id], now),
            }
        )
    sessions = []
    vm_of = {
        str(session_id): None if vm_id is None else str(vm_id)
        for session_id, vm_id in connection.execute(
            "SELECT id, vm_id FROM hub.session WHERE id = ANY(%s::uuid[])", ([item[0] for item in view.sessions],)
        ).fetchall()
    }
    for session_id, task_id, wg_id, state in view.sessions:
        latest = session_latest.get(session_id)
        sessions.append(
            {
                "session_id": session_id,
                "task_id": task_id,
                "wg_id": wg_id,
                "vm_id": vm_of.get(session_id),
                "state": state,
                "latest": latest,
                "usage": usage.get(session_id),
                "stale": is_stale(latest, now),
            }
        )
    of_session = {session_id: (task_id, wg_id) for session_id, task_id, wg_id, _ in view.sessions}
    workvms = []
    for workvm_id, device_id, session_id in view.workvms:
        latest = workvm_latest[workvm_id]  # the work VM was found by a sample within the grace
        task_id, wg_id = of_session[session_id]
        workvms.append(
            {
                "workvm_id": workvm_id,
                "device_id": device_id,
                "session_id": session_id,
                "task_id": task_id,
                "wg_id": wg_id,
                "state": latest["state"],
                "latest": latest,
                "stale": is_stale(latest, now),
                "memory_alerts": workvm_alerts[workvm_id],
                "status": vm_status(latest, workvm_alerts[workvm_id], now, "workvm"),
            }
        )
    return {
        "devices": devices,
        "vms": vms,
        "sessions": sessions,
        "workvms": workvms,
        "sessions_total": view.sessions_total,
        "truncated": view.sessions_total > len(sessions),
        "devices_truncated": view.devices_truncated,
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


def parse_series(params: Mapping[str, str | None], now: datetime) -> SeriesQuery:
    """The series request (`400 request_invalid` with the pointer of the first bad parameter)."""
    kind = params.get("entity_kind")
    if kind not in ENTITY_KINDS:
        raise _invalid("/entity_kind")
    entity_id = _entity_id(kind, params.get("entity_id"))
    metric = params.get("metric")
    if metric not in METRICS:
        raise _invalid("/metric")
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
        "samples": found["samples"],
    }


def _aggregate(metric: str, rollup: bool) -> str:
    if metric in GAUGES:
        if rollup:
            return (
                f"sum({metric}_avg::float8 * samples) / NULLIF(sum(samples) FILTER (WHERE {metric}_avg IS NOT NULL), 0)"
            )
        return f"avg({metric})::float8"
    value = "reachable::int" if metric == "reachable" else metric
    return f"(array_agg({value} ORDER BY ts DESC) FILTER (WHERE {value} IS NOT NULL))[1]"


def series(connection: Connection, query: SeriesQuery, now: datetime) -> dict[str, Any]:
    """`GET /v1/monitoring/series` for a checked query of a visible entity (module docstring)."""
    rollup = query.start < now - RAW_RETENTION
    table = "hub.metric_rollup" if rollup else "hub.metric_sample"
    value = _aggregate(query.metric, rollup)
    rows = connection.execute(
        f"SELECT floor(extract(epoch FROM ts - %(start)s) / %(step)s)::bigint AS bucket, {value}"
        f" FROM {table} WHERE entity_kind = %(kind)s AND entity_id = %(id)s AND ts >= %(start)s AND ts < %(end)s"
        " GROUP BY bucket",
        {"start": query.start, "end": query.end, "step": query.step, "kind": query.entity_kind, "id": query.entity_id},
    ).fetchall()
    values = {int(row[0]): row[1] for row in rows}
    points = []
    for index in range(query.points):
        moment = query.start + timedelta(seconds=index * query.step)
        points.append([format_time(moment), values.get(index)])
    return {"points": points}
