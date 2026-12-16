"""U-HUB-monitoring-timing (08-monitoring.md section 6.3): the free device capacity of an organization with 50 devices
- above the device lines, so the database hands over the cores and the device-free values per step (`device_frees`)
and the hub takes their core-weighted average - stays below 100 ms in its slowest single read of every range, in the
hub's process on a real PostgreSQL: raw samples of 7 hours (`1h`, `5h`), 5-minute rollups of 91 days with the
two-hour rollups and the device steps back-filled (`24h` to `90d`)."""

from __future__ import annotations

import time
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.monitoring import capacity
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_capacity import (
    back_fill,
    back_fill_steps,
    cpus,
    fill_history,
    org_devices,
    rolled_to,
    window,
)
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

DEVICES, CALLS = 50, 20
BOUND_SECONDS = 0.100
RAW = (
    "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes,"
    " reachable, state) SELECT 'device', d, %(now)s - g * interval '15 seconds', d::uuid, ((g * 0.37) %% 7.9)::real,"
    " 1000 + (g %% 97) * 13, 4000, true, 'running' FROM unnest(%(ids)s::text[]) d CROSS JOIN generate_series(1, 1680) g"
)
"""Raw samples every 15 s for 7 hours up to the hub clock, for every device."""


@pytest.mark.timing
def test_the_free_capacity_of_50_devices_stays_below_100_ms_in_every_range(
    watch: Watch, migrated_db: HubDatabase
) -> None:
    devices = org_devices(watch, migrated_db, DEVICES)
    for index, device in enumerate(devices):
        cpus(watch, device, (8, 12, 18, 24, 28, 36)[index % 6])
    rolled_to(watch, watch.now() - timedelta(hours=7))
    fill_history(watch, [("device", device.id) for device in devices], 91)
    back_fill(watch)
    back_fill_steps(watch)
    rolled_to(watch, watch.now() - timedelta(minutes=10))
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(RAW, {"now": watch.now(), "ids": [device.id for device in devices]})
    quiet(migrated_db, "hub.metric_sample", "hub.metric_rollup", "hub.metric_rollup_2h", "hub.device_capacity_step")
    slowest: dict[str, float] = {}
    with watch.hub.pool.connection() as connection:
        for range_id in capacity.RANGES:
            found = window(watch, range_id)
            body = capacity.capacity(connection, UUID(watch.mine.id), UUID(watch.admin.id), found)
            assert body["device_points"] is False
            assert len(body["devices"]) == DEVICES
            assert sum(1 for _, value in body["points"] if value is not None) > 0, range_id
            durations = []
            for _ in range(CALLS):
                started = time.perf_counter()
                capacity.capacity(connection, UUID(watch.mine.id), UUID(watch.admin.id), found)
                durations.append(time.perf_counter() - started)
            slowest[range_id] = max(durations)
    shown = ", ".join(f"{range_id} {seconds * 1000:.1f}" for range_id, seconds in slowest.items())
    print("per range, the slowest of", CALLS, "reads in ms:", shown)
    job_summary(f"`monitoring/test_capacity_timing.py` (free capacity, {DEVICES} devices), slowest in ms: {shown}")
    assert all(seconds < BOUND_SECONDS for seconds in slowest.values()), slowest
