"""U-HUB-monitoring-timing (08-monitoring.md section 6.3): the free device capacity of an organization with 50 devices
- above the device lines, so the database hands over the cores and the device-free values per step (`device_frees`)
and the hub takes their core-weighted average - and the central executor's host beside them, a member with the same
samples that the device read leaves out (`capacity.MEMBERS`), answers `GET /v1/monitoring/capacity` within the maximum
in its slowest single request of every range, on a real PostgreSQL: raw samples of 7 hours (`1h`, `5h`), 5-minute
rollups of 91 days with the two-hour rollups and the device steps back-filled (`24h` to `90d`).

Each request is measured as ADR-1191 section 2 says, by the timer around the hub app's whole ASGI stack of the
auto-fix timing test (`Timer`): from the hand-over of the request to the app to the hand-over of the answer's last
byte, so the signature and rights check, the worker thread, the read log, every statement and the encoding are inside;
the test client's own work is not. One warm request per range and a collection of the seed's garbage come first."""

from __future__ import annotations

import gc
import statistics
from datetime import timedelta

import pytest

from agent_hub.http import maximum
from agent_hub.monitoring import capacity
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_capacity import (
    PATHS,
    answer,
    back_fill,
    back_fill_steps,
    central,
    cpus,
    fill_history,
    host_member,
    org_devices,
    rolled_to,
)
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

DEVICES, CALLS = 50, 20
BOUND_SECONDS = maximum.of_seconds("GET /v1/monitoring/capacity")
"""ADR-1191 section 1, for every single request."""
PATH = PATHS[0]
RAW = (
    "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes,"
    " reachable, state) SELECT 'device', d, %(now)s - g * interval '15 seconds', d::uuid, ((g * 0.37) %% 7.9)::real,"
    " 1000 + (g %% 97) * 13, 4000, true, 'running' FROM unnest(%(ids)s::text[]) d CROSS JOIN generate_series(1, 1680) g"
)
"""Raw samples every 15 s for 7 hours up to the hub clock, for every device."""


@pytest.mark.timing
def test_the_free_capacity_of_50_devices_stays_below_the_maximum_in_every_range(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    devices = org_devices(watch, migrated_db, DEVICES)
    for index, device in enumerate(devices):
        cpus(watch, device, (8, 12, 18, 24, 28, 36)[index % 6])
    # the central executor's host, a member without cores with samples like the others, which the read leaves out
    host = host_member(watch, migrated_db)
    central(watch, host, "feature")
    rolled_to(watch, watch.now() - timedelta(hours=7))
    fill_history(watch, [("device", device.id) for device in (*devices, host)], 91)
    # the statistics autovacuum keeps in operation: without them the planner expects a few rows of the 1.3 million, and
    # each step of the back-fill walks the whole primary key instead of reading its time span by `metric_rollup_ts`
    quiet(migrated_db, "hub.metric_rollup")
    back_fill(watch)
    back_fill_steps(watch)
    rolled_to(watch, watch.now() - timedelta(minutes=10))
    with watch.hub.pool.connection() as connection, connection.transaction():
        for device in (*devices, host):  # one device per statement, far below the statement budget, as `fill_history`
            connection.execute(RAW, {"now": watch.now(), "ids": [device.id]})
    quiet(migrated_db, "hub.metric_sample", "hub.metric_rollup", "hub.metric_rollup_2h", "hub.device_capacity_step")
    for range_id in capacity.RANGES:
        # a warm request per range, which also builds the app's stack before the timer wraps it
        body = answer(watch.admin, PATH, watch.mine.id, range_id)
        assert body["device_points"] is False
        assert len(body["devices"]) == DEVICES
        assert host.id not in {device["device_id"] for device in body["devices"]}
        assert sum(1 for _, value in body["points"] if value is not None) > 0, range_id
    gc.collect()
    timer = Timer(watch.hub.app.middleware_stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)
    slowest: dict[str, float] = {}
    for range_id in capacity.RANGES:
        timer.seen.clear()
        for _ in range(CALLS):
            answer(watch.admin, PATH, watch.mine.id, range_id)
        assert len(timer.seen) == CALLS
        slowest[range_id] = max(timer.seen)
        # an aid for reports (ADR-1191 section 2): the median and which request was the slowest
        print(
            f"{range_id}: median {statistics.median(timer.seen) * 1000:.1f} ms,"
            f" slowest request {timer.seen.index(slowest[range_id]) + 1} of {CALLS}"
        )
    shown = ", ".join(f"{range_id} {seconds * 1000:.1f}" for range_id, seconds in slowest.items())
    print("per range, the slowest of", CALLS, "reads in ms:", shown)
    job_summary(f"`monitoring/test_capacity_timing.py` (free capacity, {DEVICES} devices), slowest in ms: {shown}")
    assert all(seconds < BOUND_SECONDS for seconds in slowest.values()), slowest
