"""The device capacity charts of the monitoring page (08-monitoring.md section 6.3, 03-api.md section 4.11): the
free device capacity of an organization over time (`GET /v1/monitoring/capacity`) and who used how much runner
capacity (`GET /v1/monitoring/runner-usage`), behind the feature `device_capacity_charts`.

**Window.** `range` is one of `RANGES` (length and step in seconds, the chart steps of "My subscriptions"); the hub
answers the window of that length that ends with the step holding its clock, `[to - length, to)`, by the rule of
`GET /v1/monitoring/series` (`agent_hub.monitoring.read.range_window`). A window that starts within the raw retention
(`1h`, `5h`) is read from the raw samples, every longer one from the 5-minute rollups
(`agent_hub.monitoring.read.rolled_up`). Every step is a multiple of the rollup bucket, so a bucket lies in one step.

**Free device capacity.** The devices are those of the monitoring overview: the org's device list without the retired
ones (`agent_hub.workgroups.read.org_devices`, at most its cap, `devices_truncated`). Per device and step the hub
averages the device's own samples - `cpu_ratio`, `mem_used_bytes` and `mem_limit_bytes` - as the series does
(`agent_hub.monitoring.read.aggregate`, the rollups weighted by their sample count). A device that has a sample (a
rollup) in a step is available in it. The owner's formula is `device_free` and `total_free`: the CPU utilisation is
the averaged `cpu_ratio` over the device's `cpus`, the RAM utilisation the averaged used over the averaged present
memory, each by the one rule `agent_hub.monitoring.read.share`; a device is free by the product of its free CPU and
free RAM share, and the organization by the product over its available devices, in percent. A step without an
available device is null, and so is a step in which an available device has no figure: the product without it would
claim it free.

**Runner capacity per person.** The measured CPU core-seconds of the sessions and work VMs of the organization's
workgroups the caller reads (`wg:read`), integrated by the rule of a task's consumption (ADR-477 section 2): a raw
sample covers `SAMPLE_SECONDS`, a rollup bucket its samples' seconds up to the bucket (`agent_hub.monitoring.rollup.
FIGURES`); the samples of a work VM that did not run are left out (`agent_hub.monitoring.rollup.ran`, and the rollups
hold none). A session counts for its owner, a work VM for the owner of its session
(`agent_hub.monitoring.rollup.owners`). The sessions are those whose lifetime meets the window; the work VMs are
found by their raw samples that name a session of those workgroups and, from the rollups, by the totals folded for
such a session (`hub.metric_total`), and then attributed by `owners`. `people_of` sums per person.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.monitoring import read
from agent_hub.monitoring.rollup import FIGURES, SAMPLE_SECONDS, owners, ran
from agent_hub.workgroups.read import device_window, org_devices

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
_FIGURES = dict(FIGURES)
_CORE = {
    False: f"sum(r.cpu_ratio::float8 * {SAMPLE_SECONDS})",
    True: _FIGURES["cpu_core_seconds"],
}
"""The core-seconds of an entity's raw samples or rollups `r` (null without a measured CPU value)."""
_MEASURED = {
    False: f"{SAMPLE_SECONDS} * count(r.cpu_ratio)",
    True: _FIGURES["cpu_seconds"],
}
"""The seconds covered by an entity's raw samples or rollups `r` that measured the CPU."""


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


def total_free(values: Sequence[float | None]) -> float | None:
    """The free capacity in percent 0..100 of the devices available in a step (their `device_free` values): the
    product over them; None without an available device or when one of them has no figure."""
    if not values or any(value is None for value in values):
        return None
    return 100 * math.prod(value for value in values if value is not None)


def _percent(value: float | None) -> float | None:
    return None if value is None else 100 * value


def device_steps(connection: Connection, ids: Sequence[str], window: Window) -> dict[tuple[str, int], tuple[Any, ...]]:
    """`(device, step index) -> (cpu_ratio, mem_used_bytes, mem_limit_bytes)`, averaged over the step, for every step in
    which the device sent a sample."""
    if not ids:
        return {}
    table = "hub.metric_rollup" if window.rollup else "hub.metric_sample"
    values = ", ".join(
        read.aggregate(name, window.rollup) for name in ("cpu_ratio", "mem_used_bytes", "mem_limit_bytes")
    )
    rows = connection.execute(
        f"SELECT entity_id, floor(extract(epoch FROM ts - %(start)s) / %(step)s)::bigint AS bucket, {values}"
        f" FROM {table} WHERE entity_kind = 'device' AND entity_id = ANY(%(ids)s::text[])"
        " AND ts >= %(start)s AND ts < %(end)s GROUP BY entity_id, bucket",
        {"ids": list(ids), "start": window.start, "end": window.end, "step": window.step},
    ).fetchall()
    return {(str(row[0]), int(row[1])): tuple(row[2:]) for row in rows}


def capacity(
    connection: Connection, org: UUID, user: UUID, window: Window, *, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """`GET /v1/monitoring/capacity` (module docstring); `404 not_found` for a caller who is no member of `org`."""
    read.readable_wgs(connection, org, user)
    listed = org_devices(connection, org, now, online_seconds, user=user, window=device_window(None, None))
    devices = [device for device in listed["devices"] if device["retired"] is None]
    found = device_steps(connection, [device["device_id"] for device in devices], window)
    moments = window.moments()
    shown = []
    free: list[list[float | None]] = [[] for _ in moments]
    for device in devices:
        cpus = device["capacity"].get("cpus")
        points = []
        for index, moment in enumerate(moments):
            values = found.get((device["device_id"], index))
            value = None if values is None else device_free(values[0], cpus, values[1], values[2])
            if values is not None:
                free[index].append(value)
            points.append([moment, _percent(value)])
        name = {"name_hint": device["name_hint"]} if "name_hint" in device else {}
        shown.append({"device_id": device["device_id"], **name, "cpus": cpus, "points": points})
    return {
        **window.json(),
        "points": [[moment, total_free(free[index])] for index, moment in enumerate(moments)],
        "available": [[moment, len(free[index])] for index, moment in enumerate(moments)],
        "devices": shown,
        "devices_truncated": listed.get("truncated", False),
    }


# --- runner capacity per person ---


@dataclass(frozen=True)
class Measured:
    """The measured CPU of one session or work VM in the window, for the owner of its session."""

    user_id: str
    entity_kind: str
    core_seconds: float
    measured_seconds: int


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
        person[f"{kind}s"] += 1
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


def measured(connection: Connection, org: UUID, wgs: Sequence[str], window: Window) -> list[Measured]:
    """The sessions and work VMs of the workgroups `wgs` of `org` that measured CPU in the window, each with the owner
    of its session (module docstring)."""
    table = "hub.metric_rollup" if window.rollup else "hub.metric_sample"
    only_ran = "" if window.rollup else f" AND {ran('r')}"
    # the work VMs: those whose raw samples name a session of the workgroups and, for the rollups, those whose totals
    # were folded for one; `owners` then gives each its session (the newest raw sample's, else the folded one's)
    folded = (
        " UNION SELECT k.entity_id FROM hub.metric_total k JOIN wg_sessions g ON g.id = k.session_id"
        " WHERE k.entity_kind = 'workvm' AND k.last_at >= %(start)s"
        if window.rollup
        else ""
    )
    candidates = (
        "(SELECT 'workvm'::text AS entity_kind, c.entity_id FROM (SELECT DISTINCT m.entity_id FROM hub.metric_sample m"
        " JOIN wg_sessions g ON g.id = m.session_id WHERE m.entity_kind = 'workvm' AND m.ts >= %(start)s"
        f"{folded}) c)"
    )
    rows = connection.execute(
        "WITH wg_sessions AS (SELECT id, owner_id, created_at, ended_at FROM hub.session"
        " WHERE org_id = %(org)s AND wg_id = ANY(%(wgs)s::uuid[])),"
        " e AS (SELECT 'session'::text AS entity_kind, g.id::text AS entity_id, g.owner_id FROM wg_sessions g"
        " WHERE g.created_at < %(end)s AND (g.ended_at IS NULL OR g.ended_at >= %(start)s)"
        f" UNION ALL SELECT o.entity_kind, o.entity_id, g.owner_id FROM ({owners(candidates)}) o"
        " JOIN wg_sessions g ON g.id = o.session_id)"
        " SELECT e.owner_id, e.entity_kind, f.core, f.measured FROM e CROSS JOIN LATERAL"
        f" (SELECT {_CORE[window.rollup]} AS core, {_MEASURED[window.rollup]} AS measured FROM {table} r"
        " WHERE r.entity_kind = e.entity_kind AND r.entity_id = e.entity_id AND r.ts >= %(start)s AND r.ts < %(end)s"
        f"{only_ran}) f WHERE f.core IS NOT NULL",
        {"org": org, "wgs": list(wgs), "start": window.start, "end": window.end},
    ).fetchall()
    return [Measured(str(row[0]), str(row[1]), float(row[2]), int(row[3])) for row in rows]


def runner_usage(connection: Connection, org: UUID, user: UUID, window: Window) -> dict[str, Any]:
    """`GET /v1/monitoring/runner-usage` (module docstring); `404 not_found` for a caller who is no member of `org`."""
    wgs = read.readable_wgs(connection, org, user)
    return {**window.json(), **people_of(measured(connection, org, wgs, window), window.seconds)}
