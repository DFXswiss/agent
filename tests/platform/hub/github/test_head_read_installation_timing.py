"""U-HUB-github (timing, ADR-1778 section 9, ADR-1191): `PUT /v1/github-identities/{id}/head-read-installation` answers
every single call within the maximum in the hub's process, every database statement of it stays within the maximum, and
so do the two statements the job `centralbuilds.loop` runs at use for the head read installation
(`centralbuilds.jobs.head_allowed`: the organization's current authorization and its current overview setting), on a
real PostgreSQL with 50,000 company records of other organizations that hold the App with a chosen installation and an
authorized head read installation, and 50,000 overview settings of other organizations.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`): `CALLS` calls that each change the authorization (two in turn, so every call writes its row and its
audit entry) and `CALLS` identical repeats (unchanged). Every statement is taken from the hub's own figures
(`agent_hub.http.timing.TIMINGS`, a fresh instance for the test): its largest single duration under its owner. The
99th percentile and the median are printed only as an aid for reports. Synthetic data only."""

from __future__ import annotations

import gc
import time
from typing import Any

import psycopg
import pytest

from agent_hub.centralbuilds.jobs import head_allowed
from agent_hub.dfx_app.binding import HEAD_READ_BOUND
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import Studio
from tests.platform.hub.github.test_installation_timing import APP, OTHERS, VOLUME, _record
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS = 200
WARM = 20
JOB_RUNS = 200
HEAD_VOLUME = f"""
UPDATE hub.github_app SET head_read_installation_id = installation_id + 500000,
  head_read_account_id = account_id + 500000 WHERE installation_id IS NOT NULL;
INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at)
SELECT {V7}, ARRAY['example-org/repo-1', 'example-org/repo-2', 'recipe-org/image-recipe'], %(admin)s, %(now)s
  FROM generate_series(1, {OTHERS});
ANALYZE hub.github_app, hub.core_pull_overview
"""


@pytest.mark.timing
def test_the_head_read_route_and_the_jobs_statements_stay_below_the_maximum(
    studio: Studio, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub = studio.hub
    record = _record(studio)
    now = hub.clock()
    values = {"now": now, "app": APP["app_id"], "slug": APP["slug"], "admin": studio.scene.admin.id}
    for statement in (VOLUME + ";" + HEAD_VOLUME).split(";"):  # the seed, outside the hub's figures
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.credential", "hub.github_app", "hub.core_pull_overview")
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    admin = studio.scene.admin.browser
    path = f"/v1/github-identities/{record}/head-read-installation"
    choices = ({"installation_id": 7373, "account_id": 3003}, {"installation_id": 8484, "account_id": 4004})

    def call(choice: dict[str, int]) -> None:
        hub.clock.advance(1)
        response = admin.put(path, json=choice)
        assert response.status_code == 200, response.text

    for index in range(WARM):
        call(choices[index % 2])
    gc.collect()
    measured: dict[str, list[float]] = {"changed": [], "unchanged": []}
    for index in range(CALLS):
        before = len(timer.seen)
        call(choices[index % 2])
        assert len(timer.seen) == before + 1
        measured["changed"].append(timer.seen[-1])
    for _ in range(CALLS):
        before = len(timer.seen)
        call(choices[1])
        measured["unchanged"].append(timer.seen[-1])
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    statements = [item for item in found.snapshot().statements if "head-read-installation" in item.owner]
    assert statements, [item.owner for item in found.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), over
    slow = [
        (item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements if item.largest >= BOUND_SECONDS
    ]
    assert slow == []
    _the_jobs_statements(studio)


def _the_jobs_statements(studio: Studio) -> None:
    """`head_allowed` of the scene's organization, `JOB_RUNS` times with its setting in place, each run's two
    statements timed one by one (the job runs outside every request; ADR-1191 holds its statements to the bound)."""
    studio.execute(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos",
        studio.org,
        ["example-org/repo-1", "recipe-org/image-recipe"],
        studio.scene.admin.id,
        studio.hub.clock(),
    )
    durations: dict[str, list[float]] = {"authorization": [], "setting": [], "both": []}
    with studio.hub.pool.connection() as connection:
        for _ in range(JOB_RUNS):
            start = time.perf_counter()
            connection.execute(HEAD_READ_BOUND, (studio.org, APP["app_id"])).fetchall()
            middle = time.perf_counter()
            connection.execute("SELECT repos FROM hub.core_pull_overview WHERE org_id = %s", (studio.org,)).fetchone()
            end = time.perf_counter()
            allowed = head_allowed(connection, studio.org, APP["app_id"], (8484, 4004))
            durations["authorization"].append(middle - start)
            durations["setting"].append(end - middle)
            durations["both"].append(time.perf_counter() - end)
            assert allowed == {"example-org/repo-1", "recipe-org/image-recipe"}
    for name, values in durations.items():
        print("job ms max/p99/median", name, [round(value, 2) for value in figures(values)])
    assert all(value < BOUND_SECONDS for values in durations.values() for value in values), {
        name: round(max(values) * 1000, 2) for name, values in durations.items()
    }
