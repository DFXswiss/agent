"""U-HUB-open-history (timing, ADR-1191, rule E-87): the history of the open pull requests at its full volume.

50 repositories with 1,000 pull requests each (900 open), half of the open ones linked to tasks of 20 people in three
workgroups, the setting at its 50 entries, and 30 days of snapshots: 1,440 slots, each with its rows per person and
workgroup. Measured, each single one within the maximum:

- every request of `GET /v1/orgs/{org}/pulls/open-history` through the hub app (signature, rights, read log,
  statements, encoding): the longest window for everyone and for one person, `CALLS` times each;
- every statement of the job `pulls.open_history` at that volume (`agent_hub.http.timing`): the first pass, which
  settles the 30 days of the chart a day per transaction, one that takes the snapshot of a new slot and settles it, and
  both with two jobs at once, as two hubs of a deployment run them: no statement of either waits for the other. The
  snapshot reads the 45,000 open pull requests with the person and workgroup of each, `history.PAGE` per statement.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import every, history, shown
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measured import measured
from tests.platform.hub.pulls.routes.test_age_filter_timing import POINTS
from tests.platform.hub.pulls.routes.test_pull_overview_timing import PULLS, REPOS, SEED, SETTING, counted
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

CALLS = 100
BOUND_SECONDS = maximum.DEFAULT_SECONDS
PEOPLE, WGS = 20, 3
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
LINKS = f"""
CREATE TEMP TABLE person_of AS SELECT p, {V7} AS id FROM generate_series(0, {PEOPLE - 1}) p;
CREATE TEMP TABLE wg_of AS SELECT w, CASE WHEN w = 0 THEN %(wg)s::uuid ELSE {V7} END AS id
  FROM generate_series(0, {WGS - 1}) w;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, assignee_id, state, created_at, state_at, last_activity_at)
SELECT {V7}, %(org)s, w.id, o.id, CASE WHEN p.p %% 2 = 0 THEN o.id END, 'working', %(now)s, %(now)s, %(now)s
FROM person_of p JOIN person_of o ON o.p = p.p JOIN wg_of w ON w.w = p.p %% {WGS};
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT {V7}, %(org)s, x.repo_id, x.number,
  (SELECT t.id FROM hub.task t WHERE t.org_id = %(org)s ORDER BY t.id OFFSET (x.number %% {PEOPLE}) LIMIT 1),
  'title', %(now)s
FROM hub.core_pull x WHERE x.org_id = %(org)s AND x.state = 'open' AND x.number %% 2 = 1;
ANALYZE hub.task, hub.core_pull_task, hub.core_pull
"""
HISTORY = f"""
INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete, unattributed)
SELECT {V7}, %(org)s, %(first)s::timestamptz + s * interval '{history.SLOT_SECONDS} seconds',
  %(first)s::timestamptz + s * interval '{history.SLOT_SECONDS} seconds' + interval '5 seconds',
  %(repos)s, 45000, 0, true, 22500
FROM generate_series(0, %(slots)s - 1) s;
INSERT INTO hub.core_pull_open_person (snapshot_id, org_id, slot, person_id, wg_id, open)
SELECT s.id, %(org)s, s.slot, t.owner_id, t.wg_id, 1125
FROM hub.core_pull_open_snapshot s CROSS JOIN hub.task t WHERE s.org_id = %(org)s AND t.org_id = %(org)s;
ANALYZE hub.core_pull_open_snapshot, hub.core_pull_open_person
"""
SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.task",
    "hub.core_pull_task",
    "hub.core_pull_open_snapshot",
    "hub.core_pull_open_person",
)


def run_all(owner: psycopg.Connection[Any], script: str, params: dict[str, Any]) -> None:
    for statement in script.split(";"):
        if statement.strip():
            owner.execute(statement, params)


def measure(request: Callable[[], httpx.Response]) -> list[float]:
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        response = request()
        durations.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
    return durations


def job(desk: Desk, monkeypatch: pytest.MonkeyPatch, *, written: int, hubs: int = 1) -> list[float]:
    """One pass of the job in each of `hubs` hubs at once, which write `written` snapshots together: the slowest run of
    each of its statements."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    met = threading.Barrier(hubs)

    def a_pass() -> int:
        met.wait(30)
        return timing.owned("job", "pulls.open_history", history.run_job)(desk.hub.app.state.hub)

    with ThreadPoolExecutor(hubs) as pool:
        assert sum(run.result() for run in [pool.submit(a_pass) for _ in range(hubs)]) == written
    kept = [one for one in figures.snapshot().statements if one.owner == "job pulls.open_history"]
    for one in sorted(kept, key=lambda one: one.largest, reverse=True)[:5]:
        print(f"  {one.largest * 1000:5.1f} ms of {one.count}: {one.shape.text[:120]!r}")
    measured("pulls.open_history", max(one.largest for one in kept), "the slowest statement of a pass")
    return [one.largest for one in kept]


@pytest.mark.timing
def test_the_history_and_every_statement_of_its_job_stay_within_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    now, org = desk.hub.clock(), desk.scene.org
    run_all(owner, SEED, {"org": org, "now": now})
    run_all(owner, LINKS, {"org": org, "now": now, "wg": desk.scene.wg})
    slots = 30 * 86_400 // history.SLOT_SECONDS
    first = history.slot_of(now) - timedelta(seconds=slots * history.SLOT_SECONDS)
    run_all(owner, HISTORY, {"org": org, "first": first, "slots": slots, "repos": SETTING})
    quiet(migrated_db, *SEEDED)
    reader = desk.scene.reader.browser
    assert desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    # the first pass finds a repository without a current read: it takes no snapshot yet and settles the 30 days before
    owner.execute("UPDATE hub.core_repo SET read_error = 'forbidden' WHERE org_id = %s", (org,))
    statements = {"two jobs at once, the 30 days before": job(desk, monkeypatch, written=0, hubs=2)}
    owner.execute("UPDATE hub.core_repo SET read_error = NULL WHERE org_id = %s", (org,))
    pulls = counted(owner, migrated_db, org, now)
    quiet(migrated_db, *POINTS)
    statements["job, a new slot"] = job(desk, monkeypatch, written=1)
    desk.hub.clock.advance(history.SLOT_SECONDS)
    owner.execute("UPDATE hub.core_repo SET read_at = %s WHERE org_id = %s", (desk.hub.clock(), org))
    with owner.transaction():
        shown.settle(owner, UUID(str(org)), desk.hub.clock(), worked=pulls)
    statements["two jobs at once, a new slot"] = job(desk, monkeypatch, written=1, hubs=2)
    found = owner.execute(
        "SELECT owner_id FROM hub.task WHERE org_id = %s AND wg_id = %s LIMIT 1", (org, desk.scene.wg)
    ).fetchone()
    assert found is not None
    person = found[0]
    base = f"/v1/orgs/{org}/pulls/open-history?days=30"
    everyone = reader.get(base).json()["points"]
    assert len(everyone) == slots
    assert {point["state"] for point in everyone} == {"complete"}
    assert everyone[-1]["open"] == REPOS * (PULLS - PULLS // 10)
    person_query = f"{base}&wg={desk.scene.wg}&person={person}&form={every.FORM_WG}"
    mine = reader.get(person_query).json()["points"]
    assert len(mine) == slots
    assert {point["open"] for point in mine[:-2]} == {1125}  # the last two are the slots the job took itself
    durations = {
        "history, everyone": measure(lambda: reader.get(base)),
        "history, one person": measure(lambda: reader.get(person_query)),
        **statements,
    }
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    medians = {name: round(statistics.median(values) * 1000, 1) for name, values in durations.items()}
    over = {name: sum(value > BOUND_SECONDS for value in values) for name, values in durations.items()}
    print("median ms:", medians)
    print("per request or statement, the maximum in ms:", maxima)
    job_summary(f"`routes/test_open_history_timing.py`: maximum in ms {maxima}, over the maximum {over}")
    assert not any(over.values()), (maxima, over)
