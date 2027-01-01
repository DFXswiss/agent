"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6, V34): `GET /v1/monitoring/runner-usage` at the hub at
production's volume, every single request of every range and every statement behind it.

The estate is the one of `test_rollup_pass_timing.py`, which holds production's planner estimates of 2026-12-25: 2.28
million rollups of 103,047 sessions and work VMs, 60,455 of them with a measured CPU, the raw samples of the last 7 h
and 42,500 sessions of 300 people. Here the caller reads all of it: every session lies in one workgroup of the caller's
organization, where production spreads them over many, so no organization of that volume is read more slowly. The rollup
pass stands 10 minutes back and its back-fills are done, as in operation. Not measured: the read per session, which
answers only until the back-fill after the migration reached the window (`capacity.measured_entities`), and a read with
empty caches, for the estate was just written (V34 names those figures).

Measured at the hub (`HubTime`: from the request handed to the application to the last byte handed to the transport):
per range everybody, the first page of 10, the first page of 200 and the 200 after the first page of 10, `TRIES`
requests each, the first one after the estate was written included. Each statement of the route is measured by the
hub's own timing (`agent_hub.http.timing.TIMINGS`), and the statement budget of the test run fails the test on any one
over the maximum as well. The bound holds for the slowest single request and statement; no percentile and no average
decides."""

from __future__ import annotations

import statistics
from datetime import timedelta
from typing import Any, cast

import pytest

from agent_hub.http import maximum, timing
from agent_hub.monitoring import capacity, rollup
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_rollup_pass_timing import LIFE, SAMPLES, SEED, SESSIONS
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

BOUND = maximum.of_seconds("GET /v1/monitoring/runner-usage")
"""ADR-1191 section 1: every request and every statement within the maximum, each single one."""
ROUTE = "/v1/monitoring/runner-usage"
TRIES = 20
PEOPLE = 300
"""The owners of the sessions of `SEED`."""
UNREAD = ("hub.reservation_counter", "hub.cost_hour", "hub.test_vm")
"""The tables of `SEED` the route does not read."""
TABLES = (
    "hub.session",
    "hub.metric_rollup",
    "hub.metric_rollup_2h",
    "hub.metric_sample",
    "hub.metric_total",
    "hub.runner_usage_entity",
    "hub.runner_usage_last",
    "hub.runner_usage_2h",
    "hub.runner_usage_day",
)
_MINE = (
    "UPDATE hub.session s SET org_id = %(org)s, wg_id = %(wg)s, created_at = e.born, state = 'working',"
    " owner_id = overlay(overlay(s.owner_id::text PLACING '7' FROM 15) PLACING '8' FROM 20)::uuid,"
    f" ended_at = CASE WHEN e.born + interval '{LIFE * 5} minutes' < %(now)s"
    f" THEN e.born + interval '{LIFE * 5} minutes' END"
    " FROM public.entity e WHERE e.kind = 'session' AND e.session_id = s.id"
)
"""Every session of the estate is one of the caller's workgroup and lives as long as it is measured; its owner's ID gets
the version and variant the contract asks for."""


def _estate(watch: Watch, database: HubDatabase) -> None:
    """The estate of the module docstring, by the test's own superuser connection (no statement of the hub)."""
    now = watch.now()
    reached = rollup.bucket_start(now) - timedelta(minutes=10)
    with database.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        for statement in SEED.split(";\n"):
            if not any(f"INSERT INTO {table} " in statement for table in UNREAD):
                query = statement.replace("%", "%%").replace("%%(", "%(")
                admin.execute(cast(Any, query), {"now": rollup.bucket_start(now), "raw": reached})
        admin.execute(cast(Any, SAMPLES), {"since": now - rollup.RAW_RETENTION, "until": now})
        admin.execute(cast(Any, _MINE), {"org": watch.mine.id, "wg": watch.mine.default_wg, "now": now})
        admin.execute("ANALYZE hub.session, hub.metric_rollup, hub.metric_total, hub.metric_sample")
        while capacity.progress(cast(Any, admin))[1] != rollup.NEVER:
            rollup.backfill_coarse(cast(Any, admin), now)
        admin.execute("ANALYZE hub.metric_rollup_2h")
        while capacity.usage_progress(cast(Any, admin)) != rollup.NEVER:
            rollup.backfill_usage(cast(Any, admin), now)
    quiet(database, *TABLES)


@pytest.fixture
def usage_estate(watch: Watch, migrated_db: HubDatabase) -> None:
    with statement_budget.fixture_setup("usage_estate"):
        _estate(watch, migrated_db)


@pytest.mark.timing
@pytest.mark.timeout(1200)
@pytest.mark.usefixtures("usage_estate")
def test_the_runner_usage_answers_every_request_within_the_maximum_at_production_volume(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    runs: dict[str, list[float]] = {}
    record = timing.TIMINGS.statement

    def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        # every single run of each statement shape of the route
        record(owner, shape, seconds, *limit)
        if ROUTE in owner:
            runs.setdefault(f"{shape.digest} {shape.text}", []).append(seconds)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)
    lines: list[str] = []
    over = 0
    for range_id in capacity.RANGES:
        whole: dict[str, Any] = {}
        after = ""
        for limit, follows in ((None, False), ("10", False), ("200", False), ("200", True)):
            page = {} if limit is None else {"limit": limit}
            if follows:
                page["before"] = after
            start = len(hub_time.seconds)
            body: dict[str, Any] = {}
            for _ in range(TRIES):
                response = watch.admin.browser.get(ROUTE, params={"org": watch.mine.id, "range": range_id, **page})
                assert response.status_code == 200, response.text
                body = response.json()
            if limit is None:
                whole = body
            shown = [person["user_id"] for person in whole["people"]]
            first = 10 if follows else 0
            most = len(shown) if limit is None else int(limit)
            assert [person["user_id"] for person in body["people"]] == shown[first : first + most]
            assert (body["total"], body["pending"]) == (whole["total"], None)
            after = after or body.get("next_before") or ""  # the cursor of the first page of 10
            found = hub_time.seconds[start:]
            over += sum(value > BOUND for value in found)
            lines.append(
                f"runner usage {range_id} {'everybody' if limit is None else f'limit {limit}'}"
                f"{' follows' if follows else ''}: {len(body['people'])} of {len(shown)} people, largest"
                f" {max(found) * 1000:.1f} ms, median {statistics.median(found) * 1000:.1f} ms;"
                f" every request ms {[round(value * 1000, 1) for value in found]}"
            )
    lines.extend(
        f"runner usage statement: {len(found)} runs, largest {max(found) * 1000:.1f} ms,"
        f" median {statistics.median(found) * 1000:.1f} ms: {shape[:160]}"
        for shape, found in sorted(runs.items(), key=lambda item: -max(item[1]))
    )
    print("\n".join(lines))
    # the longest range holds everybody of the estate and nearly every session of it
    assert whole["total"]["people"] == PEOPLE
    assert whole["total"]["sessions"] > SESSIONS * 0.9
    assert runs
    slowest = max(value for found in runs.values() for value in found)
    assert (over, slowest <= BOUND) == (0, True), "\n".join(lines)
