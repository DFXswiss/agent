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
minutes after its last sample), under the device that sampled them, with the session's task and workgroup. An ended
session is kept by the sample of a starting or running work VM only: a runner reports stopped work VMs too (with
their sizes, for the platform overview `agent_hub.platform.fleet`), which would otherwise keep it for good.

**Overview.** Every entity carries its newest raw sample (`latest`, null without one within the raw retention) and
`stale`: true when there is no sample or the newest one is more than `STALE_SECONDS` (60 s) older than the hub clock
(06-web.md greys such values with their age). Every sample carries the network rates `net_rx_rate`/`net_tx_rate`
(`net_rates`: bytes per second since the entity's sample before it, null without one or after a counter reset), the
shares of memory and disk in use (`mem_share`, `disk_share`; `share`: null without both values, without a positive
limit or when the used value exceeds it), the available share of the memory inside a VM (`guest_mem_available_share`,
null without it), and `stale_at` (the moment it turns stale, `ts` plus `STALE_SECONDS`, so a reader that
counts the age on its own clock greys it without a rule of its own); they are computed when a sample is read, never
stored, so a sample stored before them gets them as well. Sessions carry the share of the context window their newest
request used (`context_share`, null without a usage row or a window). Devices carry presence and the capacity fields of
the device list (`agent_hub.scheduler.core.Capacity.fields`: `capacity_low` - the host is really short, ADR-364 - with
what is short, `capacity_reasons`, `memory_use`, `cpu_use`, `session_limit`) and, once their runner proposed one,
`name_hint` (`agent_hub.device.name_hint`), sessions the VM their row names (`vm_id`, null without one) and their
`usage_counter` row (null before the first `usage` item). `summary` counts what the screen warns about, over every
entity the member sees and before the session cap: the devices with `capacity_low`, the VMs and work VMs whose fresh
memory sample raised an alarm (`mem_alarms`, 08-monitoring.md section 1.1; a stale one counts no more), and the entries
assigned to no listed device or VM (VMs of an unlisted device, sessions without a listed VM).

**Series.** `entity_kind`, `entity_id`, `metric` and either `range` (one of `RANGES`: the hub answers the window of
that range that ends with the bucket holding its clock, `[to - length, to)` with the range's step) or `from`, `to`,
`step` (seconds). The range `[from, to)` is split into `ceil((to - from) / step)` (at most `MAX_POINTS`) buckets
starting at `from`; each point is `[bucket start, value]` with null for a bucket without data. A range that starts
within the raw retention (`RAW_RETENTION`, 7 h) is read from the raw samples (`step` >= 15 s), an older one from the
5-minute rollups (`step` >= 300 s). Gauges are averaged over a bucket (rollups weighted by their sample count);
counters (`net_rx_bytes`, `net_tx_bytes`), `uptime_seconds` and `reachable` (1/0) take the newest value in the bucket.
The derived metrics `net_rx_rate`/`net_tx_rate` (`RATE_METRICS`, only on `GET /v1/monitoring/series`) are the bytes
per second of the counter between a bucket's newest value and the one of the bucket with a value before it (null for
the first such bucket and after a counter reset). The answer of `GET /v1/monitoring/series` names its window (`from`,
`to`, `step`) and whether it was read from the rollups (`rollup`). The rights are those of the overview for the
entity: a device of an org the caller is a member of, a VM or session of a workgroup the caller reads, a work VM whose
session (of its newest sample) is of a workgroup the caller reads; anything else is `404 not_found`.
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
from agent_hub.scheduler.core import CAPACITY_FIELDS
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
)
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
LATEST_COLUMNS = (*SAMPLE_COLUMNS, "cpus", *MEMORY_COLUMNS)
"""What a stored sample returns: `cpus` (a VM's or work VM's configured vCPUs) only when set, the memory columns only
with `mem_state`."""
METRICS = frozenset(name for name in SAMPLE_COLUMNS if name != "state")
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
_FLOATS = frozenset(
    {"cpu_ratio", "mem_psi_some_avg10", "mem_psi_some_avg60", "mem_psi_full_avg10", "mem_psi_full_avg60"}
)
ENTITY_KINDS = ("device", "vm", "session", "workvm")
_VM_ID_RE = re.compile(r"vm-[0-9a-f]{8}")
_WORKVM_ID_RE = re.compile(r"wvm-[0-9a-f]{8}")
_STEP_RE = re.compile(r"[1-9][0-9]{1,6}")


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


def sample_json(ts: datetime, values: Sequence[Any], previous: Sequence[Any] | None = None) -> dict[str, Any]:
    """A stored sample (`ts` and the values of `LATEST_COLUMNS`) as `objects.json#/$defs/metric_sample`, with the
    network rates since `previous` (`net_rates`), the shares of memory and disk in use (`share`: `mem_share`,
    `disk_share`), the available share of the memory inside the VM (`guest_mem_available_share`, null without it) and
    `stale_at`; `cpus` only when set, the memory columns only when the sample has them (`mem_state` set)."""
    found: dict[str, Any] = {"ts": format_time(ts)}
    named = dict(zip(LATEST_COLUMNS, values, strict=True))
    if named["cpus"] is not None:
        found["cpus"] = named["cpus"]
    inside = named["mem_state"] is not None
    for name in (*SAMPLE_COLUMNS, *MEMORY_COLUMNS) if inside else SAMPLE_COLUMNS:
        value = named[name]
        if name in _FLOATS and value is not None:
            value = float(value)
        elif name == "mem_alarms":
            value = list(value or ())
        found[name] = value
    found.update(net_rates(ts, named["net_rx_bytes"], named["net_tx_bytes"], previous))
    found["mem_share"] = share(named["mem_used_bytes"], named["mem_limit_bytes"])
    found["disk_share"] = share(named["disk_used_bytes"], named["disk_limit_bytes"])
    # null without the memory inside the VM (its columns are null then)
    found["guest_mem_available_share"] = share(named["guest_mem_available_bytes"], named["guest_mem_total_bytes"])
    found["stale_at"] = stale_at(ts)
    return found


def latest_samples(connection: Connection, kind: str, ids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The newest raw sample of every entity of `kind` among `ids` that has one, with its network rates."""
    wanted = sorted(set(ids))
    if not wanted:
        return {}
    width = len(LATEST_COLUMNS)
    rows = connection.execute(
        f"SELECT e.id, s.ts, {', '.join(f's.{name}' for name in LATEST_COLUMNS)}, prev.ts, prev.net_rx_bytes,"
        " prev.net_tx_bytes FROM unnest(%s::text[]) AS e(id) CROSS JOIN LATERAL (SELECT * FROM hub.metric_sample m"
        " WHERE m.entity_kind = %s AND m.entity_id = e.id ORDER BY m.ts DESC LIMIT 1) s"
        + PREVIOUS.format(kind="s.entity_kind", id="s.entity_id", ts="s.ts"),
        (wanted, kind),
    ).fetchall()
    return {str(row[0]): sample_json(row[1], row[2 : 2 + width], row[2 + width :]) for row in rows}


def memory_alarmed(items: Iterable[Mapping[str, Any]]) -> int:
    """The entities among `items` (with `latest` and `stale`) whose fresh memory sample raised an alarm (below the
    reserve, pressure, a process ended; 08-monitoring.md section 1.1); a stale sample counts no more."""
    return sum(1 for item in items if not item["stale"] and (item["latest"] or {}).get("mem_alarms"))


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
    sessions: list[tuple[str, str, str, str, str | None]]
    """`(session_id, task_id, wg_id, state, vm_id)`, the most recently active first (at most `SESSIONS_MAX`)."""
    sessions_total: int
    """The number of sessions shown without the cap."""
    sessions_unassigned: int = 0
    """The sessions without a listed VM (no VM, or one the member does not see), counted without the cap."""
    workvms_alarmed: int = 0
    """The work VMs of every visible session whose fresh memory sample raised an alarm, counted without the cap."""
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


_VISIBLE_SESSION = (
    "s.org_id = %(org)s AND s.wg_id = ANY(%(wgs)s::uuid[]) AND (s.ended_at IS NULL OR s.ended_at > %(grace)s"
    " OR s.id IN (SELECT session_id FROM hub.metric_sample WHERE entity_kind = 'workvm' AND ts > %(grace)s"
    " AND state IN ('starting', 'running')))"
)
"""The sessions the member sees (module docstring, `s` the session row; `org`, `wgs`, `grace`)."""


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
    # an ended session stays while a work VM it requested still runs (the task VM other sessions use); a stopped work
    # VM, which a runner keeps reporting with its sizes for the platform overview, keeps nothing
    # a session without a listed VM: none, or one that is deleted or of a workgroup the member does not read
    params = {"org": org, "wgs": wgs, "grace": now - SESSION_GRACE, "fresh": now - timedelta(seconds=STALE_SECONDS)}
    sessions = connection.execute(
        "SELECT s.id, s.task_id, s.wg_id, s.state, s.vm_id, count(*) OVER (), count(*) FILTER (WHERE NOT EXISTS"
        " (SELECT 1 FROM hub.vm v WHERE v.id = s.vm_id AND v.wg_id = ANY(%(wgs)s::uuid[]) AND v.state <> 'deleted'))"
        f" OVER () FROM hub.session s WHERE {_VISIBLE_SESSION}"
        " ORDER BY COALESCE((SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = s.id"
        " ORDER BY t.seq DESC LIMIT 1), s.created_at) DESC, s.id DESC LIMIT %(limit)s",
        {**params, "limit": SESSIONS_MAX},
    ).fetchall()
    # the work VMs of every visible session (not only the listed ones) whose newest sample is fresh and raised an alarm
    alarms = connection.execute(
        "SELECT count(*) FROM (SELECT DISTINCT entity_id FROM hub.metric_sample WHERE entity_kind = 'workvm'"
        f" AND ts > %(grace)s AND session_id IN (SELECT s.id FROM hub.session s WHERE {_VISIBLE_SESSION})) w"
        " WHERE EXISTS (SELECT 1 FROM (SELECT m.ts, m.mem_alarms FROM hub.metric_sample m"
        " WHERE m.entity_kind = 'workvm' AND m.entity_id = w.entity_id ORDER BY m.ts DESC LIMIT 1) n"
        " WHERE n.ts >= %(fresh)s AND cardinality(n.mem_alarms) > 0)",
        params,
    ).fetchone()
    # an aggregate always answers one row
    assert alarms is not None
    workvms = connection.execute(
        "SELECT entity_id, device_id, session_id FROM (SELECT DISTINCT ON (entity_id) entity_id, device_id, session_id,"
        " ts FROM hub.metric_sample WHERE entity_kind = 'workvm' AND session_id = ANY(%s::uuid[]) AND ts > %s"
        " ORDER BY entity_id, ts DESC) w ORDER BY ts DESC, entity_id",
        ([str(row[0]) for row in sessions], now - SESSION_GRACE),
    ).fetchall()
    return OrgView(
        devices=devices,
        vms=[(str(row[0]), str(row[1]), str(row[2]), str(row[3])) for row in vms],
        sessions=[
            (str(row[0]), str(row[1]), str(row[2]), str(row[3]), None if row[4] is None else str(row[4]))
            for row in sessions
        ],
        workvms=[(str(row[0]), str(row[1]), str(row[2])) for row in workvms],
        sessions_total=int(sessions[0][5]) if sessions else 0,
        sessions_unassigned=int(sessions[0][6]) if sessions else 0,
        workvms_alarmed=int(alarms[0]),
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


def context_share(usage: Mapping[str, Any] | None) -> float | None:
    """The share of the context window the session's newest request used (`context_used_tokens` over
    `context_window_tokens`); None without a usage row or without a window."""
    if usage is None or usage["context_window_tokens"] <= 0:
        return None
    return float(usage["context_used_tokens"]) / float(usage["context_window_tokens"])


def overview(connection: Connection, org: UUID, user: UUID, now: datetime, online_seconds: int) -> dict[str, Any]:
    """`GET /v1/monitoring/overview` (module docstring)."""
    view = org_view(connection, org, user, now, online_seconds)
    device_latest = latest_samples(connection, "device", (item["device_id"] for item in view.devices))
    vm_latest = latest_samples(connection, "vm", (vm[0] for vm in view.vms))
    session_latest = latest_samples(connection, "session", (session[0] for session in view.sessions))
    workvm_latest = latest_samples(connection, "workvm", (workvm[0] for workvm in view.workvms))
    usage = usage_rows(connection, (session[0] for session in view.sessions))
    devices = []
    for item in view.devices:
        latest = device_latest.get(item["device_id"])
        devices.append(
            {
                "device_id": item["device_id"],
                "online": item["online"],
                **{key: item[key] for key in CAPACITY_FIELDS},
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
            }
        )
    sessions = []
    for session_id, task_id, wg_id, state, session_vm in view.sessions:
        latest = session_latest.get(session_id)
        counted = usage.get(session_id)
        sessions.append(
            {
                "session_id": session_id,
                "task_id": task_id,
                "wg_id": wg_id,
                "state": state,
                "vm_id": session_vm,
                "latest": latest,
                "usage": counted,
                "context_share": context_share(counted),
                "stale": is_stale(latest, now),
            }
        )
    of_session = {session_id: (task_id, wg_id) for session_id, task_id, wg_id, _, _ in view.sessions}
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
            }
        )
    listed = {device["device_id"] for device in devices}
    return {
        "devices": devices,
        "vms": vms,
        "sessions": sessions,
        "workvms": workvms,
        "sessions_total": view.sessions_total,
        "truncated": view.sessions_total > len(sessions),
        "devices_truncated": view.devices_truncated,
        "summary": {
            "capacity_low": sum(1 for device in devices if device["capacity_low"]),
            # the VMs are not capped; the work VMs are counted in the database over every visible session
            "memory_alarms": memory_alarmed(vms) + view.workvms_alarmed,
            "unassigned": sum(1 for vm in vms if vm["device_id"] not in listed) + view.sessions_unassigned,
        },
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


def range_window(range_id: str, now: datetime) -> tuple[datetime, datetime, int]:
    """`(from, to, step)` of a range of `RANGES`: the window of its length that ends with the bucket holding `now`,
    aligned to the step so that repeated requests ask for the same buckets."""
    seconds, step = RANGES[range_id]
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


def _aggregate(metric: str, rollup: bool) -> str:
    if metric in GAUGES:
        if rollup:
            return (
                f"sum({metric}_avg::float8 * samples) / NULLIF(sum(samples) FILTER (WHERE {metric}_avg IS NOT NULL), 0)"
            )
        return f"avg({metric})::float8"
    value = "reachable::int" if metric == "reachable" else metric
    return f"(array_agg({value} ORDER BY ts DESC) FILTER (WHERE {value} IS NOT NULL))[1]"


def is_rollup(query: SeriesQuery, now: datetime) -> bool:
    """The query starts before the raw retention: it is read from the rollups."""
    return query.start < now - RAW_RETENTION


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
    value = _aggregate(counter or query.metric, rollup)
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
