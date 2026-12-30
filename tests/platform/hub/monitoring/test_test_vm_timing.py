"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6) for ADR-1836: the calls and statements the test VM
designation adds or changes, each single one measured at a volume like production's.

The estate: `WORK_VMS` work VMs of the scene's device, sampled every 15 s over the work VM grace (`SAMPLES` each, the
newest of every tenth stopped), a third of them recorded in `hub.test_vm` (half `test_run`, half `ci`) and a sixth in
`hub.ci_vm`; `OTHER_TEST_VMS` rows of `hub.test_vm` and `OTHER_CI_VMS` of `hub.ci_vm` of other sessions (the history
of the whole platform); `PEOPLE` people with their hours of 91 days in the four kinds of `hub.runner_usage_hour`, its
kinds and days.

Measured at the hub as ADR-1191 section 2 says (`Timer` around the app's whole ASGI stack), the slowest of `CALLS`
calls each, after one warm call: `GET /v1/platform/fleet` and `GET /v1/monitoring/runner-hours` of every range. The
fleet's answer is built outside the request (`agent_hub.platform.fleet_store`): its build is timed whole, with
`fleet.KIND_SQL` and for the record with it replaced by the CI rule alone (the build from before the change), and each
of its statements is held to the maximum by the statement budget. The statements of one rollup pass that read
`hub.test_vm` (the hours it recomputes, `NAMED_VMS` and `_HOUR_KIND`) are timed one by one through
`psycopg.Connection.execute`. Every figure is printed (`pytest -s`) and held to the maximum; the tables are vacuumed and
analyzed first (`tests.platform.hub.quiet`)."""

from __future__ import annotations

import gc
import statistics
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum
from agent_hub.monitoring import capacity, rollup
from agent_hub.monitoring.rollup import hour_start
from agent_hub.platform import fleet, routes
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_runner_hours import ROUTE
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

WORK_VMS, SAMPLES = 300, 60
"""Twice the 150 running work VMs of the fleet's own measurement in `docs/platform/hub-call-inventory.md` (#1415),
each sampled every 15 s over the 15 minutes of the work VM grace."""
OTHER_TEST_VMS, OTHER_CI_VMS = 200_000, 200_000
PEOPLE, DAYS = 20, 91
CALLS = 20
BOUND_SECONDS = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1, for every single request and statement."""
SLOWER_SECONDS = 0.010
"""How much slower the median build of the fleet's answer may be with the change than with the build from before it:
the key probe of `hub.test_vm` per listed work VM."""
UUID = "(substr(md5({0}), 1, 12) || '7' || substr(md5({0}), 14, 3) || '8' || substr(md5({0}), 18, 15))::uuid"
WVM = "'wvm-' || lpad(to_hex({0}), 8, '0')"
SAMPLES_SQL = f"""
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, disk_used_bytes, disk_limit_bytes, uptime_seconds, reachable, state, cpus)
SELECT 'workvm', {WVM.format("v")}, %(now)s - g * interval '15 seconds', %(device)s, %(session)s, 0.5, 1024,
  2147483648, 10, 16106127360, 60, true, CASE WHEN g = 0 AND v %% 10 = 0 THEN 'stopped' ELSE 'running' END,
  CASE WHEN v %% 3 = 0 THEN 4 ELSE 1 END
FROM generate_series(1, %(vms)s) v CROSS JOIN generate_series(0, %(samples)s - 1) g;
INSERT INTO hub.metric_latest (entity_kind, entity_id, ts, device_id, session_id, state)
SELECT DISTINCT ON (entity_id) entity_kind, entity_id, ts, device_id, session_id, state FROM hub.metric_sample
WHERE entity_kind = 'workvm' ORDER BY entity_id, ts DESC
"""
TEST_VMS_SQL = f"""
INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)
SELECT {WVM.format("v")}, %(session)s, CASE WHEN v %% 2 = 0 THEN 'test_run' ELSE 'ci' END, %(device)s, 4,
  %(now)s - interval '10 minutes', %(now)s - interval '1 day'
FROM generate_series(1, %(vms)s) v WHERE v %% 3 = 0;
INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at)
SELECT {WVM.format("v")}, %(session)s, %(now)s - interval '1 day' FROM generate_series(1, %(vms)s) v WHERE v %% 6 = 1;
INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at, recorded_at)
SELECT {WVM.format("v")}, {UUID.format("'test-' || v")}, CASE WHEN v %% 2 = 0 THEN 'test_run' ELSE 'ci' END,
  %(device)s, 8, %(now)s - interval '1 hour' - make_interval(secs => v),
  %(now)s - interval '1 hour' - make_interval(secs => v)
FROM generate_series(1, %(other_test)s) v;
INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at)
SELECT {WVM.format("v")}, {UUID.format("'ci-' || v")}, %(now)s - interval '1 hour' - make_interval(secs => v)
FROM generate_series(1, %(other_ci)s) v;
UPDATE hub.metric_rollup_cursor SET received_through = now() - interval '5 minutes' WHERE id = 1
"""
"""The history is recorded before the last rollup pass (`received_through`, 5 minutes ago, as the pass runs every 5
minutes): a pass reads only the test VMs recorded since, as in production."""
HOURS_SQL = f"""
INSERT INTO hub.runner_usage_hour (wg_id, ts, owner_id, kind, core_seconds)
SELECT %(wg)s, %(hour)s - h * interval '1 hour', {UUID.format("'person-' || p")}, k, 100 + h %% 7
FROM generate_series(0, %(hours)s - 1) h CROSS JOIN generate_series(1, %(people)s) p
  CROSS JOIN unnest(ARRAY['session', 'workvm', 'ci', 'test_run']) k;
INSERT INTO hub.runner_usage_hour_kind (wg_id, ts, kind, core_seconds)
SELECT wg_id, ts, kind, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3
  ON CONFLICT (wg_id, ts, kind) DO UPDATE SET core_seconds = EXCLUDED.core_seconds;
INSERT INTO hub.runner_usage_person_hour (wg_id, ts, owner_id, core_seconds)
SELECT wg_id, ts, owner_id, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3
  ON CONFLICT (wg_id, ts, owner_id) DO UPDATE SET core_seconds = EXCLUDED.core_seconds;
INSERT INTO hub.runner_usage_person_day (wg_id, day, owner_id, core_seconds)
SELECT wg_id, (ts AT TIME ZONE 'UTC')::date, owner_id, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3
  ON CONFLICT (wg_id, day, owner_id) DO UPDATE SET core_seconds = EXCLUDED.core_seconds;
UPDATE hub.metric_rollup_cursor SET hours_before = '1970-01-01T00:00:00Z' WHERE id = 1;
INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max, reachable,
  state)
SELECT 'workvm', {WVM.format("v")}, %(bucket)s - b * interval '5 minutes', %(device)s, 20, 0.5, 0.9, true, 'running'
FROM generate_series(1, %(vms)s) v CROSS JOIN generate_series(0, 11) b;
INSERT INTO hub.runner_usage_entity (entity_kind, entity_id, session_id, owner_id, wg_id, first_at, last_at)
SELECT 'workvm', {WVM.format("v")}, %(session)s, %(owner)s, %(wg)s, %(bucket)s - interval '1 hour', %(bucket)s
FROM generate_series(1, %(vms)s) v
"""
"""The hours of the people, and an hour of 5-minute rollups of every work VM with its entity (`runner_usage_entity`),
as the rollup pass keeps them, which the hours a newly recorded test VM touches sum up."""
SEEDED = (
    "hub.metric_sample",
    "hub.metric_latest",
    "hub.test_vm",
    "hub.ci_vm",
    "hub.runner_usage_hour",
    "hub.runner_usage_hour_kind",
    "hub.runner_usage_person_hour",
    "hub.runner_usage_person_day",
)


def _seed(watch: Watch, session: str) -> None:
    now = watch.now()
    values = {
        "now": now,
        "device": watch.own.id,
        "session": session,
        "vms": WORK_VMS,
        "samples": SAMPLES,
        "other_test": OTHER_TEST_VMS,
        "other_ci": OTHER_CI_VMS,
        "wg": watch.mine.default_wg,
        "hour": hour_start(now),
        "bucket": rollup.bucket_start(now),
        "owner": watch.admin.id,
        "hours": DAYS * 24,
        "people": PEOPLE,
    }
    with watch.hub.pool.connection() as connection, connection.transaction():
        for statement in (SAMPLES_SQL + ";" + TEST_VMS_SQL + ";" + HOURS_SQL).split(";"):
            if statement.strip():
                connection.execute(statement, values)


def _slowest(timer: Timer, call: Any) -> tuple[float, float]:
    call()  # warm
    gc.collect()
    timer.seen.clear()
    for _ in range(CALLS):
        call()
    assert len(timer.seen) == CALLS
    return max(timer.seen), statistics.median(timer.seen)


def _build(watch: Watch) -> None:
    """One build of the fleet's stored answer as its builder runs it (`fleet_store.Builds._built`)."""
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        routes._fleet_build(watch.hub.app.state.hub, connection, watch.now())


def _build_times(watch: Watch) -> tuple[float, float]:
    """The slowest and the median of `CALLS` builds, after one warm build."""
    _build(watch)
    seen = []
    for _ in range(CALLS):
        begun = time.perf_counter()
        _build(watch)
        seen.append(time.perf_counter() - begun)
    return max(seen), statistics.median(seen)


def _builds(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[float, float]]:
    """The key probes of `hub.test_vm` run in the build outside the request, each statement held to the bound by the
    statement budget: the whole build with the change, and for the record the build from before it, never held to
    the maximum as a whole (`fleet.KIND_SQL` stays replaced until the caller's `monkeypatch.undo`)."""
    found = {"build of the fleet's answer": _build_times(watch)}
    monkeypatch.setattr(fleet, "KIND_SQL", "(CASE WHEN {ci} THEN 'ci' ELSE 'work' END)")
    found["build of the fleet's answer (before ADR-1836, for the record)"] = _build_times(watch)
    return found


@pytest.fixture
def seeded(watch: Watch, migrated_db: HubDatabase) -> tuple[Watch, str]:
    """The estate of the module docstring, quieted, with the session of its work VMs; its bulk inserts are the test's
    own SQL, reported with the test (`tests/platform/hub/statement_budget.py`)."""
    with statement_budget.fixture_setup("seeded"):
        _task, session = watch.session(watch.own, watch.mine.default_wg)
        _seed(watch, session)
        quiet(migrated_db, *SEEDED, "hub.metric_rollup", "hub.runner_usage_entity")
    return watch, session


@pytest.mark.timing
def test_the_test_vm_designation_holds_the_bound(seeded: tuple[Watch, str], monkeypatch: pytest.MonkeyPatch) -> None:
    watch, session = seeded
    reader = admin(watch)
    figures: dict[str, tuple[float, float]] = {}
    timer = Timer(watch.hub.app.middleware_stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)

    def read_fleet() -> dict[str, Any]:
        response = reader.browser.get("/v1/platform/fleet")
        assert response.status_code == 200, response.text
        return dict(response.json())

    built(reader.browser)  # the stored answer holds the estate (`agent_hub.platform.fleet_store`)
    found = read_fleet()
    assert found["summary"]["test_vms"]["ci"] > 0
    assert found["summary"]["test_vms"]["test_run"] > 0
    figures["GET /v1/platform/fleet"] = _slowest(timer, read_fleet)
    builds = _builds(watch, monkeypatch)
    monkeypatch.undo()
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)
    for range_id in capacity.RANGES:

        def hours(range_id: str = range_id) -> None:
            response = watch.admin.browser.get(ROUTE, params={"org": watch.mine.id, "range": range_id})
            assert response.status_code == 200, response.text
            assert [line["kind"] for line in response.json()["kinds"]] == ["session", "workvm", "ci", "test_run"]

        figures[f"GET {ROUTE} {range_id}"] = _slowest(timer, hours)
    # the rollup pass: every statement that reads hub.test_vm, after a purpose recorded now (its hours recomputed)
    watch.desk.execute(
        "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at)"
        " VALUES ('wvm-00000002', %s, 'test_run', %s, 4, now())",
        session,
        watch.own.id,
    )
    timed: list[tuple[float, str]] = []
    execute = psycopg.Connection.execute

    def measured(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        begun = time.perf_counter()
        try:
            return execute(self, query, *args, **kwargs)
        finally:
            text = str(query)
            if "test_vm" in text:
                timed.append((time.perf_counter() - begun, " ".join(text.split())[:80]))

    monkeypatch.setattr(psycopg.Connection, "execute", measured)
    # the hours of the pass (`rollup.fill_hours`, as `roll_up` runs them), whose statements read hub.test_vm; the rest
    # of the pass is unchanged by ADR-1836 and measured by its own tests
    with watch.hub.pool.connection() as connection, connection.transaction():
        cursor = connection.execute("SELECT received_through FROM hub.metric_rollup_cursor WHERE id = 1").fetchone()
        assert cursor is not None
        assert rollup.fill_hours(connection, watch.now(), rollup.read_touched(connection, cursor[0])) > 0
    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    assert timed, "the pass read hub.test_vm"
    for seconds, text in timed:
        figures[f"rollup statement {text}"] = (seconds, seconds)
    shown = "; ".join(
        f"{name}: slowest {top * 1000:.1f} ms, median {mid * 1000:.1f} ms"
        for name, (top, mid) in (*figures.items(), *builds.items())
    )
    print(
        f"ADR-1836 at the hub (work VMs {WORK_VMS}, samples {WORK_VMS * SAMPLES}, test_vm {OTHER_TEST_VMS}+): {shown}"
    )
    job_summary(f"`monitoring/test_test_vm_timing.py`: {shown}")
    # the read from before the change is printed for the record; the change adds at most its two key probes per VM
    before = builds["build of the fleet's answer (before ADR-1836, for the record)"]
    assert builds["build of the fleet's answer"][1] <= before[1] + SLOWER_SECONDS, (builds, before)
    over = {name: top for name, (top, _mid) in figures.items() if top >= BOUND_SECONDS}
    assert over == {}, over
