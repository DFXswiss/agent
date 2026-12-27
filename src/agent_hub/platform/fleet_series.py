"""The charts of the fleet for platform admins (ADR-3035; 03-api.md section 4.11, 08-monitoring.md section 6.2).

`GET /v1/platform/fleet/series?range=` (`platform_series`) and `GET /v1/platform/fleet/{device}/series?range=`
(`device_series`) read only the steps the background pass stored (`agent_hub.platform.fleet_steps`,
`hub.fleet_platform_step`, `hub.fleet_device_step`): nothing is aggregated in a request. A request reads the cursor
of the pass and at most 360 rows of one step length by their primary key - two or three statements, each within the
bound of 100 ms for every call (ADR-1191).

**The window** is that of the capacity charts (`agent_hub.monitoring.capacity.parse_window`, ranges `1h`, `5h`,
`24h`, `7d`, `30d`, `90d`; a missing or unknown `range` is `400 request_invalid` at `/range`): `[from, to)` in steps
of `step` seconds, ending with the step that holds `now`. Every step of the window is one point, `ts` its start.

**Computed.** A step is computed when it starts before `computed_through` (the end of the newest 300-s step the pass
computed) and not before `backfill_before` (how far its back-fill reached backwards). A step that is not computed has
`computed: false`, null figures and 0 counts; a computed step without a row is one without a measurement: also null
figures and 0 counts, but `computed: true`, so the chart shows a gap the pass vouches for. The newest computed step of
a longer length may hold only part of its time.

**The platform's load** of a step is the load figure of the runner devices (`load_use`, 100 - the free figure, each
measurement's figure rounded up to a whole percent first as the device table rounds it, `fleet_steps.USE_MILLI`)
averaged precisely over the step per device and weighted by its CPU cores over the devices with a figure and known cores:
`use_core_milli / cores / 10`, null only while no such device was measured. `devices` counts the runner devices that
reported a measurement, `measured` those that count for the load, `cores` their cores, and `core_hours` the CPU
core-hours the sessions and work VMs of the platform measured (null when none measured CPU).

**A device's step**: `cpu_pct` and `memory_pct` the averaged CPU and memory use of its measurements, `disk_pct` the
averaged use of its disk share and `load_pct` its averaged load figure (each measurement's rounded up as in the
table, so a steady load reads the same whole percent in both), both over the measurements with a free figure (null
without one). A device that is no runner device of the fleet - removed, unknown or a central executor's host -
is `404 not_found`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.errors import HubError
from agent_hub.monitoring.capacity import Window

CURSOR_SQL = "SELECT computed_through, backfill_before FROM hub.fleet_step_cursor WHERE id = 1"
PLATFORM_SQL = (
    "SELECT ts, devices, measured, cores, use_core_milli, core_seconds FROM hub.fleet_platform_step"
    " WHERE step = %s AND ts >= %s AND ts < %s ORDER BY ts"
)
DEVICE_SQL = (
    "SELECT d.state <> 'removed' AND NOT (%s = ANY(d.features))"
    " AND NOT EXISTS (SELECT 1 FROM hub.central_certificate c WHERE c.device_id = d.id)"
    " FROM hub.device d WHERE d.id = %s"
)
"""Whether the device is a runner device of the fleet: not removed and no central executor's host (the rule of
`agent_hub.platform.fleet.CENTRAL_HOSTS_SQL` for one device, by its primary key)."""
DEVICE_STEPS_SQL = (
    "SELECT ts, measurements, figures, cpu_use_sum, memory_use_sum, disk_use_milli_sum, use_milli_sum"
    " FROM hub.fleet_device_step WHERE device_id = %s AND step = %s AND ts >= %s AND ts < %s ORDER BY ts"
)


def pct(total: int | Decimal, count: int, scale: int = 1) -> float | None:
    """`total / count / scale` in percent with one decimal place; None without a count."""
    if count <= 0:
        return None
    return round(min(float(total) / count / scale, 100.0), 1)


def computed(ts: datetime, through: datetime | None, backfilled: datetime | None) -> bool:
    """Whether the pass computed the step that starts at `ts` (module docstring, "Computed")."""
    return through is not None and backfilled is not None and backfilled <= ts < through


def _starts(window: Window) -> list[datetime]:
    return [window.start + timedelta(seconds=index * window.step) for index in range(window.points)]


def _cursor(connection: Connection[Any]) -> tuple[datetime | None, datetime | None]:
    found = connection.execute(CURSOR_SQL).fetchone()
    return (None, None) if found is None else cast(tuple[datetime | None, datetime | None], tuple(found))


def _head(range_id: str, window: Window, through: datetime | None) -> dict[str, Any]:
    return {
        "range": range_id,
        "from": format_time(window.start),
        "to": format_time(window.end),
        "step": window.step,
        "computed_through": None if through is None else format_time(through),
    }


def platform_point(ts: datetime, done: bool, row: tuple[Any, ...] | None) -> dict[str, Any]:
    """One point of the platform's series from its stored row (None: no row)."""
    if not done or row is None:
        return {
            "ts": format_time(ts),
            "computed": done,
            "load_pct": None,
            "devices": 0,
            "measured": 0,
            "cores": 0,
            "core_hours": None,
        }
    _, devices, measured, cores, use_core_milli, core_seconds = row
    return {
        "ts": format_time(ts),
        "computed": True,
        "load_pct": pct(use_core_milli, cores, 10),
        "devices": devices,
        "measured": measured,
        "cores": cores,
        "core_hours": None if core_seconds is None else round(float(core_seconds) / 3600, 3),
    }


def platform_series(connection: Connection[Any], range_id: str, window: Window) -> dict[str, Any]:
    """The answer of `GET /v1/platform/fleet/series` (module docstring)."""
    through, backfilled = _cursor(connection)
    rows = {row[0]: row for row in connection.execute(PLATFORM_SQL, (window.step, window.start, window.end)).fetchall()}
    return {
        **_head(range_id, window, through),
        "points": [platform_point(ts, computed(ts, through, backfilled), rows.get(ts)) for ts in _starts(window)],
    }


def device_point(ts: datetime, done: bool, row: tuple[Any, ...] | None) -> dict[str, Any]:
    """One point of a device's series from its stored row (None: no row)."""
    if not done or row is None:
        return {
            "ts": format_time(ts),
            "computed": done,
            "measurements": 0,
            "figures": 0,
            "cpu_pct": None,
            "memory_pct": None,
            "disk_pct": None,
            "load_pct": None,
        }
    _, measurements, figures, cpu_use, memory_use, disk_use_milli, use_milli = row
    return {
        "ts": format_time(ts),
        "computed": True,
        "measurements": measurements,
        "figures": figures,
        "cpu_pct": pct(cpu_use, measurements),
        "memory_pct": pct(memory_use, measurements),
        "disk_pct": pct(disk_use_milli, figures, 10),
        "load_pct": pct(use_milli, figures, 10),
    }


def device_series(connection: Connection[Any], device: UUID, range_id: str, window: Window) -> dict[str, Any]:
    """The answer of `GET /v1/platform/fleet/{device}/series` (module docstring); `404 not_found` for a device that
    is no runner device of the fleet."""
    found = connection.execute(DEVICE_SQL, (CENTRAL_HOST, device)).fetchone()
    if found is None or not found[0]:
        raise HubError("not_found")
    through, backfilled = _cursor(connection)
    rows = {
        row[0]: row
        for row in connection.execute(DEVICE_STEPS_SQL, (device, window.step, window.start, window.end)).fetchall()
    }
    return {
        "device_id": str(device),
        **_head(range_id, window, through),
        "points": [device_point(ts, computed(ts, through, backfilled), rows.get(ts)) for ts in _starts(window)],
    }
