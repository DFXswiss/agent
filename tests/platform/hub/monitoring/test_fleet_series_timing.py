"""U-HUB-fleet (timing, rule E-87, ADR-1191 sections 1, 2 and 6): `GET /v1/platform/fleet/series` and
`GET /v1/platform/fleet/{device}/series` answer every single request of every range within the maximum, every statement
behind them as well, and so does every statement of a pass of the background job `monitoring.fleet_steps` that
recomputes the recent steps and back-fills one longest step, with the 5-minute rollups of the sessions and work VMs.

The estate, written before the measurement (`_estate`), its rows counted and asserted:

- `DEVICES` runner devices (the scene's own and copies of one of them up to that count);
- `hub.fleet_device_step`: per device a stored step of every step length for `DAYS` days, `STEP_ROWS` rows per device;
- `hub.fleet_platform_step`: the platform's steps over the same days, `STEP_ROWS` rows;
- `hub.device_load`: one measurement per device and 15 s over the last `RECENT_HOURS` hours and over the longest step
  the back-fill computes, `LOAD_ROWS` rows per device;
- `hub.metric_rollup`: `ENTITIES` sessions and work VMs per device at every 5-minute bucket of the last `ROLLUP_DAYS`
  days, each entity living `LIFE` buckets, `ROLLUP_ROWS` rows per device;
- `hub.fleet_work_mark`: `MARKS` open marks of the rollup pass, one per longest step backwards from the one before the
  recent steps: the late work the pass takes, `fleet_steps.LATE_WINDOWS` of them (`fleet_steps.late`);
- the cursor of the pass as a pass five minutes before left it, with the back-fill `BACKFILL_AGO` back and not done
  and its redo (`redo_before`) at the start of the current longest step.

The rows are written in batches (`BATCH_DEVICES` devices or one day of rollups per transaction), each followed by a
`CHECKPOINT`, so the WAL of the seed never grows past one batch: an earlier version wrote 150 devices of 92 days in
parts of ten devices without one and filled the test VM's disk in `pg_wal`. The figures hold for this estate only.

Measured at the hub as ADR-1191 section 2 says (`HubTime`: from the request handed to the application to the last byte
handed to the transport): one pass of the job (`agent_hub.platform.fleet_steps.run`, owned by the job as the hub runs
it, each statement by the hub's own timing), then `CALLS` requests per route and range after a warm one; each statement
by the hub's own timing (`agent_hub.http.timing.TIMINGS`); the statement budget of the test run
(`tests/platform/hub/statement_budget.py`) fails the test on any statement over the maximum as well. Last the updates of
migration `20261228174450_fleet_step_free` on the same estate (`_fill`), printed without a bound."""

from __future__ import annotations

import gc
import statistics
import time
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.http import maximum, timing
from agent_hub.monitoring import capacity
from agent_hub.platform import fleet_steps
from agent_hub.platform.fleet_steps import LONGEST, floor_to
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_fleet_series import fill_statements
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, HubTime

DEVICES = 50
DAYS = 92
STEP_ROWS = sum(DAYS * 86_400 // step for step in fleet_steps.STEPS)
"""32,384 stored steps per device (and of the platform): 26,496 of 300 s, 4,416 of 1800 s, 1,104 of 7200 s, 368 of
21600 s."""
RECENT_HOURS = 7
BACKFILL_AGO = timedelta(days=2)
"""Where the back-fill stands when the measured pass begins: it computes the longest step before it."""
LOAD_ROWS = (RECENT_HOURS * 3600 + LONGEST) // 15
"""3,120 measurements per device: 1,680 of the last 7 h and 1,440 of the longest step the back-fill computes."""
ENTITIES = 5
LIFE = 21
ROLLUP_DAYS = 8
ROLLUP_ROWS = ROLLUP_DAYS * 288 * ENTITIES
"""11,520 rollups per device."""
MARKS = 2 * fleet_steps.LATE_WINDOWS
BATCH_DEVICES = 5
CALLS = 20
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
ROUTES = ("/v1/platform/fleet/series", "/v1/platform/fleet/{device}/series")
JOB = "monitoring.fleet_steps"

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
SELECT d.id, %(end)s - g * interval '15 seconds', 40, 55, 55, 450, 'memory', 600, 450, 700
FROM (SELECT id FROM hub.device WHERE id = ANY(%(ids)s::uuid[])) d CROSS JOIN generate_series(1, %(count)s) g
"""
_ROLLUPS = f"""
INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, reachable, state)
SELECT CASE WHEN k %% 2 = 0 THEN 'session' ELSE 'workvm' END,
  'e-' || d.id::text || '-' || k || '-' || floor(extract(epoch FROM b) / ({LIFE} * 300))::bigint, b, d.id, 20, 0.5,
  true, 'running'
FROM (SELECT id FROM hub.device WHERE id = ANY(%(ids)s::uuid[])) d
CROSS JOIN generate_series(0, {ENTITIES} - 1) k
CROSS JOIN generate_series(%(since)s::timestamptz, %(before)s::timestamptz - interval '5 minutes',
  interval '5 minutes') b
"""
_MARKS = f"""
INSERT INTO hub.fleet_work_mark (ts, marks)
SELECT %(boundary)s - k * interval '{LONGEST} seconds', 1 FROM generate_series(0, {MARKS} - 1) k
"""


def _checkpoint(migrated_db: HubDatabase) -> None:
    """Write the batch's pages back, so its WAL can go (the test server's `max_wal_size` stays as it is)."""
    with migrated_db.admin() as superuser:
        superuser.execute("CHECKPOINT")


def _count(owner: psycopg.Connection[Any], table: str) -> int:
    schema, name = table.split(".")
    found = owner.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(schema, name))).fetchone()
    assert found is not None
    return int(found[0])


def _estate(watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> list[str]:
    """The estate of the module docstring, written through the test's owner connection (no statement of the hub)."""
    now = watch.now()
    fine = floor_to(now, 300)
    backfill_before = floor_to(now - BACKFILL_AGO, LONGEST)
    scene = len(owner.execute("SELECT id FROM hub.device WHERE state <> 'removed'").fetchall())
    with owner.transaction():
        owner.execute(_DEVICES, {"device": watch.own.id, "count": DEVICES - scene})
    ids = [str(row[0]) for row in owner.execute("SELECT id FROM hub.device WHERE state <> 'removed'").fetchall()]
    assert len(ids) == DEVICES
    rollups_since = fine - timedelta(days=ROLLUP_DAYS)
    for start in range(0, len(ids), BATCH_DEVICES):
        part = ids[start : start + BATCH_DEVICES]
        with owner.transaction():
            owner.execute(_DEVICE_STEPS, {"now": now, "ids": part, "days": DAYS})
            owner.execute(_LOADS, {"end": now, "ids": part, "count": RECENT_HOURS * 240})
            owner.execute(_LOADS, {"end": backfill_before, "ids": part, "count": LONGEST // 15})
        _checkpoint(migrated_db)
        for day in range(ROLLUP_DAYS):
            since = rollups_since + timedelta(days=day)
            with owner.transaction():
                owner.execute(_ROLLUPS, {"ids": part, "since": since, "before": since + timedelta(days=1)})
        _checkpoint(migrated_db)
    with owner.transaction():
        owner.execute(_PLATFORM_STEPS, {"now": now, "devices": len(ids), "days": DAYS})
        # late work the rollup pass marked: the longest steps before the recent steps, backwards
        boundary = floor_to(fine - timedelta(hours=1), LONGEST) - timedelta(seconds=LONGEST)
        owner.execute(_MARKS, {"boundary": boundary})
        # the cursor as a pass five minutes before left it: the recent steps computed, the back-fill on its way, the
        # redo at the start of the current longest step
        owner.execute(
            "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = false,"
            " redo_before = %s",
            (fine, backfill_before, floor_to(fine, LONGEST)),
        )
    counted = {
        "hub.fleet_device_step": _count(owner, "hub.fleet_device_step"),
        "hub.fleet_platform_step": _count(owner, "hub.fleet_platform_step"),
        "hub.device_load": _count(owner, "hub.device_load"),
        "hub.metric_rollup": _count(owner, "hub.metric_rollup"),
    }
    print(f"\nestate: {DEVICES} devices, rows {counted}")
    # the scene's heartbeats stored a few measurements of their own beside the estate's
    assert counted["hub.fleet_device_step"] == DEVICES * STEP_ROWS
    assert counted["hub.fleet_platform_step"] == STEP_ROWS
    assert DEVICES * LOAD_ROWS <= counted["hub.device_load"] < DEVICES * LOAD_ROWS + 100
    assert DEVICES * ROLLUP_ROWS <= counted["hub.metric_rollup"] < DEVICES * ROLLUP_ROWS + 100
    quiet(
        migrated_db,
        "hub.device",
        "hub.fleet_device_step",
        "hub.fleet_platform_step",
        "hub.device_load",
        "hub.metric_rollup",
    )
    return ids


def _fill(owner: psycopg.Connection[Any], now: datetime) -> str:
    """The updates of migration `20261228174450_fleet_step_free` on the estate, in one transaction as the migrations
    run while the hub is stopped: their duration (no bound of a request) and the rows, which are bounded. The estate
    ends at the fixed clock of the suite, so the updates run with its time in the place of `now()`."""
    told = []
    with owner.transaction():
        for statement, copies in zip(fill_statements(), (1, DEVICES), strict=True):
            assert statement.count("now()") == 1
            at = statement.replace("now()", f"timestamptz '{now.isoformat()}'")
            began = time.perf_counter()
            count = owner.execute(at.encode()).rowcount
            told.append(f"{count} rows in {(time.perf_counter() - began) * 1000:.0f} ms")
            assert 1420 * copies < count <= 1440 * copies
    return ", ".join(told)


def _statements(owner: str) -> dict[str, tuple[int, float]]:
    found: dict[str, tuple[int, float]] = {}
    for item in timing.TIMINGS.snapshot().statements:
        if owner in item.owner:
            found[f"{item.shape.digest} {item.shape.text[:120]}"] = (item.count, item.largest)
    return found


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_fleet_series_and_their_pass_stay_within_the_maximum(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = admin(watch)
    ids = _estate(watch, owner, migrated_db)
    device = ids[len(ids) // 2]
    # one pass of the job over the estate, as the hub runs it outside every request: the recent steps, then one
    # back-fill step with its rollups
    began = time.perf_counter()
    with timing.attributed(JOB), watch.hub.pool.connection() as connection:
        found = fleet_steps.run(connection, watch.now())
    pass_seconds = time.perf_counter() - began
    assert min(found.fine, found.coarse, found.platform, found.backfilled, found.late, found.redone) > 0, found
    open_marks = owner.execute("SELECT count(*) FROM hub.fleet_work_mark WHERE done < marks").fetchone()
    assert open_marks == (MARKS - fleet_steps.LATE_WINDOWS,)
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
    statements = {name: _statements(name) for name in (*ROUTES, JOB)}
    for name, shapes in statements.items():
        assert shapes, name
        for shape, (count, largest) in sorted(shapes.items(), key=lambda item: -item[1][1]):
            print(f"{name} statement: {count} runs, slowest {largest * 1000:.1f} ms: {shape}")
    print(f"fleet steps pass: {found} in {pass_seconds * 1000:.0f} ms")
    print(f"fleet steps migration fill: platform and device steps {_fill(owner, watch.now())}")
    shown = ", ".join(f"{name} {seconds * 1000:.1f}" for name, seconds in slowest.items())
    worst = {name: max(largest for _, largest in shapes.values()) for name, shapes in statements.items()}
    job_summary(
        f"`monitoring/test_fleet_series_timing.py` ({len(ids)} devices, {DAYS} days of steps, {ROLLUP_DAYS} days of"
        f" rollups), slowest request in ms: {shown}; slowest statement in ms: "
        + ", ".join(f"{name} {seconds * 1000:.1f}" for name, seconds in worst.items())
    )
    assert (all(value < BOUND for value in slowest.values()), all(value < BOUND for value in worst.values())) == (
        True,
        True,
    ), (shown, worst)
