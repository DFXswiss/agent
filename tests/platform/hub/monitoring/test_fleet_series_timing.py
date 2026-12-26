"""U-HUB-fleet (timing, rule E-87, ADR-1191 sections 1, 2 and 6): `GET /v1/platform/fleet/series` and
`GET /v1/platform/fleet/{device}/series` answer every single request of every range within 100 ms, and every statement
behind them as well, at a fleet larger than production's, with the history of the stored steps full.

The estate: `DEVICES` runner devices, each with a stored step of every step length for `DAYS` days
(`hub.fleet_device_step`, some 31,000 rows per device), the platform's steps over the same days
(`hub.fleet_platform_step`), and the load measurements of the last `RECENT_HOURS` hours (`hub.device_load`, one per
device and 15 s), which one pass of the background job reads (`agent_hub.platform.fleet_steps.run`, also timed per
statement for the report). Measured at the hub as ADR-1191 section 2 says (`HubTime`: from the request handed to the
application to the last byte handed to the transport), `CALLS` requests per route and range after a warm one; each
statement by the hub's own timing (`agent_hub.http.timing.TIMINGS`); the statement budget of the test run
(`tests/platform/hub/statement_budget.py`) fails the test on any statement over 100 ms as well."""

from __future__ import annotations

import gc
import statistics
import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.monitoring import capacity
from agent_hub.platform import fleet_steps
from agent_hub.platform.fleet_steps import floor_to
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, HubTime

DEVICES = 150
DAYS = 92
RECENT_HOURS = 7
CALLS = 20
BOUND = 0.1
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
ROUTES = ("/v1/platform/fleet/series", "/v1/platform/fleet/{device}/series")

_DEVICE_STEPS = """
INSERT INTO hub.fleet_device_step (device_id, step, ts, measurements, figures, cpu_use_sum, memory_use_sum,
  disk_use_milli_sum, use_milli_sum, cores)
SELECT d.id, l.step, to_timestamp(floor(extract(epoch FROM %(now)s) / l.step) * l.step - k * l.step),
  l.step / 15, l.step / 15, 40 * l.step / 15, 55 * l.step / 15, 500 * l.step / 15, 600 * l.step / 15, 16
FROM (SELECT id FROM hub.device WHERE id = ANY(%(ids)s::uuid[])) d
CROSS JOIN (VALUES (300), (1800), (7200), (21600)) l(step)
CROSS JOIN LATERAL generate_series(1, %(days)s * 86400 / l.step) k
"""
_PLATFORM_STEPS = """
INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)
SELECT l.step, to_timestamp(floor(extract(epoch FROM %(now)s) / l.step) * l.step - k * l.step), %(devices)s,
  %(devices)s, 16 * %(devices)s, 600 * 16 * %(devices)s, 1800.5 * l.step / 300
FROM (VALUES (300), (1800), (7200), (21600)) l(step) CROSS JOIN LATERAL generate_series(1, %(days)s * 86400 / l.step) k
"""
_LOADS = """
INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score, free_milli, free_binding,
  free_cpu_milli, free_memory_milli, free_disk_milli)
SELECT d.id, %(now)s - g * interval '15 seconds', 40, 55, 55, 450, 'memory', 600, 450, 700
FROM (SELECT id FROM hub.device WHERE id = ANY(%(ids)s::uuid[])) d CROSS JOIN generate_series(1, %(count)s) g
"""


def _estate(watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> list[str]:
    """The estate of the module docstring, written through the test's owner connection (no statement of the hub)."""
    now = watch.now()
    with owner.transaction():
        owner.execute(_DEVICES, {"device": watch.own.id, "count": DEVICES - 2})
    ids = [str(row[0]) for row in owner.execute("SELECT id FROM hub.device WHERE state <> 'removed'").fetchall()]
    for start in range(0, len(ids), 10):
        with owner.transaction():
            part = ids[start : start + 10]
            owner.execute(_DEVICE_STEPS, {"now": now, "ids": part, "days": DAYS})
            owner.execute(_LOADS, {"now": now, "ids": part, "count": RECENT_HOURS * 240})
    with owner.transaction():
        owner.execute(_PLATFORM_STEPS, {"now": now, "devices": len(ids), "days": DAYS})
        # the cursor as a pass of the minute before left it: the history back-filled
        owner.execute(
            "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = true",
            (floor_to(now, 300), floor_to(now - timedelta(days=DAYS), fleet_steps.LONGEST)),
        )
    quiet(migrated_db, "hub.device", "hub.fleet_device_step", "hub.fleet_platform_step", "hub.device_load")
    return ids


def _statements(owner: str) -> dict[str, tuple[int, float]]:
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if owner in item.owner:
            found[f"{item.shape.digest} {item.shape.text[:120]}"] = (item.count, item.largest)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_fleet_series_answer_every_request_within_100_ms(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = admin(watch)
    ids = _estate(watch, owner, migrated_db)
    device = ids[len(ids) // 2]
    # one pass of the job over the estate: its statements, for the report (the job runs outside every request)
    began = time.perf_counter()
    with watch.hub.pool.connection() as connection:
        found = fleet_steps.run(connection, watch.now())
    pass_seconds = time.perf_counter() - began
    paths = {route: route.format(device=device) for route in ROUTES}
    for path in paths.values():
        for range_id in capacity.RANGES:  # a warm request per route and range
            response = reader.browser.get(path, params={"range": range_id})
            assert response.status_code == 200, response.text
            assert sum(point["computed"] for point in response.json()["points"]) > 0, (path, range_id)
    gc.collect()
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    slowest: dict[str, float] = {}
    for route, path in paths.items():
        for range_id in capacity.RANGES:
            start = len(hub_time.seconds)
            for _ in range(CALLS):
                response = reader.browser.get(path, params={"range": range_id})
                assert response.status_code == 200, response.text
            seen = hub_time.seconds[start:]
            assert len(seen) == CALLS
            slowest[f"{route} {range_id}"] = max(seen)
            print(f"{route} {range_id}: median {statistics.median(seen) * 1000:.1f} ms, slowest {max(seen) * 1000:.1f}")
    statements = {route: _statements(route) for route in ROUTES}
    for route, shapes in statements.items():
        assert shapes, route
        for shape, (count, largest) in sorted(shapes.items(), key=lambda item: -item[1][1]):
            print(f"{route} statement: {count} runs, slowest {largest * 1000:.1f} ms: {shape}")
    print(f"fleet steps pass: {found} in {pass_seconds * 1000:.0f} ms")
    shown = ", ".join(f"{name} {seconds * 1000:.1f}" for name, seconds in slowest.items())
    job_summary(f"`monitoring/test_fleet_series_timing.py` ({len(ids)} devices, {DAYS} days), slowest in ms: {shown}")
    worst_statement = max(largest for shapes in statements.values() for _, largest in shapes.values())
    assert (all(value < BOUND for value in slowest.values()), worst_statement < BOUND) == (True, True), shown
