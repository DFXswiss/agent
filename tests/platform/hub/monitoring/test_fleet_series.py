"""U-HUB-fleet (the charts of the fleet, ADR-3035): the background pass stores the steps of every runner device and of
the platform (`agent_hub.platform.fleet_steps`), back-fills the history in bounded steps, leaves the central executor's
host out, and `GET /v1/platform/fleet/series` and `GET /v1/platform/fleet/{device}/series` serve them per range for
platform admins only, without aggregating in the request: the load weighted by CPU cores, a device without a figure
counted but never making the line null, an empty platform, gaps and steps not computed yet, every range."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

import agent_hub.db
from agent_hub.crypto.encoding import format_time
from agent_hub.db.migrate import run_migrate
from agent_hub.device.features import CENTRAL_HOST
from agent_hub.monitoring import capacity, rollup
from agent_hub.monitoring import jobs as monitoring_jobs
from agent_hub.monitoring.rollup import FLEET_MARK, RAW_RETENTION, ROLLUP_RETENTION, roll_up
from agent_hub.platform import fleet_series, fleet_steps
from agent_hub.platform.fleet_steps import LONGEST, ceil_to, floor_to
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.scheduler.load import use_pct
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch, insert_sample
from tests.platform.hub.monitoring.test_fleet import admin

ROUTE = "/v1/platform/fleet/series"


def measure(
    watch: Watch,
    device: str,
    at: datetime,
    cpu: int,
    memory: int,
    *,
    free: int | None,
    binding: str | None = None,
    disk: int | None = None,
) -> None:
    """One load measurement of `device` at `at` (`hub.device_load`); `free` None: one without a free figure."""
    shares = (None, None, None) if free is None else (1000 - cpu * 10, 1000 - memory * 10, disk)
    watch.desk.execute(
        "INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score, free_milli,"
        " free_binding, free_cpu_milli, free_memory_milli, free_disk_milli) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,"
        " %s, %s)",
        device,
        at,
        cpu,
        memory,
        max(cpu, memory),
        free,
        binding,
        *shares,
    )


def _cores(watch: Watch, device: str, count: int | None) -> None:
    """The CPU cores the device reports (`capacity.cpus`); None: it reports none."""
    if count is None:
        watch.desk.execute(
            "UPDATE hub.device SET capacity = coalesce(capacity, '{}'::jsonb) - 'cpus' WHERE id = %s", device
        )
    else:
        watch.desk.execute(
            "UPDATE hub.device SET capacity = jsonb_set(coalesce(capacity, '{}'::jsonb), '{cpus}', to_jsonb(%s::int))"
            " WHERE id = %s",
            count,
            device,
        )


def later(watch: Watch) -> datetime:
    """A pass's clock a day after the hub's, in the middle of a 300-s step: the measurements the scene's heartbeats
    stored (`Desk.online`) lie in no step the test reads."""
    return floor_to(watch.now() + timedelta(days=1), 300) + timedelta(seconds=150)


def work(watch: Watch, device: str, ts: datetime, cpu_ratio: float, samples: int = 20) -> None:
    """A 5-minute rollup of a session on `device` (the work the platform carried)."""
    watch.desk.execute(
        "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, reachable,"
        " state) VALUES ('session', %s, %s, %s, %s, %s, true, 'working')",
        f"session-{device}-{int(ts.timestamp())}",  # two devices made in one millisecond share their first digits
        ts,
        device,
        samples,
        cpu_ratio,
    )


def run(watch: Watch, now: datetime) -> fleet_steps.FleetPass:
    with watch.hub.pool.connection() as connection:
        return fleet_steps.run(connection, now)


def rows(watch: Watch, sql: str, *params: Any) -> list[tuple[Any, ...]]:
    with watch.hub.pool.connection() as connection:
        return [tuple(row) for row in connection.execute(sql, params).fetchall()]


def get(user: Any, path: str, **params: str) -> Any:
    return user.browser.get(path, params=params)


def answer(user: Any, path: str, range_id: str) -> dict[str, Any]:
    response = get(user, path, range=range_id)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_pass_sums_the_measurements_per_device_and_weights_the_platform_by_cores(watch: Watch) -> None:
    now = later(watch)
    step = floor_to(now, 300) - timedelta(seconds=300)  # the newest whole 300-s step
    own, shared = watch.own.id, watch.shared.id
    _cores(watch, own, 4)
    _cores(watch, shared, 12)
    # own: two measurements, both with a figure (load 80 and 60: averaged 70)
    measure(watch, own, step + timedelta(seconds=10), 50, 80, free=200, binding="memory", disk=700)
    measure(watch, own, step + timedelta(seconds=25), 30, 60, free=400, binding="memory", disk=900)
    # shared: one with a figure (load 10), one without (no disk figures): counted, never null
    measure(watch, shared, step + timedelta(seconds=40), 10, 5, free=900, binding="cpu", disk=950)
    measure(watch, shared, step + timedelta(seconds=55), 20, 5, free=None)
    work(watch, own, step, 2.0)
    work(watch, shared, step, 1.0)
    found = run(watch, now)
    assert found.fine >= 2
    assert found.platform >= 1
    device = rows(
        watch,
        "SELECT measurements, figures, cpu_use_sum, memory_use_sum, disk_use_milli_sum, use_milli_sum, cores"
        " FROM hub.fleet_device_step WHERE device_id = %s AND step = 300 AND ts = %s",
        own,
        step,
    )
    assert device == [(2, 2, 80, 140, 300 + 100, 800 + 600, 4)]
    platform = rows(
        watch,
        "SELECT devices, measured, cores, use_core_milli, core_seconds, free_pct FROM hub.fleet_platform_step"
        " WHERE step = 300 AND ts = %s",
        step,
    )
    devices, measured, weight, use_core_milli, core_seconds, _ = platform[0]
    assert (devices, measured, weight) == (2, 2, 16)
    # (700 x 4 + 100 x 12) / 16 = 250 thousandths: 25.0 %
    assert float(use_core_milli) / weight / 10 == pytest.approx(25.0)
    # 20 samples of 15 s cover the bucket: 300 s x (2.0 + 1.0) cores
    assert float(core_seconds) == pytest.approx(900.0)
    # every longer step that holds it, with the same sums
    longer = rows(
        watch,
        "SELECT step, measurements FROM hub.fleet_device_step WHERE device_id = %s AND step > 300 ORDER BY step",
        own,
    )
    assert longer == [(1800, 2), (7200, 2), (21600, 2)]
    point = fleet_series.platform_point(step, True, (step, *platform[0]))
    assert (point["load_pct"], point["free_pct"], point["core_hours"]) == (25.0, 75.0, 0.25)


@pytest.mark.parametrize("removed", [False, True], ids=["listed", "removed"])
def test_the_central_executor_counts_for_nothing(watch: Watch, removed: bool) -> None:
    now = later(watch)
    step = floor_to(now, 300) - timedelta(seconds=300)
    executor = watch.world.device("platform")
    watch.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", CENTRAL_HOST, executor.id
    )
    if removed:  # a host removed since: the pass sums the history of removed devices, never of this one
        watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", executor.id)
    _cores(watch, executor.id, 8)
    measure(watch, executor.id, step + timedelta(seconds=10), 90, 90, free=100, binding="cpu", disk=500)
    work(watch, executor.id, step, 6.0)
    run(watch, now)
    assert rows(watch, "SELECT count(*) FROM hub.fleet_device_step WHERE device_id = %s", executor.id) == [(0,)]
    assert rows(watch, "SELECT count(*) FROM hub.fleet_platform_step WHERE ts = %s", step) == [(0,)]
    reader = admin(watch)
    response = get(reader, f"/v1/platform/fleet/{executor.id}/series", range="1h")
    assert (response.status_code, response.json()["error"]) == (404, "not_found")


def test_the_registered_job_stores_the_steps_every_300_seconds(watch: Watch) -> None:
    """Review 2 of #3035: the job `monitoring.fleet_steps` is registered with the hub's jobs at the interval of a pass
    (`fleet_steps.PASS_SECONDS`, 300 s), and its own function, run with the real hub context on the hub clock, stores
    the steps of a device and of the platform."""
    (job,) = [job for job in concat_sequences(JOBS) if job.name == "monitoring.fleet_steps"]
    assert job in monitoring_jobs.JOBS
    assert (job.interval_seconds, fleet_steps.PASS_SECONDS, job.initial_delay_seconds) == (300.0, 300.0, 60.0)
    context = watch.hub.app.state.hub
    watch.hub.clock.advance(24 * 3600)  # a day on: the scene's own heartbeat measurements lie in no step read here
    now = context.clock()
    step = floor_to(now, 300) - timedelta(seconds=300)  # the newest whole 300-s step
    own = watch.own.id
    _cores(watch, own, 4)
    measure(watch, own, step + timedelta(seconds=10), 50, 80, free=200, binding="memory", disk=700)
    measure(watch, own, step + timedelta(seconds=25), 30, 60, free=400, binding="memory", disk=900)
    found = job.run(context)
    assert isinstance(found, fleet_steps.FleetPass)
    assert found.fine >= 1
    assert found.platform >= 1
    assert rows(
        watch,
        "SELECT measurements, figures, cores FROM hub.fleet_device_step"
        " WHERE device_id = %s AND step = 300 AND ts = %s",
        own,
        step,
    ) == [(2, 2, 4)]
    assert rows(watch, "SELECT count(*) FROM hub.fleet_platform_step WHERE step = 300 AND ts = %s", step) == [(1,)]
    assert rows(watch, "SELECT computed_through > %s FROM hub.fleet_step_cursor WHERE id = 1", step) == [(True,)]


def test_an_empty_platform_and_the_first_pass(watch: Watch) -> None:
    reader = admin(watch)
    before = answer(reader, ROUTE, "1h")
    assert before["computed_through"] is None
    assert len(before["points"]) == 12
    assert all(point == {**point, "computed": False, "load_pct": None, "devices": 0} for point in before["points"])
    # the scene's two devices reported their heartbeats' measurements a moment ago (`Desk.online`): taken out of the
    # platform for this test, it has no runner device with a measurement
    watch.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = ANY(%s::uuid[])",
        CENTRAL_HOST,
        [watch.own.id, watch.shared.id],
    )
    run(watch, watch.now())
    after = answer(reader, ROUTE, "1h")
    assert after["computed_through"] is not None
    computed = [point for point in after["points"] if point["computed"]]
    assert computed  # the steps of the first pass: computed, without a measurement
    assert all(
        (point["load_pct"], point["devices"], point["measured"], point["core_hours"]) == (None, 0, 0, None)
        for point in computed
    )
    # the newest step is not over yet: not computed
    assert after["points"][-1]["computed"] is False


def test_the_back_fill_goes_backwards_in_bounded_steps_and_stops(watch: Watch) -> None:
    now = floor_to(watch.now(), 300) + timedelta(seconds=150)
    own = watch.own.id
    _cores(watch, own, 4)
    old = floor_to(now, LONGEST) - timedelta(days=2) + timedelta(seconds=60)
    measure(watch, own, old, 40, 40, free=600, binding="cpu", disk=800)
    run(watch, now)
    cursor = rows(watch, "SELECT computed_through, backfill_before, backfill_done FROM hub.fleet_step_cursor")[0]
    first_before = cursor[1]
    assert cursor[0] == floor_to(now, 300)
    assert first_before is not None
    assert cursor[2] is False
    passes = 0
    while not rows(watch, "SELECT backfill_done FROM hub.fleet_step_cursor")[0][0]:
        run(watch, now)
        passes += 1
        assert passes < 20
    through, before, done = rows(
        watch, "SELECT computed_through, backfill_before, backfill_done FROM hub.fleet_step_cursor"
    )[0]
    # the bound: the longest step that holds the oldest measurement; one longest step per pass
    assert (before, done) == (floor_to(old, LONGEST), True)
    assert passes <= (first_before - before) / timedelta(seconds=LONGEST) + 1
    assert rows(
        watch,
        "SELECT measurements FROM hub.fleet_device_step WHERE device_id = %s AND step = 300 AND ts = %s",
        own,
        floor_to(old, 300),
    ) == [(1,)]
    # the back-fill stops at the rollups' retention, however old the oldest measurement
    with watch.hub.pool.connection() as connection:
        bound = fleet_steps.backfill_bound(connection, now + timedelta(days=200), [])
    assert bound == ceil_to(now + timedelta(days=200) - ROLLUP_RETENTION, LONGEST)
    assert through == floor_to(now, 300)


def test_after_a_standstill_the_pass_catches_up_in_bounded_steps(watch: Watch) -> None:
    now = floor_to(watch.now(), 300) + timedelta(seconds=150)
    run(watch, now)
    later = now + timedelta(hours=20)
    run(watch, later)
    through = rows(watch, "SELECT computed_through FROM hub.fleet_step_cursor")[0][0]
    assert through == floor_to(now, 300) + fleet_steps.CATCH_UP
    for _ in range(4):
        run(watch, later)
    assert rows(watch, "SELECT computed_through FROM hub.fleet_step_cursor")[0][0] == floor_to(later, 300)


@pytest.mark.parametrize(
    ("range_id", "points", "step"),
    [("1h", 12, 300), ("5h", 60, 300), ("24h", 288, 300), ("7d", 336, 1800), ("30d", 360, 7200), ("90d", 360, 21600)],
)
def test_every_range(watch: Watch, range_id: str, points: int, step: int) -> None:
    reader = admin(watch)
    run(watch, watch.now())
    for path in (ROUTE, f"/v1/platform/fleet/{watch.own.id}/series"):
        found = answer(reader, path, range_id)
        window = capacity.parse_window(range_id, watch.now())
        assert (found["range"], found["step"], len(found["points"])) == (range_id, step, points)
        assert (window.step, window.points) == (step, points)
        assert found["points"][0]["ts"] == found["from"]
        assert found["computed_through"] is not None


def test_the_device_series_with_gaps_and_without_a_figure(watch: Watch) -> None:
    now = watch.now()  # the route's window is the hub's: a device of its own, which no heartbeat measured
    end = floor_to(now, 300)
    own = watch.world.device("platform").id
    _cores(watch, own, None)  # no cores: its load counts for the device, not for the platform's weight
    measure(watch, own, end - timedelta(seconds=290), 40, 60, free=250, binding="disk", disk=250)
    measure(watch, own, end - timedelta(seconds=280), 50, 70, free=None)
    # a gap: nothing in the step before, then a measurement two steps before
    measure(watch, own, end - timedelta(seconds=890), 10, 20, free=800, binding="memory", disk=900)
    run(watch, now)
    reader = admin(watch)
    found = answer(reader, f"/v1/platform/fleet/{own}/series", "1h")
    assert found["device_id"] == own
    points = {point["ts"]: point for point in found["points"]}
    newest = points[format_time(end - timedelta(seconds=300))]
    assert newest == {
        "ts": newest["ts"],
        "computed": True,
        "measurements": 2,
        "figures": 1,
        "cpu_pct": 45.0,
        "memory_pct": 65.0,
        "disk_pct": 75.0,
        "load_pct": 75.0,
        # what each figure of the use leaves free (FLEET-FREE-CAPACITY)
        "free_pct": 25.0,
        "free_cpu_pct": 55.0,
        "free_memory_pct": 35.0,
        "free_disk_pct": 25.0,
    }
    gap = points[format_time(end - timedelta(seconds=600))]
    assert (gap["computed"], gap["measurements"], gap["cpu_pct"]) == (True, 0, None)
    free = ("free_pct", "free_cpu_pct", "free_memory_pct", "free_disk_pct")
    assert [gap[name] for name in free] == [None] * 4  # a gap is no free device
    # the device without cores is counted among the devices, not among the measured ones
    assert rows(
        watch,
        "SELECT cores, figures FROM hub.fleet_device_step WHERE device_id = %s AND step = 300 AND ts = %s",
        own,
        end - timedelta(seconds=300),
    ) == [(None, 1)]
    platform = {point["ts"]: point for point in answer(reader, ROUTE, "1h")["points"]}[newest["ts"]]
    assert platform["computed"] is True
    assert platform["devices"] >= 1
    assert platform["devices"] > platform["measured"]


def newest_free(watch: Watch, now: datetime) -> dict[str, Any] | None:
    with watch.hub.pool.connection() as connection:
        return fleet_series.newest_free(connection, now)


def test_the_free_capacity_now_is_the_newest_computed_step_of_the_series(watch: Watch) -> None:
    """FLEET-FREE-CAPACITY: `free` of the fleet's answer is the last computed 300-s point of the platform's series: 100
    less the load weighted by the cores, with the devices behind it."""
    now = later(watch)
    assert newest_free(watch, now) is None  # no pass yet: nothing is known, never 0 or 100
    step = floor_to(now, 300) - timedelta(seconds=300)
    own, shared = watch.own.id, watch.shared.id
    _cores(watch, own, 4)
    _cores(watch, shared, 12)
    measure(watch, own, step + timedelta(seconds=10), 50, 80, free=200, binding="memory", disk=700)
    measure(watch, shared, step + timedelta(seconds=40), 10, 5, free=895, binding="cpu", disk=950)
    run(watch, now)
    # (80 x 4 + 11 x 12) / 16 = 28.25 % in use
    found = newest_free(watch, now)
    assert found == {"pct": 71.7, "ts": format_time(step), "devices": 2, "measured": 2, "cores": 16}
    with watch.hub.pool.connection() as connection:
        series = fleet_series.platform_series(connection, "1h", capacity.parse_window("1h", now))
    (point,) = [point for point in series["points"] if point["ts"] == format_time(step)]
    assert (point["free_pct"], point["load_pct"]) == (71.7, 28.3)  # a half of the use is rounded up
    assert [item["computed"] for item in series["points"]][-2:] == [True, False]  # the newest computed one
    # so it equals the last computed point in every range with 300-s steps, the page's default 24h among them; a longer
    # range averages longer steps and is no part of the statement (Review 1 of #3811, point 2)
    short = [range_id for range_id, (_, length) in capacity.RANGES.items() if length == 300]
    assert short == ["1h", "5h", "24h"]
    for range_id in short:
        with watch.hub.pool.connection() as connection:
            series = fleet_series.platform_series(connection, range_id, capacity.parse_window(range_id, now))
        last = [point for point in series["points"] if point["computed"]][-1]
        assert {"pct": last["free_pct"], **{name: last[name] for name in found if name != "pct"}} == found
    # as long as the pass may be late, and no longer: an old figure is never shown as the capacity now
    end = step + timedelta(seconds=300)
    assert newest_free(watch, end + fleet_series.FREE_CURRENT) == found
    assert newest_free(watch, end + fleet_series.FREE_CURRENT + timedelta(seconds=1)) is None


def test_without_a_measurement_the_free_capacity_has_no_figure(watch: Watch) -> None:
    """A computed step no device was measured in has no figure; one whose only device reports no cores neither, and
    names the device."""
    now = later(watch)
    step = floor_to(now, 300) - timedelta(seconds=300)
    run(watch, now)
    assert newest_free(watch, now) == {"pct": None, "ts": format_time(step), "devices": 0, "measured": 0, "cores": 0}
    _cores(watch, watch.own.id, None)
    measure(watch, watch.own.id, step + timedelta(seconds=10), 50, 80, free=200, binding="memory", disk=700)
    run(watch, now)
    assert newest_free(watch, now) == {"pct": None, "ts": format_time(step), "devices": 1, "measured": 0, "cores": 0}


FREE_PLATFORM = "SELECT free_pct FROM hub.fleet_platform_step WHERE step = %s AND ts = %s"
FREE_DEVICE = (
    "SELECT free_pct, free_cpu_pct, free_memory_pct, free_disk_pct FROM hub.fleet_device_step"
    " WHERE device_id = %s AND step = %s AND ts = %s"
)


@pytest.mark.parametrize(
    ("cores", "use_core_milli", "free"),
    [(16, 0, 100.0), (16, 4520, 71.7), (8, 8000, 0.0), (8, 9000, 0.0), (0, 0, None)],
    ids=["idle", "half-up", "full", "over", "no-cores"],
)
def test_a_platform_step_holds_what_is_free_whoever_writes_it(
    watch: Watch, cores: int, use_core_milli: int, free: float | None
) -> None:
    """KONZEPT E-101: the free percentage lies in the row as the page shows it. The insert and the overwrite are those
    of the release before, which knows no such column (a rollout); together with the figure of the use it is 100."""
    step = floor_to(watch.now(), 300)
    write = (
        "INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)"
        " VALUES (300, %s, 2, 2, %s, %s, NULL) ON CONFLICT (step, ts) DO UPDATE SET cores = EXCLUDED.cores,"
        " use_core_milli = EXCLUDED.use_core_milli"
    )
    watch.desk.execute(write, step, cores, use_core_milli)
    assert rows(watch, FREE_PLATFORM, 300, step) == [(free,)]
    watch.desk.execute(write, step, 4, 1000)
    assert rows(watch, FREE_PLATFORM, 300, step) == [(75.0,)]
    watch.desk.execute(write, step, cores, use_core_milli)
    assert rows(watch, FREE_PLATFORM, 300, step) == [(free,)]
    used = fleet_series.pct(use_core_milli, cores, 10)
    assert (used is None) is (free is None)
    assert used is None or free is None or used + free == pytest.approx(100)


def test_a_device_step_holds_what_is_free_whoever_writes_it(watch: Watch) -> None:
    """KONZEPT E-101: the same for the four figures of a device; without a free figure in the step the load and the disk
    have none."""
    step = floor_to(watch.now(), 300)
    write = (
        "INSERT INTO hub.fleet_device_step (device_id, step, ts, measurements, figures, cpu_use_sum, memory_use_sum,"
        " disk_use_milli_sum, use_milli_sum, cores) VALUES (%s, 300, %s, 4, %s, 101, 250, %s, %s, 8)"
        " ON CONFLICT (device_id, step, ts) DO UPDATE SET figures = EXCLUDED.figures,"
        " disk_use_milli_sum = EXCLUDED.disk_use_milli_sum, use_milli_sum = EXCLUDED.use_milli_sum"
    )
    # 101 / 4 = 25.25 and 250 / 4 = 62.5 in use; 100 / 3 thousandths of the disk and 1850 / 3 of the load
    watch.desk.execute(write, watch.own.id, step, 3, 100, 1850)
    assert rows(watch, FREE_DEVICE, watch.own.id, 300, step) == [(38.3, 74.7, 37.5, 96.7)]
    watch.desk.execute(write, watch.own.id, step, 0, 0, 0)
    assert rows(watch, FREE_DEVICE, watch.own.id, 300, step) == [(None, 74.7, 37.5, None)]


def test_a_request_serves_the_stored_free_figures(watch: Watch, migrated_db: HubDatabase) -> None:
    """KONZEPT E-101: both routes and the figure of the overview read the stored columns and compute none. Figures that
    fit no sum of their rows (written past the triggers) are served as they stand."""
    now = watch.now()
    end = floor_to(now, 300)
    own = watch.world.device("platform").id
    _cores(watch, own, 4)
    measure(watch, own, end - timedelta(seconds=290), 40, 60, free=250, binding="disk", disk=250)
    run(watch, now)
    step = end - timedelta(seconds=300)
    with migrated_db.admin() as connection, connection.transaction():
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute("UPDATE hub.fleet_platform_step SET free_pct = 12.3")
        connection.execute(
            "UPDATE hub.fleet_device_step SET free_pct = 1.1, free_cpu_pct = 2.2, free_memory_pct = 3.3,"
            " free_disk_pct = 4.4"
        )
    reader = admin(watch)
    platform = {point["ts"]: point for point in answer(reader, ROUTE, "1h")["points"]}[format_time(step)]
    assert platform["free_pct"] == 12.3
    device = {point["ts"]: point for point in answer(reader, f"/v1/platform/fleet/{own}/series", "1h")["points"]}
    names = ("free_pct", "free_cpu_pct", "free_memory_pct", "free_disk_pct")
    assert [device[format_time(step)][name] for name in names] == [1.1, 2.2, 3.3, 4.4]
    found = newest_free(watch, now)
    assert found is not None
    assert found["pct"] == 12.3


def test_the_redo_gives_the_steps_stored_before_their_free_figures(watch: Watch, migrated_db: HubDatabase) -> None:
    """Migration `20261228174450_fleet_step_free` asks the pass for a redo, which gives the stored steps its own update
    left out their free figures, of both tables and every length (here none was filled)."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=3, seconds=150)
    own = watch.own.id
    _cores(watch, own, 4)
    old = floor_to(now, LONGEST) - timedelta(seconds=2 * LONGEST) + timedelta(seconds=60)
    measure(watch, own, old, 40, 61, free=399, binding="memory", disk=700)
    while not rows(watch, "SELECT backfill_done FROM hub.fleet_step_cursor")[0][0]:
        run(watch, now)
    with migrated_db.admin() as connection, connection.transaction():  # as the release before stored them
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute("UPDATE hub.fleet_platform_step SET free_pct = NULL")
        connection.execute(
            "UPDATE hub.fleet_device_step SET free_pct = NULL, free_cpu_pct = NULL, free_memory_pct = NULL,"
            " free_disk_pct = NULL"
        )
    with watch.hub.pool.connection() as connection:
        window = capacity.parse_window("24h", now)
        points = fleet_series.device_series(connection, UUID(own), "24h", window)["points"]
    (point,) = [point for point in points if point["ts"] == format_time(floor_to(old, 300))]
    assert (point["computed"], point["load_pct"], point["free_pct"]) == (True, 61.0, None)
    watch.desk.execute(redo_statement(FREE_MIGRATION))
    passes = 0
    while rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor")[0][0] is not None:
        run(watch, now)
        passes += 1
        assert passes <= 4
    for length in fleet_steps.STEPS:
        ts = floor_to(old, length)
        assert rows(watch, FREE_DEVICE, own, length, ts) == [(39.0, 60.0, 39.0, 70.0)], length
        assert rows(watch, FREE_PLATFORM, length, ts) == [(39.0,)], length


def test_the_migration_fills_every_stored_step_a_range_can_show(hub_db: HubDatabase, tmp_path: Path) -> None:
    """Review 1 of #3854, point 2: on a database with 92 days of steps of the release before, migration
    `20261228174450_fleet_step_free` leaves no gap in any range of either chart; a step no range shows waits for the
    redo. Nothing else in a row changes, and a second run changes nothing. The migration counts its days in the time
    zone of the database, which `run_migrate` leaves as it is, so the clock of this one was set back 45 days ago."""
    now = datetime.now(UTC)
    # a POSIX zone, UTC now and 6 hours ahead before: the change moves the bound of the 90 days by one longest step
    summer, winter = (min(int((now - timedelta(days=days)).strftime("%j")), 365) for days in (180, 45))
    with hub_db.admin() as admin_connection:
        admin_connection.execute(
            f"ALTER DATABASE \"{hub_db.name}\" SET TimeZone = 'STD0DST-6,J{summer},J{winter}'"  # for new connections
        )
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < FREE_MIGRATION.name]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    device = UUID("01930014-0000-7000-8000-0000000000aa")
    fine = floor_to(now, 300)
    grid = (
        " FROM (VALUES (300), (1800), (7200), (21600)) l(step) CROSS JOIN LATERAL (SELECT to_timestamp("
        "floor(extract(epoch FROM %(now)s::timestamptz) / l.step) * l.step - k * l.step) AS ts"
        " FROM generate_series(0, 92 * 86400 / l.step) k) g WHERE g.ts < %(fine)s"
    )  # with the running step of the longer lengths, which holds what is computed of it
    kept = {
        "fleet_platform_step": "step, ts, devices, measured, cores, use_core_milli, core_seconds",
        "fleet_device_step": "device_id, step, ts, measurements, figures, cpu_use_sum, memory_use_sum,"
        " disk_use_milli_sum, use_milli_sum, cores",
    }
    platform, own = (f"SELECT {names} FROM hub.{table} ORDER BY step, ts" for table, names in kept.items())
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            f"INSERT INTO hub.fleet_platform_step ({kept['fleet_platform_step']})"
            f" SELECT l.step, g.ts, 1, 1, 16, 4520, 7{grid}",
            {"now": now, "fine": fine},
        )
        writer.execute(
            f"INSERT INTO hub.fleet_device_step ({kept['fleet_device_step']})"
            f" SELECT %(device)s::uuid, l.step, g.ts, 4, 3, 101, 250, 100, 1850, 8{grid}",
            {"now": now, "fine": fine, "device": device},
        )
        writer.execute(
            "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s",
            (fine, floor_to(now - timedelta(days=92), LONGEST)),
        )
        before = [writer.execute(sql).fetchall() for sql in (platform, own)]
    shutil.copy(FREE_MIGRATION, previous / FREE_MIGRATION.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files) + 1}", 0)
    free = "SELECT free_pct, free_cpu_pct, free_memory_pct, free_disk_pct FROM hub.fleet_device_step"
    with hub_db.connect(hub_db.writer_role, autocommit=True) as reader:
        assert [reader.execute(sql).fetchall() for sql in (platform, own)] == before
        for range_id, (length, step) in capacity.RANGES.items():
            window = capacity.parse_window(range_id, now)
            points = [p for p in fleet_series.platform_series(reader, range_id, window)["points"] if p["computed"]]
            assert len(points) >= length // step - 1, range_id
            assert {(p["load_pct"], p["free_pct"]) for p in points} == {(28.3, 71.7)}, range_id
            shown = reader.execute(
                f"{free} WHERE step = %s AND ts >= %s AND ts < %s", (step, window.start, window.end)
            ).fetchall()
            assert len(shown) == len(points), range_id
            assert set(shown) == {(38.3, 74.7, 37.5, 96.7)}, range_id
        # the bound of the fill, by the migration's own arithmetic: what lies before it is left to the redo
        with hub_db.admin() as server:
            bounds: dict[int, datetime] = {
                step: server.execute(
                    "SELECT %s::timestamptz - %s::interval - interval '6 hours'", (now, length)
                ).fetchall()[0][0]
                for step, length in ((300, "24 hours"), (1800, "7 days"), (7200, "30 days"), (21600, "90 days"))
            }
        assert bounds[7200] == now - timedelta(days=30, hours=6)
        assert bounds[21600] == now - timedelta(days=90, hours=12)  # the clock change lies in these days
        spare = timedelta(minutes=5)  # the migration ran a little after `now`
        for step, bound in bounds.items():
            left = reader.execute(f"{free} WHERE step = %s AND ts < %s", (step, bound - spare)).fetchall()
            assert set(left) == {(None, None, None, None)}, step
            filled = reader.execute(f"{free} WHERE step = %s AND ts >= %s", (step, bound + spare)).fetchall()
            assert set(filled) == {(38.3, 74.7, 37.5, 96.7)}, step
        assert reader.execute("SELECT redo_before FROM hub.fleet_step_cursor").fetchone() == (fine,)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"unchanged {len(files) + 1}", 0)


def test_only_platform_admins_read_the_series(watch: Watch) -> None:
    for path in (ROUTE, f"/v1/platform/fleet/{watch.own.id}/series"):
        response = get(watch.admin, path, range="1h")  # an org admin is no platform admin
        assert (response.status_code, response.json()["error"]) == (403, "forbidden")
        assert watch.hub.anon.get(path, params={"range": "1h"}).status_code == 401
    reader = admin(watch)
    for path in (ROUTE, f"/v1/platform/fleet/{watch.own.id}/series"):
        for bad in ({}, {"range": "2h"}):
            response = reader.browser.get(path, params=bad, extensions={"contract": False})  # invalid on purpose
            assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    removed = watch.world.device().id
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", removed)
    for device in (removed, "0193002d-0000-7000-8000-000000000042"):
        response = get(reader, f"/v1/platform/fleet/{device}/series", range="1h")
        assert (response.status_code, response.json()["error"]) == (404, "not_found")
    answer(reader, ROUTE, "1h")
    answer(reader, f"/v1/platform/fleet/{watch.own.id}/series", "24h")
    watch.hub.flush_read_log()
    actions = {
        row[0]
        for row in rows(
            watch,
            "SELECT action FROM hub.audit WHERE actor_id = %s AND action LIKE 'read.platform.fleet_%%'",
            reader.id,
        )
    }
    assert actions == {"read.platform.fleet_series", "read.platform.fleet_device_series"}


def test_the_chart_rounds_each_measurement_as_the_table_does(watch: Watch) -> None:
    """Review 2 of #3035, point 5: a measurement with the free figure 399 thousandths is 61 % in the device table
    (`use_pct`, rounded up) and 61 % in the chart's step, not 60.1 %; a step averages the rounded figures precisely."""
    now = watch.now()
    end = floor_to(now, 300)
    own = watch.world.device("platform").id
    _cores(watch, own, 4)
    measure(watch, own, end - timedelta(seconds=290), 40, 61, free=399, binding="memory", disk=700)
    measure(watch, own, end - timedelta(seconds=280), 40, 61, free=399, binding="memory", disk=700)
    # the step before: 61 and 60 averaged precisely
    measure(watch, own, end - timedelta(seconds=590), 40, 61, free=399, binding="memory", disk=700)
    measure(watch, own, end - timedelta(seconds=580), 40, 60, free=400, binding="memory", disk=700)
    run(watch, now)
    assert use_pct(399) == 61
    assert rows(
        watch,
        "SELECT use_milli_sum FROM hub.fleet_device_step WHERE device_id = %s AND step = 300 AND ts = %s",
        own,
        end - timedelta(seconds=300),
    ) == [(1220,)]
    reader = admin(watch)
    points = {point["ts"]: point for point in answer(reader, f"/v1/platform/fleet/{own}/series", "1h")["points"]}
    assert points[format_time(end - timedelta(seconds=300))]["load_pct"] == 61.0
    assert points[format_time(end - timedelta(seconds=600))]["load_pct"] == 60.5
    # the device's weight in the platform's step: 61 % of its 4 cores
    weighted = rows(
        watch,
        "SELECT use_core_milli FROM hub.fleet_device_step s JOIN hub.fleet_platform_step p USING (step, ts)"
        " WHERE s.device_id = %s AND s.step = 300 AND s.ts = %s",
        own,
        end - timedelta(seconds=300),
    )
    assert weighted[0][0] >= 610 * 4


MIGRATIONS = Path(agent_hub.db.__file__).parent / "migrations"
REDO_MIGRATION = MIGRATIONS / "20261227221157_fleet_step_late_and_redo.sql"
FREE_MIGRATION = MIGRATIONS / "20261228174450_fleet_step_free.sql"


def fill_statements() -> list[str]:
    """The updates of migration `20261228174450_fleet_step_free` that fill the stored steps, read from its file."""
    found = [part[part.index("UPDATE ") :] for part in FREE_MIGRATION.read_text().split(";") if "SET step = s" in part]
    assert len(found) == 2
    return found


def redo_statement(migration: Path = REDO_MIGRATION) -> str:
    """The statement of `migration` that sets `redo_before`, read from the file the hub applies (Review 2 of #3523,
    point 6): no copy of it in the test."""
    lines = migration.read_text().splitlines()
    (statement,) = [line for line in lines if line.startswith("UPDATE hub.fleet_step_cursor ")]
    return statement.rstrip(";")


def test_the_migration_leaves_an_empty_cursor_without_a_redo(watch: Watch) -> None:
    """Point 6: the migration's statement on a hub whose pass never ran (`computed_through` NULL) sets no redo, and the
    first pass then computes without one."""
    assert rows(watch, "SELECT computed_through, redo_before FROM hub.fleet_step_cursor") == [(None, None)]
    watch.desk.execute(redo_statement())
    assert rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor") == [(None,)]
    assert run(watch, watch.now()).redone == 0
    assert rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor") == [(None,)]


def test_the_redo_recomputes_the_stored_steps_backwards_and_stops(watch: Watch) -> None:
    """Point 5: migration `20261227221157_fleet_step_late_and_redo` sets `redo_before` to `computed_through`; the pass
    then recomputes one longest step per pass backwards down to `backfill_before` and replaces a step stored with the
    unrounded figure, without deleting a row and without a step becoming uncomputed meanwhile."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=3, seconds=150)
    own = watch.own.id
    _cores(watch, own, 4)
    old = floor_to(now, LONGEST) - timedelta(seconds=2 * LONGEST) + timedelta(seconds=60)
    measure(watch, own, old, 40, 61, free=399, binding="memory", disk=700)
    while not rows(watch, "SELECT backfill_done FROM hub.fleet_step_cursor")[0][0]:
        run(watch, now)
    step = floor_to(old, 300)
    stored = "SELECT use_milli_sum FROM hub.fleet_device_step WHERE device_id = %s AND step = %s AND ts = %s"
    assert rows(watch, stored, own, 300, step) == [(610,)]
    # as the release before stored it: 1000 - 399, unrounded, in the 300-s step and every longer one
    watch.desk.execute("UPDATE hub.fleet_device_step SET use_milli_sum = 601 WHERE device_id = %s", own)
    watch.desk.execute(redo_statement())  # the migration's own statement, on the filled cursor
    through, before = rows(watch, "SELECT computed_through, backfill_before FROM hub.fleet_step_cursor")[0]
    assert rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor")[0][0] == through
    total = rows(watch, "SELECT count(*) FROM hub.fleet_device_step")[0][0]
    passes = redone = 0
    while rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor")[0][0] is not None:
        redone += run(watch, now).redone
        assert rows(watch, "SELECT backfill_before FROM hub.fleet_step_cursor")[0][0] == before
        passes += 1
        assert passes <= (through - before) / timedelta(seconds=LONGEST) + 1
    assert redone > 0
    for length in fleet_steps.STEPS:
        assert rows(watch, stored, own, length, floor_to(step, length)) == [(610,)], length
    assert rows(watch, "SELECT count(*) FROM hub.fleet_device_step")[0][0] >= total
    assert run(watch, now).redone == 0


def test_the_redo_keeps_the_stored_work_across_the_rollups_retention(watch: Watch) -> None:
    """Review 2 of #3523, point 1: the cursor is filled back past the rollups' retention. Of three stored longest steps
    the rollups are gone completely (before the edge), in part (the edge falls in it) or all there (after it); the redo
    rounds the load figure of each and leaves its stored work and its cores exactly as they are. A recomputation with
    the work (back-fill, late work) keeps the work of the two steps the rollups no longer cover and takes it only from
    the step they cover."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=3, seconds=150)
    edge = now - ROLLUP_RETENTION  # three hours and 150 s into the step `part`
    gone, part = floor_to(edge, LONGEST) - timedelta(seconds=LONGEST), floor_to(edge, LONGEST)
    kept = part + timedelta(seconds=LONGEST)
    assert fleet_steps.work_kept(now) <= kept
    own = watch.own.id
    _cores(watch, own, 4)
    for start in (gone, part, kept):
        at = start + timedelta(seconds=LONGEST - 240)  # in the last 300-s step, after the edge in `part`
        measure(watch, own, at, 40, 61, free=399, binding="memory", disk=700)
        for length in fleet_steps.STEPS:  # as the release before stored them: unrounded, with the work of then
            ts = floor_to(at, length)
            watch.desk.execute(
                "INSERT INTO hub.fleet_device_step (device_id, step, ts, measurements, figures, cpu_use_sum,"
                " memory_use_sum, disk_use_milli_sum, use_milli_sum, cores) VALUES (%s, %s, %s, 1, 1, 40, 61, 300,"
                " 601, 4)",
                own,
                length,
                ts,
            )
            watch.desk.execute(
                "INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)"
                " VALUES (%s, %s, 1, 1, 4, 2404, 900)",
                length,
                ts,
            )
    # what is left of the rollups: none of `gone`, only the part of `part` after the edge, all of `kept`
    for start in (part, kept):
        work(watch, own, start + timedelta(seconds=LONGEST - 300), 1.0)
    _cores(watch, own, 8)  # the device reports other cores today: the stored steps keep theirs
    through = floor_to(now, 300)
    watch.desk.execute(
        "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = true,"
        " redo_before = %s WHERE id = 1",
        through,
        gone,
        kept + timedelta(seconds=LONGEST),
    )
    passes = 0
    while rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor")[0][0] is not None:
        run(watch, now)
        passes += 1
        assert passes <= 3
    stored = (
        "SELECT use_core_milli::float8, cores, core_seconds::float8 FROM hub.fleet_platform_step WHERE step = %s"
        " AND ts = %s"
    )
    for start in (gone, part, kept):
        at = start + timedelta(seconds=LONGEST - 240)
        for length in fleet_steps.STEPS:
            # the load figure rounded up per measurement (61 %) at the cores of then; the work as stored
            assert rows(watch, stored, length, floor_to(at, length)) == [(2440.0, 4, 900.0)], (start, length)
    # a recomputation with the work, as the back-fill and the late work make it, over the three steps
    with watch.hub.pool.connection() as connection, connection.transaction():
        fleet_steps.compute(connection, now, gone, kept + timedelta(seconds=LONGEST), [])
    work_of = "SELECT core_seconds::float8 FROM hub.fleet_platform_step WHERE step = %s AND ts = %s"
    assert rows(watch, work_of, LONGEST, gone) == [(900.0,)]
    assert rows(watch, work_of, LONGEST, part) == [(900.0,)]
    assert rows(watch, work_of, LONGEST, kept) == [(300.0,)]  # 20 samples of 15 s at 1.0 core: all its rollups
    # the 300-s step of `part` after the edge is covered by its rollup in full
    assert rows(watch, work_of, 300, part + timedelta(seconds=LONGEST - 300)) == [(300.0,)]


OPEN = "SELECT ts, marks, done FROM hub.fleet_work_mark WHERE done < marks ORDER BY ts"


def _marks(*steps: datetime) -> dict[str, Any]:
    """The parameters of `rollup.FLEET_MARK` for `steps` alone, as a pass that follows a pass that marked."""
    return {"steps": sorted(steps), "first": None, "before": None, "step": LONGEST}


def _mark(watch: Watch, *steps: datetime) -> None:
    """Mark `steps` as the rollup pass does (`rollup.FLEET_MARK`), committed."""
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(FLEET_MARK, _marks(*steps))


def test_a_pass_takes_at_most_eight_open_marks(watch: Watch) -> None:
    """Review 2 of #3523, point 4: of more than `LATE_WINDOWS` open marks a pass takes eight, the newest first, and
    leaves the rest open for the next pass; no mark is deleted."""
    assert fleet_steps.LATE_WINDOWS == 8
    now = watch.now()
    newest = floor_to(now, LONGEST) - timedelta(seconds=2 * LONGEST)
    steps = [newest - timedelta(seconds=LONGEST * index) for index in range(11)]
    _mark(watch, *steps)
    run(watch, now)
    assert rows(watch, OPEN) == [(ts, 1, 0) for ts in sorted(steps)[:3]]
    run(watch, now)
    assert rows(watch, OPEN) == []
    assert rows(watch, "SELECT count(*) FROM hub.fleet_work_mark WHERE done = marks") == [(11,)]


def test_late_work_beyond_the_raw_retention_reaches_its_steps_through_the_marks(watch: Watch) -> None:
    """Review 2 of #3523, point 3: a session's and a work VM's samples older than the raw retention arrive late, on both
    sides of a six-hour boundary, after the pass computed their steps. The rollup pass takes them in and prunes them in
    the same transaction; its marks bring their work to the platform steps of every length on both sides."""
    now = watch.now()
    boundary = floor_to(now - timedelta(hours=8), LONGEST)
    own = watch.own.id
    _cores(watch, own, 4)
    # the oldest measurement: the back-fill covers both longest steps around the boundary
    measure(watch, own, boundary - timedelta(seconds=LONGEST - 60), 40, 40, free=600, binding="cpu", disk=800)
    while not rows(watch, "SELECT backfill_done FROM hub.fleet_step_cursor")[0][0]:
        run(watch, now)
    before, through = rows(watch, "SELECT backfill_before, computed_through FROM hub.fleet_step_cursor")[0]
    assert before <= boundary - timedelta(seconds=LONGEST)
    assert boundary + timedelta(seconds=LONGEST) <= floor_to(through - fleet_steps.RECENT, LONGEST)
    buckets = (boundary - timedelta(seconds=600), boundary + timedelta(seconds=300))
    assert max(buckets) < now - RAW_RETENTION
    work_of = "SELECT core_seconds::float8 FROM hub.fleet_platform_step WHERE step = %s AND ts = %s"
    for bucket in buckets:
        assert rows(watch, work_of, 300, bucket) in ([], [(None,)])
    _, session = watch.session(watch.own, watch.mine.default_wg)
    workvm = "wvm-0a1b2c3d"
    for bucket in buckets:
        for index in range(2):
            at = bucket + timedelta(seconds=15 * index)
            insert_sample(watch.hub, "session", session, at, own, cpu_ratio=2.0)
            insert_sample(watch.hub, "workvm", workvm, at, own, session_id=session, cpu_ratio=1.0)
    with watch.hub.pool.connection() as connection:
        rolled = roll_up(connection, now)
    assert rolled.fleet_marks == 2
    # taken in and pruned by the same pass: no raw sample is left to find them by
    assert rows(
        watch, "SELECT count(*) FROM hub.metric_sample WHERE entity_id = ANY(%s::text[])", [session, workvm]
    ) == [(0,)]
    assert rows(watch, OPEN) == [(boundary - timedelta(seconds=LONGEST), 1, 0), (boundary, 1, 0)]
    found = run(watch, now)
    assert found.late > 0
    # in each bucket 2 samples of 15 s, at 2.0 cores of the session and 1.0 core of the work VM: 90 core-seconds
    for bucket in buckets:
        for length in fleet_steps.STEPS:
            work = rows(watch, work_of, length, floor_to(bucket, length))
            assert len(work) == 1, (bucket, length, work)
            assert work[0][0] == pytest.approx(90.0), (bucket, length, work)
    assert rows(watch, OPEN) == []
    assert run(watch, now).late == 0  # taken in once


def test_a_mark_set_again_during_a_pass_stays_open(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 3: the rollup pass marks a step again while the pass of the steps computes it; the pass takes in only the
    mark it read, so the step stays open and the next pass recomputes it."""
    now = watch.now()
    step = floor_to(now, LONGEST) - timedelta(seconds=2 * LONGEST)
    _mark(watch, step)
    late = fleet_steps.late

    def marked_again(*args: Any, **named: Any) -> int:
        # a rollup pass commits a new mark of the step after this pass read the marks (`owner`: its own connection)
        owner.execute(FLEET_MARK, _marks(step))
        return late(*args, **named)

    monkeypatch.setattr(fleet_steps, "late", marked_again)
    run(watch, now)
    assert rows(watch, OPEN) == [(step, 2, 1)]
    monkeypatch.setattr(fleet_steps, "late", late)
    run(watch, now)
    assert rows(watch, OPEN) == []
    assert rows(watch, "SELECT marks, done FROM hub.fleet_work_mark WHERE ts = %s", step) == [(2, 2)]


def test_a_failed_pass_leaves_the_marks_as_they_were(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 3: the marks belong to the transaction of each pass. A rollup pass that fails after it marked leaves no
    mark (and no rollup); a pass of the steps that fails after it took the marks in leaves them open."""
    now = watch.now()
    bucket = floor_to(now, LONGEST) - timedelta(seconds=LONGEST - 300)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    insert_sample(watch.hub, "session", session, bucket, watch.own.id, cpu_ratio=1.0)

    mark = rollup.mark_fleet_steps

    def marked_then_fails(*args: Any) -> int:
        assert mark(*args) == 1  # the pass marked, last, and fails before it commits
        raise RuntimeError("the pass fails")

    monkeypatch.setattr(rollup, "mark_fleet_steps", marked_then_fails)
    with pytest.raises(RuntimeError), watch.hub.pool.connection() as connection:
        roll_up(connection, now)
    assert rows(watch, "SELECT count(*) FROM hub.fleet_work_mark") == [(0,)]
    assert rows(watch, "SELECT count(*) FROM hub.metric_rollup WHERE entity_id = %s", session) == [(0,)]
    monkeypatch.undo()
    with watch.hub.pool.connection() as connection:
        assert roll_up(connection, now).fleet_marks == 1
    assert rows(watch, OPEN) == [(floor_to(bucket, LONGEST), 1, 0)]
    take_marks = fleet_steps.take_marks

    def taken_then_fails(*args: Any) -> None:
        take_marks(*args)  # the marks are taken in, right before the cursor would move
        raise RuntimeError("the pass fails")

    monkeypatch.setattr(fleet_steps, "take_marks", taken_then_fails)
    with pytest.raises(RuntimeError):
        run(watch, now)
    assert rows(watch, OPEN) == [(floor_to(bucket, LONGEST), 1, 0)]
    monkeypatch.undo()
    run(watch, now)
    assert rows(watch, OPEN) == []


WORK_OF = "SELECT core_seconds::float8 FROM hub.fleet_platform_step WHERE step = %s AND ts = %s"


def _quiet(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """No raw sample of the scene left, and the rollup's cursor as a pass of this release leaves it: the marks a test
    counts are its own."""
    owner.execute("DELETE FROM hub.metric_sample")
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET fleet_marked_through = received_through WHERE id = 1")


def _new(watch: Watch, now: datetime) -> int:
    """A rollup pass of this release; the rows it marked."""
    with watch.hub.pool.connection() as connection:
        return roll_up(connection, now).fleet_marks


def _old(watch: Watch, now: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rollup pass of the release before the marks, during a rolling update: it rolls up, prunes and moves the cursor
    as this release does, but marks nothing and leaves `fleet_marked_through` as it is."""

    def unmarked(*_: Any) -> int:
        return 0

    with monkeypatch.context() as patch:
        patch.setattr(rollup, "mark_fleet_steps", unmarked)
        _new(watch, now)


def _retention(now: datetime) -> list[datetime]:
    """Every longest step of the rollups' retention but the one that holds `now`: what a pass after a writer without
    marks marks."""
    first, current = floor_to(now - ROLLUP_RETENTION, LONGEST), floor_to(now, LONGEST)
    count = int((current - first).total_seconds()) // LONGEST
    return [first + timedelta(seconds=LONGEST * index) for index in range(count)]


def _computed(watch: Watch, now: datetime) -> datetime:
    """The pass of the steps has filled the history back over the two longest steps around a boundary eight hours ago
    (beyond the raw retention), which it returns."""
    boundary = floor_to(now - timedelta(hours=8), LONGEST)
    own = watch.own.id
    _cores(watch, own, 4)
    measure(watch, own, boundary - timedelta(seconds=LONGEST - 60), 40, 40, free=600, binding="cpu", disk=800)
    while not rows(watch, "SELECT backfill_done FROM hub.fleet_step_cursor")[0][0]:
        run(watch, now)
    before = rows(watch, "SELECT backfill_before FROM hub.fleet_step_cursor")[0][0]
    assert before <= boundary - timedelta(seconds=LONGEST)
    return boundary


def _late(watch: Watch, session: str, bucket: datetime) -> None:
    """Two samples of a session at 2.0 cores and of its work VM at 1.0 core in `bucket`: 90 core-seconds."""
    for index in range(2):
        at = bucket + timedelta(seconds=15 * index)
        insert_sample(watch.hub, "session", session, at, watch.own.id, cpu_ratio=2.0)
        insert_sample(watch.hub, "workvm", "wvm-0a1b2c3d", at, watch.own.id, session_id=session, cpu_ratio=1.0)


def _taken_in(watch: Watch, bucket: datetime) -> None:
    for length in fleet_steps.STEPS:
        found = rows(watch, WORK_OF, length, floor_to(bucket, length))
        assert len(found) == 1, (bucket, length, found)
        assert found[0][0] == pytest.approx(90.0), (bucket, length, found)


def test_the_rollup_marks_the_fleets_longest_step() -> None:
    """Review 1 of #3583, hint b: the step the rollup pass marks is the fleet's longest step, from one source."""
    assert rollup.FLEET_STEP_SECONDS == fleet_steps.LONGEST == fleet_steps.STEPS[-1]


def test_late_work_a_writer_without_marks_took_in_reaches_its_steps(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3583, point 1: during a rolling update a rollup pass of the release before takes in late samples
    beyond the raw retention, prunes them and moves the cursor without a mark. The next pass of this release sees the
    gap, marks every longest step of the rollups' retention once, and the pass of the steps takes the late work in; a
    second pass of this release marks nothing more."""
    now = watch.now()
    boundary = _computed(watch, now)
    _quiet(watch, owner)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    buckets = (boundary - timedelta(seconds=600), boundary + timedelta(seconds=300))
    assert max(buckets) < now - RAW_RETENTION
    for bucket in buckets:
        _late(watch, session, bucket)
    _old(watch, now, monkeypatch)
    assert rows(watch, "SELECT count(*) FROM hub.metric_sample") == [(0,)]  # pruned: nothing left to find them by
    assert rows(watch, "SELECT count(*) FROM hub.fleet_work_mark") == [(0,)]
    steps = _retention(now)
    assert _new(watch, now) == len(steps)
    assert [row[0] for row in rows(watch, OPEN)] == steps
    assert run(watch, now).late > 0
    for bucket in buckets:
        _taken_in(watch, bucket)
    assert len(rows(watch, OPEN)) == len(steps) - fleet_steps.LATE_WINDOWS
    marks = rows(watch, "SELECT sum(marks) FROM hub.fleet_work_mark")
    assert _new(watch, now) == 0  # no gap any more: nothing marked again
    assert rows(watch, "SELECT sum(marks) FROM hub.fleet_work_mark") == marks


def test_old_and_new_rollup_passes_alternating_lose_no_late_work(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 1: passes of both releases take turns, each of the release before with late work of its own; every pass of
    this release after one of the release before marks the retention again, and the pass of the steps after it takes
    that pass's late work in."""
    now = watch.now()
    boundary = _computed(watch, now)
    _quiet(watch, owner)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    steps = _retention(now)
    for bucket in (boundary - timedelta(seconds=600), boundary + timedelta(seconds=300)):
        _late(watch, session, bucket)
        _old(watch, now, monkeypatch)
        assert _new(watch, now) == len(steps)
        run(watch, now)
        _taken_in(watch, bucket)
    _old(watch, now, monkeypatch)  # without late work: the gap is still one
    assert _new(watch, now) == len(steps)
    assert _new(watch, now) == 0


def test_a_fresh_quiet_or_restored_hub_sees_no_gap(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Point 1: a hub whose rollup never ran, a quiet hub (no new samples) and a restored hub (the cursor exported with
    both columns) see no writer without marks; the hub of the migration (the column NULL behind a moved cursor) sees
    it once."""
    now = watch.now()
    _quiet(watch, owner)
    cursor = "UPDATE hub.metric_rollup_cursor SET received_through = %s, fleet_marked_through = %s WHERE id = 1"
    watch.desk.execute(cursor, rollup.NEVER, None)  # as migration 0005_metric_rollup_cursor seeded it
    assert _new(watch, now) == 0
    assert _new(watch, now) == 0  # quiet
    restored = now - timedelta(days=3)
    watch.desk.execute(cursor, restored, restored)
    assert _new(watch, now) == 0
    watch.desk.execute(cursor, restored, None)  # as the migration finds a hub that ran before
    assert _new(watch, now) == len(_retention(now))
    assert _new(watch, now) == 0
    # Review 2 of #3610, hint: a writer without marks whose database clock stepped back left the cursor before the
    # point the last pass of this release recorded
    watch.desk.execute(cursor, restored, restored + timedelta(minutes=1))
    assert _new(watch, now) == len(_retention(now))
    assert _new(watch, now) == 0


def test_the_step_that_holds_the_rollups_clock_gets_no_mark_and_the_next_pass_computes_it(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """Review 1 of #3583, hint e: late work in the longest step that holds the rollup pass's clock gets no mark, and
    the next pass of the steps takes it in anyway: it recomputes every platform step of the longest step that holds its
    recent steps."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=5, seconds=150)
    run(watch, now)
    _quiet(watch, owner)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    bucket = floor_to(now, LONGEST) + timedelta(hours=1)  # four hours before the clock: long before `RECENT`
    assert bucket < now - fleet_steps.RECENT - timedelta(hours=2)
    _late(watch, session, bucket)
    assert _new(watch, now) == 0
    assert rows(watch, "SELECT count(*) FROM hub.fleet_work_mark") == [(0,)]
    run(watch, now)
    _taken_in(watch, bucket)


def test_the_redo_keeps_unknown_cores_that_became_known(watch: Watch) -> None:
    """Review 2 of #3583, point 2: a device step stored without cores (the device reported none) keeps none through the
    redo, for every step length, after the device has come to report them; the platform counts it as not measured."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=3, seconds=150)
    own = watch.own.id
    _cores(watch, own, None)
    old = floor_to(now, LONGEST) - timedelta(seconds=2 * LONGEST) + timedelta(seconds=60)
    measure(watch, own, old, 40, 61, free=399, binding="memory", disk=700)
    while not rows(watch, "SELECT backfill_done FROM hub.fleet_step_cursor")[0][0]:
        run(watch, now)
    cores = "SELECT cores FROM hub.fleet_device_step WHERE device_id = %s AND step = %s AND ts = %s"
    load = "SELECT measured, cores FROM hub.fleet_platform_step WHERE step = %s AND ts = %s"
    for length in fleet_steps.STEPS:
        assert rows(watch, cores, own, length, floor_to(old, length)) == [(None,)], length
    _cores(watch, own, 4)  # known now, before the redo
    # Review 2 of #3610, hint: a measurement of another 300-s step of the same longer steps, after the cores became
    # known: the redo inserts its 300-s step with them, and the stored longer steps keep theirs (`REDO_COARSE_FILL`)
    new = old + timedelta(seconds=600)
    assert floor_to(new, 300) != floor_to(old, 300)
    assert floor_to(new, 1800) == floor_to(old, 1800)
    measure(watch, own, new, 40, 61, free=399, binding="memory", disk=700)
    watch.desk.execute(redo_statement())
    passes = 0
    while rows(watch, "SELECT redo_before FROM hub.fleet_step_cursor")[0][0] is not None:
        run(watch, now)
        passes += 1
        assert passes <= 4
    assert rows(watch, cores, own, 300, floor_to(new, 300)) == [(4,)]
    for length in fleet_steps.STEPS:
        assert rows(watch, cores, own, length, floor_to(old, length)) == [(None,)], length
        assert rows(watch, load, length, floor_to(old, length)) == [(0, 0)], length


def test_a_marked_step_across_the_retention_edge_takes_the_late_work_of_its_covered_steps(
    watch: Watch, owner: psycopg.Connection[Any]
) -> None:
    """Review 2 of #3583, point 3, through the rollup pass and its mark: late work arrives in the part of a longest step
    after the rollups' retention edge. The pass of the steps recomputes the marked step, and each of its steps takes the
    work or keeps it by its own start (`work_kept`): the shorter steps after the edge take the late work, the 300-s step
    before the edge and the longest step itself keep the work stored."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=3, seconds=150)
    part = floor_to(now - ROLLUP_RETENTION, LONGEST)
    bucket = part + timedelta(seconds=LONGEST - 300)
    before = part + timedelta(seconds=60)
    assert floor_to(before, 300) < fleet_steps.work_kept(now) < floor_to(bucket, 7200)
    for at in (before, bucket):
        for length in fleet_steps.STEPS:  # stored before the late work, with the work of then
            watch.desk.execute(
                "INSERT INTO hub.fleet_platform_step (step, ts, devices, measured, cores, use_core_milli, core_seconds)"
                " VALUES (%s, %s, 0, 0, 0, 0, 900) ON CONFLICT DO NOTHING",
                length,
                floor_to(at, length),
            )
    watch.desk.execute(
        "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = true,"
        " redo_before = NULL WHERE id = 1",
        floor_to(now, 300),
        part,
    )
    _quiet(watch, owner)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    _late(watch, session, bucket)
    assert _new(watch, now) == 1
    assert rows(watch, OPEN) == [(part, 1, 0)]
    assert run(watch, now).late > 0
    for length in (300, 1800, 7200):
        assert rows(watch, WORK_OF, length, floor_to(bucket, length)) == [(pytest.approx(90.0),)], length
    assert rows(watch, WORK_OF, 300, floor_to(before, 300)) == [(900.0,)]
    assert rows(watch, WORK_OF, LONGEST, part) == [(900.0,)]
    assert rows(watch, OPEN) == []


def test_after_a_gap_the_marks_at_the_retention_edge_go_first(
    watch: Watch, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3610, point 1: after a gap every longest step of the retention is open. A mark at the edge that was
    open before and the late work an old writer took in near the edge are right after the first pass of the steps,
    which takes the marks that reach the edge within a day first, oldest first; the newest marks still progress in that
    pass and in each pass after it, while the clock moves on."""
    now = floor_to(watch.now(), LONGEST) + timedelta(hours=3, seconds=150)
    part = floor_to(now - ROLLUP_RETENTION, LONGEST)
    early = part + timedelta(seconds=LONGEST - 300)  # the old writer's late work, after the edge in `part`
    marked = part + timedelta(seconds=LONGEST + 300)  # late work a pass of this release marked before the gap
    assert fleet_steps.work_kept(now) < floor_to(early, 7200)
    watch.desk.execute(
        "UPDATE hub.fleet_step_cursor SET computed_through = %s, backfill_before = %s, backfill_done = true,"
        " redo_before = NULL WHERE id = 1",
        floor_to(now, 300),
        part,
    )
    _quiet(watch, owner)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    _late(watch, session, marked)
    assert _new(watch, now) == 1
    _late(watch, session, early)
    _old(watch, now, monkeypatch)
    steps = _retention(now)
    assert len(steps) >= 360
    assert _new(watch, now) == len(steps)
    assert len(rows(watch, OPEN)) == len(steps)
    run(watch, now)
    for length in (300, 1800, 7200):
        assert rows(watch, WORK_OF, length, floor_to(early, length)) == [(pytest.approx(90.0),)], length
    _taken_in(watch, marked)
    # the five steps that reach the edge within a day, and the three newest
    assert [row[0] for row in rows(watch, OPEN)] == steps[5:-3]
    for index in range(1, 4):
        run(watch, now + timedelta(seconds=300 * index))
        assert [row[0] for row in rows(watch, OPEN)] == steps[5 : -3 - 8 * index], index


def test_a_missing_cursor_row_reads_as_nothing_computed(watch: Watch, owner: psycopg.Connection[Any]) -> None:
    """Review 2 of #3035, point 7: the migration seeds the cursor's row and the writer may not delete it (only the
    owner can, as here), but the reader keeps its guard as its neighbours do (`agent_hub.monitoring.capacity.progress`,
    `runner_hours`): without the row every step reads as not computed, through the real read of both routes."""
    run(watch, watch.now())
    owner.execute("DELETE FROM hub.fleet_step_cursor")
    try:
        reader = admin(watch)
        for path in (ROUTE, f"/v1/platform/fleet/{watch.own.id}/series"):
            found = answer(reader, path, "1h")
            assert found["computed_through"] is None
            assert not any(point["computed"] for point in found["points"])
    finally:
        owner.execute("INSERT INTO hub.fleet_step_cursor (id) VALUES (1)")


def test_the_computed_flag_follows_the_cursor() -> None:
    at = datetime.fromisoformat("2026-12-26T12:00:00+00:00")
    hour = timedelta(hours=1)
    assert fleet_series.computed(at, None, None) is False
    assert fleet_series.computed(at, at + hour, at) is True
    assert fleet_series.computed(at, at, at - hour) is False  # at or after computed_through
    assert fleet_series.computed(at - 2 * hour, at, at - hour) is False  # before the back-fill reached
    assert fleet_series.pct(0, 0) is None
    assert fleet_series.pct(1001, 10, 1) == 100.0
    assert fleet_series.pct(113, 4) == 28.3  # 28.25: a half is rounded up, as the database rounds the free figures
