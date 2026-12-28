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
averaged precisely over the step per device and weighted by its CPU cores over the devices with a figure and known
cores: `use_core_milli / cores / 10`, null only while no such device was measured. `devices` counts the runner
devices that reported a measurement, `measured` those that count for the load, `cores` their cores, and `core_hours`
the CPU core-hours the sessions and work VMs of the platform measured (null when none measured CPU).

**A device's step**: `cpu_pct` and `memory_pct` the averaged CPU and memory use of its measurements, `disk_pct` the
averaged use of its disk share and `load_pct` its averaged load figure (each measurement's rounded up as in the
table, so a steady load reads the same whole percent in both), both over the measurements with a free figure (null
without one). A device that is no runner device of the fleet - removed, unknown or a central executor's host -
is `404 not_found`.

**Free.** What the pages show is the free share (contracts/changes/FLEET-FREE-CAPACITY.md): beside each figure of the
use its free counterpart, `free_pct` beside `load_pct` in both series and `free_cpu_pct`, `free_memory_pct` and
`free_disk_pct` in a device's, each 100 less the figure of the use. They lie in the stored steps as the pages show them
and a request only reads them (KONZEPT E-101): the database writes them with every row (the triggers of migration
`20261228174450_fleet_step_free`, their one definition). They are null where the figure of the use is null, and in a
step no range shows, stored before that migration, until the redo of the pass reached it (`fleet_steps`, "Redo"): the
migration itself filled every step the ranges can show. `pct` rounds the
figures of the use, which no page shows any more, as the database rounds the free ones, so the two add up to 100.
The platform's free capacity now is the newest computed 300-s step of that same series (`newest_free`): the
background build of `GET /v1/platform/fleet` reads it (`agent_hub.platform.fleet.overview`), and no request reads
or computes it. The figure of the page and the last computed point of its chart are therefore one value in the ranges
with 300-s steps (`1h`, `5h` and the page's default `24h`); the last point of `7d`, `30d` and `90d` averages a longer
step and may differ.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast
from uuid import UUID

from psycopg import Connection

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.errors import HubError
from agent_hub.monitoring.capacity import RANGES, Window

NEWEST_STEP = timedelta(seconds=min(step for _, step in RANGES.values()))
"""The shortest step of the series (300 s): the one the platform's free capacity now is read from (`newest_free`)."""
FREE_CURRENT = 3 * NEWEST_STEP
"""How long after its end the newest computed step still counts as the platform's free capacity now. The pass runs every
300 s (`agent_hub.platform.fleet_steps.PASS_SECONDS`) and computes the steps that are over, so an end is at most two of
them old while it runs; one more covers a restart of the hub. After that the figure is not known, never an old one."""
CURSOR_SQL = "SELECT computed_through, backfill_before FROM hub.fleet_step_cursor WHERE id = 1"
PLATFORM_SQL = (
    "SELECT ts, devices, measured, cores, use_core_milli, core_seconds, free_pct FROM hub.fleet_platform_step"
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
    "SELECT ts, measurements, figures, cpu_use_sum, memory_use_sum, disk_use_milli_sum, use_milli_sum,"
    " free_pct, free_cpu_pct, free_memory_pct, free_disk_pct FROM hub.fleet_device_step"
    " WHERE device_id = %s AND step = %s AND ts >= %s AND ts < %s ORDER BY ts"
)


def pct(total: int | Decimal, count: int, scale: int = 1) -> float | None:
    """`total / count / scale` in percent with one decimal place, a half rounded up as the database rounds the free
    figures (module docstring, "Free"); None without a count."""
    if count <= 0:
        return None
    exact = min(Decimal(total) / count / scale, Decimal(100))
    return float(exact.quantize(Decimal("0.1"), ROUND_HALF_UP))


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
            "free_pct": None,
            "devices": 0,
            "measured": 0,
            "cores": 0,
            "core_hours": None,
        }
    _, devices, measured, cores, use_core_milli, core_seconds, free = row
    return {
        "ts": format_time(ts),
        "computed": True,
        "load_pct": pct(use_core_milli, cores, 10),
        "free_pct": free,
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


def newest_free(connection: Connection[Any], now: datetime) -> dict[str, Any] | None:
    """`free` of `GET /v1/platform/fleet`: the platform's free capacity now, the point of the newest computed 300-s step
    of the platform's series (`platform_point`) as `pct` (its `free_pct`), `ts`, `devices`, `measured` and `cores`.
    `pct` is None while no device was measured in that step; the whole is None
    while no step is computed or the newest one ended more than `FREE_CURRENT` ago (the pass stands still). Two
    statements, the cursor's row and one step by its primary key, run by the background build of the answer alone."""
    through, backfilled = _cursor(connection)
    if through is None or now - through > FREE_CURRENT:
        return None
    ts = through - NEWEST_STEP
    row = connection.execute(PLATFORM_SQL, (int(NEWEST_STEP.total_seconds()), ts, through)).fetchone()
    point = platform_point(ts, computed(ts, through, backfilled), row)
    return {"pct": point["free_pct"], **{name: point[name] for name in ("ts", "devices", "measured", "cores")}}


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
            "free_pct": None,
            "free_cpu_pct": None,
            "free_memory_pct": None,
            "free_disk_pct": None,
        }
    _, measurements, figures, cpu_use, memory_use, disk_use_milli, use_milli, *free = row
    return {
        "ts": format_time(ts),
        "computed": True,
        "measurements": measurements,
        "figures": figures,
        "cpu_pct": pct(cpu_use, measurements),
        "memory_pct": pct(memory_use, measurements),
        "disk_pct": pct(disk_use_milli, figures, 10),
        "load_pct": pct(use_milli, figures, 10),
        **dict(zip(("free_pct", "free_cpu_pct", "free_memory_pct", "free_disk_pct"), free, strict=True)),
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
