"""U-HUB-pull-overview person (timing, ADR-1191 V47, rule E-87): `GET /v1/orgs/{org}/pulls/open-counts` and
`GET /v1/orgs/{org}/pulls/open-list` with a responsible person and without the age, on the volume of
`test_pull_overview_timing` - 50 repositories with 1,000 pull requests each (900 open), 9,000 of them claimed by two
persons' tasks, the reader a person with 3,001 tasks - without its backlog of waiting read-log rows (`VOLUME`).

Before the repair the person's read scanned every open pull request of the setting and grouped every claimed one
(`overview._mine`), about 40 ms of statement per request on a work VM of 1 core and about twice that while the hub
chained a backlog of read-log rows beside it (V47). Now it starts from the person's task links
(`overview._mine_by_person`) and runs without JIT (the person's estimate passes `jit_above_cost`: 0.5 to 1.3 s of
compiling) and unprepared. The list of one repository keeps its shape (`_mine` over that one repository, cheaper there)
and is measured beside it. `CALLS` requests of each read through the hub app as a member's signed request on a real
PostgreSQL: every single request and every statement the hub records under the two routes (`agent_hub.http.timing`)
stays below 100 ms - no percentile, no second round (ADR-1191 section 2). The test prints the slowest, p99 and median
per request and the slowest statement, the figures of the hub call inventory. Marked `timing`: CI runs it without
coverage tracing (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.http import limits, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.test_pull_overview_timing import (
    CLAIMED,
    CLAIMS,
    PULLS,
    REPOS,
    SEED,
    SEEDED,
    SETTING,
)
from tests.platform.hub.quiet import quiet

CALLS = 100
BOUND_MS = 100.0
ROUTES = ("GET /v1/orgs/{org}/pulls/open-counts", "GET /v1/orgs/{org}/pulls/open-list")
VOLUME = ";".join(part for part in SEED.split(";") if "audit_read_wait" not in part)
"""The volume of `SEED` without its 100,000 waiting read-log rows (`hub.audit_read_wait`, the backlog of the save's
measurement, ADR-1191 V51): the hub chains them in the background for many seconds, and on one core every read measured
meanwhile took about twice as long - the measurement of this read, not the read, would carry that backlog.
`test_pull_overview_timing` keeps it and measures the same read under it."""


def measure(request: Callable[[], httpx.Response]) -> list[float]:
    """`CALLS` requests, each one's time at the client in ms."""
    took = []
    for _ in range(CALLS):
        started = time.perf_counter()
        response = request()
        took.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
    return took


def figures(took: list[float]) -> str:
    """The slowest, p99 and median request in ms."""
    ordered = sorted(took)
    p99 = ordered[len(ordered) * 99 // 100 - 1]
    return f"slowest {ordered[-1]:.1f} / p99 {p99:.1f} / median {statistics.median(took):.1f}"


@pytest.mark.timing
def test_every_request_of_the_person_read_without_age_stays_below_100_ms(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    now = desk.hub.clock()
    tasks = {
        "mine": "abcdef01-0000-7000-8000-000000000001",
        "theirs": "abcdef02-0000-7000-8000-000000000002",
        "wg": desk.scene.wg,
        "reader": str(desk.scene.reader.id),
        "writer": str(desk.scene.writer.id),
    }
    for statement in (VOLUME + ";" + CLAIMS).split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": now, **tasks})
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    org, reader = desk.scene.org, desk.scene.reader.browser
    assert desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    counts, listed = f"/v1/orgs/{org}/pulls/open-counts", f"/v1/orgs/{org}/pulls/open-list"
    mine = {"person": tasks["reader"]}
    # the warm-up, not measured: the person's even numbers in the claimed repositories, none elsewhere
    half = PULLS // 2 - PULLS // 10
    answer = {row["repo"]: row["open"] for row in reader.get(counts, params=mine).json()["repos"]}
    assert [answer[repo] for repo in SETTING] == [half] * CLAIMED + [0] * (REPOS - CLAIMED)
    assert reader.get(listed, params={"repo": "example-org/repo-1", **mine}).json()["open"] == half
    recorded = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", recorded)
    took = {
        "open-counts by person": measure(lambda: reader.get(counts, params=mine)),
        "open-list by person": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1", **mine})),
    }
    snapshot = recorded.snapshot()
    statements = [kept for kept in snapshot.statements if kept.owner in ROUTES]
    longest = max(statements, key=lambda kept: kept.largest)
    hub = {f"{route.method} {route.route}": route.largest * 1000 for route in snapshot.routes}
    # the figures of the hub call inventory
    for name, values in took.items():
        print(f"{name}: {CALLS} requests, {figures(values)} ms at the client")
    at_hub = {name: round(ms, 1) for name, ms in hub.items() if name in ROUTES}
    print(f"at the hub, slowest per route in ms: {at_hub}")
    print(f"the slowest statement {longest.largest * 1000:.1f} ms ({longest.owner}: {longest.shape.text[:100]!r})")
    assert snapshot.failures == 0
    over = {name: [round(ms, 1) for ms in values if ms >= BOUND_MS] for name, values in took.items()}
    assert not any(over.values()), over
    assert all(hub[route] < BOUND_MS for route in ROUTES), hub
    assert longest.largest * 1000 < BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
