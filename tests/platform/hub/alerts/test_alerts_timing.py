"""U-HUB-alerts (timing, rule E-87, ADR-1191, ADR-4754): a pass of the job `alerts.evaluate` with every window full and
`GET /v1/platform/alerts` with as many rows as the list ever holds. The slowest statement of the job is the row `WORK
alerts.evaluate` of the list of the response times, which holds it to the maximum of that row as the route's row does
the answer; the test judges no time (ADR-3753).

The windows hold more than any hub writes: a value a minute for the whole day of the database's size and of the mirror
process's duty and for the six hours of the stored deliveries, `SERIES` series of every other counter and `OVER_KEPT`
routes and statements over their maximum, each with that maximum, in each minute. No production row was read."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from agent_hub.alerts import jobs, rules
from agent_hub.alerts.evaluate import SERIES_MAX
from agent_hub.alerts.routes import ALERTS_MAX
from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.alerts.test_alerts import USED, clocked, context, figures
from tests.platform.hub.measured import measured
from tests.platform.hub.models.test_program_limits_timing import _slowest
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin

ROUTE = "/v1/platform/alerts"
"""Written here, so `scripts/measure_response_time.py` measures the route with this test and its longest list."""
JOB = "alerts.evaluate"
SERIES = 100
SINGLE = (rules.DATABASE, rules.DELIVERY_BYTES, rules.MIRROR_DUTY)
"""The kept metrics of one series."""
PAST = (
    "INSERT INTO hub.alert_input (metric, at, labels, value)"
    " SELECT %s, %s::timestamptz - m * interval '1 minute', CASE WHEN %s = 1 THEN '{}'::jsonb ELSE jsonb_build_object("
    "'route', '/v1/example/' || s, 'le', '0.1', 'lane', 'write', 'closed_by', 'expired', 'outcome', 'refused',"
    " 'method', 'GET', 'kind', 'plain', 'owner', 'GET /v1/example/' || s, 'statement', s::text) END, 0.2"
    " FROM generate_series(1, %s) m, generate_series(1, %s) s"
)
LISTED = (
    "INSERT INTO hub.alert_state (rule, labels, state, rank, listed, since, value, reason, evaluated_at, stale_at)"
    " SELECT r, jsonb_build_object('device', d.id, 'route', s::text), 'firing', 1, true, now(), 1, NULL, now(),"
    " now() + interval '1 minute' FROM unnest(%s::text[]) r, generate_series(1, %s) s,"
    " (SELECT id FROM hub.device LIMIT 1) d"
)


@pytest.fixture
def volume(watch: Watch) -> None:
    """Every window full."""
    with statement_budget.fixture_setup("alerts_volume"):
        for kept in rules.KEPT:
            many = rules.OVER_KEPT if kept.over is not None else SERIES
            series = 1 if kept.metric in SINGLE else many
            watch.desk.execute(PAST, kept.metric, watch.now(), series, kept.seconds // 60, series)
        watch.desk.execute("ANALYZE hub.alert_input")


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_a_pass_with_full_windows_and_the_longest_list_are_measured(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, volume: None
) -> None:
    reader = admin(watch)
    kept_times = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", kept_times)
    passes = []
    for _ in range(4):
        figures(watch, f"{USED} 0.4", f"{rules.DATABASE} 1")
        with clocked(watch), timing.attributed(JOB):
            begun = time.perf_counter()
            jobs.run(context(watch, tmp_path))
            passes.append(time.perf_counter() - begun)
        watch.hub.clock.advance(60)
    with statement_budget.fixture_setup("alerts_volume"):
        watch.desk.execute(LISTED, [rule.id for rule in rules.RULES], SERIES_MAX)

    def answer() -> None:
        response = reader.browser.get(ROUTE)
        assert response.status_code == 200, response.text
        assert ALERTS_MAX - len(rules.RULES) <= len(response.json()["alerts"]) <= ALERTS_MAX

    calls = _slowest(answer)
    statements = kept_times.snapshot().statements
    slowest = max((kept for kept in statements if kept.owner.endswith(JOB)), key=lambda kept: kept.largest)
    print(
        f"\nE-87 {JOB}: passes ms {[round(value * 1000, 1) for value in passes]}"
        f"\nE-87 GET {ROUTE}: {max(calls) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in calls]}"
    )
    measured(JOB, slowest.largest, slowest.shape.text[:120])
