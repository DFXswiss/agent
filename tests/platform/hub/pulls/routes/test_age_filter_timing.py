"""U-HUB-age-filter (timing, ADR-1516 section 11, rule E-87): the reads of the one page "Pull Requests" with the query
`age`, alone and with `person`, on the volume of `test_pull_overview_timing` (50 repositories with 1,000 pull requests
each, 900 of them open, opened over the last 400 hours, so every age keeps a part of them; 9,000 claimed by two
persons' tasks) and a history of 30 days of snapshots (1,440 slots, each with the figures by age and 40 person rows,
the first half from before the figures by age): `open-counts`, `open-list` and `open-history` for each age, `CALLS`
times each through the hub app as a member's signed request on a real PostgreSQL. Every single request stays below 100
ms in the hub's process (the owner's rule counts each request, never a percentile); the maximum per read is printed as
the figures of ADR-1191 section 6 and the hub call inventory."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import age, every, history
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.test_pull_overview_timing import CLAIMS, SEED, SEEDED, SETTING, V7, counted
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

CALLS = 60
LIMIT_SECONDS = maximum.DEFAULT_SECONDS
SLOTS = 30 * 86_400 // history.SLOT_SECONDS
PEOPLE = 40
POINTS = ("hub.core_pull_open_slot", "hub.core_pull_open_point", "hub.core_pull_open_window")
"""What the chart reads: the tables the job `pulls.open_history` settles from the snapshots."""
AGES = (
    "UPDATE hub.core_pull SET created_at = %(now)s - make_interval(hours => (number %% 400)::int)"
    " WHERE org_id = %(org)s;"
)
"""Every pull request opened up to 400 hours before: each age of `age.AGES` keeps a part of them."""
SNAPSHOTS = f"""
INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete, unattributed,
  older_24h, older_3d, older_7d)
SELECT {V7}, %(org)s, %(slot)s - make_interval(secs => s * {history.SLOT_SECONDS}),
  %(slot)s - make_interval(secs => s * {history.SLOT_SECONDS}), %(repos)s, 45000, 0, true, 40000,
  CASE WHEN s < {SLOTS // 2} THEN 30000 END, CASE WHEN s < {SLOTS // 2} THEN 20000 END,
  CASE WHEN s < {SLOTS // 2} THEN 10000 END
FROM generate_series(0, {SLOTS - 1}) s;
INSERT INTO hub.core_pull_open_person (snapshot_id, org_id, slot, person_id, wg_id, open, older_24h, older_3d, older_7d)
SELECT n.id, n.org_id, n.slot, CASE WHEN p = 0 THEN %(reader)s::uuid ELSE {V7} END, %(wg)s, 100,
  CASE WHEN n.older_24h IS NOT NULL THEN 60 END, CASE WHEN n.older_24h IS NOT NULL THEN 40 END,
  CASE WHEN n.older_24h IS NOT NULL THEN 20 END
FROM hub.core_pull_open_snapshot n CROSS JOIN generate_series(0, {PEOPLE - 1}) p WHERE n.org_id = %(org)s;
ANALYZE hub.core_pull, hub.core_pull_open_snapshot, hub.core_pull_open_person;
"""


def measure(request: Callable[[], httpx.Response]) -> list[float]:
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        response = request()
        durations.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
    return durations


def bound(get: Callable[..., httpx.Response], path: str, params: dict[str, str]) -> Callable[[], httpx.Response]:
    """One request of `measure`: `get` of `path` with exactly these query parameters."""
    return lambda: get(path, params=params)


@pytest.mark.timing
def test_every_read_of_every_age_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 40)
    now = desk.hub.clock()
    tasks = {
        "mine": "abcdef01-0000-7000-8000-000000000001",
        "theirs": "abcdef02-0000-7000-8000-000000000002",
        "wg": desk.scene.wg,
        "reader": str(desk.scene.reader.id),
        "writer": str(desk.scene.writer.id),
    }
    values = {
        "org": desk.scene.org,
        "now": now,
        "slot": history.slot_of(now),
        "repos": SETTING,
        **tasks,
    }
    for statement in (SEED + CLAIMS + AGES + SNAPSHOTS).split(";"):
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, *SEEDED, "hub.core_pull_open_snapshot", "hub.core_pull_open_person")
    org, reader = desk.scene.org, desk.scene.reader.browser
    admin = desk.scene.admin.browser
    assert admin.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    counted(owner, migrated_db, org, now)
    # the job settles the 30 days of the chart, a day per transaction; its slot of now has its snapshot already
    assert history.run_job(desk.hub.app.state.hub) == 0
    quiet(migrated_db, *POINTS)
    counts, listed = f"/v1/orgs/{org}/pulls/open-counts", f"/v1/orgs/{org}/pulls/open-list"
    chart = f"/v1/orgs/{org}/pulls/open-history"
    mine = {"wg": tasks["wg"], "person": tasks["reader"], "form": every.FORM_WG}
    # the warm-up: each age keeps fewer pull requests the older it is, and the chart has its gap and its figures
    totals = [reader.get(counts, params={"age": choice}).json()["total"] for choice in age.AGES]
    whole = reader.get(counts).json()["total"]
    assert whole > totals[0] > totals[1] > totals[2] > 0, (whole, totals)
    points = reader.get(chart, params={"age": "3d", "days": "30"}).json()["points"]
    assert {point["state"] for point in points} == {"absent", "complete"}
    assert now - history.slot_of(now) < timedelta(seconds=history.SLOT_SECONDS)
    durations: dict[str, list[float]] = {}
    # the hub's own recording of every statement of the measured requests (`agent_hub.http.timing`)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    for choice in age.AGES:
        aged = {"age": choice}
        durations[f"open-counts {choice}"] = measure(bound(reader.get, counts, aged))
        durations[f"open-counts {choice} by person"] = measure(bound(reader.get, counts, {**aged, **mine}))
        durations[f"open-list {choice}"] = measure(bound(reader.get, listed, {"repo": "example-org/repo-1", **aged}))
        durations[f"open-list {choice} by person"] = measure(
            bound(reader.get, listed, {"repo": "example-org/repo-1", **aged, **mine})
        )
        durations[f"open-history {choice} 30 days"] = measure(bound(reader.get, chart, {**aged, "days": "30"}))
        durations[f"open-history {choice} 30 days by person"] = measure(
            bound(reader.get, chart, {**aged, "days": "30", **mine})
        )
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    print("per request, the maximum in ms:", maxima)
    medians = {name: round(sorted(values)[len(values) // 2] * 1000, 1) for name, values in durations.items()}
    print("per request, the median in ms:", medians)
    over = {name: [round(v * 1000) for v in values if v >= LIMIT_SECONDS] for name, values in durations.items()}
    print("over the maximum:", {name: found for name, found in over.items() if found})
    job_summary(f"`routes/test_age_filter_timing.py` (hub routes), per request the maximum in ms: {maxima}")
    statements = [kept for kept in figures.snapshot().statements if "/pulls/open-" in kept.owner]
    # the read without the age filter, unchanged by it, on the same machine: the figure of the existing entry V47 of
    # the hub call inventory, printed beside the age filter's and judged by `test_pull_overview_timing.py`
    before = measure(lambda: reader.get(counts, params=mine))
    print(f"open-counts by person without age: slowest {max(before) * 1000:.1f} ms")
    longest = max(statements, key=lambda kept: kept.largest)
    print(
        f"{sum(kept.count for kept in statements)} statements, the longest {longest.largest * 1000:.1f} ms"
        f" ({longest.owner}: {longest.shape.text[:120]!r})"
    )
    slow = {name: sum(1 for value in values if value >= LIMIT_SECONDS) for name, values in durations.items()}
    assert all(count == 0 for count in slow.values()), (slow, maxima)
    assert longest.largest < LIMIT_SECONDS, f"a statement over the maximum: {longest}"
